#!/usr/bin/env python3
"""Bounded cmux designer loop. One launchd job per workspace, no permanent service."""
import argparse, fcntl, json, os, re, runpy, subprocess as sp, sys, time
from pathlib import Path
import roles
from delivery import active, dispatch, endpoint, history, lookup, notify, reconcile, registry, replay_pending, utc, write_event
from resources import admission, budget, cmd
from roles import read, save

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

def assert_roles(pair):
    if not pair['coordinator']['id'] or not pair['designer']['id'] or pair['coordinator']['id']==pair['designer']['id']:
        raise ValueError('distinct verified roles required')

def needs_audit(rows,slot):
    return not any(r.get('event')=='audit' and r.get('slot')==slot for r in rows)

def freeze(base,slot):
    if not isinstance(slot,int):slot=f'{slot}-{time.time_ns()}'
    dest=base/f'forecast-{slot}.json'
    if dest.exists():return
    source=base/'forecast.json'
    if source.is_file():save(dest,read(source))
    else:write_event(base,'missing_forecast',slot=slot)

def parse_reply(text):
    # The lease may emit lifecycle records around the single observer answer.
    replies=[]
    for line in text.splitlines():
        if not line.strip():continue
        data=json.loads(line,object_pairs_hook=roles.unique_values)
        if not isinstance(data,dict):raise ValueError('invalid observer output')
        if data.get('event') in ('admitted','finished') and 'regressions' not in data and 'summary' not in data:
            continue
        replies.append(data)
    if len(replies)!=1 or not isinstance(replies[0].get('summary'),str):
        raise ValueError('expected exactly one audit report')
    return replies[0]

def check(base,c,slot):
    # Obtain observations inside the same lock as the decision. A slow earlier
    # verification can never arrive after a newer dispatch for this run.
    with (base/'audit.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        if not active(base,c):return 'expired'
        with roles.ownership(base,c):
            replay_pending(base,c)
            reconcile(base)
        return observe(base,c,slot)

def observe(base,c,slot):
    refs=lookup(c)
    initial=registry(base)
    prompt=(here.parents[1]/'references/auditor.md').read_text()
    prompt+=f"\nRun directory {base}, UTC deadline {utc(c['until'])}, slot {slot}, workspace {c['workspace']}, IDs {refs}. Read run.json, mission.md, roadmap.md, journeys.json and its protected baselines, and events.jsonl including open incidents. Inspect current evidence and reproduce regressions independently."
    freeze(base,slot)
    seconds=min(900,int(c['until']-time.time())-45)
    if seconds<1 or not active(base,c):return 'expired'
    # Run the observer inside the leased dispatcher. Only its final JSON leaves Scratch.
    shell='set -eu; timeout -k 10s "$1" codex exec --ephemeral --sandbox read-only -C "$PWD" -o "$OUTPUT_ROOT/result" - >/dev/null 2>"$OUTPUT_ROOT/diagnostic"; cat "$OUTPUT_ROOT/result"'
    p=sp.run(['diskm','run','--repo',c['repo'],'--purpose','autoprod-hour','--kind','build',
              '--budget-bytes',str(budget),'--','bash','-c',shell,'_',str(seconds)],input=prompt,text=True,capture_output=True,timeout=seconds+35)
    try:
        if p.returncode:raise RuntimeError('leased observer exit '+str(p.returncode))
        result=parse_reply(p.stdout)
        with roles.ownership(base,c):
            if registry(base)!=initial:raise RuntimeError('baselines changed while observing')
            status=dispatch(base,c,slot,result)
            write_event(base,'delivery',slot=slot,status=status)
            notify(base,c,result['summary']+' · '+status,status!='clear')
            return status
    except (ValueError,RuntimeError,OSError):
        # Preserve even conflicting references without retaining arbitrary observer output.
        refs=[]
        def collect(pairs):
            refs.extend(v.strip() for k,v in pairs if k in ('current_evidence_ref','evidence_ref') and isinstance(v,str))
        for line in p.stdout.splitlines():
            try:json.loads(line,object_pairs_hook=collect)
            except ValueError:pass
        write_event(base,'rejected',slot=slot,references=refs)
        raise

def schedule(base,c,resume=False):
    lock=(root/(c['uuid']+'.lock')).open('a')
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    os.chdir(c['repo'])
    with roles.ownership(base,c,claim=True):pass
    write_event(base,'ready',pid=os.getpid(),deadline=utc(c['until']))
    while active(base,c):
        now=int(time.time())
        slot=(now-c['started'])//3600
        due=c['started']+slot*3600
        if resume or (slot>=0 and needs_audit(history(base),slot)):
            if resume and not needs_audit(history(base),slot):slot='resume'
            resume=False
            write_event(base,'claim',slot=slot)
            for attempt in range(3):
                try:
                    if not active(base,c):break
                    if not admission():raise RuntimeError('resource floor')
                    check(base,c,slot)
                    break
                except Exception as exc:
                    write_event(base,'error',slot=slot,reason=type(exc).__name__,attempt=attempt+1)
                    if attempt==2 or any(x.get('event')=='audit' and x.get('slot')==slot for x in history(base)):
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
    if not active(base,c) or not admission():raise RuntimeError('stopped, expired or resource floor')
    return check(base,c,kind)

def main(stack):
    p=argparse.ArgumentParser()
    p.add_argument('action',choices=['arm','serve','status','stop','resume','preflight','smoke'])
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
        lookup(c)
        c['endpoint']=endpoint(c)
        save(path,c)
    c=read(path)
    if args.action=='status':print(json.dumps([c,history(base)[-4:]]));return
    if args.action=='stop':(base/'STOP').touch();return
    if args.action in ('preflight','smoke'):
        os.chdir(c['repo'])
        status=boundary(base,c,args.action)
        print(status)
        if status!='clear':raise SystemExit(1)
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
    from contextlib import ExitStack
    with ExitStack() as stack:main(stack)
