"""Tests for Pre-Fab Triage parsing, CLI invocation, UI formatters, and PCM build."""
from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

from plugins.coppr_kicad.dialog import (
    format_cost_summary,
    format_fact_range,
    format_job_progress,
)
from plugins.coppr_kicad.plugin import CopprKiCadPlugin
from plugins.coppr_kicad.triage import (
    extract_refdes_from_text,
    parse_triage_json,
    run_prefab_triage,
)
from scripts.build_pcm import build_pcm
from tests.fixtures import sample_board_review_bundle_json, sample_prefab_triage_json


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
            self.assertEqual(len(stats["download_sha256"]), 64)
            self.assertGreater(stats["download_size"], 5000)
            self.assertGreater(stats["install_size"], stats["download_size"])


if __name__ == "__main__":
    unittest.main()
