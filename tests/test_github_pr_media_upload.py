"""Offline unit tests for .claude/scripts/github_pr_media_upload.py."""

from __future__ import annotations

import importlib.util
import io
import json
import os
import pathlib
import sys
import tempfile
import types
import unittest
import zipfile
from contextlib import redirect_stdout
from unittest import mock


SCRIPT_PATH = (
    pathlib.Path(__file__).resolve().parents[1]
    / ".claude"
    / "scripts"
    / "github_pr_media_upload.py"
)


def _load_module():
    fake_browser_cookie3 = types.ModuleType("browser_cookie3")
    for name in ("chrome", "edge", "brave", "firefox"):
        setattr(fake_browser_cookie3, name, mock.MagicMock())

    fake_requests = types.ModuleType("requests")
    fake_requests.Session = mock.MagicMock()

    with mock.patch.dict(
        sys.modules,
        {
            "browser_cookie3": fake_browser_cookie3,
            "requests": fake_requests,
        },
    ):
        spec = importlib.util.spec_from_file_location(
            "github_pr_media_upload_under_test", SCRIPT_PATH
        )
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


def _cookie(domain: str, name: str, value: str) -> types.SimpleNamespace:
    return types.SimpleNamespace(domain=domain, name=name, value=value)


class TestGitHubPrMediaUpload(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.mod = _load_module()

    def test_content_type_for_overrides_and_fallbacks(self) -> None:
        self.assertEqual(
            self.mod._content_type_for(pathlib.Path("demo.MP4")), "video/mp4"
        )
        self.assertEqual(
            self.mod._content_type_for(pathlib.Path("shot.png")), "image/png"
        )
        self.assertEqual(
            self.mod._content_type_for(pathlib.Path("bundle.zip")), "application/zip"
        )
        self.assertEqual(
            self.mod._content_type_for(pathlib.Path("subs.srt")), "text/plain"
        )
        self.assertEqual(
            self.mod._content_type_for(pathlib.Path("blob.unknownext999")),
            "application/octet-stream",
        )

    def test_cookie_string_from_jar_filters_to_github_domain(self) -> None:
        jar = [
            _cookie(".github.com", "_gh_sess", "abc"),
            _cookie("evil-example.com", "session", "nope"),
            _cookie("api.github.com", "user_session", "xyz"),
        ]
        self.assertEqual(
            self.mod._cookie_string_from_jar(jar),
            "_gh_sess=abc; user_session=xyz",
        )

    def test_extract_cookie_string_uses_specified_browser(self) -> None:
        chrome = mock.MagicMock(
            return_value=[_cookie(".github.com", "_gh_sess", "token123")]
        )
        with mock.patch.object(self.mod.browser_cookie3, "chrome", chrome):
            result = self.mod._extract_cookie_string("chrome")
        self.assertEqual(result, "_gh_sess=token123")
        chrome.assert_called_once_with(domain_name="github.com")

    def test_extract_cookie_string_falls_back_to_next_browser(self) -> None:
        chrome = mock.MagicMock(side_effect=RuntimeError("no profile"))
        edge = mock.MagicMock(return_value=[_cookie(".github.com", "other", "1")])
        brave = mock.MagicMock(
            return_value=[_cookie(".github.com", "user_session", "brave_tok")]
        )
        with (
            mock.patch.object(self.mod.browser_cookie3, "chrome", chrome),
            mock.patch.object(self.mod.browser_cookie3, "edge", edge),
            mock.patch.object(self.mod.browser_cookie3, "brave", brave),
            mock.patch.dict(os.environ, {}, clear=False),
        ):
            result = self.mod._extract_cookie_string(None)
        self.assertEqual(result, "user_session=brave_tok")

    def test_extract_cookie_string_falls_back_to_env_var(self) -> None:
        chrome = mock.MagicMock(side_effect=RuntimeError("boom"))
        with (
            mock.patch.object(self.mod.browser_cookie3, "chrome", chrome),
            mock.patch.dict(os.environ, {"GITHUB_COOKIE": "  _gh_sess=env  "}),
        ):
            result = self.mod._extract_cookie_string("chrome")
        self.assertEqual(result, "_gh_sess=env")

    def test_extract_cookie_string_raises_when_unavailable(self) -> None:
        chrome = mock.MagicMock(side_effect=RuntimeError("boom"))
        env = dict(os.environ)
        env.pop("GITHUB_COOKIE", None)
        with (
            mock.patch.object(self.mod.browser_cookie3, "chrome", chrome),
            mock.patch.dict(os.environ, env, clear=True),
        ):
            with self.assertRaisesRegex(RuntimeError, "GITHUB_COOKIE"):
                self.mod._extract_cookie_string("chrome")

    def test_default_headers_contains_required_keys(self) -> None:
        headers = self.mod._default_headers("_gh_sess=1")
        self.assertEqual(headers["User-Agent"], self.mod.DEFAULT_UA)
        self.assertEqual(headers["origin"], "https://github.com")
        self.assertEqual(headers["referer"], "https://github.com/")
        self.assertEqual(headers["cookie"], "_gh_sess=1")

    def test_create_zip_writes_expected_archive(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src = pathlib.Path(tmp) / "clip.mp4"
            src.write_bytes(b"fake-video-bytes")
            expected_zip = self.mod._zip_path_for(src)
            self.assertEqual(expected_zip, pathlib.Path(tmp) / "clip.mp4.zip")

            created = self.mod._create_zip(src)
            self.assertEqual(created, expected_zip)
            self.assertTrue(created.exists())
            with zipfile.ZipFile(created, "r") as zf:
                self.assertEqual(zf.namelist(), ["clip.mp4"])
                self.assertEqual(zf.read("clip.mp4"), b"fake-video-bytes")

    def test_comment_body_formats_markdown_list(self) -> None:
        body = self.mod._comment_body(
            "42",
            [
                {"original_name": "a.png", "href": "https://github.com/user-attachments/assets/1"},
                {"original_name": "b.mp4", "href": "https://github.com/user-attachments/assets/2"},
            ],
        )
        self.assertEqual(
            body,
            "\n".join(
                [
                    "## Evidence Media Uploads",
                    "",
                    "PR: 42",
                    "",
                    "- `a.png`: https://github.com/user-attachments/assets/1",
                    "- `b.mp4`: https://github.com/user-attachments/assets/2",
                ]
            ),
        )

    def test_parse_args(self) -> None:
        args = self.mod._parse_args(
            [
                "--repo",
                "org/repo",
                "--pr",
                "123",
                "--browser",
                "firefox",
                "--zip-file",
                "a.mp4",
                "--zip-file",
                "b.mp4",
                "--comment",
                "--json-output",
                "shot.png",
            ]
        )
        self.assertEqual(args.repo, "org/repo")
        self.assertEqual(args.pr, "123")
        self.assertEqual(args.browser, "firefox")
        self.assertEqual(args.zip_file, ["a.mp4", "b.mp4"])
        self.assertTrue(args.comment)
        self.assertTrue(args.json_output)
        self.assertEqual(args.files, ["shot.png"])

    def test_run_gh_strips_token_env_vars(self) -> None:
        completed = types.SimpleNamespace(stdout="  12345\n")
        with (
            mock.patch.dict(
                os.environ,
                {"GITHUB_TOKEN": "secret1", "GH_TOKEN": "secret2", "KEEP_ME": "yes"},
                clear=False,
            ),
            mock.patch.object(
                self.mod.subprocess, "run", return_value=completed
            ) as run_mock,
        ):
            out = self.mod._run_gh(["api", "repos/org/repo", "--jq", ".id"])
        self.assertEqual(out, "12345")
        passed_env = run_mock.call_args.kwargs["env"]
        self.assertNotIn("GITHUB_TOKEN", passed_env)
        self.assertNotIn("GH_TOKEN", passed_env)
        self.assertEqual(passed_env["KEEP_ME"], "yes")

    def test_upload_one_missing_file_raises(self) -> None:
        with self.assertRaises(FileNotFoundError):
            self.mod._upload_one(
                pathlib.Path("/tmp/does-not-exist-1498671.png"), "1", "_gh_sess=x"
            )

    def test_upload_one_same_origin_and_finalize(self) -> None:
        policy = {
            "form": {"key": "value"},
            "header": {"X-Custom": "1"},
            "same_origin": True,
            "upload_url": "https://github.com/upload/assets",
            "upload_authenticity_token": "upload-tok",
            "asset_upload_url": "/upload/policies/assets/99",
            "asset_upload_authenticity_token": "finalize-tok",
            "asset": {
                "id": 99,
                "href": "https://github.com/user-attachments/assets/99",
                "content_type": "image/png",
                "size": 5,
            },
        }
        policy_resp = mock.MagicMock()
        policy_resp.json.return_value = policy
        storage_resp = mock.MagicMock()
        finalize_resp = mock.MagicMock()
        session = mock.MagicMock()
        session.post.side_effect = [policy_resp, storage_resp]
        session.put.return_value = finalize_resp

        with tempfile.TemporaryDirectory() as tmp:
            media = pathlib.Path(tmp) / "shot.png"
            media.write_bytes(b"12345")
            with mock.patch.object(self.mod.requests, "Session", return_value=session):
                asset = self.mod._upload_one(media, "777", "_gh_sess=ok")

        self.assertEqual(asset, policy["asset"])
        policy_call = session.post.call_args_list[0]
        self.assertEqual(policy_call.args[0], "https://github.com/upload/policies/assets")
        self.assertEqual(policy_call.kwargs["data"]["content_type"], "image/png")

        storage_call = session.post.call_args_list[1]
        self.assertEqual(storage_call.args[0], "https://github.com/upload/assets")
        self.assertEqual(storage_call.kwargs["headers"]["X-Custom"], "1")
        self.assertEqual(storage_call.kwargs["headers"]["authenticity_token"], "upload-tok")

        put_call = session.put.call_args
        self.assertEqual(put_call.args[0], "https://github.com/upload/policies/assets/99")
        self.assertEqual(put_call.kwargs["data"], {"authenticity_token": "finalize-tok"})

    def test_upload_one_cross_origin_omits_authenticity_token_header(self) -> None:
        policy = {
            "form": {},
            "same_origin": False,
            "upload_url": "https://storage.example.com/upload",
            "asset_upload_url": "/upload/policies/assets/100",
            "asset_upload_authenticity_token": "finalize-tok",
            "asset": {
                "id": 100,
                "href": "https://github.com/user-attachments/assets/100",
                "content_type": "text/plain",
                "size": 3,
            },
        }
        policy_resp = mock.MagicMock()
        policy_resp.json.return_value = policy
        session = mock.MagicMock()
        session.post.side_effect = [policy_resp, mock.MagicMock()]
        session.put.return_value = mock.MagicMock()

        with tempfile.TemporaryDirectory() as tmp:
            media = pathlib.Path(tmp) / "note.txt"
            media.write_bytes(b"abc")
            with mock.patch.object(self.mod.requests, "Session", return_value=session):
                self.mod._upload_one(media, "777", "_gh_sess=ok")

        storage_headers = session.post.call_args_list[1].kwargs["headers"]
        self.assertNotIn("authenticity_token", storage_headers)

    def test_main_requires_repo_or_pr(self) -> None:
        with self.assertRaisesRegex(SystemExit, "--repo OWNER/REPO or --pr"):
            self.mod.main(["shot.png"])

    def test_main_json_output_and_comment_cleanup(self) -> None:
        captured_temp_paths: list[str] = []

        def fake_run_gh(args: list[str]) -> str:
            if args[:2] == ["pr", "comment"]:
                temp_path = args[args.index("--body-file") + 1]
                captured_temp_paths.append(temp_path)
                content = pathlib.Path(temp_path).read_text()
                self.assertIn("PR: 55", content)
                self.assertIn("shot.png", content)
                self.assertIn("clip.mp4.zip", content)
            return ""

        asset_iter = iter(
            [
                {
                    "id": 1,
                    "href": "https://github.com/user-attachments/assets/1",
                    "content_type": "image/png",
                    "size": 4,
                },
                {
                    "id": 2,
                    "href": "https://github.com/user-attachments/assets/2",
                    "content_type": "application/zip",
                    "size": 20,
                },
            ]
        )

        with tempfile.TemporaryDirectory() as tmp:
            img = pathlib.Path(tmp) / "shot.png"
            img.write_bytes(b"png!")
            vid = pathlib.Path(tmp) / "clip.mp4"
            vid.write_bytes(b"mp4bytes")

            buf = io.StringIO()
            with (
                mock.patch.object(self.mod, "_gh_pr_repo", return_value="org/repo"),
                mock.patch.object(self.mod, "_gh_repo_id", return_value="999"),
                mock.patch.object(self.mod, "_extract_cookie_string", return_value="_gh_sess=1"),
                mock.patch.object(self.mod, "_upload_one", side_effect=lambda *_: next(asset_iter)),
                mock.patch.object(self.mod, "_run_gh", side_effect=fake_run_gh),
                redirect_stdout(buf),
            ):
                rc = self.mod.main(
                    [
                        "--pr",
                        "55",
                        "--zip-file",
                        str(vid),
                        "--comment",
                        "--json-output",
                        str(img),
                    ]
                )

        self.assertEqual(rc, 0)
        self.assertEqual(len(captured_temp_paths), 1)
        self.assertFalse(pathlib.Path(captured_temp_paths[0]).exists())
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["repo"], "org/repo")
        self.assertEqual(payload["repository_id"], "999")
        self.assertEqual(len(payload["uploads"]), 2)


if __name__ == "__main__":
    unittest.main()
