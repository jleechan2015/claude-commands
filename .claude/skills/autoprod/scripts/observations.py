"""Scope rejected evidence to acquisition. Valid batches own their own replay."""
from contextlib import contextmanager
import json
import time
import incidents
import roles
from regression import OBSERVATIONS, REVIEWS, check_failed
from resources import cmd
from delivery import active, registry, send_repair, write_event
from journal import history

@contextmanager
def watch_failure(base,c,slot,epoch):
    """Record unexpected observer errors without masking the original failure."""
    try:
        yield
    except Exception as exc:
        ref=f"observer-{time.time_ns()}"
        write_event(base,"observer_error",slot=slot,reason=type(exc).__name__,ref=ref)
        try:
            with roles.ownership(base,c) as current:
                if current!=epoch or not active(base,c):
                    raise RuntimeError("observer lost ownership")
                # send_repair checks the endpoint after report persists the intent.
                incidents.report(base,c,"observer/"+type(exc).__name__,ref,send_repair)
        except Exception as blocked:
            write_event(base,"incident_blocked",slot=slot,ref=ref,reason=type(blocked).__name__)
        raise

def objects(text,hook):
    decoder=json.JSONDecoder(object_pairs_hook=hook)
    rest=text.lstrip()
    while rest:
        data,end=decoder.raw_decode(rest)
        yield data
        rest=rest[end:].lstrip()


def parse_reply(text):
    replies=[]
    for data in objects(text, roles.unique_values):
        if not isinstance(data,dict):raise ValueError('invalid observer output')
        if data.get('event') in ('admitted','finished') and 'regressions' not in data and 'summary' not in data:
            continue
        replies.append(data)
    if len(replies)!=1 or not isinstance(replies[0].get('summary'),str):
        raise ValueError('expected exactly one audit report')
    return replies[0]


def source_revision(c):
    return cmd('git','-C',c['repo'],'rev-parse','--verify','HEAD')


def binding(base,c,revision):
    # Finish the external probe before taking the local snapshots used at the write boundary.
    source=revision(c)
    target=base/'target.json'
    info=target.stat() if target.exists() else None
    version=[info.st_dev, info.st_ino, info.st_ctime_ns, info.st_mtime_ns] if info else None
    deployment=roles.read(target) if info else None
    stamp=inventory(base)
    return dict(source=source,deployment=deployment,target_version=version,inventory=list(stamp) if stamp else None)


def inventory(base):
    path=base/'journeys.json'
    if not path.exists():return None
    info=path.stat()
    return info.st_dev,info.st_ino,info.st_ctime_ns,info.st_mtime_ns,registry(base)


@contextmanager
def verified(base,c,slot,response,initial,epoch,check_endpoint):
    """Keep ownership during application. Only pre-acceptance errors reject evidence."""
    before=len(history(base))
    try:
        if response.returncode:raise RuntimeError('leased observer exit '+str(response.returncode))
        # Decode inside the rejection boundary, after acquiring both raw streams.
        if isinstance(getattr(response,"stderr",None),bytes):
            response.stderr.decode("utf-8")
        result=parse_reply(response.stdout.decode("utf-8") if isinstance(response.stdout,bytes) else response.stdout)
        with roles.ownership(base,c) as owner:
            if owner!=epoch:raise RuntimeError('different run owns workspace')
            check_endpoint(c)
            if inventory(base)!=initial:raise RuntimeError('baselines changed while observing')
            yield result
    finally:
        # Until a durable batch owns these references, an interrupted acquisition consumes them.
        if not any(r.get("event") in ("batch","rejected") and r.get("slot")==slot
                   for r in history(base)[before:]):
            reject_output(base,slot,response.stdout,c.get("proof_target"))


def consumed(base):
    """Snapshot outside the journal lock. Final validation only reads operator files."""
    pending={}
    for row in history(base):
        key=row.get("fingerprint")
        if row.get("event")=="repair_reconciled" or (
                row.get("event")=="harness_fix_delivery" and row.get("status")=="failed"):
            pending[key]=row
        elif row.get("event") in ("harness_fix_intent","regression_recovery_verified"):
            pending.pop(key,None)
    return pending


def check_receipts(base, pending):
    for key,row in pending.items():
        path=base/"reconciled"/(key+".json")
        receipt=roles.read(path) if path.is_file() and not path.is_symlink() else None
        if row.get("status")=="failed":
            check_failed(row,receipt)
            continue
        if (not isinstance(receipt,dict) or type(receipt.get("attempt")) is not int
                or any(receipt.get(k)!=row[k] for k in ("attempt","outcome","evidence","fingerprint"))):
            raise RuntimeError("reconciled receipt changed")


def reject_output(base,slot,text,target=None):
    if isinstance(text,bytes):text=text.decode("utf-8",errors="replace")
    refs=[]
    # Read complete JSON string pairs even if the enclosing report was cut short.
    decoder=json.JSONDecoder()
    start=text.find('"')
    while start>=0:
        try:
            key,end=decoder.raw_decode(text,start)
            tail=text[end:].lstrip()
            if key in (*OBSERVATIONS,*REVIEWS[2:]) and tail.startswith(':'):
                value,_=decoder.raw_decode(tail[1:].lstrip())
                if isinstance(value,str):refs.append(value.strip())
        except ValueError:
            end=start+1
        start=text.find('"',end)
    inventory=(target or {}).get("inventory")
    try:quality=parse_reply(text).get("quality")
    except (TypeError, ValueError):quality=None
    write_event(base,'rejected',slot=slot,references=refs,protected=inventory[-1] if inventory else {},
                target=target,report={"quality":quality})
