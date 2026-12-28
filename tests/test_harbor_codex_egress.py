"""Offline unit tests for scripts/harbor_codex_egress.py."""

import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import harbor_codex_egress as egress  # noqa: E402


AGENT_IMAGE = "sha256:" + "a" * 64
EGRESS_IMAGE = "sha256:" + "b" * 64
RUN_SHA = "c" * 64
SCOPE = "codex-" + "1" * 24 + "__"
MAIN_ID = "d" * 64
SIDECAR_ID = "e" * 64
PROJECT = "codex-" + "1" * 24 + "__trial1__env"
TRIAL_NAME = "codex-" + "1" * 24 + "__trial1"
TRIAL_UUID = "12345678-1234-5678-1234-567812345678"


def _make_row(
    cid,
    image,
    running=True,
    network_mode=None,
    service="main",
    health="healthy",
    mounts=None,
):
    return json.dumps(
        [cid, image, running, network_mode, service, health, mounts if mounts is not None else []]
    )


def _valid_inspect_lines(trial_dir: Path, main_mounts=None, sidecar_mounts=None, **overrides):
    main_mount_list = (
        main_mounts
        if main_mounts is not None
        else [{"Type": "bind", "Source": str(trial_dir / "work")}]
    )
    main_row = _make_row(
        overrides.get("main_id", MAIN_ID),
        overrides.get("main_image", AGENT_IMAGE),
        running=overrides.get("main_running", True),
        network_mode=overrides.get("main_net", f"container:{SIDECAR_ID}"),
        service=overrides.get("main_service", "main"),
        health=overrides.get("main_health", None),
        mounts=main_mount_list,
    )
    sidecar_row = _make_row(
        overrides.get("sidecar_id", SIDECAR_ID),
        overrides.get("sidecar_image", EGRESS_IMAGE),
        running=overrides.get("sidecar_running", True),
        network_mode=overrides.get("sidecar_net", f"{PROJECT}_default"),
        service=overrides.get("sidecar_service", egress.SIDECAR),
        health=overrides.get("sidecar_health", "healthy"),
        mounts=sidecar_mounts if sidecar_mounts is not None else [],
    )
    return [main_row, sidecar_row]


class TestPluginCliArgs(unittest.TestCase):
    def test_no_kwargs(self):
        self.assertEqual(egress.plugin_cli_args("pkg:Plugin"), ["--plugin", "pkg:Plugin"])

    def test_serializes_kwargs_as_json(self):
        args = egress.plugin_cli_args(
            egress.PLUGIN,
            scope="abc",
            retries=3,
            enabled=True,
            hosts=["chatgpt.com"],
        )
        self.assertEqual(
            args,
            [
                "--plugin",
                egress.PLUGIN,
                "--plugin-kwarg",
                'scope="abc"',
                "--plugin-kwarg",
                "retries=3",
                "--plugin-kwarg",
                "enabled=true",
                "--plugin-kwarg",
                'hosts=["chatgpt.com"]',
            ],
        )


class TestDockerLines(unittest.TestCase):
    def test_rejects_wrong_docker_host(self):
        env = {"DOCKER_HOST": "tcp://127.0.0.1:2375", "PATH": os.defpath, "HOME": "/tmp"}
        with patch.dict(os.environ, env, clear=True):
            with self.assertRaisesRegex(ValueError, "unexpected Docker context"):
                egress.docker_lines("ps")

    def test_rejects_missing_docker_host(self):
        env = {"PATH": os.defpath, "HOME": "/tmp"}
        with patch.dict(os.environ, env, clear=True):
            with self.assertRaisesRegex(ValueError, "unexpected Docker context"):
                egress.docker_lines("ps")

    def test_rejects_non_default_path(self):
        env = {"DOCKER_HOST": "unix:///var/run/docker.sock", "PATH": "/custom/bin", "HOME": "/tmp"}
        with patch.dict(os.environ, env, clear=True):
            with self.assertRaisesRegex(ValueError, "unexpected Docker context"):
                egress.docker_lines("ps")

    def test_passes_minimal_env_and_splits_lines(self):
        env = {
            "DOCKER_HOST": "unix:///var/run/docker.sock",
            "PATH": os.defpath,
            "HOME": "/tmp/home",
            "SECRET_TOKEN": "should-not-leak",
        }
        completed = subprocess.CompletedProcess(["docker", "ps"], 0, stdout="line1\nline2\n", stderr="")
        with patch.dict(os.environ, env, clear=True), patch.object(
            egress.subprocess, "run", return_value=completed
        ) as mock_run:
            result = egress.docker_lines("ps", "-q")

        self.assertEqual(result, ["line1", "line2"])
        call_kwargs = mock_run.call_args.kwargs
        self.assertEqual(
            call_kwargs["env"],
            {"DOCKER_HOST": "unix:///var/run/docker.sock", "HOME": "/tmp/home", "PATH": os.defpath},
        )
        self.assertEqual(call_kwargs["timeout"], 18)
        self.assertTrue(call_kwargs["check"])
        self.assertTrue(call_kwargs["capture_output"])
        self.assertTrue(call_kwargs["text"])

    def test_wraps_oserror_and_subprocess_errors(self):
        env = {"DOCKER_HOST": "unix:///var/run/docker.sock", "PATH": os.defpath, "HOME": "/tmp"}
        for exc in (
            FileNotFoundError("docker"),
            subprocess.CalledProcessError(1, ["docker"]),
            subprocess.TimeoutExpired(["docker"], 18),
        ):
            with self.subTest(exc=type(exc).__name__):
                with patch.dict(os.environ, env, clear=True), patch.object(
                    egress.subprocess, "run", side_effect=exc
                ):
                    with self.assertRaisesRegex(ValueError, "could not inspect live inference containers"):
                        egress.docker_lines("ps")


