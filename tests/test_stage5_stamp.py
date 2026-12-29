"""Offline unit tests for `.claude/skills/pr-lifecycle/scripts/stage5_stamp.py`."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = REPO_ROOT / ".claude" / "skills" / "pr-lifecycle" / "scripts" / "stage5_stamp.py"

SPEC = importlib.util.spec_from_file_location("stage5_stamp", SCRIPT_PATH)
assert SPEC and SPEC.loader
stage5_stamp = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(stage5_stamp)

HEAD = "a" * 40
OTHER_HEAD = "b" * 40
BASE = "c" * 40
FULL_SHA256 = "0123456789abcdef" * 4


def _base_body(
    *,
    head: str = HEAD,
    stage: str = "Final status: WITHHELD",
    stamp: str | None = None,
    extra: str = "",
) -> str:
    parts = [
        "# PR Title",
        "",
        f"**Evidence**: https://gist.github.com/example/1234567890 (head {head})",
        "",
        f"Packet digest sha256: `{FULL_SHA256}`",
    ]
    if extra:
        parts.extend(["", extra])
    parts.extend(
        [
            "",
            "<!-- pr-final-stage:begin -->",
            stage,
            "<!-- pr-final-stage:end -->",
        ]
    )
    if stamp is not None:
        parts.extend(
            [
                "<!-- pr-final-stamp:begin -->",
                stamp,
                "<!-- pr-final-stamp:end -->",
            ]
        )
    return "\n".join(parts) + "\n"


def _valid_receipt(head: str = HEAD) -> str:
    return (
        "COVERAGE: OK\n"
        f"DIFF sha256: {FULL_SHA256}\n"
        f"FINAL APPROVAL at {head}\n"
    )


class MarkerAndClaimDigestTests(unittest.TestCase):
    def test_strip_and_claim_sha_ignores_excluded_blocks(self):
        plain = _base_body()
        with_stamp = _base_body(stamp="receipt body", stage="Final status: FINAL_READY")
        with_gist = with_stamp + (
            "<!-- pr-closing-review-gist:begin -->\n"
            "https://gist.github.com/example/abc rev head orig san attr\n"
            "<!-- pr-closing-review-gist:end -->\n"
        )
        c1, counts1, _ = stage5_stamp.compute_claim_sha256(plain)
        c2, counts2, _ = stage5_stamp.compute_claim_sha256(with_stamp)
        c3, counts3, _ = stage5_stamp.compute_claim_sha256(with_gist)
        self.assertEqual(c1, c2)
        self.assertEqual(c2, c3)
        self.assertEqual(counts1["pr-final-stamp"], 0)
        self.assertEqual(counts2["pr-final-stamp"], 1)
        self.assertEqual(counts3["pr-closing-review-gist"], 1)

    def test_crlf_marker_stripping_matches_lf(self):
        lf = _base_body()
        crlf = _base_body(stamp="r", stage="Final status: FINAL_READY").replace(
            "\n", "\r\n"
        )
        s_lf, _, _ = stage5_stamp.parse_and_strip_markers(lf)
        s_crlf, _, _ = stage5_stamp.parse_and_strip_markers(crlf)
        self.assertEqual(s_lf, s_crlf.replace("\r\n", "\n"))

    def test_rejects_duplicate_nested_unclosed_and_malformed_stage(self):
        dup = _base_body(stamp="one") + (
            "<!-- pr-final-stamp:begin -->\ntwo\n<!-- pr-final-stamp:end -->\n"
        )
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            stage5_stamp.parse_and_strip_markers(dup)

        nested = (
            "<!-- pr-final-stamp:begin -->\n"
            "<!-- pr-final-stage:begin -->\n"
            "Final status: WITHHELD\n"
            "<!-- pr-final-stage:end -->\n"
            "<!-- pr-final-stamp:end -->\n"
        )
        with self.assertRaisesRegex(ValueError, "Nested"):
            stage5_stamp.parse_and_strip_markers(nested)

        unclosed = "<!-- pr-final-stage:begin -->\nFinal status: WITHHELD\n"
        with self.assertRaisesRegex(ValueError, "Unclosed"):
            stage5_stamp.parse_and_strip_markers(unclosed)

        unmatched = "<!-- pr-final-stamp:end -->\n"
        with self.assertRaisesRegex(ValueError, "Unmatched"):
            stage5_stamp.parse_and_strip_markers(unmatched)

        bad_stage = _base_body(stage="Final status: PENDING")
        with self.assertRaisesRegex(ValueError, "pr-final-stage block"):
            stage5_stamp.parse_and_strip_markers(bad_stage)


class PreflightTests(unittest.TestCase):
    def test_passes_valid_body_and_receipt(self):
        visual = (
            "Visual findings required\n\n"
            "### Reviewer visual findings\n"
            "| Seat | Reviewed head | Verdict |\n"
            "| --- | --- | --- |\n"
            f"| visual-1 | `{HEAD}` | PASS |\n"
        )
        res = stage5_stamp.run_preflight(
            body=_base_body(extra=visual),
            head=HEAD,
            receipt=_valid_receipt(),
            comments=[{"id": 1, "body": f"sha256: {FULL_SHA256}"}],
        )
        self.assertTrue(res["passed"], res)

    def test_missing_or_wrong_evidence_marker(self):
        res_missing = stage5_stamp.run_preflight(
            body="<!-- pr-final-stage:begin -->\nFinal status: WITHHELD\n<!-- pr-final-stage:end -->\n",
            head=HEAD,
        )
        self.assertFalse(res_missing["passed"])
        self.assertTrue(res_missing["checks"]["evidence_marker"])

        res_wrong = stage5_stamp.run_preflight(
            body=_base_body(head=OTHER_HEAD),
            head=HEAD,
        )
        self.assertFalse(res_wrong["passed"])
        self.assertIn(OTHER_HEAD, res_wrong["checks"]["evidence_marker"][0])

    def test_stage_must_be_withheld_and_zero_stamps(self):
        res_ready = stage5_stamp.run_preflight(
            body=_base_body(stage="Final status: FINAL_READY"),
            head=HEAD,
        )
        self.assertFalse(res_ready["passed"])
        self.assertTrue(res_ready["checks"]["marker_state"])

        res_existing = stage5_stamp.run_preflight(
            body=_base_body(stamp="already stamped"),
            head=HEAD,
        )
        self.assertFalse(res_existing["passed"])
        self.assertTrue(res_existing["checks"]["marker_state"])

    def test_visual_findings_checks(self):
        missing_sec = _base_body(extra="Visual findings required")
        res1 = stage5_stamp.run_preflight(body=missing_sec, head=HEAD)
        self.assertFalse(res1["passed"])
        self.assertTrue(res1["checks"]["visual_findings"])

        wrong_sha = _base_body(
            extra=(
                "### Reviewer visual findings\n"
                "| Seat | Reviewed head | Verdict |\n"
                "| --- | --- | --- |\n"
                f"| visual-1 | `{HEAD[:8]}` | PASS |\n"
            )
        )
        res2 = stage5_stamp.run_preflight(body=wrong_sha, head=HEAD)
        self.assertFalse(res2["passed"])
        self.assertTrue(res2["checks"]["visual_findings"])

        empty_table = _base_body(extra="### Reviewer visual findings\nNothing yet.\n")
        res3 = stage5_stamp.run_preflight(body=empty_table, head=HEAD)
        self.assertFalse(res3["passed"])
        self.assertTrue(res3["checks"]["visual_findings"])

    def test_truncated_sha256_detected_across_sources(self):
        body = _base_body(extra="receipt_sha256: `deadbeef1234...`")
        res = stage5_stamp.run_preflight(
            body=body,
            head=HEAD,
            receipt=f"digest: 12345678\nFINAL APPROVAL at {HEAD}\n",
            comments=[{"id": 99, "body": "SHA-256: abc12345"}],
        )
        self.assertFalse(res["passed"])
        self.assertEqual(len(res["checks"]["sha256_full"]), 3)

    def test_full_sha256_and_plain_words_not_flagged(self):
        body = _base_body(extra=f"digest: facade\nreceipt_sha256: {FULL_SHA256}")
        res = stage5_stamp.run_preflight(body=body, head=HEAD)
        self.assertTrue(res["passed"], res)

    def test_receipt_rules_length_paths_email_suffix(self):
        bad_len = ("x" * 2301) + f"\nFINAL APPROVAL at {HEAD}"
        res_len = stage5_stamp.run_preflight(body=_base_body(), head=HEAD, receipt=bad_len)
        self.assertFalse(res_len["passed"])
        self.assertTrue(any("exceeds max" in e for e in res_len["checks"]["receipt"]))

        for prefix in ("/Users", "/home", "/Volumes", "/tmp"):
            rec = f"path {prefix}/demo/file\nFINAL APPROVAL at {HEAD}"
            res = stage5_stamp.run_preflight(body=_base_body(), head=HEAD, receipt=rec)
            self.assertFalse(res["passed"], prefix)
            self.assertTrue(any("absolute path" in e for e in res["checks"]["receipt"]))

        bad_email = f"contact a@example.com\nFINAL APPROVAL at {HEAD}"
        res_email = stage5_stamp.run_preflight(body=_base_body(), head=HEAD, receipt=bad_email)
        self.assertFalse(res_email["passed"])
        self.assertTrue(any("email" in e for e in res_email["checks"]["receipt"]))

        bad_suffix = f"FINAL APPROVAL at {OTHER_HEAD}"
        res_sfx = stage5_stamp.run_preflight(body=_base_body(), head=HEAD, receipt=bad_suffix)
        self.assertFalse(res_sfx["passed"])
        self.assertTrue(any("must end with" in e for e in res_sfx["checks"]["receipt"]))


class _FakeGh:
    def __init__(self, body: str, *, head: str = HEAD, state: str = "open") -> None:
        self.body = body
        self.head = head
        self.state = state
        self.patches: list[str] = []
        self.on_before_patch = None
        self.corrupt_readback = False

    def __call__(self, args: list[str], *, input_bytes=None, timeout: int = 60) -> bytes:
        if args[:2] == ["api", "markdown"]:
            return b'<p><img src="https://example.com/a.png"></p>'
        if args[:3] == ["api", "-X", "PATCH"]:
            payload_path = Path(args[args.index("--input") + 1])
            data = json.loads(payload_path.read_text(encoding="utf-8"))
            self.body = data["body"]
            self.patches.append(self.body)
            if self.corrupt_readback:
                self.body += "\ndrift"
            return b"{}"
        endpoint = args[-1]
        if endpoint.endswith("/pulls/42"):
            if self.on_before_patch and len(self.patches) == 0:
                self.on_before_patch(self)
            return json.dumps(
                {
                    "number": 42,
                    "state": self.state,
                    "draft": False,
                    "mergeable": True,
                    "mergeable_state": "clean",
                    "title": "Test PR",
                    "body": self.body,
                    "head": {"sha": self.head},
                    "base": {"sha": BASE, "ref": "main"},
                    "labels": [{"name": "stage:5-final-approval"}],
                }
            ).encode("utf-8")
        if "check-runs" in endpoint:
            return json.dumps(
                [
                    {
                        "check_runs": [
                            {
                                "name": "tests",
                                "status": "completed",
                                "conclusion": "success",
                                "completed_at": "2026-12-28T00:00:00Z",
                                "html_url": "https://example.com/check/1",
                            }
                        ]
                    }
                ]
            ).encode("utf-8")
        if "required_status_checks" in endpoint:
            return json.dumps({"contexts": ["tests"]}).encode("utf-8")
        if "issues/42/comments" in endpoint:
            return json.dumps(
                [[{"id": 7, "user": {"login": "bot"}, "body": "ok"}]]
            ).encode("utf-8")
        if "pulls/42/reviews" in endpoint:
            return json.dumps(
                [[{"id": 8, "user": {"login": "rev"}, "state": "APPROVED", "body": "ok"}]]
            ).encode("utf-8")
        raise AssertionError(f"Unexpected gh call: {args}")


class PackAndPublishTests(unittest.TestCase):
    def test_pack_writes_sealed_packet_and_sha256sums(self):
        body = _base_body()
        fake_gh = _FakeGh(body)

        def fake_git(_git_dir, args, timeout=60):
            return ("git " + " ".join(args) + "\n").encode("utf-8")

        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "pkt"
            meta = stage5_stamp.pack_packet(
                repo="org/repo",
                pr_number=42,
                out_dir=out,
                git_dir=Path(td),
                spec_path="spec.md",
                prod_paths=["src/app.py"],
                gh_runner=fake_gh,
                git_runner=fake_git,
            )
            expected_files = {
                "pr.json",
                "body.md",
                "raw.txt",
                "full.diff",
                "prod-functions.diff",
                "spec.md",
                "check-runs.tsv",
                "required-contexts.txt",
                "rendered-check.json",
                "comments.json",
                "reviews.json",
                "SHA256SUMS",
            }
            actual_files = {
                p.relative_to(out).as_posix()
                for p in out.rglob("*")
                if p.is_file()
            }
            self.assertEqual(actual_files, expected_files)
            rendered = json.loads((out / "rendered-check.json").read_text())
            self.assertEqual(rendered["img_count"], 1)
            self.assertEqual(
                meta["claim_sha256"], stage5_stamp.compute_claim_sha256(body)[0]
            )
            for line in (out / "SHA256SUMS").read_text().splitlines():
                digest, rel = line.split("  ", 1)
                actual = hashlib.sha256((out / rel).read_bytes()).hexdigest()
                self.assertEqual(digest, actual)

    def test_publish_two_step_receipt_then_final_ready(self):
        body = _base_body()
        receipt = _valid_receipt()
        claim = stage5_stamp.compute_claim_sha256(body)[0]
        fake_gh = _FakeGh(body)

        r1 = stage5_stamp.publish_stamp(
            repo="org/repo",
            pr_number=42,
            head=HEAD,
            claim_sha=claim,
            receipt_text=receipt,
            mode="receipt",
            sleep_seconds=0,
            gh_runner=fake_gh,
        )
        self.assertEqual(r1["mode"], "receipt")
        self.assertIn("<!-- pr-final-stamp:begin -->", fake_gh.body)
        self.assertIn("Final status: WITHHELD", fake_gh.body)

        r2 = stage5_stamp.publish_stamp(
            repo="org/repo",
            pr_number=42,
            head=HEAD,
            claim_sha=claim,
            receipt_text=receipt,
            mode="final-ready",
            sleep_seconds=0,
            gh_runner=fake_gh,
        )
        self.assertEqual(r2["mode"], "final-ready")
        self.assertIn("Final status: FINAL_READY", fake_gh.body)
        self.assertEqual(len(fake_gh.patches), 2)

    def test_publish_aborts_if_moved_before_patch_or_wrong_receipt(self):
        body = _base_body()
        receipt = _valid_receipt()
        claim = stage5_stamp.compute_claim_sha256(body)[0]

        fake_gh = _FakeGh(body)
        calls = {"n": 0}

        def mutate_on_second_fetch(gh_obj):
            calls["n"] += 1
            if calls["n"] == 2:
                gh_obj.body = body + "concurrent edit\n"

        fake_gh.on_before_patch = mutate_on_second_fetch
        with self.assertRaisesRegex(RuntimeError, "moved before PATCH"):
            stage5_stamp.publish_stamp(
                repo="org/repo",
                pr_number=42,
                head=HEAD,
                claim_sha=claim,
                receipt_text=receipt,
                mode="receipt",
                sleep_seconds=0,
                gh_runner=fake_gh,
            )
        self.assertEqual(fake_gh.patches, [])

        # Wrong receipt in final-ready mode must fail attempt identity check.
        stamped = _base_body(stamp=receipt)
        fake_gh2 = _FakeGh(stamped)
        with self.assertRaisesRegex(RuntimeError, "Attempt identity"):
            stage5_stamp.publish_stamp(
                repo="org/repo",
                pr_number=42,
                head=HEAD,
                claim_sha=claim,
                receipt_text=_valid_receipt(OTHER_HEAD),
                mode="final-ready",
                sleep_seconds=0,
                gh_runner=fake_gh2,
            )
        self.assertEqual(fake_gh2.patches, [])

    def test_publish_detects_post_patch_readback_mismatch(self):
        body = _base_body()
        claim = stage5_stamp.compute_claim_sha256(body)[0]
        fake_gh = _FakeGh(body)
        fake_gh.corrupt_readback = True
        with self.assertRaisesRegex(RuntimeError, "readback mismatch"):
            stage5_stamp.publish_stamp(
                repo="org/repo",
                pr_number=42,
                head=HEAD,
                claim_sha=claim,
                receipt_text=_valid_receipt(),
                mode="receipt",
                sleep_seconds=0,
                gh_runner=fake_gh,
            )


if __name__ == "__main__":
    unittest.main()
