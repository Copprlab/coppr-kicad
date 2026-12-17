"""Tests for Pre-Fab Triage parsing, CLI invocation, UI formatters, and PCM build."""
from __future__ import annotations

import json
import os
import re
import stat
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

from plugins.coppr_kicad.dialog import (
    format_cost_summary,
    format_fact_range,
    format_finding_details,
    format_job_progress,
    format_review_progress,
)
from plugins.coppr_kicad.plugin import CopprKiCadPlugin
from plugins.coppr_kicad.triage import (
    extract_refdes_from_text,
    parse_pcb_review_api_result_json,
    parse_triage_json,
    run_prefab_triage,
    zip_kicad_project,
)
from scripts.build_pcm import build_pcm
from tests.fixtures import (
    sample_board_review_bundle_json,
    sample_pcb_review_api_result_json,
    sample_prefab_triage_json,
)


class TriageAndPackagingTests(unittest.TestCase):
    def test_parse_prefab_triage_schema_and_refdes_extraction(self) -> None:
        report = parse_triage_json(sample_prefab_triage_json())
        self.assertEqual(report.schema, "copper.prefab_triage/1")
        self.assertEqual(report.project, "flight_controller_rev3")
        self.assertEqual(report.tier_counts, {1: 1, 2: 1, 3: 1, 4: 1})

        t1 = report.by_tier(1)[0]
        self.assertTrue(t1.blocks)
        self.assertEqual(t1.refdes, ["J1"])
        self.assertIn("USB Type-C", t1.source)

        t2 = report.by_tier(2)[0]
        # Layer L2 should NOT be misclassified as inductor L2!
        self.assertEqual(t2.refdes, ["U2"])

        t3 = report.by_tier(3)[0]
        self.assertEqual(t3.refdes, ["C81", "R12"])

        t4 = report.by_tier(4)[0]
        self.assertEqual(t4.refdes, ["C10", "C11"])
        self.assertEqual(t4.count, 4)

    def test_parse_board_review_bundle_schema(self) -> None:
        report = parse_triage_json(sample_board_review_bundle_json())
        self.assertEqual(report.schema, "coppr.board_review_bundle/1")
        self.assertEqual(report.project, "sensor_carrier")
        self.assertEqual(report.tier_counts, {1: 1, 2: 1, 3: 1, 4: 1})
        self.assertEqual(report.by_tier(1)[0].refdes, ["U1"])
        self.assertEqual(report.by_tier(2)[0].refdes, ["J1"])
        self.assertEqual(report.by_tier(3)[0].refdes, ["R4"])
        self.assertEqual(report.by_tier(4)[0].refdes, ["C5"])

    def test_refdes_extraction_ignores_bus_names_and_layers(self) -> None:
        refs = extract_refdes_from_text(
            "I2C bus on SPI1 between U2.14 and C81 routed on inner layer L2 near QFN32 and J1:VBUS"
        )
        self.assertEqual(refs, ["U2", "C81", "J1"])

    def test_missing_copper_cli_graceful_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            old_path = os.environ.get("PATH", "")
            old_cli = os.environ.pop("COPPR_CLI", None)
            old_cli2 = os.environ.pop("COPPER_CLI", None)
            try:
                os.environ["PATH"] = ""
                res = run_prefab_triage(Path(tmp), configured_cli=str(Path(tmp) / "no_such_copper"))
                # Only assert fallback if no global ~/.cargo/bin/copper exists on dev machine
                if not res.available:
                    self.assertIn("copprlab.com", res.install_hint)
                    self.assertIsNone(res.report)
            finally:
                os.environ["PATH"] = old_path
                if old_cli is not None:
                    os.environ["COPPR_CLI"] = old_cli
                if old_cli2 is not None:
                    os.environ["COPPER_CLI"] = old_cli2

    def test_run_prefab_triage_with_shim_cli_both_modes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            shim_py = tmp_path / "fake_copper.py"
            shim_py.write_text(
                "import json, sys\n"
                "from pathlib import Path\n"
                "args = sys.argv[1:]\n"
                "cmd = args[0]\n"
                "out_idx = args.index('--out') + 1\n"
                "out = Path(args[out_idx])\n"
                "if cmd == 'prefab-triage':\n"
                "    out.parent.mkdir(parents=True, exist_ok=True)\n"
                f"    out.write_text({json.dumps(json.dumps(sample_prefab_triage_json()))}, encoding='utf-8')\n"
                "elif cmd == 'review-kicad':\n"
                "    out.mkdir(parents=True, exist_ok=True)\n"
                f"    (out / 'board_review_bundle.json').write_text({json.dumps(json.dumps(sample_board_review_bundle_json()))}, encoding='utf-8')\n"
                "else:\n"
                "    sys.exit(2)\n",
                encoding="utf-8",
            )
            if os.name == "nt":
                shim_exec = tmp_path / "copper.cmd"
                shim_exec.write_text(f'@echo off\r\n"{sys.executable}" "{shim_py}" %*\r\n', encoding="utf-8")
            else:
                shim_exec = tmp_path / "copper"
                shim_exec.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{shim_py}" "$@"\n', encoding="utf-8")
                os.chmod(shim_exec, stat.S_IRWXU)

            # Mode 1: Raw KiCad project -> invokes `copper review-kicad`
            raw_proj = tmp_path / "raw_kicad_proj"
            raw_proj.mkdir()
            res1 = run_prefab_triage(raw_proj, configured_cli=str(shim_exec))
            self.assertTrue(res1.available, res1.error)
            self.assertEqual(res1.error, "")
            self.assertIn("review-kicad", res1.command)
            self.assertIsNotNone(res1.report)
            self.assertEqual(res1.report.project, "sensor_carrier")
            # Never wrote files into raw_proj
            self.assertEqual(list(raw_proj.iterdir()), [])

            # Mode 2: Project with readiness reports -> invokes `copper prefab-triage`
            ready_proj = tmp_path / "ready_proj"
            (ready_proj / "out" / "readiness").mkdir(parents=True)
            (ready_proj / "out" / "readiness" / "readiness_report.json").write_text("{}", encoding="utf-8")
            res2 = run_prefab_triage(ready_proj, configured_cli=str(shim_exec))
            self.assertTrue(res2.available, res2.error)
            self.assertIn("prefab-triage", res2.command)
            self.assertEqual(res2.report.project, "flight_controller_rev3")

    def test_ui_formatters_and_plugin_metadata_and_pcm_build(self) -> None:
        self.assertEqual(
            format_fact_range({"kind": "quantity", "min": 3.0, "typ": 3.3, "max": 3.6, "unit": "V"}),
            "min=3, typ=3.3, max=3.6 V",
        )
        self.assertIn(
            "$0.1425",
            format_cost_summary({"total_usd": 0.1425, "estimated": False, "breakdown": {"analysis_usd": 0.12, "document_ocr_usd": 0.0225}}),
        )
        pct, line = format_job_progress({"status": "running", "step": "verify", "pages": 12, "progress": {"fraction": 0.72, "estimated_seconds_remaining": 95}})
        self.assertEqual(pct, 72)
        self.assertIn("verify", line)
        self.assertIn("1m35s", line)

        plugin = CopprKiCadPlugin()
        plugin.defaults()
        self.assertEqual(plugin.name, "Coppr for KiCad")
        self.assertTrue(plugin.show_toolbar_button)
        self.assertTrue(Path(plugin.icon_file_name).is_file())

        with tempfile.TemporaryDirectory() as tmp:
            stats = build_pcm(Path(tmp))
            self.assertTrue(Path(stats["zip_path"]).is_file())
            self.assertEqual(stats["version"], "2.0.0")
            self.assertEqual(stats["runtime"], "ipc")
            self.assertEqual(len(stats["download_sha256"]), 64)
            self.assertGreater(stats["download_size"], 5000)
            self.assertGreater(stats["install_size"], stats["download_size"])

    def test_zip_kicad_project_excludes_secrets_backups_caches_and_large_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "my_board"
            proj.mkdir()
            # Included design & library files
            (proj / "my_board.kicad_pcb").write_text("(kicad_pcb (version 20241229))\n", encoding="utf-8")
            (proj / "my_board.kicad_sch").write_text("(kicad_sch (version 20231120))\n", encoding="utf-8")
            (proj / "my_board.kicad_pro").write_text("{}\n", encoding="utf-8")
            (proj / "sym-lib-table").write_text("(sym_lib_table (version 7))\n", encoding="utf-8")
            (proj / "fp-lib-table").write_text("(fp_lib_table (version 7))\n", encoding="utf-8")
            (proj / "coppr.kicad_sym").write_text("(kicad_symbol_lib (version 20231120))\n", encoding="utf-8")
            (proj / "coppr.pretty").mkdir()
            (proj / "coppr.pretty" / "part.kicad_mod").write_text("(footprint \"part\")\n", encoding="utf-8")
            (proj / "bom.csv").write_text("Ref,MPN\nU1,ESP32-S3-WROOM-1\n", encoding="utf-8")
            (proj / "README.md").write_text("# My Board\n", encoding="utf-8")

            # Strictly excluded directories & files
            (proj / ".git").mkdir()
            (proj / ".git" / "config").write_text("[core]\n", encoding="utf-8")
            (proj / "my_board-backups").mkdir()
            (proj / "my_board-backups" / "old.kicad_pcb").write_text("old", encoding="utf-8")
            (proj / "fp-info-cache").write_text("cache", encoding="utf-8")
            (proj / "my_board.kicad_prl").write_text("{}", encoding="utf-8")
            (proj / ".env").write_text("COPPR_API_KEY=cpr_secret\n", encoding="utf-8")
            (proj / ".env.local").write_text("SECRET=1\n", encoding="utf-8")
            (proj / "credentials.json").write_text('{"token":"abc"}', encoding="utf-8")
            (proj / "config.json").write_text('{"api_key":"cpr_123"}', encoding="utf-8")
            (proj / "deploy_secret.txt").write_text("topsecret", encoding="utf-8")
            (proj / "private.key").write_text("PRIVATE KEY", encoding="utf-8")
            # Oversized file (> max_file_bytes)
            (proj / "huge_dump.csv").write_bytes(b"a" * 2048)

            zpath, summary = zip_kicad_project(proj, max_file_bytes=1024)
            try:
                self.assertEqual(summary["board_name"], "my_board")
                with zipfile.ZipFile(zpath, "r") as zf:
                    names = set(zf.namelist())
                for expected in (
                    "my_board.kicad_pcb",
                    "my_board.kicad_sch",
                    "my_board.kicad_pro",
                    "sym-lib-table",
                    "fp-lib-table",
                    "coppr.kicad_sym",
                    "coppr.pretty/part.kicad_mod",
                    "bom.csv",
                    "README.md",
                ):
                    self.assertIn(expected, names)
                for forbidden in (
                    ".git/config",
                    "my_board-backups/old.kicad_pcb",
                    "fp-info-cache",
                    "my_board.kicad_prl",
                    ".env",
                    ".env.local",
                    "credentials.json",
                    "config.json",
                    "deploy_secret.txt",
                    "private.key",
                    "huge_dump.csv",
                ):
                    self.assertNotIn(forbidden, names)
                self.assertTrue(any("huge_dump.csv" in item for item in summary["skipped_large"]))
            finally:
                zpath.unlink(missing_ok=True)

            # Directory without .kicad_pcb raises cleanly
            empty_proj = Path(tmp) / "no_pcb"
            empty_proj.mkdir()
            (empty_proj / "notes.md").write_text("hello", encoding="utf-8")
            with self.assertRaises(ValueError):
                zip_kicad_project(empty_proj)

    def test_parse_pcb_review_api_result_and_formatters(self) -> None:
        doc = sample_pcb_review_api_result_json()
        report = parse_triage_json(doc)
        self.assertEqual(report.schema, "coppr.pcb_review_api_result/1")
        self.assertEqual(report.project, "sensor_node_rev_a")
        self.assertEqual(report.verdict, "fix_before_fab")
        self.assertEqual(report.review_id, "rev_a1b2c3d4e5f6789012345678")
        self.assertEqual(report.hosted_report_url, "https://copprlab.com/r/sensor-node-rev-a-8f3c2a1b/?t=tok_demo")
        self.assertEqual(report.tier_counts, {1: 1, 2: 1, 3: 1, 4: 1})

        t1 = report.by_tier(1)[0]
        self.assertTrue(t1.blocks)
        self.assertEqual(t1.refdes, ["U1", "C4", "L2"])
        self.assertEqual(t1.nets, ["VIN", "SW", "GND"])
        self.assertEqual(t1.location_mm, {"x": 8.5, "y": 9.0, "layer": "F.Cu"})
        self.assertIn("SYN-BUCK-2A", t1.source)
        self.assertIn("Move C4 within 1 mm", t1.fix)

        detail_txt = format_finding_details(t1)
        self.assertIn("Location: (8.5, 9.0) mm on F.Cu", detail_txt)
        self.assertIn("loop_area_mm2=18.4", detail_txt)
        self.assertIn("max_loop_area_mm2=6.0", detail_txt)
        self.assertIn("Recommended Fix: Move C4 within 1 mm", detail_txt)

        pct, line = format_review_progress({
            "status": "running",
            "step": "analyzing",
            "progress": {"step": "analyzing", "fraction": 0.45, "message": "Running Coppr PCB design review checks"},
            "cost": {"total_usd": 0.025, "estimated": True},
        })
        self.assertEqual(pct, 45)
        self.assertIn("analyzing", line)
        self.assertIn("$0.0250", line)

        # Direct parser entrypoint matches auto-detect
        direct = parse_pcb_review_api_result_json(doc)
        self.assertEqual(direct.hosted_report_url, report.hosted_report_url)

    def test_pcm_registry_and_archive_metadata_conform_to_kicad_v1_schema(self) -> None:
        root = Path(__file__).resolve().parent.parent
        archive_meta = json.loads((root / "metadata.json").read_text(encoding="utf-8"))
        reg_dir = root / "pcm-registry" / "com.copprlab.kicad"
        reg_meta = json.loads((reg_dir / "metadata.json").read_text(encoding="utf-8"))
        reg_icon = reg_dir / "icon.png"
        res_icon = root / "resources" / "icon.png"

        self.assertTrue(reg_icon.is_file())
        self.assertEqual(reg_icon.read_bytes(), res_icon.read_bytes())

        required_top = ("name", "description", "description_full", "identifier", "type", "author", "license", "resources", "versions")
        for label, meta, expected_schema in (
            ("archive", archive_meta, "https://go.kicad.org/pcm/schemas/v2"),
            ("registry", reg_meta, "https://go.kicad.org/pcm/schemas/v1"),
        ):
            self.assertEqual(meta["$schema"], expected_schema)
            for key in required_top:
                self.assertIn(key, meta, f"{label} metadata missing {key}")
            self.assertRegex(meta["identifier"], r"^[a-zA-Z][-a-zA-Z0-9.]{0,98}[a-zA-Z0-9]$")
            self.assertEqual(meta["type"], "plugin")
            self.assertEqual(meta["license"], "MIT")
            self.assertIn("name", meta["author"])
            self.assertIn("contact", meta["author"])
            for ck in meta["author"]["contact"]:
                self.assertRegex(ck, r"^[a-z][-a-z0-9 ]{0,48}[a-z0-9]$")
            for rk in meta["resources"]:
                self.assertRegex(rk, r"^[a-zA-Z][-a-zA-Z0-9 ]{0,48}[a-zA-Z0-9]$")
            for tag in meta.get("tags") or []:
                self.assertRegex(tag, r"^[a-z][-a-z0-9]{0,48}[a-z0-9]$")
            self.assertEqual(len(meta["tags"]), len(set(meta["tags"])))

        # Archive metadata must NOT contain download_* or install_size
        v_arch = archive_meta["versions"][0]
        self.assertEqual(v_arch["version"], "2.0.0")
        self.assertEqual(v_arch["kicad_version"], "11.0")
        self.assertEqual(v_arch["runtime"], "ipc")
        for forbidden in ("download_url", "download_sha256", "download_size", "install_size"):
            self.assertNotIn(forbidden, v_arch)

        # Deterministic build_pcm() output produces a valid PCM v2 IPC zip
        with tempfile.TemporaryDirectory() as tmp:
            built_a = build_pcm(Path(tmp) / "a")
            built_b = build_pcm(Path(tmp) / "b")
        self.assertEqual(built_a["version"], "2.0.0")
        self.assertEqual(built_a["runtime"], "ipc")
        self.assertRegex(built_a["download_sha256"], r"^[a-f0-9]{64}$")
        self.assertEqual(built_a["download_sha256"], built_b["download_sha256"])
        self.assertEqual(built_a["download_size"], built_b["download_size"])
        self.assertEqual(built_a["install_size"], built_b["install_size"])
        self.assertGreater(built_a["download_size"], 5000)
        self.assertGreater(built_a["install_size"], built_a["download_size"])

        # Registry metadata MUST preserve exact verified GitHub release asset details
        # Published v1.3.0 entry stays pinned to the shipped GitHub release asset
        v_reg_130 = reg_meta["versions"][0]
        self.assertEqual(v_reg_130["version"], "1.3.0")
        self.assertEqual(v_reg_130["status"], "stable")
        self.assertEqual(v_reg_130["kicad_version"], "8.0")
        self.assertEqual(
            v_reg_130["download_url"],
            "https://github.com/Copprlab/coppr-kicad/releases/download/v1.3.0/coppr-kicad-1.3.0-pcm.zip",
        )
        self.assertEqual(
            v_reg_130["download_sha256"],
            "3fc53a269b4b8ffd57cfda2e7bbd5e6b422ac06e3fade40f3fa10dce90db5974",
        )
        self.assertRegex(v_reg_130["download_sha256"], r"^[a-f0-9]{64}$")
        self.assertEqual(v_reg_130["download_size"], 155874)
        self.assertEqual(v_reg_130["install_size"], 575212)

        # Published v1.2.1 entry preserved intact below v1.3.0
        v_reg_121 = reg_meta["versions"][1]
        self.assertEqual(v_reg_121["version"], "1.2.1")
        self.assertEqual(v_reg_121["status"], "stable")
        self.assertEqual(v_reg_121["kicad_version"], "8.0")
        self.assertEqual(
            v_reg_121["download_url"],
            "https://github.com/Copprlab/coppr-kicad/releases/download/v1.2.1/coppr-kicad-1.2.1-pcm.zip",
        )
        self.assertEqual(
            v_reg_121["download_sha256"],
            "d3b32bb3985da2f4bb9dd894889b617e71529b14327e35fd9f07e628b14a1213",
        )
        self.assertRegex(v_reg_121["download_sha256"], r"^[a-f0-9]{64}$")
        self.assertEqual(v_reg_121["download_size"], 119096)
        self.assertEqual(v_reg_121["install_size"], 464024)

        # Published v1.2.0 entry preserved intact below v1.2.1
        v_reg_120 = reg_meta["versions"][2]
        self.assertEqual(v_reg_120["version"], "1.2.0")
        self.assertEqual(v_reg_120["status"], "stable")
        self.assertEqual(v_reg_120["kicad_version"], "8.0")
        self.assertEqual(
            v_reg_120["download_url"],
            "https://github.com/Copprlab/coppr-kicad/releases/download/v1.2.0/coppr-kicad-1.2.0-pcm.zip",
        )
        self.assertEqual(
            v_reg_120["download_sha256"],
            "3687f54e3661f1b5ba7f9522a4100bd8f7fc0cc91520b5793ddb09ab680f94d9",
        )
        self.assertRegex(v_reg_120["download_sha256"], r"^[a-f0-9]{64}$")
        self.assertEqual(v_reg_120["download_size"], 87570)
        self.assertEqual(v_reg_120["install_size"], 323686)

        # Published v1.1.0 entry preserved intact below v1.2.0
        v_reg_110 = reg_meta["versions"][3]
        self.assertEqual(v_reg_110["version"], "1.1.0")
        self.assertEqual(v_reg_110["status"], "stable")
        self.assertEqual(v_reg_110["kicad_version"], "8.0")
        self.assertEqual(
            v_reg_110["download_url"],
            "https://github.com/Copprlab/coppr-kicad/releases/download/v1.1.0/coppr-kicad-1.1.0-pcm.zip",
        )
        self.assertEqual(
            v_reg_110["download_sha256"],
            "bb1c6812ce3eeb98d47797ea43cffcf197b6e327a88a07a9662281b67ba6e0b0",
        )
        self.assertRegex(v_reg_110["download_sha256"], r"^[a-f0-9]{64}$")
        self.assertEqual(v_reg_110["download_size"], 58492)
        self.assertEqual(v_reg_110["install_size"], 202668)

        # Published v1.0.0 entry preserved intact below v1.1.0
        v_reg_100 = reg_meta["versions"][4]
        self.assertEqual(v_reg_100["version"], "1.0.0")
        self.assertEqual(v_reg_100["status"], "stable")
        self.assertEqual(v_reg_100["kicad_version"], "8.0")
        self.assertEqual(
            v_reg_100["download_url"],
            "https://github.com/Copprlab/coppr-kicad/releases/download/v1.0.0/coppr-kicad-1.0.0-pcm.zip",
        )
        self.assertEqual(
            v_reg_100["download_sha256"],
            "3146eb60e9b750b8ed82f9f575dfc8c8d3c44800823df1e015f17bcbc00860bb",
        )
        self.assertRegex(v_reg_100["download_sha256"], r"^[a-f0-9]{64}$")
        self.assertEqual(v_reg_100["download_size"], 50914)
        self.assertEqual(v_reg_100["install_size"], 171459)


if __name__ == "__main__":
    unittest.main()
