"""Bound a coordinator request to the role UUID, incident and run deadline."""
import json, os, re, time
import subprocess as sp
from datetime import datetime, timezone

import integration, regression
import roles
from resources import cmd
from journal import write_event, write_events, history

def can_send(msg,rows):
    return bool(msg and len(msg)<=180 and msg[0].isalnum() and msg.isprintable()
                and not set(msg).intersection('\\$<>|;&'+chr(96))
                and not any(row.get('intent')==msg for row in rows))

def utc(t):return datetime.fromtimestamp(t,timezone.utc).isoformat(timespec='seconds')
def lookup(c):
    w=roles.workspace_for(roles.tree(),c['workspace'])
    if w['id']!=c['uuid']:raise ValueError('workspace identity changed')
    live={s['id']:s for p in w['panes'] for s in p['surfaces'] if s['type']=='terminal'}
    return {k:live[v['id']]['ref'] for k,v in c['roles'].items() if k!='designer' or v['id'] in live}

def notify(base,c,body,alert=False):
    try:
        cmd('cmux','notify','--workspace',c['workspace'],'--surface',lookup(c)['designer'],
            '--desktop',str(alert).lower(),'--title','Autoprod','--body',body[:320])
    except Exception as e:write_event(base,'notification_error',reason=type(e).__name__)

def active(base,c):return not (base/'STOP').exists() and time.time()<c['until']

def endpoint(c):
    """Pin the foreground process, session surface and repository. No terminal input."""
    target=c['roles']['coordinator']['id']
    workspace=roles.workspace_for(roles.tree(),c['workspace'])
    if workspace['id']!=c['uuid']:raise ValueError('workspace changed')
    link,=[s for p in workspace['panes'] for s in p['surfaces']
           if s.get('type')=='terminal' and s.get('id')==target]
    tty=link.get('tty') or ''
    if not re.fullmatch(r'(?:tty[\w.-]+|pts/\d+)',tty):raise ValueError('unknown terminal')
    processes=cmd('ps','-t',tty,'-o','pid=,tpgid=,lstart=,comm=').splitlines()
    foreground,=[line.strip() for line in processes if len(line.split())>=8 and
                 line.split()[0]==line.split()[1]]
    pid=foreground.split()[0]
    if not pid.isdigit() or os.path.basename(foreground.split(None,7)[-1]).lstrip('-') in (
            'bash','sh','zsh','fish','login','dash'):raise ValueError('no foreground agent')
    cwd,=[v[1:] for v in cmd('lsof','-a','-p',pid,'-d','cwd','-Fn').splitlines() if v.startswith('n')]
    repo=cmd('git','-C',cwd,'rev-parse','--show-toplevel')
    if os.path.realpath(repo)!=os.path.realpath(c['repo']):raise ValueError('repository changed')
    status=json.loads(cmd('cmux','agent','messages','status',target,'--json'))
    if status.get('id')!=target or status.get('receiving') is not True:
        raise ValueError('coordinator hooks unavailable')
    return dict(surface=target,tty=tty,process=foreground,repo=repo,title=link.get('title'))

def steer(base,c,msg,*,repair=False):
    if not active(base,c):return 'no send'
    if repair:
        if not re.fullmatch(r'/harness --fix [a-f0-9]{64}',msg):
            raise ValueError('invalid repair request')
    elif not can_send(msg,history(base)):return 'no send'
    try:
        bound=c.get('endpoint')
        if not bound or endpoint(c)!=bound:return 'identity changed'
    except (OSError,ValueError,KeyError,RuntimeError,sp.SubprocessError):
        return 'identity changed'
    if not active(base,c):return 'no send'
    write_event(base,'sending',intent=msg)
    if not active(base,c):return 'no send'
    if c.get('before_effect'):c['before_effect']()
    if not active(base,c):return 'no send'
    # Never inject keys. A queued message may still execute even after a client timeout.
    target=bound['surface']
    try:
        receipt=json.loads(cmd('cmux','agent','message',target,'--json','--',msg))
        if not isinstance(receipt,dict):return 'unverified'
        if (receipt.get('recipient_surface_id')!=target or receipt.get('recipient_workspace_id')!=c['uuid']
                or receipt.get('recipient_has_agent') is not True or not receipt.get('id') or receipt.get('body')!=msg):return 'unverified'
        state=receipt.get('state')
        write_event(base,'hook_receipt',intent=msg,message_id=receipt['id'],state=state)
        return 'sent' if state in ('queued','delivered','read') else 'unverified'
    except (OSError,ValueError,sp.SubprocessError):
        return 'unverified'

def registry(base):
    path=base/'journeys.json'
    if not path.is_file():return {}
    data=roles.read(path)
    if not isinstance(data,dict) or not all(isinstance(v,str) and v.strip() for v in data.values()):
        return {}
    return data

