import sys, unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
import runtime as r
from delivery import can_send

class Runtime(unittest.TestCase):
    def test_minutes(self):
        self.assertEqual(r.duration("45 minutes"),2700)
        self.assertEqual(r.duration("12 hrs"),43200)
        with self.assertRaises(ValueError): r.duration("0m")
    def test_deadline(self):
        self.assertEqual(r.next_step(1000,3700,1900),("wait",3700))
        self.assertEqual(r.next_step(1000,3700,3700),("finish",None))
        self.assertEqual(r.next_step(1000,9700,4600),("audit",4600))
        self.assertEqual(r.next_step(1000,9700,3000,True),("finish",None))
    def test_run_window_cannot_be_extended_or_rekeyed_on_resume(self):
        c=dict(started=100,until=3700,original_started_at=r.utc(100),
               approved_for_started_at=r.utc(100),approved_until=r.utc(3700))
        r.check_window(c)
        for change in (dict(started=101),dict(until=3701),dict(approved_for_started_at=r.utc(101))):
            with self.assertRaises(ValueError):r.check_window(c|change)

    def test_restart(self):
        self.assertEqual(r.next_step(4600,9000,4601),("wait",8200))
        self.assertFalse(can_send("same",[{"intent":"same"}]))
        self.assertFalse(can_send("a\nb",[]))
        self.assertTrue(can_send("Check the production smoke receipt.",[]))
    def test_no_role_aliasing(self):
        with self.assertRaises(ValueError): r.assert_roles({"coordinator":{"id":"a"},"designer":{"id":"a"}})
