"""An offline experiment in selecting repair strategies for numeric transformations.

Only integers and fixed operations cross this interface. No generated program,
provider, product source, path, credential or command is accepted.
"""
from copy import deepcopy

RULES = ('constant', 'shift', 'scale', 'reverse', 'square')
SIZE = 12


def example():
    return dict(mode='local', method=dict(rank=list(RULES), probe=1, mutation='rotate'),
                feedback=['shift', 'scale'],
                banks=[[dict(family=f'{label}-{i}', rule=label, parameter=i)
                        for i in range(2, SIZE+2)] for label in ('shift', 'scale')])


def validate(spec):
    """User scope: a generic offline optimizer experiment under a fixed budget."""
    if not isinstance(spec,dict) or set(spec) != {'mode','method','feedback','banks'} or spec['mode'] not in ('local','recorded'):
        raise ValueError('unsupported_in_phase_1')
    recorded=spec['mode']=='recorded'
    method=spec['method']
    if (not isinstance(method,dict) or set(method)!={'rank','probe','mutation'}
            or not isinstance(method['rank'],list) or not all(isinstance(r,str) for r in method['rank'])
            or len(set(method['rank']))!=len(method['rank']) or any(not x.strip() for x in method['rank'])
            or len(method['rank'])<3 or not recorded and sorted(method['rank'])!=sorted(RULES)
            or type(method['probe']) is not int
            or method['probe'] not in (1,-1) or method['mutation'] not in ('rotate','reverse')):
        raise ValueError('bad seed method')
    if not isinstance(spec['feedback'],list) or len(spec['feedback'])!=2:
        raise ValueError('two public calibration sets required')
    if not isinstance(spec['banks'],list) or len(spec['banks'])!=2:
        raise ValueError('two banks required')
    names, tasks=set(),set()
    if recorded:
        for group in spec['feedback']:
            if not isinstance(group,list) or not group:
                raise ValueError('missing calibration')
            for task in group:
                check_record(task,method,names,tasks)
    elif any(x not in RULES for x in spec['feedback']):
        raise ValueError('unsupported calibration')
    for bank in spec['banks']:
        if not isinstance(bank,list) or len(bank)!=SIZE:
            raise ValueError('incomplete bank')
        for task in bank:
            if recorded:
                check_record(task,method,names,tasks)
                continue
            if (not isinstance(task,dict) or set(task)!={'family','rule','parameter'}
                    or not isinstance(task['family'],str) or not task['family'].strip()
                    or task['rule'] not in RULES or type(task['parameter']) is not int):
                raise ValueError('bad synthetic task')
            identity=task['rule'],task['parameter']
            if task['family'] in names or identity in tasks:
                raise ValueError('duplicate task or family')
            names.add(task['family'])
            tasks.add(identity)


def check_record(task,method,names,tasks):
    """Require matched observations for every available strategy before comparing."""
    if (not isinstance(task,dict) or set(task)!={'family','results'} or not isinstance(task['family'],str)
            or not task['family'].strip() or task['family'] in names or not isinstance(task['results'],dict)
            or set(task['results'])!=set(method['rank'])):
        raise ValueError('incomplete or reused family')
    names.add(task['family'])
    for row in task['results'].values():
        if (not isinstance(row,dict) or set(row)!={'candidate','replay','baseline_red','candidate_pass',
                                                   'verified_pass','protected'}
                or not all(isinstance(row[k],str) and row[k].strip() for k in ('candidate','replay'))
                or row['candidate'] in tasks):
            raise ValueError('bad or reused observation')
        tasks.add(row['candidate'])


def evidence(row):
    return dict(identity=row['candidate']==row['replay'],baseline_red=row['baseline_red'],
                candidate_pass=row['candidate_pass'],replay=row['verified_pass'],protected=row['protected'])


def target(rule,k,x):
    return {'constant':k,'shift':x+k,'scale':x*k,'reverse':k-x,'square':x*x+k}[rule]


def fit(rule,x,y):
    """Infer one coefficient from the public example, using one hypothesis."""
    if rule=='scale':
        return y//x
    return y-target(rule,0,x)


def calibration(kind):
    # Calibration is separate from either task bank and contains no task keys.
    return [[x,target(kind,-3,x)] for x in (1,-1,2)]


def propose(parent,observations):
    """Rank the parent's strategies using failures on a public calibration case."""
    method=deepcopy(parent)
    methods=method['rank']
    # Identical exploration in both arms. Only the feedback session sees labels.
    order=methods[-1:]+methods[:-1] if parent['mutation']=='rotate' else methods[::-1]
    if observations and isinstance(observations[0],dict):
        # Only public calibration records are in scope here. Keep the parent's
        # exploration policy to break equal empirical success counts.
        order.sort(key=lambda name:sum(not t[name] for t in observations))
    elif observations:
        (x,y),*checks=observations
        def mistakes(rule):
            k=fit(rule,x,y)
            return sum(target(rule,k,a)!=b for a,b in checks)
        order.sort(key=mistakes)
    method['rank']=order
    method['probe']=-parent['probe']
    method['mutation']='reverse' if parent['mutation']=='rotate' else 'rotate'
    return method


def execute(method,public_example):
    """This callback gets only one public pair. It cannot see a task or arm ID."""
    rule=method['rank'][0]
    return [rule,fit(rule,*public_example)]


def adjudicate(task,proposal,probe):
    """Score the unseen counterexample and replay independently on other inputs."""
    def expected(x):
        return target(task['rule'],task['parameter'],x)
    def candidate(x):
        return target(*proposal,x)
    # Each task starts with a missing transformation. Candidate behavior on a
    # fresh input and the original example must both agree with the target.
    checks=[probe,0,2,-2]
    passed=all(candidate(x)==expected(x) for x in checks)
    replay=all(candidate(x)==expected(x) for x in (-3,3,4))
    return dict(identity=True,baseline_red=any(x!=expected(x) for x in checks),candidate_pass=passed,replay=replay,
                protected=candidate(probe)==expected(probe))
