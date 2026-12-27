import subprocess
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "check_prw_remote_credentials.sh"


class CheckPrwRemoteCredentialsTests(unittest.TestCase):
    def _run(self, *args):
        return subprocess.run(
            ["bash", str(SCRIPT), *args],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_usage_error_on_wrong_arg_count(self):
        for args in ((), ("--remote",), ("--remote", "https://example.com", "extra")):
            with self.subTest(args=args):
                proc = self._run(*args)
                self.assertEqual(proc.returncode, 64)
                self.assertIn("usage: check_prw_remote_credentials.sh OPTION URL", proc.stderr)

    def test_allows_clean_https_and_ssh_urls(self):
        for url in (
            "https://github.com/org/repo.git",
            "git@github.com:org/repo.git",
            "ssh://git@github.com/org/repo.git",
            "https://github.com/org/repo/path?a=1",
        ):
            with self.subTest(url=url):
                proc = self._run("--metrics-remote", url)
                self.assertEqual(proc.returncode, 0, msg=proc.stderr)
                self.assertEqual(proc.stdout, "")
                self.assertEqual(proc.stderr, "")

    def test_rejects_embedded_credentials_without_echoing_secret(self):
        cases = (
            ("https://user:s3cr3t@github.com/org/repo.git", "s3cr3t"),
            ("https://ghp_secret123@github.com/org/repo.git", "ghp_secret123"),
            ("ssh://user:pass99@github.com/org/repo.git", "pass99"),
            ("user:pw77@github.com:org/repo.git", "pw77"),
        )
        for url, secret in cases:
            with self.subTest(url=url):
                proc = self._run("--metrics-remote", url)
                self.assertEqual(proc.returncode, 2)
                self.assertIn("--metrics-remote must not embed credentials", proc.stderr)
                self.assertNotIn(secret, proc.stdout)
                self.assertNotIn(secret, proc.stderr)


if __name__ == "__main__":
    unittest.main()
