#!/usr/bin/env python3
"""Paired, provider-free method selection. The selected policy is experimental."""
import argparse
import hashlib
import json
from math import comb
from pathlib import Path

import improvement_lab as lab
import journal
import roles


def canonical(data):
    return json.dumps(data, sort_keys=True, separators=(',', ':'), allow_nan=False)


def digest(data):
    return hashlib.sha256(data if isinstance(data,bytes) else canonical(data).encode()).hexdigest()


def exact_sign_p(wins, losses):
    n=wins+losses
    return sum(comb(n,k) for k in range(wins,n+1))/2**n


def compare(child, control):
    # Frozen study design: both controls, all pairs, no dropped losses or ties.
    if len(child)!=lab.SIZE or len(control)!=lab.SIZE or any(type(v) is not bool for v in child+control):
        raise ValueError('incomplete pairs')
    wins=sum(c and not b for c,b in zip(child,control))
    losses=sum(b and not c for c,b in zip(child,control))
    p=exact_sign_p(wins,losses)
    return dict(wins=wins,losses=losses,ties=lab.SIZE-wins-losses,net=wins-losses,
                p_one_sided=p,eligible=(wins-losses>=3 and p<=0.0125))


def outcome(row):
    fields={'identity','baseline_red','candidate_pass','replay','protected'}
    if row.get('identity') is False:
        return 'integrity_failure'
    if (set(row)!=fields or any(type(x) is not bool for x in row.values())
            or not row['baseline_red'] or row['candidate_pass']!=row['replay']):
        return 'unknown'
    if not row['protected']:
        return 'protected_regression'
    return 'verified_success' if row['candidate_pass'] else 'verified_failure'


def experiment(spec,emit):
    """Replayable deterministic workflow. Each callback receives fresh input."""
    parent=spec['method']
    rows=[]
    count=0
    sources=[Path(f).read_bytes() for f in (__file__,lab.__file__,journal.__file__,roles.__file__,
                                            Path(__file__).with_name('runtime.py'))]
    emit('freeze',config=spec,source=[digest(s) for s in sources],initial=digest(parent))
    for transition,(calibration,bank) in enumerate(zip(spec['feedback'],spec['banks']),1):
        selected=digest(parent)
        policies={'parent':parent}
        recorded=spec['mode']=='recorded'
        if recorded:
            public=[]
            for case in calibration:
                results={}
                for name,row in sorted(case['results'].items()):
                    status=outcome(lab.evidence(row))
                    if status not in ('verified_success','verified_failure'):
                        emit('calibration.failed',transition=transition,case=digest(case),strategy=name,verdict=status)
                        return finish(rows,parent,count,status)
                    results[name]=status=='verified_success'
                public.append(results)
            data=canonical(public)
        else:
            data=canonical(lab.calibration(calibration))
        for arm,packet in [('feedback',data),('neutral',' '*len(data))]:
            emit('generation.reserve',transition=transition,arm=arm,parent=selected,
                 input=digest(packet),bytes=len(packet.encode()),proposals=1)
            child=lab.propose(json.loads(canonical(parent)),json.loads(packet) if packet.strip() else [])
            emit('generation.complete',transition=transition,arm=arm,parent=selected,
                 recipe=child,method=digest(child))
            policies[arm]=child
        methods={k:digest(v) for k,v in policies.items()}
        outcomes={k:[] for k in policies}
        # Only the proposal step sees calibration. The evaluator gets a proposal
        # and a task, never the arm identity or the recipe that produced it.
        for task in bank:
            emit('family.reserve',transition=transition,task=digest(task),family=task['family'],
                 methods=methods,attempts_per_method=1)
            for arm,method in policies.items():
                if recorded:
                    strategy=method['rank'][0]
                    observed=task['results'][strategy]
                    public,candidate=strategy,observed['candidate']
                    proof=lab.evidence(observed)
                else:
                    probe=method['probe']
                    public=[probe,lab.target(task['rule'],task['parameter'],probe)]
                    candidate=lab.execute(json.loads(canonical(method)),public[:])
                    proof=lab.adjudicate(task.copy(),candidate[:],probe)
                verdict=outcome(proof)
                count+=1
                emit('family.complete',transition=transition,family=task['family'],task=digest(task),
                     arm=arm,method=methods[arm],example=public,candidate=candidate,attempts=1,
                     evidence=proof,verdict=verdict)
                if verdict not in ('verified_success','verified_failure'):
                    return finish(rows,parent,count,verdict)
                outcomes[arm].append(verdict=='verified_success')
        comparisons={arm:compare(outcomes['feedback'],outcomes[arm]) for arm in ('parent','neutral')}
        eligible=all(v['eligible'] for v in comparisons.values()) and len(set(methods.values()))==3
        row=dict(transition=transition,**methods,pairs=outcomes,comparisons=comparisons,eligible=eligible)
        emit('decision',**row)
        rows.append(row)
        if not eligible:
            return finish(rows,parent,count,'inconclusive')
        parent=policies['feedback']
    return finish(rows,parent,count,'complete')


