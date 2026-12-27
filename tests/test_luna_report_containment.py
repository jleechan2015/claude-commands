import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "luna_audit_prs", ROOT / ".claude/skills/luna/scripts/audit_prs.py"
)
audit_prs = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = audit_prs
SPEC.loader.exec_module(audit_prs)

REPO = "acme/widgets"
SLUG = "acme__widgets"  # Scratch folder keeps the owner: acme/widgets -> acme__widgets


class LunaReportContainmentTests(unittest.TestCase):
    def fixture(self):
        temp = tempfile.TemporaryDirectory(dir="/var/tmp")
        root = Path(temp.name).resolve()
        scratch = root / "scratch"
        scratch.mkdir()
        return temp, root, scratch

    def item(self):
        return {
            "number": 7,
            "title": "fixture",
            "branch": "fixture",
            "age_hours": 9.0,
            "url": "https://example.invalid/7",
            "category": "CLEAN_GREEN",
        }

    def test_directory_escape_rejected_before_creation(self):
        temp, root, scratch = self.fixture()
        with temp:
            outside = root / "outside"
            outside.mkdir()
            (scratch / SLUG).symlink_to(outside, target_is_directory=True)
            with mock.patch.object(audit_prs, "_scratch_root", return_value=str(scratch)):
                with self.assertRaisesRegex(RuntimeError, "outside Scratch"):
                    audit_prs.get_luna_review_dir(REPO)
            self.assertFalse((outside / "luna-reviews").exists())

    def test_dispatch_rejects_directory_escape_before_provider_dispatch(self):
        temp, root, scratch = self.fixture()
        with temp:
            outside = root / "outside"
            outside.mkdir()
            (scratch / SLUG).symlink_to(outside, target_is_directory=True)
            with mock.patch.object(audit_prs, "_scratch_root", return_value=str(scratch)), \
                    mock.patch.object(audit_prs, "run_cmd") as run_cmd:
                with self.assertRaises(RuntimeError):
                    audit_prs.dispatch_review(7, repo=REPO)
            run_cmd.assert_not_called()

    def test_review_rejects_leaf_symlink_before_provider_dispatch(self):
        temp, root, scratch = self.fixture()
        with temp:
            report_dir = scratch / SLUG / "luna-reviews"
            report_dir.mkdir(parents=True)
            outside = root / "outside"
            outside.mkdir()
            target = outside / "escaped.md"
            target.write_text("sentinel")
            (report_dir / "PR_7_review.md").symlink_to(target)
            with mock.patch.object(audit_prs, "_scratch_root", return_value=str(scratch)), \
                    mock.patch.object(audit_prs, "run_cmd") as run_cmd, \
                    mock.patch.object(audit_prs.subprocess, "Popen") as popen:
                with self.assertRaises(RuntimeError):
                    audit_prs.review_single_pr(self.item(), repo=REPO, report_dir=str(report_dir))
            run_cmd.assert_not_called()
            popen.assert_not_called()
            self.assertEqual(target.read_text(), "sentinel")

    def test_parallel_master_report_rejects_escape_before_provider_dispatch(self):
        temp, root, scratch = self.fixture()
        with temp:
            outside = root / "outside"
            outside.mkdir()
            with mock.patch.object(audit_prs, "get_stale_prs", return_value=[self.item()]), \
                    mock.patch.object(audit_prs, "inspect_pr_status", side_effect=lambda item, repo=None: item), \
                    mock.patch.object(audit_prs, "get_luna_review_dir", return_value=str(outside)), \
                    mock.patch.object(audit_prs, "review_single_pr") as review:
                with mock.patch.object(sys, "argv", ["audit_prs.py", "--parallel", "--repo", REPO]):
                    with self.assertRaises(RuntimeError):
                        audit_prs.main()
            review.assert_not_called()

    def test_inward_alias_is_canonicalized_inside_scratch(self):
        temp, root, scratch = self.fixture()
        with temp:
            real_dir = scratch / SLUG / "luna-reviews"
            real_dir.mkdir(parents=True)
            alias = scratch / "alias"
            alias.symlink_to(scratch / SLUG, target_is_directory=True)
            with mock.patch.object(audit_prs, "_scratch_root", return_value=str(scratch)):
                report = audit_prs._safe_report_path(str(alias / "luna-reviews"), "PR_7_review.md")
                audit_prs._write_report_file(str(alias / "luna-reviews"), "PR_7_review.md", "inside\n")
            self.assertEqual(report.parent, real_dir.resolve())
            self.assertEqual((real_dir / "PR_7_review.md").read_text(), "inside\n")

    def test_same_basename_repos_keep_distinct_report_directories(self):
        temp, root, scratch = self.fixture()
        with temp:
            with mock.patch.object(audit_prs, "_scratch_root", return_value=str(scratch)):
                first = Path(audit_prs.get_luna_review_dir("acme/widgets"))
                second = Path(audit_prs.get_luna_review_dir("other/widgets"))
                self.assertNotEqual(first, second)
                audit_prs._write_report_file(str(first), "PR_7_review.md", "acme\n")
                audit_prs._write_report_file(str(second), "PR_7_review.md", "other\n")
            self.assertEqual((first / "PR_7_review.md").read_text(), "acme\n")
            self.assertEqual((second / "PR_7_review.md").read_text(), "other\n")
            self.assertEqual(first.parent.parent, scratch)
            self.assertEqual(second.parent.parent, scratch)

    def test_write_report_rejects_ancestor_symlink_swap_after_resolve(self):
        temp, root, scratch = self.fixture()
        with temp:
            report_dir = scratch / SLUG / "luna-reviews"
            report_dir.mkdir(parents=True)
            outside = root / "outside"
            (outside / "luna-reviews").mkdir(parents=True)
            real_resolve = audit_prs._resolve_scratch_target

            def swap_ancestor_after_resolve(rdir, fname):
                target = real_resolve(rdir, fname)
                ancestor = scratch / SLUG
                ancestor.rename(root / "moved_slug")
                ancestor.symlink_to(outside, target_is_directory=True)
                return target

            with mock.patch.object(audit_prs, "_scratch_root", return_value=str(scratch)),                     mock.patch.object(
                        audit_prs,
                        "_resolve_scratch_target",
                        side_effect=swap_ancestor_after_resolve,
                    ):
                with self.assertRaisesRegex(RuntimeError, "outside Scratch"):
                    audit_prs._write_report_file(str(report_dir), "PR_7_review.md", "escape\n")
            self.assertFalse((outside / "luna-reviews" / "PR_7_review.md").exists())

    def test_get_luna_review_dir_rejects_ancestor_symlink_swap_during_walk(self):
        temp, root, scratch = self.fixture()
        with temp:
            outside = root / "outside"
            outside.mkdir()
            real_mkdir = os.mkdir

            def race_symlink_on_mkdir(name, mode=0o777, *, dir_fd=None):
                if name == SLUG and dir_fd is not None:
                    (scratch / SLUG).symlink_to(outside, target_is_directory=True)
                    raise FileExistsError(name)
                return real_mkdir(name, mode, dir_fd=dir_fd)

            with mock.patch.object(audit_prs, "_scratch_root", return_value=str(scratch)),                     mock.patch.object(audit_prs.os, "mkdir", side_effect=race_symlink_on_mkdir):
                with self.assertRaisesRegex(RuntimeError, "outside Scratch"):
                    audit_prs.get_luna_review_dir(REPO)
            self.assertFalse((outside / "luna-reviews").exists())

    def test_write_report_rejects_leaf_parent_symlink_swap_after_resolve(self):
        temp, root, scratch = self.fixture()
        with temp:
            report_dir = scratch / SLUG / "luna-reviews"
            report_dir.mkdir(parents=True)
            outside = root / "outside"
            outside.mkdir()
            real_resolve = audit_prs._resolve_scratch_target

            def swap_parent_after_resolve(rdir, fname):
                target = real_resolve(rdir, fname)
                report_dir.rename(root / "moved_luna_reviews")
                report_dir.symlink_to(outside, target_is_directory=True)
                return target

            with mock.patch.object(audit_prs, "_scratch_root", return_value=str(scratch)),                     mock.patch.object(
                        audit_prs,
                        "_resolve_scratch_target",
                        side_effect=swap_parent_after_resolve,
                    ):
                with self.assertRaisesRegex(RuntimeError, "outside Scratch"):
                    audit_prs._write_report_file(str(report_dir), "PR_7_review.md", "escape\n")
            self.assertFalse((outside / "PR_7_review.md").exists())
