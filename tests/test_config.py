"""Tests for user-scoped config storage, validation, and secret isolation."""
from __future__ import annotations

import os
import stat
import tempfile
import unittest
from pathlib import Path

from plugins.coppr_kicad.config import (
    ConfigError,
    CopprConfig,
    ENV_CONFIG_PATH,
    default_config_path,
    load_config,
    mask_api_key,
    save_config,
    validate_api_url,
    validate_lib_name,
)


class ConfigTests(unittest.TestCase):
    def test_save_and_load_roundtrip_atomic(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "coppr-kicad" / "config.json"
            cfg = CopprConfig(
                api_url="https://api.copprlab.com/",
                api_key="cpr_test_secret_1234567890abcdef",
                copper_cli_path="/usr/local/bin/copper",
                default_lib_name="coppr_custom",
                request_timeout_s=45.0,
            )
            saved = save_config(cfg, cfg_path)
            self.assertEqual(saved, cfg_path)
            self.assertTrue(cfg_path.is_file())

            if os.name != "nt":
                mode = stat.S_IMODE(cfg_path.stat().st_mode)
                self.assertEqual(mode, 0o600)

            loaded = load_config(cfg_path, strict=True)
            self.assertEqual(loaded.api_url, "https://api.copprlab.com")
            self.assertEqual(loaded.api_key, "cpr_test_secret_1234567890abcdef")
            self.assertEqual(loaded.copper_cli_path, "/usr/local/bin/copper")
            self.assertEqual(loaded.default_lib_name, "coppr_custom")
            self.assertEqual(loaded.request_timeout_s, 45.0)

            # Ensure no stray temp files remain
            leftovers = list(cfg_path.parent.glob("*.tmp"))
            self.assertEqual(leftovers, [])

    def test_url_validation_allows_https_and_loopback_rejects_remote_http(self) -> None:
        self.assertEqual(validate_api_url("https://api.copprlab.com/"), "https://api.copprlab.com")
        self.assertEqual(validate_api_url("http://127.0.0.1:8080/"), "http://127.0.0.1:8080")
        self.assertEqual(validate_api_url("http://localhost:9000"), "http://localhost:9000")
        self.assertEqual(validate_api_url("http://[::1]:8080"), "http://[::1]:8080")

        for bad in (
            "http://api.copprlab.com",
            "http://example.com:8080",
            "ftp://api.copprlab.com",
            "file:///etc/passwd",
            "https://user:pass@api.copprlab.com",
            "https://api.copprlab.com?foo=bar",
        ):
            with self.assertRaises(ConfigError, msg=f"Expected ConfigError for {bad}"):
                validate_api_url(bad)

    def test_lib_name_validation(self) -> None:
        self.assertEqual(validate_lib_name("coppr"), "coppr")
        self.assertEqual(validate_lib_name("my_parts-v2.1"), "my_parts-v2.1")
        self.assertEqual(validate_lib_name(""), "coppr")
        for bad in ("../escape", "bad/name", "has space", ":colon"):
            with self.assertRaises(ConfigError):
                validate_lib_name(bad)

    def test_mask_api_key_and_safe_summary(self) -> None:
        key = "cpr_abcdefghijklmnopqrstuvwxyz1234567890"
        masked = mask_api_key(key)
        self.assertTrue(masked.startswith("cpr_abcd"))
        self.assertTrue(masked.endswith("7890"))
        self.assertNotIn("ijklmnop", masked)

        cfg = CopprConfig(api_key=key)
        summary = cfg.safe_summary()
        self.assertEqual(summary["api_key"], masked)

    def test_default_path_never_uses_project_cwd(self) -> None:
        with tempfile.TemporaryDirectory() as proj_dir:
            old_env = os.environ.pop(ENV_CONFIG_PATH, None)
            try:
                path = default_config_path()
                self.assertFalse(str(path.resolve()).startswith(str(Path(proj_dir).resolve())))
            finally:
                if old_env is not None:
                    os.environ[ENV_CONFIG_PATH] = old_env

    def test_corrupt_config_graceful_vs_strict(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad_path = Path(tmp) / "config.json"
            bad_path.write_text("{not valid json", encoding="utf-8")
            default_cfg = load_config(bad_path, strict=False)
            self.assertEqual(default_cfg.api_url, "https://api.copprlab.com")
            with self.assertRaises(ConfigError):
                load_config(bad_path, strict=True)


if __name__ == "__main__":
    unittest.main()
