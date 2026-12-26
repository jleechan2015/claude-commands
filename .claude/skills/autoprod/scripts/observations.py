"""Scope rejected evidence to acquisition. Valid batches own their own replay."""
from contextlib import contextmanager
import json
import roles
from delivery import registry, write_event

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


def inventory(base):
    path=base/'journeys.json'
    if not path.exists():return None
    info=path.stat()
    return info.st_dev,info.st_ino,info.st_ctime_ns,info.st_mtime_ns,registry(base)


@contextmanager
def verified(base,c,slot,response,initial,epoch,check_endpoint):
    """Keep ownership during application. Only pre-acceptance errors reject evidence."""
    accepted=False
    try:
        if response.returncode:raise RuntimeError('leased observer exit '+str(response.returncode))
        result=parse_reply(response.stdout)
        with roles.ownership(base,c) as owner:
            if owner!=epoch:raise RuntimeError('different run owns workspace')
            check_endpoint(c)
            if inventory(base)!=initial:raise RuntimeError('baselines changed while observing')
            accepted=True
            yield result
    finally:
        if not accepted:
            refs=[]
            def collect(pairs):
                refs.extend(v.strip() for k,v in pairs if k in ('current_evidence_ref','evidence_ref') and isinstance(v,str))
            for line in response.stdout.splitlines():
                try:json.loads(line,object_pairs_hook=collect)
                except ValueError:pass
            write_event(base,'rejected',slot=slot,references=refs)
