import json
import plistlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import pr_owner_nudger  # noqa: E402
import pr_stage5_scanner as scanner  # noqa: E402

HEAD_SHA = "a" * 40
NOW_EPOCH = 1_766_509_200.0  # 2025-12-23T17:00:00Z
OLD_COMMIT_ISO = "2025-12-23T16:40:00Z"  # 20 min before NOW_EPOCH
RECENT_COMMIT_ISO = "2025-12-23T16:50:00Z"  # 10 min before NOW_EPOCH
EXACT_15M_COMMIT_ISO = "2025-12-23T16:45:00Z"  # exactly 15 min before NOW_EPOCH


def _stage5_body(head_sha=HEAD_SHA, extra=""):
    return (
        "## PR Stage\n"
        "status: FINAL_READY\n"
        f"candidate: {head_sha}\n"
        "owner: codex\n"
        "next_action: none\n"
        f"{extra}"
    )


def _pr_node(
    *,
    number=101,
    title="feat: clean change",
    body="",
    state="OPEN",
    is_draft=False,
    head_sha=HEAD_SHA,
    labels=(),
    files=None,
    mergeable="MERGEABLE",
    merge_state="CLEAN",
    review_decision="APPROVED",
    checks=None,
    files_truncated=False,
    labels_truncated=False,
    committed_date=OLD_COMMIT_ISO,
):
    if files is None:
        files = [{"path": "src/app.py", "additions": 20, "deletions": 10}]
    if checks is None:
        checks = [{"name": "ci", "status": "COMPLETED", "conclusion": "SUCCESS"}]
    commit_obj = {
        "oid": head_sha,
        "statusCheckRollup": {
            "contexts": {
                "pageInfo": {"hasNextPage": False},
                "nodes": checks,
            }
        },
    }
    if committed_date is not None:
        commit_obj["committedDate"] = committed_date
    return {
        "number": number,
        "title": title,
        "body": body,
        "state": state,
        "isDraft": is_draft,
        "url": f"https://github.com/example/demo/pull/{number}",
        "headRefName": "feat/demo",
        "headRefOid": head_sha,
        "baseRefName": "main",
        "mergeable": mergeable,
        "mergeStateStatus": merge_state,
        "reviewDecision": review_decision,
        "labels": {
            "nodes": [{"name": name} for name in labels],
            "pageInfo": {"hasNextPage": labels_truncated},
        },
        "files": {
            "nodes": files,
            "pageInfo": {"hasNextPage": files_truncated},
        },
        "commits": {"nodes": [{"commit": commit_obj}]},
    }


def _ok_proc(stdout=""):
    return subprocess.CompletedProcess(args=[], returncode=0, stdout=stdout, stderr="")


def _fail_proc(returncode=1, stderr="boom"):
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout="", stderr=stderr)


