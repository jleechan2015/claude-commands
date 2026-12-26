"""Bound a coordinator request to the role UUID, incident and run deadline."""
import fcntl
import json
import os
import re
import subprocess as sp
import time
from datetime import datetime, timezone

import regression
import roles
from resources import cmd

def can_send(msg,rows):
    return bool(msg and len(msg)<=180 and msg[0].isalnum() and msg.isprintable()
                and not set(msg).intersection('\\$<>|;&'+chr(96))
                and not any(row.get('intent')==msg for row in rows))

def utc(t):return datetime.fromtimestamp(t,timezone.utc).isoformat(timespec='seconds')
def lookup(c):
    w=roles.workspace_for(roles.tree(),c['workspace'])
    if w['id']!=c['uuid']:raise ValueError('workspace identity changed')
    live={s['id']:s for p in w['panes'] for s in p['surfaces'] if s['type']=='terminal'}
    return {k:live[v['id']]['ref'] for k,v in c['roles'].items()}

def write_event(base,event,**data):
    with (base/'events.jsonl').open('a') as f:
        print(json.dumps(dict(utc=utc(time.time()),event=event,**data)),file=f,flush=True)
        os.fsync(f.fileno())

def history(base):
    p=base/'events.jsonl'
    return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []

def notify(base,c,body,alert=False):
    try:
        cmd('cmux','notify','--workspace',c['workspace'],'--surface',lookup(c)['designer'],
            '--desktop',str(alert).lower(),'--title','Autoprod','--body',body[:320])
    except Exception as e:write_event(base,'notification_error',reason=type(e).__name__)

def active(base,c):return not (base/'STOP').exists() and time.time()<c['until']

def steer(base,c,msg,*,repair=False):
    if not active(base,c):return 'no send'
    if repair:
        if not re.fullmatch(r'/harness --fix [a-f0-9]{64}',msg):
            raise ValueError('invalid repair request')
    elif not can_send(msg,history(base)):return 'no send'
    ref=lookup(c)['coordinator']
    def cm(verb,*args):return cmd('cmux',verb,'--workspace',c['workspace'],'--surface',ref,*args)
    screen=cm('capture-pane','--scrollback','--lines','1500')
    tail=screen[-800:]
    prompts=re.findall(r'(?m)^[>›❯](.*)$',tail)
    if not prompts or prompts[-1].strip() or 'alt+m' in tail or 'queued messages' in tail or not any(k in tail for k in ('Gemini','Codex','shortcuts')):
        return 'unverified composer'
    if lookup(c)['coordinator']!=ref or not active(base,c):return 'identity changed'
    write_event(base,'sending',intent=msg)  # persist before typing: reconcile uncertainty on restart
    try:
        cm('send','--',msg if repair else 'Autoprod: '+msg)
        if not active(base,c) or lookup(c)['coordinator']!=ref:return 'unverified pending input' # the draft may be present
        cm('send-key','enter')
    except (sp.SubprocessError,OSError) as e:
        return 'unverified '+type(e).__name__+' during '+str(getattr(e,'cmd',['','transport'])[1])
    time.sleep(8)
    echo=cm('capture-pane','--scrollback','--lines','1500')[-4000:]
    return 'queued' if 'alt+m' in echo else 'echoed' if ''.join(msg.split()) in ''.join(echo.split()) else 'unverified'

def dispatch(base,c,slot,result):
    # Promotion and smoke can overlap a scheduled audit. Serialize the ledger transition.
    with (base/'dispatch.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        return apply_report(base,c,slot,result)

def apply_report(base,c,slot,result):
    write_event(base,'audit',slot=slot,report=result)
    if result.get('stop') is True:
        (base/'STOP').touch()
        return 'stop'
    if not active(base,c):return 'expired'
    def send(key):
        status=steer(base,c,'/harness --fix '+key,repair=True)
        if status in ('queued','echoed'):return 'sent'
        if status in ('no send','unverified composer','identity changed'):return 'failed'
        return 'unverified'
    def emit(event,**fields):
        write_event(base,event,slot=slot,**fields)
    reports=result.get('regressions', [result.get('regression')])
    if not isinstance(reports,list) or not reports:return 'missing regression audit'
    registry=base/'journeys.json'
    if not registry.is_file():return 'no protected baselines'
    protected=roles.read(registry)
    if not isinstance(protected,dict) or not protected:return 'no protected baselines'
    ids=[r.get('journey_id') for r in reports if isinstance(r,dict)]
    statuses=[]
    previous=history(base)
    closed={r['fingerprint'] for r in previous if r.get('event')=='regression_recovery_verified'}
    open_incidents={r['journey_id']: r['baseline_evidence_ref'] for r in previous
                    if r.get('event')=='harness_fix_intent' and r['fingerprint'] not in closed}
    for journey,baseline in protected.items():
        if not active(base,c):return 'expired'
        if ids.count(journey)!=1:
            statuses.append('missing or duplicate journey')
            continue
        report=next(r for r in reports if isinstance(r,dict) and r.get('journey_id')==journey)
        if not baseline or report.get('baseline_evidence_ref')!=baseline or open_incidents.get(journey,baseline)!=baseline:
            statuses.append('baseline mismatch')
            continue
        statuses.append(regression.handle(report,history(base),emit,send))
    rows=history(base)
    pending={x['fingerprint'] for x in rows if x.get('event')=='harness_fix_intent'}
    pending.difference_update(x['fingerprint'] for x in rows if x.get('event')=='regression_recovery_verified')
    if pending:return 'pending repair: '+', '.join(statuses)
    if len(reports)!=len(protected) or not all(x in ('no regression','recovery verified') for x in statuses):return 'insufficient evidence'
    msg=result.get('steer')
    if isinstance(msg,str) and msg.strip():
        # Steer with a fixed pointer. Untrusted evidence or analysis is never typed into a terminal.
        note='Review the latest audit in events.jsonl and reconcile the next action for slot '+str(slot)+'.'
        write_event(base,'steering',slot=slot,status=steer(base,c,note))
    return 'clear'