def reconcile(base):
    latest={r['fingerprint']:r for r in history(base) if r.get('event')=='harness_fix_intent'}
    for key in latest:
        rows=history(base)
        log=regression.attempts(rows,key)
        if log[-1]['event']=='repair_reconciled':continue
        path=base/'reconciled'/(key+'.json')
        if not path.is_file() or path.is_symlink():continue
        try:receipt=roles.read(path)
        except (ValueError,OSError):continue
        if not isinstance(receipt,dict):continue
        attempt=latest[key]['attempt']
        if type(receipt.get('attempt'))!=int or receipt['attempt']!=attempt:continue
        if receipt.get('outcome')=='not_delivered' and regression.accepted(rows,key):continue
        if receipt.get('outcome')=='completed' and log[-1].get('status')=='failed':continue
        proof=receipt.get('evidence')
        if (receipt.get('fingerprint')==key and receipt.get('outcome') in ('completed','not_delivered')
                and regression.distinct([proof]) and regression.fresh({'ref':proof},rows)):
            write_event(base,'repair_reconciled',fingerprint=key,attempt=attempt,outcome=receipt['outcome'],evidence=proof)
            if (attempt==3 and receipt['outcome']=='not_delivered'
                    and not any(r.get('event')=='harness_fix_blocked' and r.get('fingerprint')==key for r in rows)):
                write_event(base,'harness_fix_blocked',fingerprint=key,attempt=attempt)

def pending(rows):
    closed={x['fingerprint'] for x in rows if x.get('event')=='regression_recovery_verified'}
    return {r['journey_id']:r['baseline_evidence_ref'] for r in rows
            if r.get('event')=='harness_fix_intent' and r['fingerprint'] not in closed}

def send_repair(base,c,key):
    status=steer(base,c,'/harness --fix '+key,repair=True)
    if status=='sent':return 'sent'
    if status in ('no send','identity changed'):return 'failed'
    return 'unverified'

def replay_pending(base,c):
    rows=history(base)
    done={r.get('batch') for r in rows if r.get('event') in ('audit','rejected')}
    for r in rows:
        if r.get('event')=='batch' and r['batch'] not in done:
            if r.get('target')!=c.get('proof_target'):
                write_event(base,'rejected',slot=r['slot'],references=list(regression.references(r['report'])),batch=r['batch'],protected=r['protected'])
                continue
            if not active(base,c) or registry(base)!=r['protected']:
                raise RuntimeError('resolve interrupted audit against its registered baselines')
            data={k:r[k] for k in ('slot','report','batch','protected','target')}
            apply_batch(base,c,data,replay=True)

def dispatch(base,c,slot,result,finish=None):
    reports=result.get('regressions')
    refs=list(regression.references(result))
    protected=registry(base)
    def reject(reason):
        write_event(base,'rejected',slot=slot,references=refs,report=result,protected=protected,target=c.get('proof_target'))
        return reason
    if not active(base,c):return reject('expired')
    if result.get('stop') is True:return reject('stop reported')
    if not protected or not isinstance(reports,list) or len(reports)!=len(protected):
        return reject('missing regression audit')
    if len(set(refs))!=len(refs) or set(refs).intersection(protected.values()):
        return reject('overlapping evidence')
    if any(not isinstance(r,dict) or not isinstance(r.get('journey_id'),str) for r in reports):
        return reject('invalid regression audit')
    by_id={r['journey_id']:r for r in reports}
    opened=pending(history(base))
    if not opened.keys()<=protected.keys() or set(by_id)!=set(protected) or any(by_id[k].get('baseline_evidence_ref')!=v
            or opened.get(k,v)!=v for k,v in protected.items()):
        return reject('pending baseline mismatch')
    batch=dict(slot=slot,report=result,target=c.get('proof_target'),batch=os.urandom(16).hex(),protected=protected)
    write_event(base,'batch',**batch)
    return apply_batch(base,c,batch,finish=finish)

def apply_batch(base,c,batch,replay=False,finish=None):
    result,slot=batch['report'],batch['slot']
    prior=[r for r in history(base) if r.get('batch')!=batch['batch'] or r['event']!='batch']
    conflict=integration.conflict(batch,prior)
    if conflict:
        write_event(base,'rejected',slot=slot,batch=batch['batch'],references=list(regression.references(result)),protected=batch['protected'])
        return conflict
    statuses,staged=[],[]
    reviewed=regression.reviewed(result,batch.get("target"))
    problem=integration.problem(batch,prior,reviewed)
    run=[str(base.resolve()), c.get('uuid'), c.get('started'), c.get('endpoint')]
    def emit(event,**fields):
        row=dict(event=event,slot=slot,batch=batch['batch'],**fields)
        if event=='regression_recovery_verified':staged.append(row)
        else:write_event(base,**row)
    for report in result['regressions']:
        if not active(base,c):raise RuntimeError('run expired during audit')
        if c.get('before_effect'):c['before_effect']()
        if replay:
            # No interrupted verification can close a newer incident.
            if not regression.confirmed_regression(report):continue
            if any(x.get('batch')==batch['batch'] and x.get('journey_id')==report['journey_id']
                   and x.get('event')=='harness_fix_intent' for x in history(base)):continue
        statuses.append(regression.handle(report,prior,emit,
                         lambda key:send_repair(base,c,key),run,review_ok=reviewed and not problem))
    status=problem or 'clear'
    if pending(history(base)+staged):status='pending repair: '+', '.join(statuses)
    elif not all(x in ('no regression','recovery verified') for x in statuses):status='insufficient evidence'
    elif not replay and status=='clear' and result.get('steer'):
        note='Review the latest audit in events.jsonl and reconcile the next action for slot '+str(slot)+'.'
        sent=steer(base,c,note)
        write_event(base,'steering',slot=slot,status=sent)
        if sent=='identity changed':raise RuntimeError('coordinator changed during dispatch')
    if finish:finish(status)
    if not active(base,c):return 'expired'
    staged.append(dict(event='audit',status=status if not replay else 'replayed',**batch))
    if finish:staged.append(dict(event='delivery',slot=slot,status=status))
    write_events(base,staged,c.get('before_effect'))
    return status
