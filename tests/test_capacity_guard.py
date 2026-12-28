"""Offline stdlib unit tests for .claude/skills/dot-coordinator/scripts/capacity_guard.py."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import pathlib
import tempfile
import unittest

MODULE_PATH = (
    pathlib.Path(__file__).resolve().parents[1]
    / ".claude"
    / "skills"
    / "dot-coordinator"
    / "scripts"
    / "capacity_guard.py"
)
SPEC = importlib.util.spec_from_file_location("capacity_guard", MODULE_PATH)
assert SPEC and SPEC.loader
capacity_guard = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(capacity_guard)


def _row(
    item_id: str,
    task_class: str = "short",
    *,
    state: str | None = "running",
    include_state: bool = True,
    parked: object = False,
    evidence: object | None = None,
) -> dict:
    if evidence is None:
        evidence = {"owner": "dot-a", "action": "testing", "receipt": "rcpt-1"}
    item: dict = {"id": item_id, "class": task_class, "evidence": evidence}
    if include_state:
        item["state"] = state
    if parked is not False:
        item["parked"] = parked
    return item


class CapacityGuardTest(unittest.TestCase):
    def _write_state(self, directory: str, payload: object, name: str = "state.json") -> pathlib.Path:
        path = pathlib.Path(directory) / name
        if isinstance(payload, str):
            path.write_text(payload, encoding="utf-8")
        else:
            path.write_text(json.dumps(payload), encoding="utf-8")
        return path

    def test_load_state_valid_and_invalid_inputs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            valid = self._write_state(tmp, {"active": []}, "valid.json")
            self.assertEqual(capacity_guard.load_state(valid), {"active": []})

            missing = pathlib.Path(tmp) / "does-not-exist.json"
            with self.assertRaisesRegex(capacity_guard.InputError, "cannot read state"):
                capacity_guard.load_state(missing)

            bad_json = self._write_state(tmp, "{not json", "bad.json")
            with self.assertRaisesRegex(capacity_guard.InputError, "cannot read state"):
                capacity_guard.load_state(bad_json)

            non_dict = self._write_state(tmp, [], "list.json")
            with self.assertRaisesRegex(capacity_guard.InputError, "active"):
                capacity_guard.load_state(non_dict)

            bad_active = self._write_state(tmp, {"active": "nope"}, "bad_active.json")
            with self.assertRaisesRegex(capacity_guard.InputError, "active"):
                capacity_guard.load_state(bad_active)

    def test_is_executing_states_and_errors(self) -> None:
        for state in sorted(capacity_guard.EXECUTING_STATES):
            with self.subTest(executing_state=state):
                self.assertTrue(capacity_guard.is_executing(_row("a", state=state)))

        self.assertTrue(capacity_guard.is_executing(_row("a", include_state=False)))

        for state in sorted(capacity_guard.NON_EXECUTING_STATES):
            with self.subTest(non_executing_state=state):
                self.assertFalse(capacity_guard.is_executing(_row("a", state=state)))

        with self.assertRaisesRegex(capacity_guard.InputError, "must be an object"):
            capacity_guard.is_executing("not-a-dict")

        with self.assertRaisesRegex(capacity_guard.InputError, "unknown class"):
            capacity_guard.is_executing(_row("a", task_class="medium"))

        with self.assertRaisesRegex(capacity_guard.InputError, "state must be a string"):
            capacity_guard.is_executing(_row("a", state=None, include_state=True))

        with self.assertRaisesRegex(capacity_guard.InputError, "UNKNOWN occupancy"):
            capacity_guard.is_executing(_row("a", state="UNKNOWN"))

        with self.assertRaisesRegex(capacity_guard.InputError, "unknown state"):
            capacity_guard.is_executing(_row("a", state="mystery"))

    def test_is_executing_parked_and_evidence_checks(self) -> None:
        self.assertFalse(capacity_guard.is_executing(_row("a", parked=True)))
        self.assertTrue(capacity_guard.is_executing(_row("a", parked="true")))
        self.assertFalse(capacity_guard.is_executing(_row("a", evidence="bad")))
        self.assertFalse(capacity_guard.is_executing(_row("a", evidence={})))

        for field in capacity_guard.EVIDENCE_FIELDS:
            with self.subTest(blank_field=field):
                ev = {"owner": "dot-a", "action": "run", "receipt": "r-1"}
                ev[field] = "   "
                self.assertFalse(capacity_guard.is_executing(_row("a", evidence=ev)))

            with self.subTest(non_str_field=field):
                ev = {"owner": "dot-a", "action": "run", "receipt": "r-1"}
                ev[field] = 123
                self.assertFalse(capacity_guard.is_executing(_row("a", evidence=ev)))

    def test_counts_tallies_and_validation(self) -> None:
        state = {
            "active": [
                _row("c1", "complex", state="active"),
                _row("s1", "short", state="running"),
                _row("s2", "short", state="executing"),
                _row("s3", "short", state="queued"),
                _row("c2", "complex", parked=True),
                _row("c3", "complex", evidence={}),
            ]
        }
        self.assertEqual(capacity_guard.counts(state), {"complex": 1, "short": 2})

        for bad_item in (None, {}, {"id": "   ", "class": "short"}, {"id": 42, "class": "short"}):
            with self.subTest(bad_item=bad_item):
                with self.assertRaisesRegex(capacity_guard.InputError, "non-empty string id"):
                    capacity_guard.counts({"active": [bad_item]})

        with self.assertRaisesRegex(capacity_guard.InputError, "duplicate active id: dup"):
            capacity_guard.counts({"active": [_row("dup"), _row("dup")]})

    def test_decide_shared_cap_and_candidate_collisions(self) -> None:
        with self.assertRaisesRegex(capacity_guard.InputError, "unknown class"):
            capacity_guard.decide({"active": []}, "other")

        five_active = {
            "active": [
                _row(f"c{i}", "complex") for i in range(3)
            ] + [
                _row(f"s{i}", "short") for i in range(2)
            ] + [
                _row("q1", "short", state="queued")
            ]
        }
        admit, tally, cap = capacity_guard.decide(five_active, "complex", "new-1")
        self.assertTrue(admit)
        self.assertEqual(tally, {"complex": 3, "short": 2})
        self.assertEqual(cap, capacity_guard.SLOT_CAP)

        six_active = {"active": five_active["active"] + [_row("s2", "short")]}
        admit, tally, cap = capacity_guard.decide(six_active, "short", "new-2")
        self.assertFalse(admit)
        self.assertEqual(tally, {"complex": 3, "short": 3})
        self.assertEqual(cap, 6)

        with self.assertRaisesRegex(capacity_guard.InputError, "candidate id already present in active state: q1"):
            capacity_guard.decide(five_active, "short", "q1")

    def test_main_cli_modes_and_exit_codes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            below = self._write_state(tmp, {"active": [_row("c1", "complex")]}, "below.json")
            full = self._write_state(tmp, {"active": [_row(f"x{i}", "short") for i in range(6)]}, "full.json")
            bad = self._write_state(tmp, {"active": [_row("u1", state="UNKNOWN")]}, "bad.json")

            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                rc = capacity_guard.main(["--state", str(below)])
            self.assertEqual(rc, 0)
            self.assertEqual(stdout.getvalue().strip(), 'COUNTS {"complex": 1, "short": 0}')

            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                rc = capacity_guard.main(["--state", str(below), "--class", "short", "--id", "job-9"])
            self.assertEqual(rc, 0)
            self.assertEqual(stdout.getvalue().strip(), "BELOW_CAP short:job-9 active=1 cap=6")

            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                rc = capacity_guard.main(["--state", str(full), "--class", "complex"])
            self.assertEqual(rc, 3)
            self.assertEqual(stdout.getvalue().strip(), "REJECT complex active=6 cap=6")

            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                rc = capacity_guard.main(["--state", str(bad), "--class", "short"])
            self.assertEqual(rc, 2)
            self.assertIn("ERROR UNKNOWN occupancy", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
