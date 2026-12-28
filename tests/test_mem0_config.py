"""Offline edge-case unit tests for .claude/hooks/mem0_config.py."""

import copy
import importlib.util
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_MODULE_PATH = Path(__file__).resolve().parent.parent / ".claude" / "hooks" / "mem0_config.py"


def _load_mem0_config():
    spec = importlib.util.spec_from_file_location("mem0_config_under_test", _MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    with mock.patch.dict(os.environ, {"HERMES_CONFIG_PATH": "/nonexistent/hermes.json"}, clear=False):
        with mock.patch.object(Path, "home", return_value=Path("/nonexistent-home-dir")):
            spec.loader.exec_module(module)
    return module


class Mem0ConfigExpandEnvVarsTests(unittest.TestCase):
    def setUp(self):
        self.mod = _load_mem0_config()

    def test_empty_string_returned_as_is(self):
        self.assertEqual(self.mod._expand_env_vars(""), "")

    def test_literal_value_preserved(self):
        self.assertEqual(self.mod._expand_env_vars("sk-literal-12345"), "sk-literal-12345")

    def test_set_env_var_expanded(self):
        with mock.patch.dict(os.environ, {"TEST_MEM0_KEY": "secret-val"}, clear=False):
            self.assertEqual(self.mod._expand_env_vars("$TEST_MEM0_KEY"), "secret-val")
            self.assertEqual(self.mod._expand_env_vars("${TEST_MEM0_KEY}"), "secret-val")

    def test_unset_env_var_returns_empty_string(self):
        env_clean = {k: v for k, v in os.environ.items() if k != "DEFINITELY_UNSET_MEM0_VAR"}
        with mock.patch.dict(os.environ, env_clean, clear=True):
            self.assertEqual(self.mod._expand_env_vars("$DEFINITELY_UNSET_MEM0_VAR"), "")
            self.assertEqual(self.mod._expand_env_vars("${DEFINITELY_UNSET_MEM0_VAR}"), "")

    def test_embedded_unset_var_not_stripped(self):
        env_clean = {k: v for k, v in os.environ.items() if k != "UNSET_PART"}
        with mock.patch.dict(os.environ, env_clean, clear=True):
            self.assertEqual(self.mod._expand_env_vars("prefix-$UNSET_PART"), "prefix-$UNSET_PART")


class Mem0ConfigPathAndNormalizeTests(unittest.TestCase):
    def setUp(self):
        self.mod = _load_mem0_config()

    def test_hermes_config_path_uses_env_override_with_expanduser(self):
        with mock.patch.dict(os.environ, {"HERMES_CONFIG_PATH": "~/custom/h.json"}, clear=False):
            result = self.mod._hermes_config_path()
            self.assertEqual(result, Path(os.path.expanduser("~/custom/h.json")))

    def test_hermes_config_path_defaults_to_home_hermes_json(self):
        env_clean = {k: v for k, v in os.environ.items() if k != "HERMES_CONFIG_PATH"}
        with mock.patch.dict(os.environ, env_clean, clear=True):
            with mock.patch.object(Path, "home", return_value=Path("/tmp/fakehome")):
                self.assertEqual(
                    self.mod._hermes_config_path(),
                    Path("/tmp/fakehome/.hermes/hermes.json"),
                )

    def test_normalize_embedder_rejects_empty_and_non_dict(self):
        self.assertIsNone(self.mod._normalize_embedder_block(None))
        self.assertIsNone(self.mod._normalize_embedder_block({}))
        self.assertIsNone(self.mod._normalize_embedder_block("openai"))
        self.assertIsNone(self.mod._normalize_embedder_block({"provider": "   ", "config": {}}))

    def test_normalize_embedder_maps_camel_case_and_expands_env(self):
        with mock.patch.dict(os.environ, {"MY_EMB_KEY": "k-123"}, clear=False):
            emb = {
                "provider": " openai ",
                "config": {
                    "apiKey": "$MY_EMB_KEY",
                    "modelName": "text-embedding-3-small",
                    "embeddingDims": 512,
                    "ollamaBaseUrl": "http://127.0.0.1:11434",
                    "custom_flag": True,
                },
            }
            normalized = self.mod._normalize_embedder_block(emb)
            self.assertEqual(
                normalized,
                {
                    "provider": "openai",
                    "config": {
                        "api_key": "k-123",
                        "model_name": "text-embedding-3-small",
                        "embedding_dims": 512,
                        "ollama_base_url": "http://127.0.0.1:11434",
                        "custom_flag": True,
                    },
                },
            )

    def test_normalize_embedder_handles_non_dict_config(self):
        result = self.mod._normalize_embedder_block({"provider": "ollama", "config": "bad"})
        self.assertEqual(result, {"provider": "ollama", "config": {}})


class Mem0ConfigMergeTests(unittest.TestCase):
    def setUp(self):
        self.mod = _load_mem0_config()
        self.baseline = copy.deepcopy(self.mod.MEM0_CONFIG)

    def test_merge_noop_when_no_files_exist(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp)
            with mock.patch.dict(
                os.environ,
                {"HERMES_CONFIG_PATH": str(fake_home / "missing.json")},
                clear=False,
            ):
                with mock.patch.object(Path, "home", return_value=fake_home):
                    self.mod._merge_mem0_from_hermes_json()
        self.assertEqual(self.mod.MEM0_CONFIG, self.baseline)

    def test_merge_falls_back_to_mem0_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp)
            hermes_dir = fake_home / ".hermes"
            hermes_dir.mkdir()
            (hermes_dir / "mem0.json").write_text(
                json.dumps(
                    {
                        "embedder_model": "bge-m3",
                        "embedder_dims": "1024",
                        "ollama_base": "http://ollama.local:11434",
                        "llm_model": "qwen2.5:3b",
                        "qdrant_host": "https://qdrant.local",
                        "qdrant_port": "6334",
                        "collection": "custom_mem",
                    }
                ),
                encoding="utf-8",
            )
            with mock.patch.dict(
                os.environ,
                {"HERMES_CONFIG_PATH": str(hermes_dir / "absent-hermes.json")},
                clear=False,
            ):
                with mock.patch.object(Path, "home", return_value=fake_home):
                    self.mod._merge_mem0_from_hermes_json()

        self.assertEqual(self.mod.MEM0_CONFIG["embedder"]["provider"], "ollama")
        self.assertEqual(self.mod.MEM0_CONFIG["embedder"]["config"]["model"], "bge-m3")
        self.assertEqual(self.mod.MEM0_CONFIG["embedder"]["config"]["embedding_dims"], 1024)
        self.assertEqual(self.mod.MEM0_CONFIG["llm"]["config"]["model"], "qwen2.5:3b")
        self.assertEqual(
            self.mod.MEM0_CONFIG["vector_store"]["config"],
            {
                "host": "qdrant.local",
                "port": 6334,
                "collection_name": "custom_mem",
                "embedding_model_dims": 1024,
            },
        )

    def test_merge_hermes_json_applies_oss_and_skips_bad_ints_and_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "hermes.json"
            cfg_path.write_text(
                json.dumps(
                    {
                        "plugins": {
                            "entries": {
                                "hermes-mem0": {
                                    "config": {
                                        "oss": {
                                            "embedder": {
                                                "provider": "openai",
                                                "config": {"apiKey": "$TEST_OSS_KEY"},
                                            },
                                            "vectorStore": {
                                                "config": {
                                                    "host": "db.internal",
                                                    "port": "not-a-number",
                                                    "collectionName": "team_mem",
                                                    "embeddingModelDims": None,
                                                }
                                            },
                                        }
                                    }
                                }
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )
            with mock.patch.dict(
                os.environ,
                {"HERMES_CONFIG_PATH": str(cfg_path), "TEST_OSS_KEY": "expanded-key"},
                clear=False,
            ):
                self.mod._merge_mem0_from_hermes_json()

        self.assertEqual(self.mod.MEM0_CONFIG["embedder"]["config"]["api_key"], "expanded-key")
        vs_cfg = self.mod.MEM0_CONFIG["vector_store"]["config"]
        self.assertEqual(vs_cfg["host"], "db.internal")
        self.assertEqual(vs_cfg["port"], 6333)  # unchanged due to invalid int
        self.assertEqual(vs_cfg["collection_name"], "team_mem")
        self.assertEqual(vs_cfg["embedding_model_dims"], 768)  # unchanged due to None

    def test_merge_hermes_json_ignores_missing_oss(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "hermes.json"
            cfg_path.write_text(json.dumps({"plugins": {}}), encoding="utf-8")
            with mock.patch.dict(os.environ, {"HERMES_CONFIG_PATH": str(cfg_path)}, clear=False):
                self.mod._merge_mem0_from_hermes_json()
        self.assertEqual(self.mod.MEM0_CONFIG, self.baseline)

    def test_merge_corrupt_json_fails_soft_and_logs_only_in_debug(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "hermes.json"
            cfg_path.write_text("{not valid json", encoding="utf-8")

            stderr_quiet = io.StringIO()
            with mock.patch.dict(
                os.environ,
                {"HERMES_CONFIG_PATH": str(cfg_path), "MEM0_HOOKS_DEBUG": "0"},
                clear=False,
            ):
                with mock.patch("sys.stderr", stderr_quiet):
                    self.mod._merge_mem0_from_hermes_json()
            self.assertEqual(stderr_quiet.getvalue(), "")

            stderr_debug = io.StringIO()
            with mock.patch.dict(
                os.environ,
                {"HERMES_CONFIG_PATH": str(cfg_path), "MEM0_HOOKS_DEBUG": "1"},
                clear=False,
            ):
                with mock.patch("sys.stderr", stderr_debug):
                    self.mod._merge_mem0_from_hermes_json()
            self.assertIn("Failed to merge hermes config", stderr_debug.getvalue())


class Mem0HooksEnabledTests(unittest.TestCase):
    def setUp(self):
        self.mod = _load_mem0_config()

    def test_ollama_llm_and_ollama_embedder_enabled_without_keys(self):
        self.mod.MEM0_CONFIG["llm"] = {"provider": "ollama", "config": {}}
        self.mod.MEM0_CONFIG["embedder"] = {"provider": "ollama", "config": {}}
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertTrue(self.mod.mem0_hooks_enabled())

    def test_openai_embedder_requires_key_in_config_or_env(self):
        self.mod.MEM0_CONFIG["llm"] = {"provider": "ollama", "config": {}}
        self.mod.MEM0_CONFIG["embedder"] = {"provider": "openai", "config": {"api_key": ""}}
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertFalse(self.mod.mem0_hooks_enabled())
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-env"}, clear=True):
            self.assertTrue(self.mod.mem0_hooks_enabled())
        self.mod.MEM0_CONFIG["embedder"] = {"provider": "openai", "config": {"api_key": "sk-cfg"}}
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertTrue(self.mod.mem0_hooks_enabled())

    def test_openai_embedder_whitespace_config_key_shadows_env(self):
        # Current behavior: truthy whitespace short-circuits `or os.environ.get(...)`
        # before `.strip()`, returning False even when OPENAI_API_KEY is set.
        self.mod.MEM0_CONFIG["llm"] = {"provider": "ollama", "config": {}}
        self.mod.MEM0_CONFIG["embedder"] = {"provider": "openai", "config": {"api_key": "   "}}
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-env"}, clear=True):
            self.assertFalse(self.mod.mem0_hooks_enabled())

    def test_non_ollama_llm_requires_api_key(self):
        self.mod.MEM0_CONFIG["llm"] = {"provider": "openai", "config": {"api_key": ""}}
        self.mod.MEM0_CONFIG["embedder"] = {"provider": "ollama", "config": {}}
        self.assertFalse(self.mod.mem0_hooks_enabled())

        self.mod.MEM0_CONFIG["llm"] = {"provider": "openai", "config": {"api_key": "sk-llm"}}
        self.assertTrue(self.mod.mem0_hooks_enabled())

    def test_other_embedder_provider_checks_only_config_api_key(self):
        self.mod.MEM0_CONFIG["llm"] = {"provider": "ollama", "config": {}}
        self.mod.MEM0_CONFIG["embedder"] = {"provider": "cohere", "config": {}}
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-env"}, clear=True):
            self.assertFalse(self.mod.mem0_hooks_enabled())
        self.mod.MEM0_CONFIG["embedder"] = {"provider": "cohere", "config": {"api_key": "co-key"}}
        self.assertTrue(self.mod.mem0_hooks_enabled())


if __name__ == "__main__":
    unittest.main()