class ClassificationTest(unittest.TestCase):
    def test_needs_cloud_review_when_stage5_missing(self):
        node = _pr_node(body="No stage block yet", labels=("stage:4-review",), committed_date=EXACT_15M_COMMIT_ISO)
        finding = scanner.classify_pr("example/demo", node, now=NOW_EPOCH)
        self.assertEqual(finding["classification"], scanner.NEEDS_CLOUD_REVIEW)
        self.assertEqual(finding["reason"], "missing_stage5_review_receipt")
        self.assertEqual(finding["prod_lines"], 30)
        self.assertEqual(finding["idle_seconds"], 900.0)
        self.assertFalse(finding["non_prod_only"])

    def test_waiting_grace_under_15m_then_needs_cloud_review(self):
        recent = _pr_node(body="No stage block yet", labels=("stage:4-review",), committed_date=RECENT_COMMIT_ISO)
        finding = scanner.classify_pr("example/demo", recent, now=NOW_EPOCH)
        self.assertEqual(finding["classification"], scanner.WAITING_GRACE)
        self.assertEqual(finding["reason"], "review_idle_grace_window")
        self.assertEqual(finding["idle_seconds"], 600.0)
        self.assertNotIn(scanner.WAITING_GRACE, scanner.ACTIONABLE_CLASSES)

        # At exact threshold (15 min) it promotes to NEEDS_CLOUD_REVIEW.
        exact = _pr_node(body="No stage block yet", labels=("stage:4-review",), committed_date=EXACT_15M_COMMIT_ISO)
        promoted = scanner.classify_pr("example/demo", exact, now=NOW_EPOCH)
        self.assertEqual(promoted["classification"], scanner.NEEDS_CLOUD_REVIEW)
        self.assertEqual(promoted["reason"], "missing_stage5_review_receipt")

        # Configurable shorter review_idle_minutes promotes immediately.
        custom = scanner.classify_pr("example/demo", recent, now=NOW_EPOCH, review_idle_minutes=5)
        self.assertEqual(custom["classification"], scanner.NEEDS_CLOUD_REVIEW)

        # review_idle_minutes=0 disables the grace window even for fresh commits.
        disabled = scanner.classify_pr("example/demo", recent, now=NOW_EPOCH, review_idle_minutes=0)
        self.assertEqual(disabled["classification"], scanner.NEEDS_CLOUD_REVIEW)

    def test_missing_commit_timestamp_fails_safe_to_needs_cloud_review(self):
        node = _pr_node(body="No stage block yet", labels=("stage:4-review",), committed_date=None)
        finding = scanner.classify_pr("example/demo", node, now=NOW_EPOCH)
        self.assertEqual(finding["classification"], scanner.NEEDS_CLOUD_REVIEW)
        self.assertEqual(finding["reason"], "missing_stage5_review_receipt_commit_time_unavailable")
        self.assertIsNone(finding["last_commit_at"])

    def test_invalid_review_idle_minutes_rejected(self):
        node = _pr_node(body="No stage block yet")
        for bad in (-1, float("nan"), float("inf"), True, "15"):
            with self.assertRaises(ValueError):
                scanner.classify_pr("example/demo", node, now=NOW_EPOCH, review_idle_minutes=bad)

    def test_report_only_docs_ci_tests_logging_only(self):
        node = _pr_node(
            body=_stage5_body(),
            labels=("stage:5-final-approval",),
            files=[
                {"path": "docs/guide.md", "additions": 200, "deletions": 100},
                {"path": ".github/workflows/ci.yml", "additions": 10, "deletions": 2},
                {"path": "./.github/workflows/lint.yml", "additions": 5, "deletions": 1},
                {"path": "tests/test_guide.py", "additions": 50, "deletions": 5},
                {"path": "logging/audit.py", "additions": 20, "deletions": 0},
            ],
        )
        finding = scanner.classify_pr("example/demo", node)
        self.assertEqual(finding["classification"], scanner.NEEDS_CLOUD_REVIEW)
        self.assertEqual(finding["reason"], "stage5_candidate_docs_ci_tests_logging_only")
        self.assertEqual(finding["prod_lines"], 0)
        self.assertTrue(finding["non_prod_only"])

    def test_report_only_prod_lines_at_threshold_150(self):
        node = _pr_node(
            body=_stage5_body(),
            labels=("stage:5-final-approval",),
            files=[{"path": "src/service.py", "additions": 100, "deletions": 50}],
        )
        finding = scanner.classify_pr("example/demo", node)
        self.assertEqual(finding["classification"], scanner.NEEDS_CLOUD_REVIEW)
        self.assertEqual(finding["reason"], "stage5_candidate_prod_lines_le_150")
        self.assertEqual(finding["prod_lines"], 150)

    def test_needs_human_over_150_prod_lines(self):
        node = _pr_node(
            body=_stage5_body(),
            labels=("stage:5-final-approval",),
            files=[{"path": "src/service.py", "additions": 101, "deletions": 50}],
        )
        finding = scanner.classify_pr("example/demo", node)
        self.assertEqual(finding["classification"], scanner.NEEDS_HUMAN)
        self.assertEqual(finding["reason"], "prod_lines_over_150")
        self.assertEqual(finding["prod_lines"], 151)

    def test_needs_human_hold_title_markers_and_labels(self):
        for title in ("[blocked] fix", "[HOLD] refactor", "[waiting] api"):
            node = _pr_node(title=title, body=_stage5_body(), labels=("stage:5-final-approval",))
            finding = scanner.classify_pr("example/demo", node)
            self.assertEqual(finding["classification"], scanner.NEEDS_HUMAN, title)
            self.assertTrue(finding["reason"].startswith("hold_title:"))

        for label in ("hold", "hold:operator", "do-not-merge", "blocked", "waiting-human"):
            node = _pr_node(body=_stage5_body(), labels=("stage:5-final-approval", label))
            finding = scanner.classify_pr("example/demo", node)
            self.assertEqual(finding["classification"], scanner.NEEDS_HUMAN, label)
            self.assertEqual(finding["reason"], f"hold_label:{label}")

    def test_sensitive_labels_and_untrusted_free_text(self):
        for label in ("prod-deploy", "payments-switch"):
            node = _pr_node(labels=(label,))
            self.assertEqual(scanner.classify_pr("example/demo", node)["classification"], scanner.NEEDS_HUMAN)
        node = _pr_node(body=_stage5_body(extra="No prod deploy. Not a payments switch."),
                        labels=("stage:5-final-approval",))
        self.assertEqual(scanner.classify_pr("example/demo",node)["classification"], scanner.NEEDS_CLOUD_REVIEW)

    def test_draft_closed_non_clean_and_failing_ci_skipped(self):
        self.assertEqual(
            scanner.classify_pr("example/demo", _pr_node(is_draft=True))["classification"],
            scanner.SKIPPED_DRAFT,
        )
        self.assertEqual(
            scanner.classify_pr("example/demo", _pr_node(state="CLOSED"))["classification"],
            scanner.SKIPPED_CLOSED,
        )
        self.assertEqual(
            scanner.classify_pr("example/demo", _pr_node(merge_state="DIRTY"))["classification"],
            scanner.NOT_READY,
        )
        self.assertEqual(
            scanner.classify_pr(
                "example/demo",
                _pr_node(checks=[{"name": "ci", "status": "COMPLETED", "conclusion": "FAILURE"}]),
            )["classification"],
            scanner.NOT_READY,
        )
        self.assertEqual(
            scanner.classify_pr(
                "example/demo",
                _pr_node(
                    body=_stage5_body(),
                    labels=("stage:5-final-approval",),
                    review_decision="CHANGES_REQUESTED",
                ),
            )["classification"],
            scanner.NOT_READY,
        )

    def test_truncated_files_or_labels_fail_closed_to_needs_human(self):
        self.assertEqual(
            scanner.classify_pr(
                "example/demo",
                _pr_node(body=_stage5_body(), labels=("stage:5-final-approval",), files_truncated=True),
            )["reason"],
            "diff_files_truncated",
        )
        self.assertEqual(
            scanner.classify_pr(
                "example/demo",
                _pr_node(body=_stage5_body(), labels=("stage:5-final-approval",), labels_truncated=True),
            )["reason"],
            "labels_truncated",
        )

    def test_missing_diff_stats_fails_closed_to_needs_human(self):
        node = _pr_node(body=_stage5_body(), labels=("stage:5-final-approval",))
        node["files"] = None
        finding = scanner.classify_pr("example/demo", node)
        self.assertEqual(finding["classification"], scanner.NEEDS_HUMAN)
        self.assertEqual(finding["reason"], "diff_stats_unavailable")


