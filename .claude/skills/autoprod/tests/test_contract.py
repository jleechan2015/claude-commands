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
        rows.append(dict(event='audit',slot=2,status='replayed'))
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

    def test_hook_only_and_transport_failure(self):
        from unittest.mock import patch
        with TemporaryDirectory() as tmp:
            base=Path(tmp)
            endpoint=dict(surface="s", process="old", repo="assigned")
            c=dict(endpoint=endpoint, until=r.time.time()+90, uuid="w")
            for mismatch in ({"process":"new"},{"repo":"other"},{"surface":"new"}):
                with patch.object(delivery,'endpoint',return_value=endpoint|mismatch), \
                     patch.object(delivery,'cmd') as cm:
                    self.assertEqual(delivery.steer(base,c,'Check proof'),'identity changed')
                    cm.assert_not_called()
            with patch.object(delivery,'endpoint',return_value=endpoint), \
                 patch.object(delivery,'cmd',side_effect=TimeoutError) as cm:
                self.assertEqual(delivery.steer(base,c,'Check proof'),'unverified')
                self.assertEqual(delivery.steer(base,c,'Check proof'),'no send')
                cm.assert_called_once()
                self.assertEqual(cm.call_args.args[:3],('cmux','agent','message'))
