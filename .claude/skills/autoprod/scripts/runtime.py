#!/usr/bin/env python3
"""Bounded cmux designer loop. One launchd job per workspace, no permanent service."""
import argparse, fcntl, json, os, re, runpy, subprocess as sp, sys, time, roles
from pathlib import Path
from contextlib import ExitStack
from integration import STEPS, SUCCESS, failed_landing, correction
from delivery import active, dispatch, endpoint, history, lookup, notify, reconcile, registry, replay_pending, utc, write_event
from resources import admission, budget, cmd
from roles import read, save, assert_roles
from observations import inventory, verified, binding, source_revision, reject_output, consumed, check_receipts, watch_failure

home=Path.home()
here=Path(__file__).resolve()
root=home/'.local/state/autoprod'
os.umask(0o077)

def duration(token):
    parser=here.parents[2]/'mairon-loop/scripts/window.py'
    if parser.is_file():
        return runpy.run_path(str(parser))['parse_duration_token'](token)['seconds']
    # Standalone installations do not ship the optional window adapter.
    match=re.fullmatch(r'([1-9][0-9]*)\s*(m|min|mins|minutes?|h|hrs?|hours?)', token.strip(), re.I)
    if not match:raise ValueError('positive minutes or hours required')
    return int(match[1])*(60 if match[2].lower().startswith('m') else 3600)

def next_step(last,until,now,stop=False):
    if stop or now>=until:return 'finish',None
    return ('audit' if now>=last+3600 else 'wait'), min(until,last+3600)

def check_window(c):
    if (type(c['started']) is not int or type(c['until']) is not int or c['until']<=c['started']
            or c['original_started_at']!=utc(c['started']) or c['approved_for_started_at']!=utc(c['started'])
            or c['approved_until']!=utc(c['until'])):
        raise ValueError('run clock differs from recorded approval')

def needs_audit(rows,slot):
    return not any(r.get('event')=='audit' and r.get('slot')==slot and r.get('status')!='replayed' for r in rows)

def freeze(base,slot):
    if not isinstance(slot,int):slot=f'{slot}-{time.time_ns()}'
    dest=base/f'forecast-{slot}.json'
    if dest.exists():return
    source=base/'forecast.json'
    if source.is_file():save(dest,read(source))
    else:write_event(base,'missing_forecast',slot=slot)

def check_endpoint(c):
    if endpoint(c)!=c['endpoint']:raise RuntimeError('coordinator changed')

def check(base,c,slot,*,admit=False):
    # Serialize observation and decision so an earlier result cannot overtake a later one.
    with (base/'audit.lock').open('a') as lock, ExitStack() as audit:
        fcntl.flock(lock,fcntl.LOCK_EX)
        if not active(base,c):return 'expired'
        with roles.ownership(base,c) as epoch:
            if slot in STEPS:write_event(base,'boundary_started',slot=slot)
            if admit and not admission():raise RuntimeError('resource floor')
            audit.enter_context(watch_failure(base,c,slot,epoch))
            failed=failed_landing(history(base))
            if slot in ("plan","preflight") and failed:
                if not (base/'target.json').is_file() or not correction(read(base/'target.json'),failed):
                    return "unresolved landing"
            check_endpoint(c)
            snapshot=binding(base,c,source_revision)
            def validate():
                check_endpoint(c)
                if binding(base,c,source_revision)!=snapshot:raise RuntimeError('audit inputs changed')
                check_receipts(base,receipts)
                if not active(base,c):raise RuntimeError('inactive run')
            c=dict(c,proof_target=snapshot,before_effect=validate)
            reconcile(base)
            receipts=consumed(base)
            check_receipts(base,receipts)
            replay_pending(base,c)
        return observe(base,c,slot,epoch)

def observe(base,c,slot,epoch):
    refs=lookup(c)
    initial=inventory(base)
    prompt=(here.parents[1]/'references/auditor.md').read_text()
    prompt+=f"\nRun directory {base}, UTC deadline {utc(c['until'])}, slot {slot}, workspace {c['workspace']}, IDs {refs}. Read run.json, mission.md, roadmap.md, journeys.json and its protected baselines, and events.jsonl including open incidents. Inspect current evidence and reproduce regressions independently."
    prompt+=f" Pinned input: {json.dumps(c['proof_target'])}. Confirm the target revision from actual evidence. Do not treat current working files as a verified deployment. Read any current captures identified in the baseline records."
    freeze(base,slot)
    seconds=min(900,int(c['until']-time.time())-45)
    if seconds<1 or not active(base,c):return 'expired'
    # Run the observer inside the leased dispatcher. Only its final JSON leaves Scratch.
    shell='set -u; timeout -k 10s "$1" codex exec --ephemeral --sandbox read-only -C "$PWD" -o "$OUTPUT_ROOT/result" - >/dev/null 2>"$OUTPUT_ROOT/diagnostic"; rc=$?; cat "$OUTPUT_ROOT/result" || exit 1; exit "$rc"'
    try:
        p=sp.run(['diskm','run','--repo',c['repo'],'--purpose','autoprod-hour','--kind','build',
                  '--budget-bytes',str(budget),'--','bash','-c',shell,'_',str(seconds)],input=prompt.encode(),capture_output=True,timeout=seconds+35,cwd=c['repo'])
    except sp.TimeoutExpired as exc:
        reject_output(base,slot,exc.stdout or "",c["proof_target"])
        raise
    with verified(base,c,slot,p,initial,epoch,lambda _:c['before_effect']()) as result:
        def finish(status):
            # Notification announces a pending check, never pre-authorizes a release.
            notify(base,c,'Audit in progress. Check the committed result in events.jsonl.',status!='clear')
            check_endpoint(c)
            if inventory(base)!=initial:raise RuntimeError('baselines changed during dispatch')
        status=dispatch(base,c,slot,result,finish)
        if status not in SUCCESS and status!='expired' and active(base,c):
            notify(base,c,'Audit requires attention: '+status,True)
        return status if active(base,c) else 'expired'