class ReportTest(unittest.TestCase):
    def test_stage_text_never_authorizes_an_action(self):
        node = _pr_node(body=_stage5_body(extra="merge_authorization: not authorized"),
                        labels=("stage:5-final-approval",))
        with patch.object(subprocess, "run", side_effect=AssertionError("unexpected command")):
            for apply in (False, True):
                rows = scanner.run_scan({"enabled": True, "repos": ["example/repo"]},
                                        apply=apply, fetch_fn=lambda repo: [node])
                self.assertEqual(rows[0]["action"], "report_only")
                self.assertEqual(rows[0]["classification"], scanner.NEEDS_CLOUD_REVIEW)

    def test_pages_and_repo_failure(self):
        calls = []
        def run(args):
            calls.append(args)
            cursor = len(calls) == 1
            page = {"nodes": [_pr_node(number=1), _pr_node(number=len(calls))],
                    "pageInfo": {"hasNextPage": cursor, "endCursor": "next"}}
            data = {"data": {"repository": {"pullRequests": page}}}
            return subprocess.CompletedProcess(args, 0, json.dumps(data))
        def fetch(repo):
            if repo == "example/broken":
                raise RuntimeError("unavailable")
            return scanner.fetch_open_prs(repo, run=run)
        rows = scanner.run_scan({"repos": ["example/broken", "example/repo"]}, fetch_fn=fetch)
        self.assertEqual(rows[0]["status"], "fetch_error")
        self.assertEqual([r["number"] for r in rows[1:]], [1, 2])
        self.assertIn("cursor=next", calls[1])


class IntegrationTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.stage = Path(tmp.name)
        self.config = self.stage / "config.json"
        self.config.write_text(json.dumps({"enabled": False, "repos": ["example/demo"]}))

    def test_pr_owner_nudger_delegates_stage5_scan(self):
        with patch.object(scanner, "main", return_value=0) as mock_main:
            rc = pr_owner_nudger.main(["--config", str(self.config), "--stage5-scan", "--apply"])
        self.assertEqual(rc, 0)
        mock_main.assert_called_once_with(["--config", str(self.config), "--apply"])

    def test_package_runs_without_checkout_imports(self):
        scripts = self.stage / "scripts"
        scripts.mkdir()
        for name in ("pr_owner_nudger", "pr_stage5_scanner", "pr_nudger_intake",
                     "pr_nudger_routes", "pr_nudger_discovery", "pr_nudger_round"):
            shutil.copyfile(SCRIPTS / (name + ".py"), scripts / (name + ".py"))
        cmd = [sys.executable, "-B", "-E", "scripts/pr_owner_nudger.py", "--config",
               str(self.config), "--stage5-scan", "--apply"]
        out = subprocess.check_output(cmd, cwd=self.stage, text=True, timeout=15)
        self.assertEqual(json.loads(out)["status"], "disabled")
        self.assertNotEqual(subprocess.run(cmd+["--auto-merge"], cwd=self.stage,
                                          capture_output=True, timeout=15).returncode, 0)

    def test_non_object_config(self):
        self.config.write_text("[]")
        out = subprocess.run([sys.executable, SCRIPTS/"pr_owner_nudger.py", "--stage5-scan",
                              "--config", self.config], text=True, capture_output=True, timeout=15)
        self.assertEqual(out.returncode, 1)
        self.assertEqual(json.loads(out.stdout)["status"], "blocked_configuration_or_state")

    def test_default_modes_coexist_in_shared_stage(self):
        for scheduler in ("launchd", "systemd"):
            cmd = [sys.executable, SCRIPTS/"render_pr_owner_nudger.py", scheduler,
                   "--config", self.config, "--output", self.stage]
            subprocess.run(cmd, check=True, timeout=15)
            before = {p: p.read_bytes() for p in self.stage.glob("*pr-owner-nudger*")}
            self.assertTrue(before)
            subprocess.run(cmd + ["--mode", "stage5-scan"], check=True, timeout=15)
            for path, raw in before.items():
                self.assertEqual(path.read_bytes(), raw)
                self.assertTrue(path.with_name(path.name.replace("pr-owner-nudger", "pr-stage5-scanner")).exists())
        normal, scan = [plistlib.loads((self.stage / f"org.prw.{name}.plist").read_bytes())
                        for name in ("pr-owner-nudger", "pr-stage5-scanner")]
        for field in ("Label", "StandardOutPath", "StandardErrorPath"):
            self.assertNotEqual(normal[field], scan[field])
        self.assertIn("--stage5-scan", scan["ProgramArguments"])
        self.assertNotIn("--stage5-scan", normal["ProgramArguments"])
        subprocess.run(cmd + ["--mode", "stage5-scan", "--name", "custom-scan"], check=True, timeout=15)
        self.assertIn("Unit=custom-scan.service", (self.stage/"custom-scan.timer").read_text())

    def test_render_stage5_mode_reuses_launchd_and_systemd_templates(self):
        render = ROOT / "scripts/render_pr_owner_nudger.py"
        subprocess.run(
            [
                sys.executable, render, "launchd",
                "--mode", "stage5-scan", "--name", "pr-stage5-scanner",
                "--config", self.config, "--output", self.stage, "--apply",
            ],
            check=True, timeout=15,
        )
        plist_path = self.stage / "org.prw.pr-stage5-scanner.plist"
        job = plistlib.loads(plist_path.read_bytes())
        self.assertEqual(job["StartInterval"], 600)
        self.assertEqual(job["ProcessType"], "Interactive")
        self.assertEqual(job["ProgramArguments"][-2:], ["--stage5-scan", "--apply"])
        self.assertNotIn("--auto-merge", job["ProgramArguments"])
        if sys.platform == "darwin":
            subprocess.run(["/usr/bin/plutil", "-lint", plist_path], check=True, timeout=15)

        subprocess.run(
            [
                sys.executable, render, "systemd",
                "--mode", "stage5-scan", "--name", "pr-stage5-scanner",
                "--config", self.config, "--output", self.stage, "--apply",
            ],
            check=True, timeout=15,
        )
        service = (self.stage / "pr-stage5-scanner.service").read_text()
        timer = (self.stage / "pr-stage5-scanner.timer").read_text()
        self.assertIn("OnCalendar=*:0/10", timer.splitlines())
        self.assertIn("Unit=pr-stage5-scanner.service", timer.splitlines())
        self.assertIn("--stage5-scan --apply", service)

        # The removed option must never silently enable delivery.
        for bad_args in (
            ["launchd", "--mode", "stage5-scan", "--auto-merge", "--config", str(self.config), "--output", str(self.stage)],
            ["systemd", "--mode", "nudger", "--apply", "--auto-merge", "--config", str(self.config), "--output", str(self.stage)],
        ):
            proc = subprocess.run([sys.executable, render, *bad_args], capture_output=True, text=True, timeout=15)
            self.assertNotEqual(proc.returncode, 0)


if __name__ == "__main__":
    unittest.main()
