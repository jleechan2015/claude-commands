"""Scope rejected evidence to acquisition. Valid batches own their own replay."""
from contextlib import contextmanager
import json
import roles
from regression import OBSERVATIONS
from resources import cmd
from delivery import registry, write_event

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
    target=base/'target.json'
    info=target.stat() if target.exists() else None
    version=[info.st_dev, info.st_ino, info.st_ctime_ns, info.st_mtime_ns] if info else None
    deployment=roles.read(target) if info else None
    stamp=inventory(base)
    return dict(source=revision(c),deployment=deployment,target_version=version,inventory=list(stamp) if stamp else None)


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
        if not accepted:reject_output(base,slot,response.stdout)


def reject_output(base,slot,text):
    if isinstance(text,bytes):text=text.decode("utf-8",errors="replace")
    refs=[]
    def collect(pairs):
        refs.extend(v.strip() for k,v in pairs if k in OBSERVATIONS and isinstance(v,str))
    # Even a malformed wrapper must not hide a complete inner observation.
    decoder=json.JSONDecoder(object_pairs_hook=collect)
    start=text.find('{')
    while start>=0:
        try:_,end=decoder.raw_decode(text,start)
        except ValueError:end=start+1
        start=text.find('{',end)
    write_event(base,'rejected',slot=slot,references=refs)