def schedule(base,c,resume=False):
    lock=(root/(c['uuid']+'.lock')).open('a')
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    os.chdir(c['repo'])
    if not active(base,c):return
    check_endpoint(c)
    with roles.ownership(base,c,claim=True):pass
    write_event(base,'ready',pid=os.getpid(),deadline=utc(c['until']))
    while active(base,c):
        now=int(time.time())
        slot=(now-c['started'])//3600
        due=c['started']+slot*3600
        if resume or (slot>=0 and needs_audit(history(base),slot)):
            prior=len(history(base))
            if resume and not needs_audit(history(base),slot):slot='resume'
            resume=False
            write_event(base,'claim',slot=slot)
            for attempt in range(3):
                try:
                    if not active(base,c):break
                    if not admission():raise RuntimeError('resource floor')
                    if check(base,c,slot)=='expired':
                        write_event(base,'incomplete',slot=slot,reason='expired')
                    break
                except Exception as exc:
                    write_event(base,'error',slot=slot,reason=type(exc).__name__,attempt=attempt+1)
                    if attempt==2 or not needs_audit(history(base)[prior:],slot):
                        notify(base,c,'Audit or delivery incomplete. Inspect '+str(base),True)
                        break
                    time.sleep(20*(attempt+1))
        wake=next_step(due,c['until'],int(time.time()))[1]
        if wake is None:break
        write_event(base,'next',due=utc(wake))
        while active(base,c) and time.time()<wake:time.sleep(max(0,min(20,wake-time.time())))
    write_event(base,'finished')
    notify(base,c,'Run closed. Check the final roadmap and release receipts.')
    if sys.platform=='darwin' and os.getppid()==1:
        info=cmd('launchctl','list',c['label'])
        if str(here) in info and ('"PID" = '+str(os.getpid())+';') in info:
            os.execl('/bin/launchctl','launchctl','remove',c['label'])

def boundary(base,c,kind):
    return check(base,c,kind,admit=True)

def main(stack):
    if sys.argv[1:2]==['improve']:
        import improve
        return improve.main(sys.argv[2:])
    p=argparse.ArgumentParser(epilog='Use improve --help for bounded offline method comparisons.')
    p.add_argument('action',choices=['arm','serve','status','stop','resume',*STEPS])
    p.add_argument('run')
    p.add_argument('--workspace'); p.add_argument('--duration'); p.add_argument('--started',type=int)
    p.add_argument('--resuming', action='store_true')
    args=p.parse_args()
    if not re.fullmatch('[a-zA-Z0-9][a-zA-Z0-9_-]{0,70}',args.run):p.error('unsafe run id')
    base=root/args.run
    if base.is_symlink() or not (base/'mission.md').is_file():p.error('create private run directory and mission.md first')
    path=base/'run.json'
    if args.action=='arm':
        if not args.duration or not args.workspace:p.error('arm requires --workspace and --duration')
        guard=stack.enter_context((base/'arm.lock').open('a'))
        fcntl.flock(guard,fcntl.LOCK_EX|fcntl.LOCK_NB)
        if path.exists():p.error('use resume, never reset an existing clock')
        w=roles.workspace_for(roles.tree(),args.workspace)
        pair=read(root/'roles.json')['workspaces'][w['id']]
        assert_roles(pair)
        start=args.started if args.started is not None else int(time.time())
        end=start+duration(args.duration)
        if end<=time.time() or start>time.time():p.error('invalid start')
        c=dict(workspace=args.workspace,uuid=w['id'],roles=pair,repo=cmd('git','rev-parse','--show-toplevel'),
               started=start,until=end,original_started_at=utc(start),approved_for_started_at=utc(start),
               approved_until=utc(end),label='local.autoprod.'+w['id'].lower())
        if 'designer' not in lookup(c):raise RuntimeError('missing designer')
        c['endpoint']=endpoint(c)
        save(path,c)
    c=read(path)
    if args.action=='status':print(json.dumps([c,history(base)[-4:]]));return
    if args.action=='stop':(base/'STOP').touch();return
    check_window(c)
    if args.action in STEPS:
        status=boundary(base,c,args.action)
        if not active(base,c):status='expired'
        print(status)
        if status not in SUCCESS:raise SystemExit(1)
        return
    if args.action=='serve':schedule(base,c,args.resuming);return
    if not active(base,c):p.error('stopped or expired')
    lookup(c)
    if sys.platform!='darwin':schedule(base,c,args.action=='resume');return
    # launchd may have a different PATH than the verified login shell.
    cmd('launchctl','submit','-l',c['label'],'-o',str(base/'job.log'),'-e',str(base/'error.log'),
        '--','/usr/bin/env','PATH='+os.environ['PATH'],sys.executable,'-B',str(here),'serve',args.run,*(['--resuming'] if args.action=='resume' else []))
    print(json.dumps(c))
if __name__=='__main__':
    with ExitStack() as stack:main(stack)
