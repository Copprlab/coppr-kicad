"""Tests for the deterministic KiCad PCM v1 repository builder (scripts/build_pcm_repo.py)."""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import struct
import tempfile
import unittest
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from scripts import build_pcm, build_pcm_repo

ROOT = Path(__file__).resolve().parent.parent
EXPECTED_V130_SHA256 = "3fc53a269b4b8ffd57cfda2e7bbd5e6b422ac06e3fade40f3fa10dce90db5974"
EXPECTED_V121_SHA256 = "d3b32bb3985da2f4bb9dd894889b617e71529b14327e35fd9f07e628b14a1213"
EXPECTED_V120_SHA256 = "3687f54e3661f1b5ba7f9522a4100bd8f7fc0cc91520b5793ddb09ab680f94d9"
EXPECTED_V110_SHA256 = "bb1c6812ce3eeb98d47797ea43cffcf197b6e327a88a07a9662281b67ba6e0b0"
EXPECTED_V100_SHA256 = "3146eb60e9b750b8ed82f9f575dfc8c8d3c44800823df1e015f17bcbc00860bb"
UTC_TIME_RE = re.compile(r"^2\d\d\d-\d\d-\d\d \d\d:\d\d:\d\d$")


class BuildPcmRepoTests(unittest.TestCase):
    def test_build_is_deterministic_and_hashes_match_exactly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_a = Path(tmp) / "run_a"
            out_b = Path(tmp) / "run_b"

            summary_a = build_pcm_repo.build_pcm_repo(out_a)
            summary_b = build_pcm_repo.build_pcm_repo(out_b)

            for fname in ("repository.json", "packages.json", "resources.zip"):
                bytes_a = (out_a / fname).read_bytes()
                bytes_b = (out_b / fname).read_bytes()
                self.assertEqual(bytes_a, bytes_b, f"{fname} must be byte-identical across runs")

            self.assertEqual(
                summary_a["repository_json"]["sha256"],
                summary_b["repository_json"]["sha256"],
            )
            self.assertEqual(
                summary_a["packages_json"]["sha256"],
                summary_b["packages_json"]["sha256"],
            )
            self.assertEqual(
                summary_a["resources_zip"]["sha256"],
                summary_b["resources_zip"]["sha256"],
            )

            # LF line endings only in generated JSON files
            for fname in ("repository.json", "packages.json"):
                self.assertNotIn(b"\r\n", (out_a / fname).read_bytes(), fname)

    def test_generated_repository_packages_and_resources_conform_to_kicad_pcm_v1(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "pcm-repo"
            build_pcm_repo.build_pcm_repo(out_dir)

            repo_bytes = (out_dir / "repository.json").read_bytes()
            pkg_bytes = (out_dir / "packages.json").read_bytes()
            res_bytes = (out_dir / "resources.zip").read_bytes()

            repo = json.loads(repo_bytes.decode("utf-8"))
            self.assertEqual(
                repo["$schema"],
                "https://go.kicad.org/pcm/schemas/v1#/definitions/Repository",
            )
            self.assertEqual(repo["name"], "Coppr Official KiCad Repository")
            self.assertEqual(
                repo["maintainer"],
                {
                    "name": "Coppr",
                    "contact": {
                        "web": "https://copprlab.com",
                        "email": "support@copprlab.com",
                    },
                },
            )

            # Exact hash & URL checks for packages.json and resources.zip
            self.assertEqual(repo["packages"]["url"], "https://copprlab.com/kicad/packages.json")
            self.assertEqual(repo["packages"]["sha256"], hashlib.sha256(pkg_bytes).hexdigest())
            self.assertRegex(repo["packages"]["update_time_utc"], UTC_TIME_RE)
            self.assertIsInstance(repo["packages"]["update_timestamp"], int)
            self.assertEqual(
                datetime.fromtimestamp(repo["packages"]["update_timestamp"], tz=timezone.utc).strftime(
                    "%Y-%m-%d %H:%M:%S"
                ),
                repo["packages"]["update_time_utc"],
            )

            self.assertEqual(repo["resources"]["url"], "https://copprlab.com/kicad/resources.zip")
            self.assertEqual(repo["resources"]["sha256"], hashlib.sha256(res_bytes).hexdigest())
            self.assertRegex(repo["resources"]["update_time_utc"], UTC_TIME_RE)
            self.assertIsInstance(repo["resources"]["update_timestamp"], int)
            self.assertEqual(
                datetime.fromtimestamp(repo["resources"]["update_timestamp"], tz=timezone.utc).strftime(
                    "%Y-%m-%d %H:%M:%S"
                ),
                repo["resources"]["update_time_utc"],
            )

            # packages.json content
            packages_doc = json.loads(pkg_bytes.decode("utf-8"))
            self.assertEqual(list(packages_doc.keys()), ["packages"])
            self.assertEqual(len(packages_doc["packages"]), 1)
            pkg = packages_doc["packages"][0]
            self.assertEqual(pkg["$schema"], "https://go.kicad.org/pcm/schemas/v1")
            self.assertEqual(pkg["identifier"], "com.copprlab.kicad")
            self.assertEqual(pkg["type"], "plugin")

            versions = {v["version"]: v for v in pkg["versions"]}
            self.assertIn("1.3.0", versions)
            self.assertIn("1.2.1", versions)
            self.assertIn("1.2.0", versions)
            self.assertIn("1.1.0", versions)
            self.assertIn("1.0.0", versions)
            self.assertEqual(versions["1.3.0"]["download_sha256"], EXPECTED_V130_SHA256)
            self.assertEqual(
                versions["1.3.0"]["download_url"],
                "https://github.com/Copprlab/coppr-kicad/releases/download/v1.3.0/coppr-kicad-1.3.0-pcm.zip",
            )
            self.assertEqual(versions["1.3.0"]["download_size"], 155874)
            self.assertEqual(versions["1.3.0"]["install_size"], 575212)
            self.assertEqual(versions["1.2.1"]["download_sha256"], EXPECTED_V121_SHA256)
            self.assertEqual(
                versions["1.2.1"]["download_url"],
                "https://github.com/Copprlab/coppr-kicad/releases/download/v1.2.1/coppr-kicad-1.2.1-pcm.zip",
            )
            self.assertEqual(versions["1.2.1"]["download_size"], 119096)
            self.assertEqual(versions["1.2.1"]["install_size"], 464024)
            self.assertEqual(versions["1.2.0"]["download_sha256"], EXPECTED_V120_SHA256)
            self.assertEqual(
                versions["1.2.0"]["download_url"],
                "https://github.com/Copprlab/coppr-kicad/releases/download/v1.2.0/coppr-kicad-1.2.0-pcm.zip",
            )
            self.assertEqual(versions["1.2.0"]["download_size"], 87570)
            self.assertEqual(versions["1.2.0"]["install_size"], 323686)
            self.assertEqual(versions["1.1.0"]["download_sha256"], EXPECTED_V110_SHA256)
            self.assertEqual(
                versions["1.1.0"]["download_url"],
                "https://github.com/Copprlab/coppr-kicad/releases/download/v1.1.0/coppr-kicad-1.1.0-pcm.zip",
            )
            self.assertEqual(versions["1.1.0"]["download_size"], 58492)
            self.assertEqual(versions["1.1.0"]["install_size"], 202668)

            self.assertEqual(versions["1.0.0"]["download_sha256"], EXPECTED_V100_SHA256)
            self.assertEqual(
                versions["1.0.0"]["download_url"],
                "https://github.com/Copprlab/coppr-kicad/releases/download/v1.0.0/coppr-kicad-1.0.0-pcm.zip",
            )
            self.assertEqual(versions["1.0.0"]["download_size"], 50914)
            self.assertEqual(versions["1.0.0"]["install_size"], 171459)

            # resources.zip structure and icon bytes
            src_icon = (ROOT / "pcm-registry" / "com.copprlab.kicad" / "icon.png").read_bytes()
            with zipfile.ZipFile(out_dir / "resources.zip", "r") as zf:
                self.assertIsNone(zf.testzip())
                self.assertEqual(zf.namelist(), ["com.copprlab.kicad/icon.png"])
                archived_icon = zf.read("com.copprlab.kicad/icon.png")
                self.assertEqual(archived_icon, src_icon)
                w, h = struct.unpack(">II", archived_icon[16:24])
                self.assertEqual((w, h), (64, 64))

    def test_latest_package_build_matches_repository_metadata_sha256(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pkg_a = build_pcm.build_pcm(Path(tmp) / "pkg_a")
            pkg_b = build_pcm.build_pcm(Path(tmp) / "pkg_b")
            self.assertEqual(pkg_a["version"], "2.0.0")
            self.assertEqual(pkg_b["version"], "2.0.0")
            self.assertEqual(pkg_a["runtime"], "ipc")
            self.assertRegex(pkg_a["download_sha256"], r"^[a-f0-9]{64}$")
            self.assertEqual(pkg_a["download_sha256"], pkg_b["download_sha256"])
            self.assertEqual(pkg_a["download_size"], pkg_b["download_size"])
            self.assertEqual(pkg_a["install_size"], pkg_b["install_size"])
            self.assertGreater(pkg_a["download_size"], 5000)
            self.assertGreater(pkg_a["install_size"], pkg_a["download_size"])

            # Frozen v1.3.0 PCM registry remains untouched while MR !789 is open
            repo_out = Path(tmp) / "repo"
            build_pcm_repo.build_pcm_repo(repo_out)
            packages_doc = json.loads((repo_out / "packages.json").read_text(encoding="utf-8"))
            latest = packages_doc["packages"][0]["versions"][0]
            self.assertEqual(latest["version"], "1.3.0")
            self.assertEqual(latest["download_sha256"], EXPECTED_V130_SHA256)
            self.assertEqual(latest["download_size"], 155874)
            self.assertEqual(latest["install_size"], 575212)

    def test_explicit_timestamp_and_base_url_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "custom"
            build_pcm_repo.build_pcm_repo(
                out_dir,
                base_url="https://example.com/custom-kicad///",
                timestamp=1796400000,
            )
            repo = json.loads((out_dir / "repository.json").read_text(encoding="utf-8"))
            self.assertEqual(repo["packages"]["url"], "https://example.com/custom-kicad/packages.json")
            self.assertEqual(repo["resources"]["url"], "https://example.com/custom-kicad/resources.zip")
            self.assertEqual(repo["packages"]["update_timestamp"], 1796400000)
            self.assertEqual(repo["packages"]["update_time_utc"], "2026-12-04 16:00:00")
            self.assertEqual(repo["resources"]["update_timestamp"], 1796400000)
            self.assertEqual(repo["resources"]["update_time_utc"], "2026-12-04 16:00:00")

    def test_validation_rejects_corrupt_inputs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)

            # 1. Pre-2000 timestamp rejected
            with self.assertRaises(ValueError):
                build_pcm_repo.build_pcm_repo(base / "out_old_ts", timestamp=100)

            # 2. Bad icon (not a PNG)
            reg_bad_icon = base / "reg_bad_icon"
            shutil.copytree(ROOT / "pcm-registry", reg_bad_icon)
            (reg_bad_icon / "com.copprlab.kicad" / "icon.png").write_bytes(b"not a png")
            with self.assertRaises(ValueError):
                build_pcm_repo.build_pcm_repo(base / "out_bad_icon", registry_dir=reg_bad_icon)

            # 3. Bad SHA-256 in metadata.json
            reg_bad_sha = base / "reg_bad_sha"
            shutil.copytree(ROOT / "pcm-registry", reg_bad_sha)
            meta_file = reg_bad_sha / "com.copprlab.kicad" / "metadata.json"
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
            meta["versions"][0]["download_sha256"] = "not-a-valid-sha"
            meta_file.write_text(json.dumps(meta), encoding="utf-8")
            with self.assertRaises(ValueError):
                build_pcm_repo.build_pcm_repo(base / "out_bad_sha", registry_dir=reg_bad_sha)

            # 4. Identifier directory mismatch
            reg_bad_id = base / "reg_bad_id"
            shutil.copytree(ROOT / "pcm-registry", reg_bad_id)
            (reg_bad_id / "com.copprlab.kicad").rename(reg_bad_id / "com.copprlab.other")
            with self.assertRaises(ValueError):
                build_pcm_repo.build_pcm_repo(base / "out_bad_id", registry_dir=reg_bad_id)


if __name__ == "__main__":
    unittest.main()
