"""Observable outcomes and replay for the provider-free optimizer."""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor

BASE = Path(__file__).parents[1]
sys.path.insert(0, str(BASE / 'scripts'))
import improve
import improvement_lab as lab


class Experiments(TestCase):
    def setUp(self):
        home = TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.run = Path(home.name) / "study"
        self.config = lab.example()

    def test_decision_counts_losses_and_stops_on_ties(self):
        for wins, losses, expected in [(6, 0, False), (7, 0, True), (9, 1, True),
                                       (10, 1, True), (8, 1, False), (0, 0, False)]:
            child = [True]*wins + [False]*(12-wins)
            control = [False]*wins + [True]*losses + [False]*(12-wins-losses)
            row = improve.compare(child, control)
            self.assertEqual(row['eligible'], expected)
            self.assertEqual(row['ties'], 12-wins-losses)
        with self.assertRaises(ValueError):
            improve.compare([True]*11,[False]*11)
        with self.assertRaises(ValueError):
            improve.compare([None]*12,[False]*12)

    def test_real_methods_and_matched_controls(self):
        report = improve.run(self.run,self.config)
        self.assertEqual(report, improve.verify(self.run))
        a,b = report['transitions']
        self.assertTrue(a['eligible'] and b['eligible'])
        self.assertNotEqual(a['feedback'],a['neutral'])
        self.assertEqual(b['parent'],a['feedback'])
        self.assertEqual(report['selected'],b['feedback'])
        self.assertFalse(report['promotion_authorized'])
        self.assertEqual(report['evaluations'],72)
        self.assertNotEqual(lab.propose(self.config["method"],lab.calibration("scale")),
                            lab.propose(self.config["method"],lab.calibration("shift")))
        with self.assertRaises(FileExistsError):
            improve.run(self.run,self.config)
        self.assertEqual(report, improve.verify(self.run))

    def test_ties_and_regressions_retain_last_verified_parent(self):
        self.config["feedback"][1] = "shift"
        record = improve.run(self.run,self.config)
        one,two = record['transitions']
        self.assertTrue(one["eligible"])
        self.assertFalse(two["eligible"])
        self.assertEqual(record['selected'],one['feedback'])
        self.assertEqual(record['selected'],two['parent'])
        self.assertFalse(record['promotion_authorized'])

    def test_evidence_precedence(self):
        for changes, expected in [
            (dict(identity=False,protected=False),'integrity_failure'),
            (dict(replay=False,protected=False),'unknown'),
            (dict(protected=False),'protected_regression'),
            (dict(baseline_red=False),'unknown'),
            (dict(candidate_pass=False,replay=False),'verified_failure'),
            (dict(candidate_pass=True),'verified_success'),
            (dict(protected=1),'unknown')]:
            row=dict(identity=True,baseline_red=True,candidate_pass=True,replay=True,protected=True)
            self.assertEqual(improve.outcome(row|changes),expected)

    def test_unauthorized_requests_and_invalid_recipes_do_not_launch(self):
        for invalid in [dict(mode='live'),dict(adapter='shell'),dict(provider='paid'),
                        dict(feedback=['shift']),dict(method={'code':'foo'})]:
            with self.assertRaises(ValueError):
                improve.run(self.run,self.config|invalid)
            self.assertFalse(self.run.exists())
        for parameter in [2.5, True]:
            self.config['banks'][1][1]['parameter']=parameter
            with self.assertRaises(ValueError):
                improve.run(self.run,self.config)
            self.assertFalse(self.run.exists())
        self.config['banks'][1][1]=self.config['banks'][0][0]
        with self.assertRaises(ValueError):
            improve.run(self.run,self.config)
        self.assertFalse(self.run.exists())

    def test_preemption_consumes_family_before_first_attempt(self):
        with patch.object(lab,'execute',side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                improve.run(self.run,self.config)
        rows=(self.run/'events.jsonl').read_text().splitlines()
        self.assertEqual(json.loads(rows[-1])['event'],'family.reserve')
        with self.assertRaises(FileExistsError):
            improve.run(self.run,self.config)
        with self.assertRaises(ValueError):
            improve.verify(self.run)

    def test_realized_outcomes_change_which_strategy_gets_the_next_attempt(self):
        # Recorded independent executions, not a proposal's prediction.
        methods=['smallest','trace','unused','replay']
        def record(label, winner):
            return dict(family=label,results={
                m:dict(candidate=label+'-'+m, replay=label+'-'+m, baseline_red=True,
                       candidate_pass=m==winner, verified_pass=m==winner,protected=True)
                for m in methods})
        dataset=dict(mode='recorded',method=dict(rank=methods,probe=1,mutation='rotate'),
                     feedback=[[record('cal1','trace')],[record('cal2','replay')]],
                     banks=[[record(str(i), 'trace') for i in range(12)],
                            [record(str(i),'replay') for i in range(12,24)]])
        a=improve.run(self.run,dataset)
        self.assertEqual(a['evaluations'],72)
        self.assertEqual(a['recipe']['rank'][0],'replay')
        self.assertEqual(a,improve.verify(self.run))
        row=dataset['feedback'][0][0]['results']['trace']
        for key,value,verdict in [('candidate_pass',None,'unknown'),('replay','other','integrity_failure'),
                                  ('protected',False,'protected_regression')]:
            original=row[key]
            row[key]=value
            with patch.object(lab,'propose',side_effect=AssertionError('invalid calibration')):
                report=improve.run(self.run.parent/verdict,dataset)
            self.assertEqual(report['state'],verdict)
            self.assertEqual(report['evaluations'],0)
            self.assertEqual(improve.verify(self.run.parent/verdict),report)
            row[key]=original
        original=row.pop('protected')
        with self.assertRaises(ValueError):
            improve.run(self.run.parent/'malformed',dataset)
        self.assertFalse((self.run.parent/'malformed').exists())
        row['protected']=original
        dataset['feedback'][0]=[record('cal1','smallest')]
        self.assertEqual(improve.run(self.run.parent/'tie',dataset)['state'],'inconclusive')
        dataset['banks'][0][0]['results']['smallest']['replay']='different'
        self.assertEqual(improve.run(self.run.parent/'bad',dataset)['state'],'integrity_failure')
        dataset['banks'][0][0]=record('0','trace')
        for key,value,state in [('replay','different','integrity_failure'),('candidate_pass',None,'unknown'),
                                ('protected',False,'protected_regression')]:
            invalid=json.loads(json.dumps(dataset))
            invalid['banks'][1][-1]['results']['unused'][key]=value
            root=self.run.parent/('unused-'+key)
            result=improve.run(root,invalid)
            self.assertEqual((result['state'],result['evaluations']),(state,0))
            self.assertEqual(improve.verify(root),result)
        dataset['banks'][0][0]=record('cal1','trace')
        with self.assertRaises(ValueError):
            improve.run(self.run.parent/'reused',dataset)

    def test_protected_failure_stops_before_another_proposal(self):
        real=lab.adjudicate
        def regression(*args):
            return real(*args)|dict(protected=False)
        with patch.object(lab,'adjudicate',side_effect=regression):
            result=improve.run(self.run,self.config)
        self.assertEqual(result['state'],'protected_regression')
        self.assertEqual(result['evaluations'],1)
        self.assertEqual(result['recipe'],self.config['method'])

    def test_identical_successors_and_changed_mutation_policy(self):
        parent=self.config['method']
        calibration=lab.calibration("shift")
        guided=lab.propose(parent,calibration)
        neutral=lab.propose(parent,[])
        self.assertEqual((guided["probe"],guided["mutation"]),(neutral["probe"],neutral["mutation"]))
        self.assertNotEqual(guided,lab.propose(parent|dict(mutation="reverse"),calibration))
        self.assertNotEqual(lab.execute(neutral,(1,4)),lab.execute(guided,(1,4)))
        with patch.object(lab,"propose",return_value=guided):
            result=improve.run(self.run,self.config)
        self.assertEqual(result['state'],'inconclusive')
        self.assertEqual(result['recipe'],parent)
        self.assertEqual(result['evaluations'],36)

    def test_missing_report_or_missing_arm_never_verifies(self):
        with patch.object(improve.roles,'save',side_effect=OSError('interrupted')):
            with self.assertRaises(OSError):
                improve.run(self.run,self.config)
        with self.assertRaises(OSError):
            improve.verify(self.run)
        other=self.run.parent/'other'
        improve.run(other,self.config)
        read=Path.read_bytes
        for source in ['runtime.py','improve.py','improvement_lab.py','roles.py','journal.py']:
            with patch.object(Path,'read_bytes',lambda f:read(f)+(b' ' if f.name==source else b'')):
                with self.assertRaisesRegex(ValueError,'experiment changed'):
                    improve.verify(other)
        path=other/'events.jsonl'
        lines=path.read_text().splitlines()
        lines.pop(next(i for i,l in enumerate(lines) if json.loads(l)['event']=='family.complete'))
        path.write_text('\n'.join(lines)+'\n')
        with self.assertRaises(ValueError):
            improve.verify(other)


    def test_concurrent_launch_and_changed_journal(self):
        def launch():
            try:
                improve.run(self.run,self.config)
                return True
            except FileExistsError:
                return False
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(pool.map(lambda _:launch(), range(2))),1)
        path=self.run/'events.jsonl'
        lines=path.read_text().splitlines()
        path.write_text('\n'.join(lines[:-1])+'\n')
        with self.assertRaises(ValueError):
            improve.verify(self.run)
