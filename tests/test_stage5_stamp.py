"""Offline unit tests for `.claude/skills/pr-lifecycle/scripts/stage5_stamp.py`."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import subprocess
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
DIFF_BASE = "d" * 40
FULL_SHA256 = "0123456789abcdef" * 4
FULL_SHA256_B = "fedcba9876543210" * 4
GIST_LINE = (
    f"https://gist.github.com/example/1234567890abcdef "
    f"1111111111111111111111111111111111111111 {HEAD} "
    f"{FULL_SHA256} {FULL_SHA256_B} reviewer-seat"
)


def _base_body(
    *,
    head: str = HEAD,
    stage: str = "Final status: WITHHELD",
    stamp: str | None = None,
    extra: str = "",
    eol: str = "\n",
    trailing_eol: bool = True,
) -> str:
    parts = [
        "# PR Title",
        "",
        f"**Evidence**: https://gist.github.com/example/1234567890 (head {head})",
        "",
        f"Packet sha256: `{FULL_SHA256}`",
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
    return eol.join(parts) + (eol if trailing_eol else "")


def _valid_receipt(head: str = HEAD, *, eol: str = "\n", reviewer: str = "reviewer-seat") -> str:
    return (
        f"Reviewer: {reviewer}{eol}"
        f"COVERAGE: OK{eol}"
        f"DIFF sha256: {FULL_SHA256}{eol}"
        f"FINAL APPROVAL at {head}"
    )


class MarkerAndClaimDigestTests(unittest.TestCase):
    def test_strip_and_claim_sha_ignores_valid_excluded_blocks(self):
        plain = _base_body()
        with_stamp = _base_body(stamp=_valid_receipt(), stage="Final status: FINAL_READY")
        with_gist = (
            with_stamp
            + "<!-- pr-closing-review-gist:begin -->\n"
            + GIST_LINE
            + "\n<!-- pr-closing-review-gist:end -->\n"
        )
        c1, counts1, _ = stage5_stamp.compute_claim_sha256(plain)
        c2, counts2, _ = stage5_stamp.compute_claim_sha256(with_stamp)
        c3, counts3, _ = stage5_stamp.compute_claim_sha256(with_gist)
        self.assertEqual(c1, c2)
        self.assertEqual(c2, c3)
        self.assertEqual(counts1["pr-final-stamp"], 0)
        self.assertEqual(counts2["pr-final-stamp"], 1)
        self.assertEqual(counts3["pr-closing-review-gist"], 1)

    def test_rejects_malformed_closing_gist_and_markers(self):
        for bad_gist in (
            "arbitrary\nclaim",
            "arbitrary single line",
            f"https://gist.github.com/example/abc rev {HEAD} {FULL_SHA256}",
            f"https://gist.github.com/example/abc nope {HEAD} {FULL_SHA256} {FULL_SHA256_B} rev",
            f"https://gist.github.com/example/abc {'1'*40} {OTHER_HEAD} {FULL_SHA256} {FULL_SHA256_B} rev",
            f"https://gist.github.com/u/abNOTHEX {'1'*40} {HEAD} {FULL_SHA256} {FULL_SHA256_B} rev",
            f"{GIST_LINE} extra",
        ):
            body = (
                _base_body()
                + "<!-- pr-closing-review-gist:begin -->\n"
                + bad_gist
                + "\n<!-- pr-closing-review-gist:end -->\n"
            )
            with self.assertRaises(ValueError, msg=bad_gist):
                stage5_stamp.parse_markers(body, expected_head=HEAD)

        dup = _base_body(stamp="one") + (
            "<!-- pr-final-stamp:begin -->\ntwo\n<!-- pr-final-stamp:end -->\n"
        )
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            stage5_stamp.parse_markers(dup)

        nested = (
            "<!-- pr-final-stamp:begin -->\n"
            "<!-- pr-final-stage:begin -->\n"
            "Final status: WITHHELD\n"
            "<!-- pr-final-stage:end -->\n"
            "<!-- pr-final-stamp:end -->\n"
        )
        with self.assertRaisesRegex(ValueError, "Nested"):
            stage5_stamp.parse_markers(nested)

        with self.assertRaisesRegex(ValueError, "Unclosed"):
            stage5_stamp.parse_markers("<!-- pr-final-stage:begin -->\nFinal status: WITHHELD\n")
        with self.assertRaisesRegex(ValueError, "Unmatched"):
            stage5_stamp.parse_markers("<!-- pr-final-stamp:end -->\n")
        with self.assertRaisesRegex(ValueError, "pr-final-stage block"):
            stage5_stamp.parse_markers(_base_body(stage="Final status: PENDING"))


class PreflightTests(unittest.TestCase):
    def test_passes_valid_body_and_receipt(self):
        visual = (
            "Visual findings required\n\n"
            "### Reviewer visual findings\n"
            "| Seat | Reviewed | Head | Verdict |\n"
            "| --- | --- | --- | --- |\n"
            f"| visual-1 | 2026-12-28 | `{HEAD}` | PASS |\n"
        )
        res = stage5_stamp.run_preflight(
            body=_base_body(extra=visual),
            head=HEAD,
            receipt=_valid_receipt(),
            comments=[{"id": 1, "body": f"sha256: {FULL_SHA256}"}],
        )
        self.assertTrue(res["passed"], res)

    def test_ignores_evidence_in_comment_and_four_backtick_fence(self):
        comment_only = (
            f"<!-- **Evidence**: https://gist.github.com/example/1 (head {HEAD}) -->\n"
            "````markdown\n"
            "```\n"
            f"**Evidence**: https://gist.github.com/example/2 (head {HEAD})\n"
            "````\n"
            "No visual findings required.\n"
            "<!-- pr-final-stage:begin -->\nFinal status: WITHHELD\n<!-- pr-final-stage:end -->\n"
        )
        res = stage5_stamp.run_preflight(body=comment_only, head=HEAD)
        self.assertFalse(res["passed"])
        self.assertTrue(res["checks"]["evidence_marker"])
        self.assertEqual(res["checks"]["visual_findings"], [])

        mixed_visual = _base_body(
            extra="No visual findings required for API.\nUI changed: Visual findings required."
        )
        res_mv = stage5_stamp.run_preflight(body=mixed_visual, head=HEAD)
        self.assertFalse(res_mv["passed"])
        self.assertTrue(res_mv["checks"]["visual_findings"])

    def test_visual_table_rejects_stale_head_column_even_with_head_in_notes(self):
        body = _base_body(
            extra=(
                "### Reviewer visual findings\n"
                "| Seat | Head | Notes |\n"
                "| --- | --- | --- |\n"
                f"| visual-1 | `{OTHER_HEAD}` | compared with {HEAD} |\n"
            )
        )
        res = stage5_stamp.run_preflight(body=body, head=HEAD)
        self.assertFalse(res["passed"])
        self.assertTrue(res["checks"]["visual_findings"])

    def test_truncated_sha256_edge_cases_and_plain_numbers(self):
        bad_cases = [
            "receipt_sha256: `deadbeef1234...`",
            "sha256: deadbeef…",
            "sha256: deadbeef",
            "sha256: `deadbeef`...",
            "sha256: 123",
            "sha256: 1234…",
            "**Diff SHA-256**: `abcdef12...`",
            "| sha256 | 12345678 |",
            f"sha256: {FULL_SHA256}a",
        ]
        for case in bad_cases:
            res = stage5_stamp.run_preflight(body=_base_body(extra=case), head=HEAD)
            self.assertFalse(res["passed"], case)
            self.assertTrue(res["checks"]["sha256_full"], case)

        # Dates labeled 'digest:' should not false-positive as truncated SHA-256.
        res_ok = stage5_stamp.run_preflight(
            body=_base_body(extra=f"digest: 20261228\nsha256: {FULL_SHA256}"), head=HEAD
        )
        self.assertTrue(res_ok["passed"], res_ok)

    def test_receipt_validation_blocks_negative_paths_email_and_length(self):
        bad_neg = f"NOT FINAL APPROVAL at {HEAD}"
        self.assertTrue(stage5_stamp.validate_receipt(bad_neg, HEAD))
        self.assertTrue(stage5_stamp.validate_receipt("WITHHELD", HEAD))
        self.assertTrue(stage5_stamp.validate_receipt(f"    FINAL APPROVAL at {HEAD}", HEAD))
        self.assertTrue(
            stage5_stamp.validate_receipt(
                f"Reviewer: alpha2\nFINAL APPROVAL at {HEAD}",
                HEAD,
                expected_reviewer="alpha",
            )
        )
        self.assertTrue(
            stage5_stamp.validate_receipt(
                f"Reviewer: other\nSource: reviewer-seat\nFINAL APPROVAL at {HEAD}",
                HEAD,
                expected_reviewer="reviewer-seat",
            )
        )
        self.assertTrue(
            stage5_stamp.validate_receipt(
                f"FINAL APPROVAL at {HEAD}",
                HEAD,
                expected_reviewer="",
            )
        )

        for path_sample in (
            "file=/tmp/demo",
            "file:///tmp/example",
            "file:///Users/alice/x",
            "</home/example>",
            "src:/Volumes/disk/file",
            "home=/Users/alice/x",
            "linux=/home/bob/y",
            "mac=/private/tmp/z",
        ):
            errs = stage5_stamp.validate_receipt(
                f"{path_sample}\nFINAL APPROVAL at {HEAD}", HEAD
            )
            self.assertTrue(any("absolute path" in e for e in errs), path_sample)
            # Diagnostics must not echo private path contents.
            self.assertFalse(any(path_sample in e for e in errs), errs)

        self.assertTrue(
            any(
                "email" in e
                for e in stage5_stamp.validate_receipt(
                    f"contact a@example.com\nFINAL APPROVAL at {HEAD}", HEAD
                )
            )
        )
        # Retina filename is not an email.
        self.assertEqual(
            stage5_stamp.validate_receipt(f"asset icon@2x.png\nFINAL APPROVAL at {HEAD}", HEAD),
            [],
        )
        self.assertTrue(
            any(
                "exceeds max" in e
                for e in stage5_stamp.validate_receipt(
                    ("x" * 2301) + f"\nFINAL APPROVAL at {HEAD}", HEAD
                )
            )
        )


class _FakeGh:
    def __init__(
        self,
        body: str,
        *,
        head: str = HEAD,
        base: str = BASE,
        state: str = "open",
        classic_contexts=None,
        ruleset_contexts=None,
        classic_error=None,
    ) -> None:
        self.body = body
        self.head = head
        self.base = base
        self.state = state
        self.updated_at = "2026-12-28T00:00:00Z"
        self.classic_contexts = classic_contexts if classic_contexts is not None else ["tests"]
        self.ruleset_contexts = ruleset_contexts if ruleset_contexts is not None else []
        self.classic_error = classic_error
        self.patches: list[str] = []
        self.on_before_patch = None
        self.on_after_patch = None
        self.seen_inputs: list[bytes] = []

    def __call__(self, args: list[str], *, input_bytes=None, timeout: int = 60) -> bytes:
        if input_bytes is not None:
            self.seen_inputs.append(input_bytes)
        if args[:2] == ["api", "markdown"]:
            self.assert_stdin = args[-2:] == ["--input", "-"]
            return b'<p><img src="https://example.com/a.png"></p>'
        if args[:3] == ["api", "-X", "PATCH"]:
            assert args[-2:] == ["--input", "-"] and input_bytes is not None
            data = json.loads(input_bytes.decode("utf-8"))
            self.body = data["body"]
            self.patches.append(self.body)
            if self.on_after_patch:
                self.on_after_patch(self)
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
                    "updated_at": self.updated_at,
                    "head": {"sha": self.head},
                    "base": {"sha": self.base, "ref": "release/1.0"},
                    "labels": [{"name": "stage:5-final-approval"}],
                }
            ).encode("utf-8")
        if "check-runs" in endpoint:
            return json.dumps(
                [
                    {
                        "total_count": 2,
                        "check_runs": [
                            {
                                "id": 101,
                                "name": "tests",
                                "status": "completed",
                                "conclusion": "success",
                                "completed_at": "2026-12-28T00:00:00Z",
                                "html_url": "https://example.com/check/1",
                                "app": {"id": 17},
                            }
                        ],
                    },
                    {
                        "total_count": 2,
                        "check_runs": [
                            {
                                "id": 102,
                                "name": "lint",
                                "status": "completed",
                                "conclusion": "success",
                                "app": {"id": 17},
                            }
                        ],
                    },
                ]
            ).encode("utf-8")
        if "/status" in endpoint:
            return json.dumps([{"state": "success", "statuses": [], "total_count": 0}]).encode("utf-8")
        if "required_status_checks" in endpoint:
            assert "release%2F1.0" in endpoint
            if self.classic_error is not None:
                raise self.classic_error
            return json.dumps({"contexts": self.classic_contexts}).encode("utf-8")
        if "rules/branches/" in endpoint:
            assert "release%2F1.0" in endpoint
            return json.dumps(
                [
                    [
                        {
                            "type": "required_status_checks",
                            "parameters": {
                                "required_status_checks": [
                                    {"context": c} for c in self.ruleset_contexts
                                ]
                            },
                        }
                    ]
                ]
            ).encode("utf-8")
        if "issues/42/comments" in endpoint:
            return json.dumps([[{"id": 7, "user": {"login": "bot"}, "body": "ok"}]]).encode("utf-8")
        if "pulls/42/reviews" in endpoint:
            return json.dumps(
                [[{"id": 8, "user": {"login": "rev"}, "state": "APPROVED", "body": "ok"}]]
            ).encode("utf-8")
        raise AssertionError(f"Unexpected gh call: {args}")


class PackAndPublishTests(unittest.TestCase):
    def _fake_git(self, _git_dir, args, timeout=60):
        if args[0] == "merge-base":
            return (DIFF_BASE + "\n").encode("utf-8")
        return ("git " + " ".join(args) + "\n").encode("utf-8")

    def test_pack_unions_classic_and_ruleset_and_uses_merge_base(self):
        fake_gh = _FakeGh(_base_body(), classic_contexts=["ci/a"], ruleset_contexts=["ci/b"])
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "pkt"
            meta = stage5_stamp.pack_packet(
                repo="org/repo",
                pr_number=42,
                out_dir=out,
                git_dir=Path(td),
                spec_path="spec.md",
                gh_runner=fake_gh,
                git_runner=self._fake_git,
            )
            self.assertEqual(meta["repo"], "org/repo")
            self.assertEqual(meta["diff_base"], DIFF_BASE)
            self.assertIn(DIFF_BASE, (out / "full.diff").read_text(encoding="utf-8"))
            self.assertEqual(
                (out / "required-contexts.txt").read_text(encoding="utf-8").splitlines(),
                ["ci/a", "ci/b"],
            )
            self.assertEqual(stage5_stamp.verify_packet_manifest(out), [])
            # Tampering with body.md breaks manifest verification.
            (out / "body.md").write_text("tampered\n", encoding="utf-8")
            self.assertTrue(stage5_stamp.verify_packet_manifest(out))

            # CLI publish --packet rejects repo and PR-number mismatches before touching GitHub.
            pkt_ok = Path(td) / "pkt_ok"
            meta_ok = stage5_stamp.pack_packet(
                repo="org/repo",
                pr_number=42,
                out_dir=pkt_ok,
                git_dir=Path(td),
                gh_runner=_FakeGh(_base_body(), classic_contexts=["tests"]),
                git_runner=self._fake_git,
            )
            rec_file = Path(td) / "rec.md"
            rec_text = _valid_receipt()
            rec_file.write_bytes(rec_text.encode("utf-8"))
            rec_sha = hashlib.sha256(rec_text.encode("utf-8")).hexdigest()
            for bad_repo, bad_pr in (("other/repo", "42"), ("org/repo", "99")):
                with self.assertRaisesRegex(RuntimeError, "repo/pr/head/base/claim_sha"):
                    stage5_stamp.main(
                        [
                            "publish",
                            "--repo", bad_repo,
                            "--pr", bad_pr,
                            "--head", meta_ok["head"],
                            "--base", meta_ok["base"],
                            "--claim-sha", meta_ok["claim_sha256"],
                            "--receipt", str(rec_file),
                            "--receipt-sha256", rec_sha,
                            "--reviewer", "reviewer-seat",
                            "--expected-check-id", "101",
                            "--packet", str(pkt_ok),
                            "--mode", "final-ready",
                            "--exclusive-owner",
                        ]
                    )
            # Path traversal and incomplete packets fail verification.
            bad_pkt = Path(td) / "bad_pkt"
            bad_pkt.mkdir()
            secret = Path(td) / "outside.txt"
            secret.write_text("s", encoding="utf-8")
            sec_sha = hashlib.sha256(b"s").hexdigest()
            (bad_pkt / "SHA256SUMS").write_text(f"{sec_sha}  ../outside.txt\n", encoding="utf-8")
            errs = stage5_stamp.verify_packet_manifest(bad_pkt)
            self.assertTrue(any("Unsafe path" in e for e in errs), errs)
            self.assertTrue(any("Mandatory packet file" in e for e in errs), errs)

    def test_pack_fails_on_non_404_required_checks_error_and_collision(self):
        err403 = subprocess.CalledProcessError(1, ["gh"], stderr=b"gh: HTTP 403 Forbidden")
        fake_gh = _FakeGh(_base_body(), classic_error=err403)
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaisesRegex(RuntimeError, "Failed to query branch protection"):
                stage5_stamp.pack_packet(
                    repo="org/repo",
                    pr_number=42,
                    out_dir=Path(td) / "pkt",
                    git_dir=Path(td),
                    gh_runner=fake_gh,
                    git_runner=self._fake_git,
                )
            # Extra file colliding with reserved name is rejected.
            bad_extra = Path(td) / "full.diff"
            bad_extra.write_text("evil", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "colliding"):
                stage5_stamp.pack_packet(
                    repo="org/repo",
                    pr_number=42,
                    out_dir=Path(td) / "pkt2",
                    git_dir=Path(td),
                    extra_files=[bad_extra],
                    gh_runner=_FakeGh(_base_body()),
                    git_runner=self._fake_git,
                )
            # Option-shaped --base is rejected.
            with self.assertRaisesRegex(ValueError, "Invalid 40-char"):
                stage5_stamp.pack_packet(
                    repo="org/repo",
                    pr_number=42,
                    out_dir=Path(td) / "pkt3",
                    git_dir=Path(td),
                    base="--output=/tmp/x",
                    gh_runner=_FakeGh(_base_body()),
                    git_runner=self._fake_git,
                )

    def test_pack_treats_404_branch_protection_as_unprotected_and_keeps_rulesets(self):
        err404 = subprocess.CalledProcessError(1, ["gh"], stderr=b"gh: Branch not protected (HTTP 404)")
        fake_gh = _FakeGh(_base_body(), classic_error=err404, ruleset_contexts=["ruleset-ci"])
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "pkt"
            meta = stage5_stamp.pack_packet(
                repo="org/repo",
                pr_number=42,
                out_dir=out,
                git_dir=Path(td),
                gh_runner=fake_gh,
                git_runner=self._fake_git,
            )
            self.assertEqual(meta["required_contexts_status"]["classic_protection"], "not_protected_404")
            self.assertEqual(
                (out / "required-contexts.txt").read_text(encoding="utf-8").splitlines(),
                ["ruleset-ci"],
            )

    def test_publish_requires_exclusive_owner_and_valid_receipt(self):
        body = _base_body()
        claim = stage5_stamp.compute_claim_sha256(body)[0]
        fake_gh = _FakeGh(body)
        with self.assertRaisesRegex(RuntimeError, "exclusive_owner"):
            stage5_stamp.publish_stamp(
                repo="org/repo",
                pr_number=42,
                head=HEAD,
                base=BASE,
                claim_sha=claim,
                receipt_text=_valid_receipt(),
                mode="receipt",
                expected_receipt_sha256=hashlib.sha256(_valid_receipt().encode("utf-8")).hexdigest(),
                expected_reviewer="reviewer-seat",
                gh_runner=fake_gh,
            )
        with self.assertRaisesRegex(ValueError, "expected_receipt_sha256"):
            stage5_stamp.publish_stamp(
                repo="org/repo",
                pr_number=42,
                head=HEAD,
                base=BASE,
                claim_sha=claim,
                receipt_text=_valid_receipt(),
                mode="receipt",
                exclusive_owner=True,
                expected_receipt_sha256="",
                expected_reviewer="reviewer-seat",
                gh_runner=fake_gh,
            )
        with self.assertRaisesRegex(ValueError, "expected_reviewer"):
            stage5_stamp.publish_stamp(
                repo="org/repo",
                pr_number=42,
                head=HEAD,
                base=BASE,
                claim_sha=claim,
                receipt_text=_valid_receipt(),
                mode="receipt",
                exclusive_owner=True,
                expected_receipt_sha256=hashlib.sha256(_valid_receipt().encode("utf-8")).hexdigest(),
                expected_reviewer="",
                gh_runner=fake_gh,
            )
        with self.assertRaisesRegex(RuntimeError, "Invalid receipt"):
            stage5_stamp.publish_stamp(
                repo="org/repo",
                pr_number=42,
                head=HEAD,
                base=BASE,
                claim_sha=claim,
                receipt_text="WITHHELD",
                mode="receipt",
                exclusive_owner=True,
                expected_receipt_sha256=hashlib.sha256(b"WITHHELD").hexdigest(),
                expected_reviewer="reviewer-seat",
                gh_runner=fake_gh,
            )
        self.assertEqual(fake_gh.patches, [])

    def test_publish_two_step_with_inline_marker_and_crlf_no_trailing_eol(self):
        extra = "Inline mention `<!-- pr-final-stage:end -->` in prose."
        body = _base_body(extra=extra, eol="\r\n", trailing_eol=False)
        receipt = _valid_receipt(eol="\r\n")
        claim = stage5_stamp.compute_claim_sha256(body)[0]
        rec_sha = hashlib.sha256(receipt.encode("utf-8")).hexdigest()
        fake_gh = _FakeGh(body)

        with tempfile.TemporaryDirectory() as td:
            lock = Path(td) / "pr.lock"
            stage5_stamp.publish_stamp(
                repo="org/repo",
                pr_number=42,
                head=HEAD,
                base=BASE,
                claim_sha=claim,
                receipt_text=receipt,
                mode="receipt",
                exclusive_owner=True,
                lock_path=lock,
                expected_receipt_sha256=rec_sha,
                expected_reviewer="reviewer-seat",
                gh_runner=fake_gh,
            )
            stage5_stamp.publish_stamp(
                repo="org/repo",
                pr_number=42,
                head=HEAD,
                base=BASE,
                claim_sha=claim,
                receipt_text=receipt,
                mode="final-ready",
                exclusive_owner=True,
                lock_path=lock,
                expected_receipt_sha256=rec_sha,
                expected_reviewer="reviewer-seat",
                expected_check_ids=[101],
                expected_required_checks=[("tests", None)],
                gh_runner=fake_gh,
            )
        self.assertIn("Final status: FINAL_READY", fake_gh.body)
        self.assertEqual(len(fake_gh.patches), 2)

    def test_publish_aborts_on_move_and_detects_base_and_state_drift(self):
        body = _base_body()
        receipt = _valid_receipt()
        claim = stage5_stamp.compute_claim_sha256(body)[0]

        fake_gh = _FakeGh(body)
        calls = {"n": 0}

        def mutate_before_patch(gh_obj):
            calls["n"] += 1
            if calls["n"] == 2:
                gh_obj.body = body + "concurrent\n"

        fake_gh.on_before_patch = mutate_before_patch
        rec_sha = hashlib.sha256(receipt.encode("utf-8")).hexdigest()
        with self.assertRaisesRegex(RuntimeError, "moved before PATCH"):
            stage5_stamp.publish_stamp(
                repo="org/repo",
                pr_number=42,
                head=HEAD,
                base=BASE,
                claim_sha=claim,
                receipt_text=receipt,
                mode="receipt",
                exclusive_owner=True,
                expected_receipt_sha256=rec_sha,
                expected_reviewer="reviewer-seat",
                gh_runner=fake_gh,
            )
        self.assertEqual(fake_gh.patches, [])

        # Closed state or base change during PATCH fails readback.
        for field, value, pattern in (
            ("state", "closed", "not open"),
            ("base", OTHER_HEAD, "base mismatch"),
        ):
            gh2 = _FakeGh(body)
            gh2.on_after_patch = lambda g, f=field, v=value: setattr(g, f, v)
            with self.assertRaisesRegex(RuntimeError, pattern):
                stage5_stamp.publish_stamp(
                    repo="org/repo",
                    pr_number=42,
                    head=HEAD,
                    base=BASE,
                    claim_sha=claim,
                    receipt_text=receipt,
                    mode="receipt",
                    exclusive_owner=True,
                    expected_receipt_sha256=rec_sha,
                    expected_reviewer="reviewer-seat",
                    gh_runner=gh2,
                )

    def test_publish_withdraws_final_ready_on_readback_body_drift(self):
        receipt = _valid_receipt()
        rec_sha = hashlib.sha256(receipt.encode("utf-8")).hexdigest()
        body = _base_body(stamp=receipt)
        claim = stage5_stamp.compute_claim_sha256(body)[0]
        gh = _FakeGh(body)

        def drift_once(g):
            if len(g.patches) == 1:
                g.body = g.body + "\nnoise"

        gh.on_after_patch = drift_once
        with self.assertRaisesRegex(RuntimeError, "claim_sha256 mismatch"):
            stage5_stamp.publish_stamp(
                repo="org/repo",
                pr_number=42,
                head=HEAD,
                base=BASE,
                claim_sha=claim,
                receipt_text=receipt,
                mode="final-ready",
                exclusive_owner=True,
                expected_receipt_sha256=rec_sha,
                expected_reviewer="reviewer-seat",
                expected_check_ids=[101],
                expected_required_checks=[("tests", None)],
                gh_runner=gh,
            )
        # Withdrawal PATCH reverted FINAL_READY back to WITHHELD and was verified.
        self.assertEqual(len(gh.patches), 2)
        self.assertIn("Final status: WITHHELD", gh.body)

    def test_publish_reports_uncertain_readiness_on_fetch_or_withdrawal_failure(self):
        receipt = _valid_receipt()
        rec_sha = hashlib.sha256(receipt.encode("utf-8")).hexdigest()
        body = _base_body(stamp=receipt)
        claim = stage5_stamp.compute_claim_sha256(body)[0]

        # Post-PATCH readback failure reports UNCERTAIN PUBLIC READINESS.
        gh_err = _FakeGh(body)
        def runner_timeout(args, *, input_bytes=None, timeout=60):
            if len(gh_err.patches) >= 1 and args[:3] != ["api", "-X", "PATCH"]:
                raise TimeoutError("boom")
            return gh_err(args, input_bytes=input_bytes, timeout=timeout)
        with self.assertRaisesRegex(RuntimeError, "UNCERTAIN PUBLIC READINESS"):
            stage5_stamp.publish_stamp(
                repo="org/repo",
                pr_number=42,
                head=HEAD,
                base=BASE,
                claim_sha=claim,
                receipt_text=receipt,
                mode="final-ready",
                exclusive_owner=True,
                expected_receipt_sha256=rec_sha,
                expected_reviewer="reviewer-seat",
                expected_check_ids=[101],
                expected_required_checks=[("tests", None)],
                gh_runner=runner_timeout,
            )

        # Base change after promotion leaves withdrawal skipped and explicitly reported.
        gh_base = _FakeGh(body)
        gh_base.on_after_patch = lambda g: setattr(g, "base", OTHER_HEAD)
        with self.assertRaisesRegex(RuntimeError, "UNCERTAIN PUBLIC READINESS"):
            stage5_stamp.publish_stamp(
                repo="org/repo",
                pr_number=42,
                head=HEAD,
                base=BASE,
                claim_sha=claim,
                receipt_text=receipt,
                mode="final-ready",
                exclusive_owner=True,
                expected_receipt_sha256=rec_sha,
                expected_reviewer="reviewer-seat",
                expected_check_ids=[101],
                expected_required_checks=[("tests", None)],
                gh_runner=gh_base,
            )

        # Unverified withdrawal PATCH (fails to revert FINAL_READY) reports UNCERTAIN.
        gh_stuck = _FakeGh(body)
        def stuck_withdrawal(g):
            if len(g.patches) == 1:
                g.body = g.body + "\nnoise"
            else:
                # Simulate silent non-revert on withdrawal PATCH.
                g.body = g.body.replace("WITHHELD", "FINAL_READY", 1)
        gh_stuck.on_after_patch = stuck_withdrawal
        with self.assertRaisesRegex(RuntimeError, "UNCERTAIN PUBLIC READINESS"):
            stage5_stamp.publish_stamp(
                repo="org/repo",
                pr_number=42,
                head=HEAD,
                base=BASE,
                claim_sha=claim,
                receipt_text=receipt,
                mode="final-ready",
                exclusive_owner=True,
                expected_receipt_sha256=rec_sha,
                expected_reviewer="reviewer-seat",
                expected_check_ids=[101],
                expected_required_checks=[("tests", None)],
                gh_runner=gh_stuck,
            )

        # Lost PATCH response after server applied FINAL_READY triggers withdrawal and verifies WITHHELD.
        gh_lost = _FakeGh(body)
        def lost_response(g):
            if len(g.patches) == 1:
                raise TimeoutError("PATCH response lost")
        gh_lost.on_after_patch = lost_response
        with self.assertRaisesRegex(RuntimeError, "withdrawn back to WITHHELD and verified"):
            stage5_stamp.publish_stamp(
                repo="org/repo",
                pr_number=42,
                head=HEAD,
                base=BASE,
                claim_sha=claim,
                receipt_text=receipt,
                mode="final-ready",
                exclusive_owner=True,
                expected_receipt_sha256=rec_sha,
                expected_reviewer="reviewer-seat",
                expected_check_ids=[101],
                expected_required_checks=[("tests", None)],
                gh_runner=gh_lost,
            )
        self.assertEqual(len(gh_lost.patches), 2)
        self.assertIn("Final status: WITHHELD", gh_lost.body)

    def test_publish_rejects_readiness_drift_before_and_after_promotion(self):
        receipt = _valid_receipt()
        rec_sha = hashlib.sha256(receipt.encode("utf-8")).hexdigest()
        body = _base_body(stamp=receipt)
        claim = stage5_stamp.compute_claim_sha256(body)[0]

        # Pre-promotion draft blocks PATCH.
        gh_pre = _FakeGh(body)
        def pre_draft(args, *, input_bytes=None, timeout=60):
            out = gh_pre(args, input_bytes=input_bytes, timeout=timeout)
            if args[-1].endswith("/pulls/42"):
                d = json.loads(out.decode("utf-8"))
                d["draft"] = True
                return json.dumps(d).encode("utf-8")
            return out
        with self.assertRaisesRegex(RuntimeError, "still draft"):
            stage5_stamp.publish_stamp(
                repo="org/repo",
                pr_number=42,
                head=HEAD,
                base=BASE,
                claim_sha=claim,
                receipt_text=receipt,
                mode="final-ready",
                exclusive_owner=True,
                expected_receipt_sha256=rec_sha,
                expected_reviewer="reviewer-seat",
                expected_check_ids=[101],
                expected_required_checks=[("tests", None)],
                gh_runner=pre_draft,
            )
        self.assertEqual(gh_pre.patches, [])

        # Post-promotion readiness drift triggers verified withdrawal back to WITHHELD.
        gh_post = _FakeGh(body)
        def post_dirty(args, *, input_bytes=None, timeout=60):
            out = gh_post(args, input_bytes=input_bytes, timeout=timeout)
            if args[-1].endswith("/pulls/42") and len(gh_post.patches) == 1 and args[:3] != ["api", "-X", "PATCH"]:
                d = json.loads(out.decode("utf-8"))
                # Trigger dirty state only on the initial post-PATCH readback (call #3).
                if getattr(post_dirty, "triggered", False) is False:
                    post_dirty.triggered = True
                    d["draft"] = True
                    d["mergeable"] = False
                    d["mergeable_state"] = "dirty"
                    return json.dumps(d).encode("utf-8")
            return out
        with self.assertRaisesRegex(RuntimeError, "withdrawn back to WITHHELD and verified"):
            stage5_stamp.publish_stamp(
                repo="org/repo",
                pr_number=42,
                head=HEAD,
                base=BASE,
                claim_sha=claim,
                receipt_text=receipt,
                mode="final-ready",
                exclusive_owner=True,
                expected_receipt_sha256=rec_sha,
                expected_reviewer="reviewer-seat",
                expected_check_ids=[101],
                expected_required_checks=[("tests", None)],
                gh_runner=post_dirty,
            )
        self.assertEqual(len(gh_post.patches), 2)
        self.assertIn("Final status: WITHHELD", gh_post.body)

    def test_publish_rejects_neutral_wrong_app_absent_ci_and_prepatch_dirty(self):
        receipt = _valid_receipt()
        rec_sha = hashlib.sha256(receipt.encode("utf-8")).hexdigest()
        body = _base_body(stamp=receipt)
        claim = stage5_stamp.compute_claim_sha256(body)[0]

        def _run(gh_runner, expected_check_ids=None, expected_required_checks=None):
            return stage5_stamp.publish_stamp(
                repo="org/repo",
                pr_number=42,
                head=HEAD,
                base=BASE,
                claim_sha=claim,
                receipt_text=receipt,
                mode="final-ready",
                exclusive_owner=True,
                expected_receipt_sha256=rec_sha,
                expected_reviewer="reviewer-seat",
                expected_check_ids=expected_check_ids,
                expected_required_checks=(
                    [("tests", None)]
                    if expected_required_checks is None
                    else expected_required_checks
                ),
                gh_runner=gh_runner,
            )

        # 1. Neutral required check-run produces zero PATCHes.
        gh_neutral = _FakeGh(body)
        def neutral_runner(args, *, input_bytes=None, timeout=60):
            if "check-runs" in args[-1]:
                return json.dumps(
                    [{"total_count": 1, "check_runs": [{"id": 101, "name": "tests", "status": "completed", "conclusion": "neutral"}]}]
                ).encode("utf-8")
            return gh_neutral(args, input_bytes=input_bytes, timeout=timeout)
        with self.assertRaisesRegex(RuntimeError, "not completed success"):
            _run(neutral_runner)
        self.assertEqual(gh_neutral.patches, [])

        # 2. Wrong producer app_id (and bool app.id=True for app_id=1) produce zero PATCHes.
        gh_app = _FakeGh(body)
        def app_runner(args, *, input_bytes=None, timeout=60):
            if "required_status_checks" in args[-1]:
                return json.dumps({"checks": [{"context": "tests", "app_id": 1}]}).encode("utf-8")
            if "check-runs" in args[-1]:
                return json.dumps(
                    [{"total_count": 1, "check_runs": [{"id": 101, "name": "tests", "status": "completed", "conclusion": "success", "app": {"id": True}}]}]
                ).encode("utf-8")
            return gh_app(args, input_bytes=input_bytes, timeout=timeout)
        with self.assertRaisesRegex(RuntimeError, "missing required check-run"):
            _run(app_runner, expected_required_checks=[("tests", 1)])
        self.assertEqual(gh_app.patches, [])

        # 3. No required checks without pinned --expected-check-id fails closed.
        gh_empty = _FakeGh(body, classic_contexts=[])
        def empty_runner(args, *, input_bytes=None, timeout=60):
            if "check-runs" in args[-1]:
                return json.dumps([{"total_count": 0, "check_runs": []}]).encode("utf-8")
            return gh_empty(args, input_bytes=input_bytes, timeout=timeout)
        with self.assertRaisesRegex(RuntimeError, "expected-check-id"):
            _run(empty_runner, expected_required_checks=[])
        self.assertEqual(gh_empty.patches, [])

        # 4. Replacement check-run ID rejected both when pinned ID differs and when unpinned.
        gh_rep = _FakeGh(body)
        def rep_runner(args, *, input_bytes=None, timeout=60):
            if "check-runs" in args[-1]:
                return json.dumps(
                    [{"total_count": 1, "check_runs": [{"id": 999, "name": "tests", "status": "completed", "conclusion": "success", "app": {"id": 17}}]}]
                ).encode("utf-8")
            return gh_rep(args, input_bytes=input_bytes, timeout=timeout)
        with self.assertRaisesRegex(RuntimeError, "pinned check-run"):
            _run(rep_runner, expected_check_ids=[101])
        with self.assertRaisesRegex(RuntimeError, "pinned check-run"):
            _run(rep_runner, expected_check_ids=None)
        self.assertEqual(gh_rep.patches, [])

        # Replayed duplicate page with identical check-run ID fails closed.
        gh_dup = _FakeGh(body)
        def dup_page_runner(args, *, input_bytes=None, timeout=60):
            if "check-runs" in args[-1]:
                page = {"total_count": 2, "check_runs": [{"id": 101, "name": "tests", "status": "completed", "conclusion": "success", "app": {"id": 17}}]}
                return json.dumps([page, page]).encode("utf-8")
            return gh_dup(args, input_bytes=input_bytes, timeout=timeout)
        with self.assertRaisesRegex(RuntimeError, "duplicate check-run ID"):
            _run(dup_page_runner, expected_check_ids=[101])
        self.assertEqual(gh_dup.patches, [])

        # Required-check drift after promotion triggers verified withdrawal back to WITHHELD.
        gh_drift = _FakeGh(body)
        def req_drift(args, *, input_bytes=None, timeout=60):
            if "required_status_checks" in args[-1] and len(gh_drift.patches) == 1 and not getattr(req_drift, "done", False):
                req_drift.done = True
                return json.dumps({"contexts": []}).encode("utf-8")
            return gh_drift(args, input_bytes=input_bytes, timeout=timeout)
        with self.assertRaisesRegex(RuntimeError, "withdrawn back to WITHHELD and verified"):
            _run(req_drift, expected_check_ids=[101])
        self.assertEqual(len(gh_drift.patches), 2)
        self.assertIn("Final status: WITHHELD", gh_drift.body)

        # Duplicate commit status IDs across replayed pages fail closed.
        gh_dup_st = _FakeGh(body, classic_contexts=["legacy"])
        def dup_st_runner(args, *, input_bytes=None, timeout=60):
            if "/status" in args[-1]:
                page = {"state": "success", "statuses": [{"id": 55, "context": "legacy", "state": "success"}], "total_count": 2}
                return json.dumps([page, page]).encode("utf-8")
            return gh_dup_st(args, input_bytes=input_bytes, timeout=timeout)
        with self.assertRaisesRegex(RuntimeError, "Duplicate commit status id"):
            _run(dup_st_runner, expected_check_ids=None, expected_required_checks=[("legacy", None)])
        self.assertEqual(gh_dup_st.patches, [])

        # Sealed expected_required_checks catches pre-build removal, addition, and app_id reassignment (0 PATCHes).
        for live_ctx, live_app, label in (
            ([], None, "removal"),
            ([("tests", None), ("extra", None)], None, "addition"),
            ([("tests", 99)], 99, "app_id reassignment"),
        ):
            gh_seal = _FakeGh(body)
            def seal_runner(args, *, input_bytes=None, timeout=60, _lc=live_ctx, _g=gh_seal):
                if "required_status_checks" in args[-1]:
                    return json.dumps({"checks": [{"context": c, "app_id": a} for c, a in _lc]}).encode("utf-8")
                return _g(args, input_bytes=input_bytes, timeout=timeout)
            with self.assertRaisesRegex(RuntimeError, "required checks drifted"):
                stage5_stamp.publish_stamp(
                    repo="org/repo",
                    pr_number=42,
                    head=HEAD,
                    base=BASE,
                    claim_sha=claim,
                    receipt_text=receipt,
                    mode="final-ready",
                    exclusive_owner=True,
                    expected_receipt_sha256=rec_sha,
                    expected_reviewer="reviewer-seat",
                    expected_check_ids=[101],
                    expected_required_checks=[("tests", 17)],
                    gh_runner=seal_runner,
                )
            self.assertEqual(gh_seal.patches, [], label)

        # Omitted expected_required_checks in final-ready mode raises ValueError (0 PATCHes).
        gh_omit = _FakeGh(body, classic_contexts=[])
        with self.assertRaisesRegex(ValueError, "expected_required_checks"):
            stage5_stamp.publish_stamp(
                repo="org/repo",
                pr_number=42,
                head=HEAD,
                base=BASE,
                claim_sha=claim,
                receipt_text=receipt,
                mode="final-ready",
                exclusive_owner=True,
                expected_receipt_sha256=rec_sha,
                expected_reviewer="reviewer-seat",
                expected_check_ids=[101],
                gh_runner=gh_omit,
            )
        with self.assertRaisesRegex(ValueError, "not bool"):
            stage5_stamp.publish_stamp(
                repo="org/repo",
                pr_number=42,
                head=HEAD,
                base=BASE,
                claim_sha=claim,
                receipt_text=receipt,
                mode="final-ready",
                exclusive_owner=True,
                expected_receipt_sha256=rec_sha,
                expected_reviewer="reviewer-seat",
                expected_check_ids=[101],
                expected_required_checks=[("tests", True)],
                gh_runner=gh_omit,
            )
        self.assertEqual(gh_omit.patches, [])

        # 5. Dirty state appearing solely on the freshest pre-PATCH fetch produces zero PATCHes.
        gh_prepatch = _FakeGh(body)
        fetches = {"n": 0}
        def dirty_on_second(args, *, input_bytes=None, timeout=60):
            out = gh_prepatch(args, input_bytes=input_bytes, timeout=timeout)
            if args[-1].endswith("/pulls/42") and args[:3] != ["api", "-X", "PATCH"]:
                fetches["n"] += 1
                if fetches["n"] == 2:
                    d = json.loads(out.decode("utf-8"))
                    d["mergeable"] = False
                    d["mergeable_state"] = "dirty"
                    return json.dumps(d).encode("utf-8")
            return out
        with self.assertRaisesRegex(RuntimeError, "pre-patch"):
            _run(dirty_on_second, expected_check_ids=[101])
        self.assertEqual(gh_prepatch.patches, [])

        # 6. Advisory check failure does not block when required check succeeded and ID matches.
        gh_adv = _FakeGh(body)
        def adv_runner(args, *, input_bytes=None, timeout=60):
            if "check-runs" in args[-1]:
                return json.dumps(
                    [
                        {
                            "total_count": 2,
                            "check_runs": [
                                {"id": 101, "name": "tests", "status": "completed", "conclusion": "success", "app": {"id": 17}},
                                {"id": 202, "name": "advisory-bot", "status": "completed", "conclusion": "failure"},
                            ],
                        }
                    ]
                ).encode("utf-8")
            return gh_adv(args, input_bytes=input_bytes, timeout=timeout)
        _run(adv_runner, expected_check_ids=[101])
        self.assertEqual(len(gh_adv.patches), 1)
        self.assertIn("Final status: FINAL_READY", gh_adv.body)

        # 7. Classic app_id=-1 ("any app") matches any valid app id, and malformed nested rulesets fail closed.
        gh_any = _FakeGh(body)
        def any_app_runner(args, *, input_bytes=None, timeout=60):
            if "required_status_checks" in args[-1]:
                return json.dumps({"checks": [{"context": "tests", "app_id": -1}]}).encode("utf-8")
            return gh_any(args, input_bytes=input_bytes, timeout=timeout)
        _run(any_app_runner, expected_check_ids=[101])
        self.assertEqual(len(gh_any.patches), 1)

        gh_bad_rule = _FakeGh(body)
        def bad_rule_runner(args, *, input_bytes=None, timeout=60):
            if "rules/branches/" in args[-1]:
                return json.dumps([[123, "bad"]]).encode("utf-8")
            return gh_bad_rule(args, input_bytes=input_bytes, timeout=timeout)
        with self.assertRaisesRegex(RuntimeError, "Malformed paginated entry"):
            _run(bad_rule_runner, expected_check_ids=[101])
        self.assertEqual(gh_bad_rule.patches, [])

        # 8. Legacy status cannot bypass pinned IDs, and failed required legacy status blocks promotion.
        gh_leg1 = _FakeGh(body, classic_contexts=["legacy"])
        def leg_bypass(args, *, input_bytes=None, timeout=60):
            if "/status" in args[-1]:
                return json.dumps([{"state": "success", "statuses": [{"context": "legacy", "state": "success"}], "total_count": 1}]).encode("utf-8")
            return gh_leg1(args, input_bytes=input_bytes, timeout=timeout)
        with self.assertRaisesRegex(RuntimeError, "missing required check-run 'legacy'"):
            _run(leg_bypass, expected_check_ids=[102], expected_required_checks=[("legacy", None)])
        self.assertEqual(gh_leg1.patches, [])

        gh_leg2 = _FakeGh(body, classic_contexts=["tests"])
        def leg_fail(args, *, input_bytes=None, timeout=60):
            if "/status" in args[-1]:
                return json.dumps([{"state": "failure", "statuses": [{"context": "tests", "state": "failure"}], "total_count": 1}]).encode("utf-8")
            return gh_leg2(args, input_bytes=input_bytes, timeout=timeout)
        with self.assertRaisesRegex(RuntimeError, "not all success"):
            _run(leg_fail, expected_check_ids=[101])
        self.assertEqual(gh_leg2.patches, [])

        # Incomplete/null/404 legacy status evidence, inconsistent totals, truncated check-runs, and null ruleset parameters fail closed.
        for payload, pattern in (
            ([{"state": "failure", "statuses": [{"context": "other", "state": "success"}] * 100, "total_count": 101}], "Incomplete paginated response"),
            ([{"state": "failure", "statuses": [{"context": "other", "state": "success"}] * 100}], "missing or invalid 'total_count'"),
            ([{"state": "failure", "statuses": [{"context": "other", "state": "success"}] * 100, "total_count": None}], "missing or invalid 'total_count'"),
            ([{"state": "success", "statuses": [{"context": "a", "state": "success"}] * 100, "total_count": 101}, {"state": "success", "statuses": [{"context": "b", "state": "success"}], "total_count": 102}], "Inconsistent 'total_count'"),
            ([{"state": "success", "statuses": None, "total_count": 0}], "Malformed paginated page"),
            ([{"state": "failure", "statuses": [{"context": "tests", "state": "failure"}, {"context": "tests", "state": "success"}], "total_count": 2}], "not all success"),
            ([{"state": "success", "statuses": [{"context": "   ", "state": "success"}], "total_count": 1}], "non-empty string 'context'"),
        ):
            gh_bad = _FakeGh(body, classic_contexts=["tests"])
            def bad_st(args, *, input_bytes=None, timeout=60, _p=payload, _g=gh_bad):
                if "/status" in args[-1]:
                    return json.dumps(_p).encode("utf-8")
                return _g(args, input_bytes=input_bytes, timeout=timeout)
            with self.assertRaisesRegex(RuntimeError, pattern):
                _run(bad_st, expected_check_ids=[101])
            self.assertEqual(gh_bad.patches, [])

        # Truncated check-runs and ruleset parameters=null fail closed.
        gh_tr = _FakeGh(body)
        def tr_runs(args, *, input_bytes=None, timeout=60):
            if "check-runs" in args[-1]:
                return json.dumps([{"total_count": 101, "check_runs": [{"id": 101, "name": "tests", "status": "completed", "conclusion": "success", "app": {"id": 17}}]}]).encode("utf-8")
            return gh_tr(args, input_bytes=input_bytes, timeout=timeout)
        with self.assertRaisesRegex(RuntimeError, "Incomplete paginated response"):
            _run(tr_runs, expected_check_ids=[101])
        self.assertEqual(gh_tr.patches, [])

        gh_nr = _FakeGh(body)
        def null_rule(args, *, input_bytes=None, timeout=60):
            if "rules/branches/" in args[-1]:
                return json.dumps([[{"type": "required_status_checks", "parameters": None}]]).encode("utf-8")
            return gh_nr(args, input_bytes=input_bytes, timeout=timeout)
        with self.assertRaisesRegex(RuntimeError, "parameters.required_status_checks"):
            _run(null_rule, expected_check_ids=[101])
        self.assertEqual(gh_nr.patches, [])

        gh_404 = _FakeGh(body, classic_contexts=["tests"])
        def st_404(args, *, input_bytes=None, timeout=60):
            if "/status" in args[-1]:
                raise subprocess.CalledProcessError(1, ["gh"], stderr=b"HTTP 404 Not Found")
            return gh_404(args, input_bytes=input_bytes, timeout=timeout)
        with self.assertRaisesRegex(RuntimeError, "complete commit statuses"):
            _run(st_404, expected_check_ids=[101])
        self.assertEqual(gh_404.patches, [])

    def test_publish_rejects_mismatched_closing_gist_bindings(self):
        receipt = _valid_receipt()
        rec_sha = hashlib.sha256(receipt.encode("utf-8")).hexdigest()
        for gist_line in (
            f"https://gist.github.com/example/abc {'1'*40} {OTHER_HEAD} {rec_sha} {FULL_SHA256_B} reviewer-seat",
            f"https://gist.github.com/example/abc {'1'*40} {HEAD} {FULL_SHA256} {FULL_SHA256_B} reviewer-seat",
            f"https://gist.github.com/example/abc {'1'*40} {HEAD} {rec_sha} {FULL_SHA256_B} other-seat",
        ):
            body = (
                _base_body(stamp=receipt)
                + "<!-- pr-closing-review-gist:begin -->\n"
                + gist_line
                + "\n<!-- pr-closing-review-gist:end -->\n"
            )
            claim = stage5_stamp.compute_claim_sha256(body)[0]
            gh = _FakeGh(body)
            with self.assertRaises(ValueError, msg=gist_line):
                stage5_stamp.publish_stamp(
                    repo="org/repo",
                    pr_number=42,
                    head=HEAD,
                    base=BASE,
                    claim_sha=claim,
                    receipt_text=receipt,
                    mode="final-ready",
                    exclusive_owner=True,
                    expected_receipt_sha256=rec_sha,
                    expected_reviewer="reviewer-seat",
                    expected_check_ids=[101],
                    expected_required_checks=[("tests", None)],
                    gh_runner=gh,
                )
            self.assertEqual(gh.patches, [])


if __name__ == "__main__":
    unittest.main()
