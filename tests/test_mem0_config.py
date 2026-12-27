#!/usr/bin/env python3
"""Offline stdlib unit tests for .claude/hooks/mem0_config.py."""

from __future__ import annotations

import copy
import importlib.util
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
MODULE_PATH = REPO_ROOT / ".claude" / "hooks" / "mem0_config.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("mem0_config_test_mod", MODULE_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestMem0Config(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmpdir.name)
        env_patch = mock.patch.dict(
            os.environ,
            {
                "HOME": str(self.tmp),
                "HERMES_CONFIG_PATH": str(self.tmp / "missing_hermes.json"),
                "OPENAI_API_KEY": "",
                "MEM0_HOOKS_DEBUG": "",
            },
            clear=False,
        )
        env_patch.start()
        self.addCleanup(env_patch.stop)
        self.addCleanup(self._tmpdir.cleanup)
        self.mod = _load_module()
        self.base_cfg = copy.deepcopy(self.mod.MEM0_CONFIG)

    def tearDown(self) -> None:
        self.mod.MEM0_CONFIG = self.base_cfg

    def test_expand_env_vars_empty_and_literal(self) -> None:
        self.assertEqual(self.mod._expand_env_vars(""), "")
        self.assertEqual(self.mod._expand_env_vars("sk-literal"), "sk-literal")

    def test_expand_env_vars_expands_set_and_blanks_unset(self) -> None:
        with mock.patch.dict(os.environ, {"MY_TEST_KEY": "secret-123"}, clear=False):
            self.assertEqual(self.mod._expand_env_vars("$MY_TEST_KEY"), "secret-123")
            self.assertEqual(self.mod._expand_env_vars("${MY_TEST_KEY}"), "secret-123")
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("DEFINITELY_UNSET_VAR_XYZ", None)
            self.assertEqual(self.mod._expand_env_vars("$DEFINITELY_UNSET_VAR_XYZ"), "")
            self.assertEqual(self.mod._expand_env_vars("${DEFINITELY_UNSET_VAR_XYZ}"), "")

    def test_hermes_config_path_env_override_and_default(self) -> None:
        custom = self.tmp / "custom" / "hermes.json"
        with mock.patch.dict(os.environ, {"HERMES_CONFIG_PATH": str(custom)}, clear=False):
            self.assertEqual(self.mod._hermes_config_path(), custom)
        with mock.patch.dict(os.environ, {"HERMES_CONFIG_PATH": ""}, clear=False):
            self.assertEqual(
                self.mod._hermes_config_path(),
                Path.home() / ".hermes" / "hermes.json",
            )

    def test_normalize_embedder_block_invalid_and_empty_provider(self) -> None:
        self.assertIsNone(self.mod._normalize_embedder_block({}))
        self.assertIsNone(self.mod._normalize_embedder_block("not-a-dict"))  # type: ignore[arg-type]
        self.assertIsNone(self.mod._normalize_embedder_block({"provider": "   "}))

    def test_normalize_embedder_block_converts_camelcase_and_expands_env(self) -> None:
        with mock.patch.dict(os.environ, {"TEST_EMB_KEY": "emb-secret"}, clear=False):
            result = self.mod._normalize_embedder_block(
                {
                    "provider": " openai ",
                    "config": {
                        "apiKey": "$TEST_EMB_KEY",
                        "modelName": "text-embedding-3-small",
                        "embeddingDims": 768,
                        "ollamaBaseUrl": "http://localhost:11434",
                        "customKey": "keep",
                    },
                }
            )
        self.assertEqual(
            result,
            {
                "provider": "openai",
                "config": {
                    "api_key": "emb-secret",
                    "model_name": "text-embedding-3-small",
                    "embedding_dims": 768,
                    "ollama_base_url": "http://localhost:11434",
                    "customKey": "keep",
                },
            },
        )

    def test_normalize_embedder_block_handles_non_dict_config(self) -> None:
        result = self.mod._normalize_embedder_block({"provider": "ollama", "config": "bad"})
        self.assertEqual(result, {"provider": "ollama", "config": {}})

    def test_merge_from_fallback_mem0_json(self) -> None:
        hermes_dir = self.tmp / ".hermes"
        hermes_dir.mkdir(parents=True)
        (hermes_dir / "mem0.json").write_text(
            json.dumps(
                {
                    "embedder_model": "bge-m3",
                    "llm_model": "llama3:8b",
                    "ollama_base": "http://127.0.0.1:11435",
                    "embedder_dims": 1024,
                    "qdrant_host": "https://qdrant.local",
                    "qdrant_port": 6335,
                    "collection": "custom_mem0",
                }
            ),
            encoding="utf-8",
        )
        self.mod._merge_mem0_from_hermes_json()
        self.assertEqual(self.mod.MEM0_CONFIG["embedder"]["provider"], "ollama")
        self.assertEqual(self.mod.MEM0_CONFIG["embedder"]["config"]["model"], "bge-m3")
        self.assertEqual(self.mod.MEM0_CONFIG["embedder"]["config"]["embedding_dims"], 1024)
        self.assertEqual(self.mod.MEM0_CONFIG["llm"]["config"]["model"], "llama3:8b")
        self.assertEqual(
            self.mod.MEM0_CONFIG["vector_store"]["config"],
            {
                "host": "qdrant.local",
                "port": 6335,
                "collection_name": "custom_mem0",
                "embedding_model_dims": 1024,
            },
        )

    def test_merge_from_hermes_json_oss_block(self) -> None:
        hermes_file = self.tmp / "hermes.json"
        hermes_file.write_text(
            json.dumps(
                {
                    "plugins": {
                        "entries": {
                            "hermes-mem0": {
                                "config": {
                                    "oss": {
                                        "embedder": {
                                            "provider": "openai",
                                            "config": {
                                                "apiKey": "$TEST_OSS_KEY",
                                                "embeddingDims": 512,
                                            },
                                        },
                                        "vectorStore": {
                                            "config": {
                                                "host": "10.0.0.5",
                                                "port": "6340",
                                                "collectionName": "oss_col",
                                                "embeddingModelDims": "512",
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
            {"HERMES_CONFIG_PATH": str(hermes_file), "TEST_OSS_KEY": "oss-tok"},
            clear=False,
        ):
            self.mod._merge_mem0_from_hermes_json()

        self.assertEqual(self.mod.MEM0_CONFIG["embedder"]["config"]["api_key"], "oss-tok")
        self.assertEqual(self.mod.MEM0_CONFIG["embedder"]["config"]["embedding_dims"], 512)
        self.assertEqual(
            self.mod.MEM0_CONFIG["vector_store"]["config"],
            {
                "host": "10.0.0.5",
                "port": 6340,
                "collection_name": "oss_col",
                "embedding_model_dims": 512,
            },
        )

    def test_merge_from_hermes_json_skips_invalid_numeric_fields(self) -> None:
        hermes_file = self.tmp / "hermes.json"
        hermes_file.write_text(
            json.dumps(
                {
                    "plugins": {
                        "entries": {
                            "hermes-mem0": {
                                "config": {
                                    "oss": {
                                        "vector_store": {
                                            "config": {
                                                "port": "not-an-int",
                                                "embedding_model_dims": "bad",
                                                "collection_name": "valid_col",
                                            }
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        with mock.patch.dict(os.environ, {"HERMES_CONFIG_PATH": str(hermes_file)}, clear=False):
            self.mod._merge_mem0_from_hermes_json()
        vs = self.mod.MEM0_CONFIG["vector_store"]["config"]
        self.assertEqual(vs["port"], 6333)
        self.assertEqual(vs["embedding_model_dims"], 768)
        self.assertEqual(vs["collection_name"], "valid_col")

    def test_merge_from_hermes_json_malformed_logs_only_with_debug(self) -> None:
        hermes_file = self.tmp / "hermes.json"
        hermes_file.write_text("{not valid json", encoding="utf-8")
        stderr_silent = io.StringIO()
        with (
            mock.patch.dict(
                os.environ,
                {"HERMES_CONFIG_PATH": str(hermes_file), "MEM0_HOOKS_DEBUG": "0"},
                clear=False,
            ),
            mock.patch("sys.stderr", stderr_silent),
        ):
            self.mod._merge_mem0_from_hermes_json()
        self.assertEqual(stderr_silent.getvalue(), "")

        stderr_debug = io.StringIO()
        with (
            mock.patch.dict(
                os.environ,
                {"HERMES_CONFIG_PATH": str(hermes_file), "MEM0_HOOKS_DEBUG": "1"},
                clear=False,
            ),
            mock.patch("sys.stderr", stderr_debug),
        ):
            self.mod._merge_mem0_from_hermes_json()
        self.assertIn("Failed to merge hermes config", stderr_debug.getvalue())

    def test_mem0_hooks_enabled_cases(self) -> None:
        # Default: ollama LLM + openai embedder with no key -> False
        self.assertFalse(self.mod.mem0_hooks_enabled())

        # OpenAI embedder with env key -> True
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-env"}, clear=False):
            self.assertTrue(self.mod.mem0_hooks_enabled())

        # Ollama embedder needs no key -> True
        self.mod.MEM0_CONFIG["embedder"] = {"provider": "ollama", "config": {}}
        self.assertTrue(self.mod.mem0_hooks_enabled())

        # Non-ollama LLM without api_key -> False
        self.mod.MEM0_CONFIG["llm"] = {"provider": "openai", "config": {"api_key": "  "}}
        self.assertFalse(self.mod.mem0_hooks_enabled())

        # Non-ollama LLM with api_key + custom embedder with key -> True
        self.mod.MEM0_CONFIG["llm"] = {"provider": "openai", "config": {"api_key": "sk-llm"}}
        self.mod.MEM0_CONFIG["embedder"] = {"provider": "cohere", "config": {"api_key": "ck-1"}}
        self.assertTrue(self.mod.mem0_hooks_enabled())

        # Custom embedder without key -> False
        self.mod.MEM0_CONFIG["embedder"] = {"provider": "cohere", "config": {}}
        self.assertFalse(self.mod.mem0_hooks_enabled())


if __name__ == "__main__":
    unittest.main()