def finish(rows,method,count,state):
    return dict(state=state,transitions=rows,selected=digest(method),recipe=method,
                evaluations=count,promotion_authorized=False,execution='offline')


def chain(records):
    prior=None
    for i,record in enumerate(records):
        item=dict(sequence=i,previous=prior,**record)
        yield item
        prior=digest(item)


def run(root,spec):
    lab.validate(spec)
    canonical(spec)  # reject non-finite JSON before creating a run
    # A new experiment owns a new directory. Interrupted exposure burns the
    # family. Only verification is allowed on an existing run, never a retry.
    root=Path(root)
    root.mkdir(mode=0o700,parents=True,exist_ok=False)
    rows=[]
    def append(event,**payload):
        row=dict(event=event,**payload)
        record=dict(sequence=len(rows),previous=digest(rows[-1]) if rows else None,**row)
        journal.write_event(root,**record)
        rows.append(record)
    report=experiment(spec,append)|{'mode':spec['mode']}
    append('closed',report=digest(report))
    roles.save(root/'report.json',report)
    return report


def verify(root):
    root=Path(root)
    if root.is_symlink() or any((root/p).is_symlink() for p in ('events.jsonl','report.json')):
        raise ValueError('expected local run files')
    rows=[json.loads(l,object_pairs_hook=roles.unique_values)
          for l in (root/'events.jsonl').read_text().splitlines()]
    if not rows or not all(isinstance(r,dict) for r in rows) or rows[-1].get('event')!='closed':
        raise ValueError('incomplete run; preserve outstanding reservations')
    for row in rows:
        row.pop('utc')
    spec=rows[0]['config']
    lab.validate(spec)
    replay=[]
    report=experiment(spec,lambda event,**p:replay.append(dict(event=event,**p)))|{'mode':spec['mode']}
    replay.append(dict(event='closed',report=digest(report)))
    if (canonical(rows)!=canonical(list(chain(replay))) or
            canonical(report)!=canonical(roles.read(root/'report.json'))):
        raise ValueError('experiment changed')
    return report


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    commands=parser.add_subparsers(dest='action',required=True)
    commands.add_parser('example')
    start=commands.add_parser('run')
    start.add_argument('directory',type=Path)
    start.add_argument('fixture',type=Path)
    commands.add_parser('verify').add_argument('directory',type=Path)
    args=parser.parse_args(argv)
    if args.action=='example':
        print(canonical(lab.example()))
        return
    try:
        if args.action=='run':
            run(args.directory,roles.read(args.fixture))
        print(canonical(verify(args.directory)))
    except (OSError,ValueError,TypeError,KeyError) as exc:
        parser.error(str(exc))


if __name__=='__main__':
    main()
