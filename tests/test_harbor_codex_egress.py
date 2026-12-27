"""Offline unit tests for scripts/harbor_codex_egress.py."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "harbor_codex_egress.py"
SPEC = importlib.util.spec_from_file_location("harbor_codex_egress", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
egress = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = egress
SPEC.loader.exec_module(egress)

MAIN_ID = "a" * 64
SIDECAR_ID = "b" * 64
AGENT_IMAGE = "sha256:" + "1" * 64
EGRESS_IMAGE = "sha256:" + "2" * 64
RUN_SHA = "3" * 64
SCOPE = "codex-" + "c" * 24 + "__"
PROJECT = "codex-" + "c" * 24 + "__trial1__env"
TRIAL = "codex-" + "c" * 24 + "__trial1"
TRIAL_UUID = "12345678-1234-5678-1234-567812345678"


def _make_rows(
    trial_dir: Path,
    *,
    main_image: str = AGENT_IMAGE,
    egress_image: str = EGRESS_IMAGE,
    main_running: bool = True,
    sidecar_running: bool = True,
    main_net: str | None = None,
    sidecar_net: str | None = None,
    sidecar_health: str = "healthy",
    main_mounts: list[dict] | None = None,
    sidecar_mounts: list[dict] | None = None,
) -> list[list]:
    if main_net is None:
        main_net = f"container:{SIDECAR_ID}"
    if sidecar_net is None:
        sidecar_net = f"{PROJECT}_default"
    if main_mounts is None:
        main_mounts = [{"Type": "bind", "Source": str(trial_dir / "work")}]
    if sidecar_mounts is None:
        sidecar_mounts = []
    return [
        [MAIN_ID, main_image, main_running, main_net, "main", None, main_mounts],
        [
            SIDECAR_ID,
            egress_image,
            sidecar_running,
            sidecar_net,
            egress.SIDECAR,
            sidecar_health,
            sidecar_mounts,
        ],
    ]


class PluginCliArgsTests(unittest.TestCase):
    def test_formats_plugin_and_json_kwargs(self) -> None:
        argv = egress.plugin_cli_args(
            egress.PLUGIN,
            scope=SCOPE,
            count=2,
            nested={"a": True},
        )
        self.assertEqual(
            argv,
            [
                "--plugin",
                egress.PLUGIN,
                "--plugin-kwarg",
                f"scope={json.dumps(SCOPE)}",
                "--plugin-kwarg",
                "count=2",
                "--plugin-kwarg",
                'nested={"a": true}',
            ],
        )


class DockerLinesTests(unittest.TestCase):
    def test_rejects_unexpected_docker_host(self) -> None:
        env = {"DOCKER_HOST": "tcp://127.0.0.1:2375", "PATH": os.defpath, "HOME": "/tmp"}
        with mock.patch.dict(os.environ, env, clear=True):
            with self.assertRaisesRegex(ValueError, "unexpected Docker context"):
                egress.docker_lines("ps")

    def test_rejects_unexpected_path(self) -> None:
        env = {"DOCKER_HOST": "unix:///var/run/docker.sock", "PATH": "/usr/local/bin", "HOME": "/tmp"}
        with mock.patch.dict(os.environ, env, clear=True):
            with self.assertRaisesRegex(ValueError, "unexpected Docker context"):
                egress.docker_lines("ps")

    def test_passes_sanitized_env_and_splits_stdout(self) -> None:
        env = {
            "DOCKER_HOST": "unix:///var/run/docker.sock",
            "PATH": os.defpath,
            "HOME": "/tmp/home",
            "SECRET_TOKEN": "should-not-leak",
        }
        fake_result = SimpleNamespace(stdout="line1\nline2\n")
        with mock.patch.dict(os.environ, env, clear=True):
            with mock.patch.object(egress.subprocess, "run", return_value=fake_result) as run_mock:
                out = egress.docker_lines("ps", "-q")
        self.assertEqual(out, ["line1", "line2"])
        kwargs = run_mock.call_args.kwargs
        self.assertEqual(
            kwargs["env"],
            {
                "DOCKER_HOST": "unix:///var/run/docker.sock",
                "HOME": "/tmp/home",
                "PATH": os.defpath,
            },
        )
        self.assertEqual(run_mock.call_args.args[0], ["docker", "ps", "-q"])

    def test_wraps_subprocess_errors(self) -> None:
        env = {"DOCKER_HOST": "unix:///var/run/docker.sock", "PATH": os.defpath, "HOME": "/tmp"}
        for exc in (OSError("no docker"), subprocess.CalledProcessError(1, ["docker"])):
            with mock.patch.dict(os.environ, env, clear=True):
                with mock.patch.object(egress.subprocess, "run", side_effect=exc):
                    with self.assertRaisesRegex(ValueError, "could not inspect live inference containers"):
                        egress.docker_lines("ps")


class BoundInferenceContainersTests(unittest.TestCase):
    def test_happy_path_runs_policy_and_qualify_route(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            trial_dir = Path(tmp) / TRIAL
            (trial_dir / "work").mkdir(parents=True)
            rows = _make_rows(trial_dir)
            calls: list[tuple[str, ...]] = []
            route_calls: list[tuple[str, str, str]] = []

            def fake_docker(*args: str) -> list[str]:
                calls.append(args)
                if args[0] == "ps":
                    return [MAIN_ID, SIDECAR_ID]
                if args[0] == "inspect":
                    return [json.dumps(row) for row in rows]
                if args == ("exec", SIDECAR_ID, "network-policy", "show"):
                    allow_seen = any(c[:4] == ("exec", SIDECAR_ID, "network-policy", "allow") for c in calls)
                    if not allow_seen:
                        return list(egress.OFFLINE_POLICY)
                    return [*egress.POLICY_HEADER, f"1 {egress.INFERENCE_HOST}"]
                return []

            with mock.patch.object(egress, "docker_lines", side_effect=fake_docker):
                proof = egress.bound_inference_containers(
                    PROJECT,
                    AGENT_IMAGE,
                    EGRESS_IMAGE,
                    trial_dir,
                    qualify_route=lambda p, m, s: route_calls.append((p, m, s)),
                )

            self.assertEqual(
                proof,
                {
                    "project": PROJECT,
                    "main": MAIN_ID,
                    "sidecar": SIDECAR_ID,
                    "allowed_host": egress.INFERENCE_HOST,
                },
            )
            self.assertEqual(route_calls, [(PROJECT, MAIN_ID, SIDECAR_ID)])
            self.assertIn(("exec", SIDECAR_ID, "network-policy", "allow", egress.INFERENCE_HOST), calls)
            self.assertIn(
                ("exec", "--user", "baseline", MAIN_ID, "/usr/local/bin/codex", "--harbor-check-preupload-route"),
                calls,
            )

    def test_rejects_wrong_container_count_or_bad_ids(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            trial_dir = Path(tmp) / TRIAL
            trial_dir.mkdir()
            for listed in ([MAIN_ID], [MAIN_ID, MAIN_ID], [MAIN_ID, "not-a-hex-id"]):
                with mock.patch.object(egress, "docker_lines", return_value=listed):
                    with self.assertRaisesRegex(ValueError, "exactly two live inference container identities"):
                        egress.bound_inference_containers(PROJECT, AGENT_IMAGE, EGRESS_IMAGE, trial_dir)

    def test_rejects_bad_mounts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            trial_dir = Path(tmp) / TRIAL
            trial_dir.mkdir()
            outside = Path(tmp) / "outside"
            outside.mkdir()
            bad_cases = [
                _make_rows(trial_dir, sidecar_mounts=[{"Type": "volume", "Source": "/var/lib/docker"}]),
                _make_rows(trial_dir, main_mounts=[{"Type": "volume", "Source": str(trial_dir)}]),
                _make_rows(trial_dir, main_mounts=[{"Type": "bind", "Source": str(outside)}]),
            ]
            for rows in bad_cases:
                def fake_docker(*args: str, _rows=rows) -> list[str]:
                    if args[0] == "ps":
                        return [MAIN_ID, SIDECAR_ID]
                    if args[0] == "inspect":
                        return [json.dumps(r) for r in _rows]
                    return []

                with mock.patch.object(egress, "docker_lines", side_effect=fake_docker):
                    with self.assertRaisesRegex(ValueError, "unexpected persistent or external mounts"):
                        egress.bound_inference_containers(PROJECT, AGENT_IMAGE, EGRESS_IMAGE, trial_dir)

    def test_rejects_non_offline_initial_policy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            trial_dir = Path(tmp) / TRIAL
            (trial_dir / "work").mkdir(parents=True)
            rows = _make_rows(trial_dir)

            def fake_docker(*args: str) -> list[str]:
                if args[0] == "ps":
                    return [MAIN_ID, SIDECAR_ID]
                if args[0] == "inspect":
                    return [json.dumps(r) for r in rows]
                return [*egress.POLICY_HEADER, "1 example.com"]

            with mock.patch.object(egress, "docker_lines", side_effect=fake_docker):
                with self.assertRaisesRegex(ValueError, "qualified offline policy"):
                    egress.bound_inference_containers(PROJECT, AGENT_IMAGE, EGRESS_IMAGE, trial_dir)

    def test_rejects_post_allow_policy_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            trial_dir = Path(tmp) / TRIAL
            (trial_dir / "work").mkdir(parents=True)
            rows = _make_rows(trial_dir)
            show_count = 0

            def fake_docker(*args: str) -> list[str]:
                nonlocal show_count
                if args[0] == "ps":
                    return [MAIN_ID, SIDECAR_ID]
                if args[0] == "inspect":
                    return [json.dumps(r) for r in rows]
                if args == ("exec", SIDECAR_ID, "network-policy", "show"):
                    show_count += 1
                    if show_count == 1:
                        return list(egress.OFFLINE_POLICY)
                    return [*egress.POLICY_HEADER, "1 wrong.example"]
                return []

            with mock.patch.object(egress, "docker_lines", side_effect=fake_docker):
                with self.assertRaisesRegex(ValueError, "did not match qualification"):
                    egress.bound_inference_containers(PROJECT, AGENT_IMAGE, EGRESS_IMAGE, trial_dir)

    def test_rejects_health_and_network_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            trial_dir = Path(tmp) / TRIAL
            (trial_dir / "work").mkdir(parents=True)
            for kwargs in (
                {"sidecar_health": "starting"},
                {"main_net": "host"},
                {"main_running": False},
                {"main_image": "sha256:" + "9" * 64},
            ):
                rows = _make_rows(trial_dir, **kwargs)

                def fake_docker(*args: str, _rows=rows) -> list[str]:
                    if args[0] == "ps":
                        return [MAIN_ID, SIDECAR_ID]
                    if args[0] == "inspect":
                        return [json.dumps(r) for r in _rows]
                    return []

                with mock.patch.object(egress, "docker_lines", side_effect=fake_docker):
                    with self.assertRaisesRegex(ValueError, "did not match qualification"):
                        egress.bound_inference_containers(PROJECT, AGENT_IMAGE, EGRESS_IMAGE, trial_dir)


class BindInferenceSidecarTests(unittest.TestCase):
    def _hook(self) -> egress.BindInferenceSidecar:
        return egress.BindInferenceSidecar(
            egress_image=EGRESS_IMAGE,
            agent_image=AGENT_IMAGE,
            scope=SCOPE,
            run_sha256=RUN_SHA,
        )

    def test_init_rejects_invalid_inputs(self) -> None:
        for kwargs in (
            {"scope": "bad-scope"},
            {"run_sha256": "short"},
            {"agent_image": "ubuntu:latest"},
            {"egress_image": "sha256:bad"},
        ):
            params = {
                "egress_image": EGRESS_IMAGE,
                "agent_image": AGENT_IMAGE,
                "scope": SCOPE,
                "run_sha256": RUN_SHA,
                **kwargs,
            }
            with self.assertRaisesRegex(ValueError, "invalid qualified Docker binding"):
                egress.BindInferenceSidecar(**params)

    def test_on_job_start_registers_before_agent(self) -> None:
        hook = self._hook()
        registered = []
        job = SimpleNamespace(on_agent_started=registered.append)
        asyncio.run(hook.on_job_start(job))
        self.assertEqual(registered, [hook.before_agent])

    def test_before_agent_writes_binding_and_receipt(self) -> None:
        hook = self._hook()
        with tempfile.TemporaryDirectory() as tmp:
            trials_dir = Path(tmp)
            (trials_dir / TRIAL).mkdir()
            event = SimpleNamespace(
                trial_name=TRIAL,
                config=SimpleNamespace(
                    trials_dir=str(trials_dir),
                    agent=SimpleNamespace(extra_allowed_hosts=[egress.INFERENCE_HOST]),
                ),
                result=SimpleNamespace(id=TRIAL_UUID),
            )
            proof = {
                "project": PROJECT,
                "main": MAIN_ID,
                "sidecar": SIDECAR_ID,
                "allowed_host": egress.INFERENCE_HOST,
            }
            with (
                mock.patch.object(hook, "bind_live", return_value=proof) as bind_mock,
                mock.patch.object(egress, "docker_lines", return_value=[]) as docker_mock,
            ):
                asyncio.run(hook.before_agent(event))

            bind_mock.assert_called_once_with(PROJECT, trials_dir / TRIAL)
            exec_args = docker_mock.call_args.args
            self.assertEqual(exec_args[:4], ("exec", "--user", "0:0", MAIN_ID))
            self.assertEqual(exec_args[-1], egress.BINDING)
            self.assertEqual(
                json.loads(exec_args[-2]),
                {"run_sha256": RUN_SHA, "trial": TRIAL, "trial_id": TRIAL_UUID},
            )
            receipt_path = trials_dir / TRIAL / egress.RECEIPT
            self.assertEqual(json.loads(receipt_path.read_text(encoding="utf-8")), proof)

            with (
                mock.patch.object(hook, "bind_live", return_value=proof),
                mock.patch.object(egress, "docker_lines", return_value=[]),
            ):
                with self.assertRaises(FileExistsError):
                    asyncio.run(hook.before_agent(event))

    def test_before_agent_rejects_bad_trial_and_network_plan(self) -> None:
        hook = self._hook()
        bad_trial = SimpleNamespace(
            trial_name="other__trial",
            config=SimpleNamespace(
                trials_dir="/tmp",
                agent=SimpleNamespace(extra_allowed_hosts=[egress.INFERENCE_HOST]),
            ),
            result=SimpleNamespace(id=TRIAL_UUID),
        )
        with self.assertRaisesRegex(ValueError, "outside the qualified Docker scope"):
            asyncio.run(hook.before_agent(bad_trial))

        bad_hosts = SimpleNamespace(
            trial_name=TRIAL,
            config=SimpleNamespace(
                trials_dir="/tmp",
                agent=SimpleNamespace(extra_allowed_hosts=["example.com"]),
            ),
            result=SimpleNamespace(id=TRIAL_UUID),
        )
        with self.assertRaisesRegex(ValueError, "unexpected native inference network plan"):
            asyncio.run(hook.before_agent(bad_hosts))


if __name__ == "__main__":
    unittest.main()