class TestBoundInferenceContainers(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.trial_dir = Path(self._tmp.name) / TRIAL_NAME
        (self.trial_dir / "work").mkdir(parents=True)

    def tearDown(self):
        self._tmp.cleanup()

    def _run_with_responses(self, responses, qualify_route=None):
        with patch.object(egress, "docker_lines", side_effect=responses) as mock_docker:
            proof = egress.bound_inference_containers(
                PROJECT, AGENT_IMAGE, EGRESS_IMAGE, self.trial_dir, qualify_route=qualify_route
            )
            return proof, mock_docker

    def test_happy_path_and_qualify_route(self):
        responses = [
            [MAIN_ID, SIDECAR_ID],
            _valid_inspect_lines(self.trial_dir),
            list(egress.OFFLINE_POLICY),
            [],
            [*egress.POLICY_HEADER, f"1 {egress.INFERENCE_HOST}"],
            [],
        ]
        qualify = MagicMock()
        proof, mock_docker = self._run_with_responses(responses, qualify_route=qualify)

        self.assertEqual(
            proof,
            {
                "project": PROJECT,
                "main": MAIN_ID,
                "sidecar": SIDECAR_ID,
                "allowed_host": egress.INFERENCE_HOST,
            },
        )
        qualify.assert_called_once_with(PROJECT, MAIN_ID, SIDECAR_ID)
        self.assertEqual(
            mock_docker.call_args_list[3].args,
            ("exec", SIDECAR_ID, "network-policy", "allow", egress.INFERENCE_HOST),
        )
        self.assertEqual(
            mock_docker.call_args_list[5].args,
            ("exec", "--user", "baseline", MAIN_ID, "/usr/local/bin/codex", "--harbor-check-preupload-route"),
        )

    def test_rejects_bad_container_listing(self):
        bad_listings = [
            [],
            [MAIN_ID],
            [MAIN_ID, MAIN_ID],
            [MAIN_ID, SIDECAR_ID, "f" * 64],
            ["not-a-sha", SIDECAR_ID],
            [MAIN_ID, "E" * 64],  # uppercase hex rejected
        ]
        for listing in bad_listings:
            with self.subTest(listing=listing):
                with self.assertRaisesRegex(ValueError, "exactly two live inference container identities"):
                    self._run_with_responses([listing])

    def test_rejects_incomplete_inspect_rows(self):
        bad_inspects = [
            [json.dumps([MAIN_ID, AGENT_IMAGE])],
            [json.dumps({"not": "a-list"}), json.dumps([SIDECAR_ID] * 7)],
            [json.dumps([MAIN_ID] * 6), json.dumps([SIDECAR_ID] * 7)],
        ]
        for rows in bad_inspects:
            with self.subTest(rows=rows):
                with self.assertRaisesRegex(ValueError, "incomplete live inference container inspection"):
                    self._run_with_responses([[MAIN_ID, SIDECAR_ID], rows])

    def test_rejects_mismatched_ids_or_services(self):
        wrong_id = _valid_inspect_lines(self.trial_dir, main_id="f" * 64)
        wrong_service = _valid_inspect_lines(self.trial_dir, main_service="other")
        for rows in (wrong_id, wrong_service):
            with self.subTest(rows=rows):
                with self.assertRaisesRegex(ValueError, "unexpected live inference container identities"):
                    self._run_with_responses([[MAIN_ID, SIDECAR_ID], rows])

    def test_rejects_image_running_network_or_health_mismatch(self):
        cases = {
            "main_image": {"main_image": "sha256:" + "0" * 64},
            "sidecar_image": {"sidecar_image": "sha256:" + "0" * 64},
            "main_not_running": {"main_running": False},
            "sidecar_not_running": {"sidecar_running": False},
            "main_net": {"main_net": "bridge"},
            "sidecar_net": {"sidecar_net": "other_default"},
            "sidecar_health": {"sidecar_health": "starting"},
        }
        for name, overrides in cases.items():
            with self.subTest(case=name):
                with self.assertRaisesRegex(ValueError, "did not match qualification"):
                    self._run_with_responses(
                        [[MAIN_ID, SIDECAR_ID], _valid_inspect_lines(self.trial_dir, **overrides)]
                    )

    def test_rejects_unexpected_mounts(self):
        outside = Path(self._tmp.name) / "outside"
        outside.mkdir()
        cases = {
            "sidecar_mount": _valid_inspect_lines(
                self.trial_dir, sidecar_mounts=[{"Type": "bind", "Source": str(self.trial_dir / "work")}]
            ),
            "volume_type": _valid_inspect_lines(
                self.trial_dir, main_mounts=[{"Type": "volume", "Source": str(self.trial_dir / "work")}]
            ),
            "relative_source": _valid_inspect_lines(
                self.trial_dir, main_mounts=[{"Type": "bind", "Source": "work"}]
            ),
            "outside_trial": _valid_inspect_lines(
                self.trial_dir, main_mounts=[{"Type": "bind", "Source": str(outside)}]
            ),
        }
        for name, rows in cases.items():
            with self.subTest(case=name):
                with self.assertRaisesRegex(ValueError, "unexpected persistent or external mounts"):
                    self._run_with_responses([[MAIN_ID, SIDECAR_ID], rows])

    def test_rejects_non_offline_initial_policy(self):
        responses = [
            [MAIN_ID, SIDECAR_ID],
            _valid_inspect_lines(self.trial_dir),
            [*egress.POLICY_HEADER, f"1 {egress.INFERENCE_HOST}"],
        ]
        with self.assertRaisesRegex(ValueError, "did not start in the qualified offline policy"):
            self._run_with_responses(responses)

    def test_rejects_bad_post_allow_policy(self):
        bad_policies = [
            ["wrong header", "allowlist: /opt/egress-sidecar/allowlist.txt", f"1 {egress.INFERENCE_HOST}"],
            list(egress.POLICY_HEADER),
            [*egress.POLICY_HEADER, f"1 {egress.INFERENCE_HOST}", "2 evil.example"],
            [*egress.POLICY_HEADER, "1 evil.example"],
            [*egress.POLICY_HEADER, f"2 {egress.INFERENCE_HOST}"],
        ]
        for policy in bad_policies:
            with self.subTest(policy=policy):
                responses = [
                    [MAIN_ID, SIDECAR_ID],
                    _valid_inspect_lines(self.trial_dir),
                    list(egress.OFFLINE_POLICY),
                    [],
                    policy,
                ]
                with self.assertRaisesRegex(ValueError, "live inference network policy did not match"):
                    self._run_with_responses(responses)


class TestBindInferenceSidecar(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.trials_dir = Path(self._tmp.name) / "trials"
        self.trial_dir = self.trials_dir / TRIAL_NAME
        self.trial_dir.mkdir(parents=True)
        self.hook = egress.BindInferenceSidecar(
            egress_image=EGRESS_IMAGE,
            agent_image=AGENT_IMAGE,
            scope=SCOPE,
            run_sha256=RUN_SHA,
        )

    def tearDown(self):
        self._tmp.cleanup()

    def _make_event(self, trial_name=TRIAL_NAME, extra_hosts=None, result_id=TRIAL_UUID):
        return SimpleNamespace(
            trial_name=trial_name,
            config=SimpleNamespace(
                agent=SimpleNamespace(
                    extra_allowed_hosts=[egress.INFERENCE_HOST] if extra_hosts is None else extra_hosts
                ),
                trials_dir=str(self.trials_dir),
            ),
            result=SimpleNamespace(id=result_id),
        )

    def test_init_rejects_invalid_bindings(self):
        bad_kwargs = [
            {"scope": "bad-scope__"},
            {"run_sha256": "xyz"},
            {"agent_image": "latest"},
            {"egress_image": "sha256:" + "z" * 64},
        ]
        for override in bad_kwargs:
            kwargs = {
                "egress_image": EGRESS_IMAGE,
                "agent_image": AGENT_IMAGE,
                "scope": SCOPE,
                "run_sha256": RUN_SHA,
                **override,
            }
            with self.subTest(override=override):
                with self.assertRaisesRegex(ValueError, "invalid qualified Docker binding"):
                    egress.BindInferenceSidecar(**kwargs)

    def test_on_job_start_and_end(self):
        job = MagicMock()
        asyncio.run(self.hook.on_job_start(job))
        job.on_agent_started.assert_called_once_with(self.hook.before_agent)
        self.assertIsNone(asyncio.run(self.hook.on_job_end(object())))

    def test_before_agent_rejects_out_of_scope_or_bad_trial_name(self):
        for bad_name in ("other-prefix__t1", f"{SCOPE}bad/name", f"{SCOPE}bad name", f"{SCOPE}a.b"):
            with self.subTest(trial_name=bad_name):
                with self.assertRaisesRegex(ValueError, "trial outside the qualified Docker scope"):
                    asyncio.run(self.hook.before_agent(self._make_event(trial_name=bad_name)))

    def test_before_agent_rejects_unexpected_allowed_hosts(self):
        for bad_hosts in ([], ["example.com"], [egress.INFERENCE_HOST, "example.com"]):
            with self.subTest(extra_hosts=bad_hosts):
                with self.assertRaisesRegex(ValueError, "unexpected native inference network plan"):
                    asyncio.run(self.hook.before_agent(self._make_event(extra_hosts=bad_hosts)))

    def test_before_agent_rejects_invalid_result_uuid(self):
        proof = {"project": PROJECT, "main": MAIN_ID, "sidecar": SIDECAR_ID, "allowed_host": egress.INFERENCE_HOST}
        with patch.object(self.hook, "bind_live", return_value=proof), patch.object(egress, "docker_lines"):
            with self.assertRaises(ValueError):
                asyncio.run(self.hook.before_agent(self._make_event(result_id="not-a-uuid")))

    def test_before_agent_writes_binding_and_receipt(self):
        proof = {"project": PROJECT, "main": MAIN_ID, "sidecar": SIDECAR_ID, "allowed_host": egress.INFERENCE_HOST}
        with patch.object(self.hook, "bind_live", return_value=proof) as mock_bind, patch.object(
            egress, "docker_lines", return_value=[]
        ) as mock_docker:
            asyncio.run(self.hook.before_agent(self._make_event()))

        mock_bind.assert_called_once_with(PROJECT, self.trial_dir)
        expected_binding = json.dumps(
            {"run_sha256": RUN_SHA, "trial": TRIAL_NAME, "trial_id": TRIAL_UUID},
            sort_keys=True,
        )
        mock_docker.assert_called_once_with(
            "exec",
            "--user",
            "0:0",
            MAIN_ID,
            "/bin/sh",
            "-c",
            'set -C; umask 077; printf "%s\\n" "$1" > "$2"',
            "sh",
            expected_binding,
            egress.BINDING,
        )
        receipt_path = self.trial_dir / egress.RECEIPT
        self.assertTrue(receipt_path.is_file())
        self.assertEqual(json.loads(receipt_path.read_text(encoding="utf-8")), proof)

    def test_before_agent_refuses_to_overwrite_existing_receipt(self):
        receipt_path = self.trial_dir / egress.RECEIPT
        receipt_path.write_text("existing", encoding="utf-8")
        proof = {"project": PROJECT, "main": MAIN_ID, "sidecar": SIDECAR_ID, "allowed_host": egress.INFERENCE_HOST}
        with patch.object(self.hook, "bind_live", return_value=proof), patch.object(
            egress, "docker_lines", return_value=[]
        ):
            with self.assertRaises(FileExistsError):
                asyncio.run(self.hook.before_agent(self._make_event()))


if __name__ == "__main__":
    unittest.main()
