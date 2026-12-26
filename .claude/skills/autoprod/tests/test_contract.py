import re
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
import runtime as r
import delivery

ROOT = Path(__file__).resolve().parents[1]

class Contract(unittest.TestCase):
    def test_links_and_size(self):
        for p in [ROOT/'SKILL.md', ROOT/'AGENTS.md', *ROOT.glob('scripts/*.py')]:
            self.assertLessEqual(len(p.read_text().splitlines()), 200, p)
            if p.suffix == '.md':
                self.assertLess(p.stat().st_size, 24000)
                for link in re.findall(r'\]\(([^)]+)\)',p.read_text()):
                    self.assertTrue((ROOT/link).is_file(),link)


    def test_unfinished_claim_is_recoverable(self):
        rows=[dict(event='claim',slot=2)]
        self.assertTrue(r.needs_audit(rows,2))
        rows.append(dict(event='audit',slot=2))
        self.assertFalse(r.needs_audit(rows,2))

    def test_frozen_forecast_survives_retry_and_new_slot(self):
        with TemporaryDirectory() as tmp:
            base=Path(tmp)
            f=base/'forecast.json'
            r.save(f,dict(outcomes=['one']))
            r.freeze(base,0)
            r.save(f,dict(outcomes=['two']))
            r.freeze(base,0)
            r.freeze(base,1)
            self.assertEqual(r.read(base/'forecast-0.json')['outcomes'],['one'])
            self.assertEqual(r.read(base/'forecast-1.json')['outcomes'],['two'])

    def test_draft_and_transport_failure(self):
        from unittest.mock import patch
        with TemporaryDirectory() as tmp, patch.object(delivery,'lookup',return_value={'coordinator':'c'}):
            base=Path(tmp)
            c=dict(workspace='w',until=r.time.time()+90)
            with patch.object(delivery,'cmd',return_value='>\nCodex\n> active draft') as cm:
                self.assertEqual(delivery.steer(base,c,'Check proof'),'unverified composer')
                self.assertEqual(cm.call_count,1)
            with patch.object(delivery,'cmd',side_effect=['Codex\n>',r.sp.CalledProcessError(1,['cmux','send'])]):
                self.assertIn('unverified',delivery.steer(base,c,'Check proof'))
                self.assertEqual(delivery.steer(base,c,'Check proof'),'no send')
