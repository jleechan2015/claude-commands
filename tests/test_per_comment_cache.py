"""Offline unit tests for .claude/commands/_copilot_modules/per_comment_cache.py."""

import importlib.util
import json
from pathlib import Path
import tempfile
import unittest


REPO_ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = (
    REPO_ROOT / ".claude" / "commands" / "_copilot_modules" / "per_comment_cache.py"
)


def _load_module():
    spec = importlib.util.spec_from_file_location("per_comment_cache", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


per_comment_cache = _load_module()
PerCommentCache = per_comment_cache.PerCommentCache


class TestPerCommentCache(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.cache_dir = Path(self._tmpdir.name) / "repo" / "branch"
        self.cache = PerCommentCache(self.cache_dir)

    def tearDown(self):
        self._tmpdir.cleanup()

    def test_init_creates_comments_directory(self):
        self.assertTrue(self.cache.comments_dir.is_dir())
        self.assertEqual(self.cache.index_file, self.cache_dir / "comments_index.json")

    def test_save_and_load_single_comment(self):
        comment = {"id": "101", "body": "Fix typo", "type": "review"}
        self.cache.save_comment(comment)
        loaded = self.cache.load_comment("101")
        self.assertEqual(loaded, comment)

    def test_save_comment_empty_id_raises(self):
        with self.assertRaises(ValueError):
            self.cache.save_comment({"id": "", "body": "missing id"})

    def test_save_comment_none_id_writes_none_json_quirk(self):
        # Documents current behavior: str(None) == "None", which is truthy.
        self.cache.save_comment({"body": "no id field"})
        loaded = self.cache.load_comment("None")
        self.assertEqual(loaded, {"body": "no id field"})

    def test_save_comments_and_index_counts(self):
        comments = [
            {"id": "1", "type": "inline", "body": "a"},
            {"id": 2, "type": "inline", "body": "b"},
            {"id": "3", "body": "c"},
        ]
        ci_status = {"conclusion": "success"}
        self.cache.save_comments(comments, "42", "2026-12-28T00:00:00Z", ci_status)

        index = self.cache.load_index()
        self.assertEqual(index["pr"], "42")
        self.assertEqual(index["fetched_at"], "2026-12-28T00:00:00Z")
        self.assertEqual(index["comment_ids"], ["1", "2", "3"])
        self.assertEqual(index["total"], 3)
        self.assertEqual(index["ci_status"], ci_status)
        self.assertEqual(index["by_type"], {"inline": 2, "unknown": 1})
        self.assertEqual(self.cache.get_comment_count(), 3)
        self.assertTrue(self.cache.has_comments())

    def test_empty_cache_accessors(self):
        self.assertIsNone(self.cache.load_comment("does-not-exist"))
        self.assertIsNone(self.cache.load_index())
        self.assertEqual(self.cache.load_all_comments(), [])
        self.assertEqual(self.cache.get_comment_count(), 0)
        self.assertFalse(self.cache.has_comments())
        self.assertFalse(self.cache.is_handled("does-not-exist"))
        self.assertEqual(self.cache.get_unhandled_comments(), [])

    def test_load_comment_corrupted_json_returns_none(self):
        bad_file = self.cache.comments_dir / "bad.json"
        bad_file.write_text("{not valid json", encoding="utf-8")
        self.assertIsNone(self.cache.load_comment("bad"))

    def test_load_index_and_all_comments_corrupted_json_return_empty(self):
        self.cache.index_file.write_text("{broken", encoding="utf-8")
        self.assertIsNone(self.cache.load_index())
        self.assertEqual(self.cache.load_all_comments(), [])
        self.assertEqual(self.cache.get_comment_count(), 0)
        self.assertFalse(self.cache.has_comments())

    def test_load_all_comments_skips_missing_or_corrupted_entries(self):
        self.cache.save_comments(
            [
                {"id": "1", "body": "ok"},
                {"id": "2", "body": "to-corrupt"},
                {"id": "3", "body": "to-delete"},
            ],
            "99",
            "2026-12-28T00:00:00Z",
            {},
        )
        (self.cache.comments_dir / "2.json").write_text("oops", encoding="utf-8")
        (self.cache.comments_dir / "3.json").unlink()

        loaded = self.cache.load_all_comments()
        self.assertEqual(loaded, [{"id": "1", "body": "ok"}])

    def test_add_or_update_comment_empty_id_raises(self):
        with self.assertRaises(ValueError):
            self.cache.add_or_update_comment({"id": "", "body": "nope"})

    def test_add_or_update_comment_without_index_only_writes_comment(self):
        comment = {"id": "77", "body": "solo", "type": "issue"}
        self.cache.add_or_update_comment(comment)
        self.assertEqual(self.cache.load_comment("77"), comment)
        self.assertFalse(self.cache.index_file.exists())

    def test_add_or_update_comment_updates_existing_index(self):
        self.cache.save_comments(
            [{"id": "1", "type": "review", "body": "v1"}],
            "10",
            "2026-12-28T00:00:00Z",
            {},
        )
        self.cache.add_or_update_comment({"id": "2", "type": "inline", "body": "new"})
        self.cache.add_or_update_comment({"id": "1", "type": "review", "body": "v2"})

        index = self.cache.load_index()
        self.assertEqual(index["comment_ids"], ["1", "2"])
        self.assertEqual(index["total"], 2)
        self.assertEqual(self.cache.load_comment("1")["body"], "v2")
        self.assertEqual(index["by_type"]["inline"], 1)
        # Current implementation increments by_type on every call, including updates.
        self.assertEqual(index["by_type"]["review"], 2)

    def test_add_or_update_comment_recovers_corrupted_index(self):
        self.cache.index_file.write_text("not-json", encoding="utf-8")
        self.cache.add_or_update_comment(
            {
                "id": "55",
                "pr": "123",
                "created_at": "2026-12-28T01:02:03Z",
                "type": "review",
            }
        )
        index = self.cache.load_index()
        self.assertEqual(index["pr"], "123")
        self.assertEqual(index["fetched_at"], "2026-12-28T01:02:03Z")
        self.assertEqual(index["comment_ids"], ["55"])
        self.assertEqual(index["total"], 1)
        self.assertEqual(index["by_type"], {"review": 1})

    def test_mark_handled_missing_comment_is_noop(self):
        self.cache.mark_handled("missing", "reply-1")
        self.assertFalse((self.cache.comments_dir / "missing.json").exists())
        self.assertFalse(self.cache.is_handled("missing"))

    def test_mark_handled_and_is_handled(self):
        self.cache.save_comment({"id": "10", "body": "please fix"})
        self.assertFalse(self.cache.is_handled("10"))

        self.cache.mark_handled("10", "reply-99", status="acknowledged")
        self.assertTrue(self.cache.is_handled("10"))

        loaded = self.cache.load_comment("10")
        self.assertEqual(loaded["handled"]["status"], "acknowledged")
        self.assertEqual(loaded["handled"]["reply_id"], "reply-99")
        self.assertIn("T", loaded["handled"]["handled_at"])

    def test_is_handled_guards_corrupted_handled_field(self):
        self.cache.save_comment({"id": "20", "handled": "replied"})
        self.assertFalse(self.cache.is_handled("20"))

        self.cache.save_comment({"id": "21", "handled": {"reply_id": "r1"}})
        self.assertFalse(self.cache.is_handled("21"))

        self.cache.save_comment({"id": "22", "handled": {"status": None}})
        self.assertFalse(self.cache.is_handled("22"))

    def test_get_unhandled_comments_filters_and_guards(self):
        self.cache.save_comments(
            [
                {"id": "1", "requires_response": True, "body": "needs reply"},
                {"id": "2", "requires_response": False, "body": "info only"},
                {"id": "3", "body": "default false"},
                {
                    "id": "4",
                    "requires_response": True,
                    "handled": {"status": "replied"},
                    "body": "done",
                },
                {
                    "id": "5",
                    "requires_response": True,
                    "handled": "corrupted-non-dict",
                    "body": "still unhandled",
                },
                {
                    "id": "6",
                    "requires_response": True,
                    "handled": {"status": None},
                    "body": "null status",
                },
            ],
            "7",
            "2026-12-28T00:00:00Z",
            {},
        )
        unhandled_ids = [c["id"] for c in self.cache.get_unhandled_comments()]
        self.assertEqual(unhandled_ids, ["1", "5", "6"])

        self.cache.mark_handled("1", "r100")
        unhandled_ids = [c["id"] for c in self.cache.get_unhandled_comments()]
        self.assertEqual(unhandled_ids, ["5", "6"])


if __name__ == "__main__":
    unittest.main()
