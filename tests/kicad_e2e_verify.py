"""Real-KiCad end-to-end verification script for KiCad 9 (9.0.9) and KiCad 10 (10.0.8).

Runs inside official `kicad/kicad:9.0` or `kicad/kicad:10.0` Docker containers:
  - Test A: Generate `.kicad_sym` for 3 real Coppr Cloud parts (ESP32-S3-WROOM-1,
    ICM-42688-P, USB4105-GF-A) and validate via `kicad-cli sym export svg` and
    `kicad-cli sym upgrade` with zero parse errors.
  - Test B: Import a realistic `/v1/jobs/{id}/export` `.zip` (symbol + footprint)
    into a fresh KiCad project, load `.kicad_mod` with real `pcbnew.FootprintLoad`,
    place onto a real `.kicad_pcb` board, save, and run `kicad-cli pcb export svg`
    and `kicad-cli pcb drc`.
  - Test C: Install the built PCM zip into a real KiCad plugin directory under
    `com_copprlab_kicad`, import it, verify `ActionPlugin` registers with `pcbnew`,
    verify `wxPython` GUI module imports cleanly (and instantiates `CopprDialog`
    if `$DISPLAY` is set), and verify `focus_reference(board, "U1")` selects the
    exact footprint on the real `pcbnew.BOARD`.
"""
from __future__ import annotations

import argparse
import importlib
import json
import os
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _run_cli(cmd: list[str]) -> subprocess.CompletedProcess:
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(
            f"Command failed (exit {proc.returncode}): {' '.join(cmd)}\n"
            f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )
    return proc


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify Coppr for KiCad inside real KiCad")
    parser.add_argument("--pcm-zip", type=Path, required=True, help="Built PCM zip path")
    args = parser.parse_args()

    import pcbnew  # type: ignore[import-not-found]
    import wx  # type: ignore[import-not-found]

    from tests.fixtures import (
        build_sample_export_zip,
        esp32_s3_wroom_1_part,
        icm_42688_p_part,
        usb4105_gf_a_part,
    )

    kicad_cli_ver = _run_cli(["kicad-cli", "--version"]).stdout.strip()
    pcbnew_ver = pcbnew.GetBuildVersion()
    wx_ver = wx.__version__

    report = {
        "kicad_cli_version": kicad_cli_ver,
        "pcbnew_version": pcbnew_ver,
        "wx_version": wx_ver,
        "tests": {},
    }

    with tempfile.TemporaryDirectory(prefix="coppr-kicad-e2e-") as tmp:
        work = Path(tmp)

        # ---- Test C (first, so we test the actual installed PCM package!) ----
        plugin_root = work / "3rdparty" / "plugins"
        installed_pkg_dir = plugin_root / "com_copprlab_kicad"
        installed_pkg_dir.mkdir(parents=True)

        with zipfile.ZipFile(args.pcm_zip, "r") as zf:
            for member in zf.infolist():
                if member.filename.startswith("plugins/") and not member.is_dir():
                    rel = Path(member.filename).relative_to("plugins")
                    dest = installed_pkg_dir / rel
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(zf.read(member))

        sys.path.insert(0, str(plugin_root))
        pcm_mod = importlib.import_module("com_copprlab_kicad")
        plugin = pcm_mod._REGISTERED_PLUGIN
        if plugin is None or not isinstance(plugin, pcbnew.ActionPlugin):
            raise AssertionError(f"CopprKiCadPlugin did not register as pcbnew.ActionPlugin: {plugin!r}")
        if plugin.GetName() != "Coppr for KiCad":
            raise AssertionError(f"Unexpected registered plugin name: {plugin.GetName()!r}")
        if not plugin.GetShowToolbarButton():
            raise AssertionError("Plugin toolbar button flag is False")
        icon_file = Path(plugin.GetIconFileName(False))
        if not icon_file.is_file():
            raise AssertionError(f"Registered plugin icon does not exist: {icon_file}")

        # Import installed submodules to exercise exact PCM relative import tree
        importer_mod = importlib.import_module("com_copprlab_kicad.coppr_kicad.importer")
        pcb_bridge_mod = importlib.import_module("com_copprlab_kicad.coppr_kicad.pcb_bridge")
        dialog_mod = importlib.import_module("com_copprlab_kicad.coppr_kicad.dialog")
        triage_mod = importlib.import_module("com_copprlab_kicad.coppr_kicad.triage")
        api_mod = importlib.import_module("com_copprlab_kicad.coppr_kicad.api")

        # ---- Test A: kicad-cli sym export svg + sym upgrade on 3 real parts + all 12 pin types
        kicad_sym_mod = importlib.import_module("com_copprlab_kicad.coppr_kicad.kicad_sym")
        all_pin_types_part = {
            "mpn": "ALL-12-PIN-TYPES",
            "manufacturer": 'Coppr "Verification" \\ Lab',
            "description": "Tests all 12 KiCad electrical pin types and escaping",
            "revision": {"id": 9999, "label": "rev-1.0", "verification_status": "verified"},
            "pins": [
                {"pin_number": str(i + 1), "pin_name": f"PIN_{ptype}", "electrical_type": ptype, "signal_roles": []}
                for i, ptype in enumerate(sorted(kicad_sym_mod.KICAD_PIN_TYPES))
            ],
        }
        proj_a = work / "proj_symbols"
        proj_a.mkdir()
        for part in (esp32_s3_wroom_1_part(), icm_42688_p_part(), usb4105_gf_a_part(), all_pin_types_part):
            importer_mod.import_cloud_part(part, proj_a, lib_name="coppr")

        sym_lib = proj_a / "coppr.kicad_sym"
        svg_dir = work / "sym_svgs"
        svg_dir.mkdir()
        proc_svg = _run_cli(["kicad-cli", "sym", "export", "svg", "-o", str(svg_dir), str(sym_lib)])
        svgs = sorted(p.name for p in svg_dir.glob("*.svg") if p.stat().st_size > 200)
        if len(svgs) != 4:
            raise AssertionError(f"Expected 4 non-empty symbol SVGs, got: {svgs}")

        upgraded_sym = work / "coppr_upgraded.kicad_sym"
        proc_upg = _run_cli(["kicad-cli", "sym", "upgrade", "--force", "-o", str(upgraded_sym), str(sym_lib)])
        if not upgraded_sym.is_file() or upgraded_sym.stat().st_size < 1000:
            raise AssertionError("kicad-cli sym upgrade did not produce valid output")

        # Also re-export SVG from the upgraded file to confirm zero drift/errors
        svg_dir_2 = work / "sym_svgs_upgraded"
        svg_dir_2.mkdir()
        _run_cli(["kicad-cli", "sym", "export", "svg", "-o", str(svg_dir_2), str(upgraded_sym)])

        report["tests"]["test_a_sym_validation"] = {
            "passed": True,
            "symbols_exported": svgs,
            "svg_stderr": proc_svg.stderr.strip(),
            "upgrade_stderr": proc_upg.stderr.strip(),
        }

        # ---- Test B: Export zip import + pcbnew.FootprintLoad + save + DRC/SVG
        proj_b = work / "proj_board"
        proj_b.mkdir()
        export_zip = build_sample_export_zip(draft_footprint=False, include_kicad=True)
        imp_res = importer_mod.import_export_zip(export_zip, proj_b, lib_name="coppr")
        if imp_res.footprint_status != "verified" or not imp_res.footprint_files:
            raise AssertionError(f"Unexpected export import result: {imp_res}")

        board_path = proj_b / "test_board.kicad_pcb"
        board = pcbnew.CreateEmptyBoard()
        board.SetFileName(str(board_path))

        # Add a minimal rectangular Edge.Cuts outline (20x20 mm around 100,100) for clean DRC/SVG
        for (x1, y1), (x2, y2) in [
            ((90.0, 90.0), (110.0, 90.0)),
            ((110.0, 90.0), (110.0, 110.0)),
            ((110.0, 110.0), (90.0, 110.0)),
            ((90.0, 110.0), (90.0, 90.0)),
        ]:
            seg = pcbnew.PCB_SHAPE(board)
            seg.SetShape(pcbnew.SHAPE_T_SEGMENT)
            seg.SetLayer(pcbnew.Edge_Cuts)
            seg.SetWidth(pcbnew.FromMM(0.15))
            seg.SetStart(pcbnew.VECTOR2I(pcbnew.FromMM(x1), pcbnew.FromMM(y1)))
            seg.SetEnd(pcbnew.VECTOR2I(pcbnew.FromMM(x2), pcbnew.FromMM(y2)))
            board.Add(seg)

        placed = pcb_bridge_mod.load_and_place_footprint(
            board,
            imp_res.fp_lib_dir,
            imp_res.footprint_files[0].stem,
            reference="U1",
            value="NRS4018T2R2MDGJ",
            x_mm=100.0,
            y_mm=100.0,
        )
        # Place a second footprint to verify focus_reference switches selection cleanly
        pcb_bridge_mod.load_and_place_footprint(
            board,
            imp_res.fp_lib_dir,
            imp_res.footprint_files[0].stem,
            reference="L2",
            value="NRS4018T2R2MDGJ",
            x_mm=106.0,
            y_mm=100.0,
        )
        pcbnew.SaveBoard(str(board_path), board)

        # Reload board from disk to verify real serialization
        reloaded = pcbnew.LoadBoard(str(board_path))
        refs = pcb_bridge_mod.list_board_references(reloaded)
        if "U1" not in refs or "L2" not in refs:
            raise AssertionError(f"Placed footprints missing after SaveBoard/LoadBoard: {refs}")

        pcb_svg = work / "board.svg"
        _run_cli([
            "kicad-cli", "pcb", "export", "svg",
            "--layers", "F.Cu,F.SilkS,F.Fab,Edge.Cuts",
            "-o", str(pcb_svg),
            str(board_path),
        ])
        if not pcb_svg.is_file() or pcb_svg.stat().st_size < 300:
            raise AssertionError("kicad-cli pcb export svg produced empty output")

        drc_json = work / "drc.json"
        _run_cli([
            "kicad-cli", "pcb", "drc",
            "--format", "json",
            "-o", str(drc_json),
            str(board_path),
        ])
        drc_data = json.loads(drc_json.read_text(encoding="utf-8"))
        drc_violations = len(drc_data.get("violations") or [])

        report["tests"]["test_b_board_placement_drc_svg"] = {
            "passed": True,
            "placed": placed,
            "board_refs": refs,
            "pcb_svg_bytes": pcb_svg.stat().st_size,
            "drc_violations": drc_violations,
        }

        # ---- Test C: PCM plugin registration, focus_reference, & optional wx GUI
        focused = pcb_bridge_mod.focus_reference(reloaded, "U1")
        if not focused:
            raise AssertionError("focus_reference(reloaded, 'U1') returned False")
        fp_u1 = reloaded.FindFootprintByReference("U1")
        fp_l2 = reloaded.FindFootprintByReference("L2")
        if not fp_u1.IsSelected() or fp_l2.IsSelected():
            raise AssertionError(
                f"Expected U1 selected and L2 unselected, got U1={fp_u1.IsSelected()}, L2={fp_l2.IsSelected()}"
            )

        import ast

        dialog_src = Path(dialog_mod.__file__).read_text(encoding="utf-8")
        wx_attrs = {
            node.attr
            for node in ast.walk(ast.parse(dialog_src))
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "wx"
        }
        missing_wx = sorted(a for a in wx_attrs if not hasattr(wx, a))
        if missing_wx:
            raise AssertionError(f"Missing wxPython attributes in dialog.py: {missing_wx}")

        gui_tested = False
        if os.environ.get("DISPLAY"):
            app = wx.App(False)
            dlg = dialog_mod.CopprDialog(None, board=reloaded)
            gui_tested = dlg.GetTitle().startswith("Coppr for KiCad")
            dlg.Destroy()
            app.Destroy()

        report["tests"]["test_c_pcm_plugin_and_focus"] = {
            "passed": True,
            "plugin_name": plugin.GetName(),
            "plugin_category": plugin.GetCategoryName(),
            "plugin_show_toolbar_button": bool(plugin.GetShowToolbarButton()),
            "plugin_icon_exists": icon_file.is_file(),
            "focus_u1_selected": bool(fp_u1.IsSelected()),
            "focus_l2_unselected": not bool(fp_l2.IsSelected()),
            "wx_dialog_class_available": hasattr(dialog_mod, "CopprDialog"),
            "wx_settings_dialog_available": hasattr(dialog_mod, "SettingsDialog"),
            "wx_api_symbols_verified": len(wx_attrs),
            "wx_gui_instantiated": gui_tested,
        }

        # ---- Test E (v1.1.0): Real KiCad board zip -> mock Cloud Review API -> parse -> focus_reference
        import http.server
        import socketserver
        import threading
        from tests.fixtures import sample_pcb_review_api_result_json

        # Plant forbidden files inside proj_b to verify zip_kicad_project excludes them
        (proj_b / ".env").write_text("SECRET=never_upload\n", encoding="utf-8")
        (proj_b / ".git").mkdir(exist_ok=True)
        (proj_b / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
        (proj_b / "fp-info-cache").write_text("cache", encoding="utf-8")

        review_zip, zip_summary = triage_mod.zip_kicad_project(proj_b)
        try:
            with zipfile.ZipFile(review_zip, "r") as zf:
                archived_names = set(zf.namelist())
            if "test_board.kicad_pcb" not in archived_names:
                raise AssertionError(f"test_board.kicad_pcb missing from review zip: {archived_names}")
            for bad in (".env", ".git/HEAD", "fp-info-cache"):
                if bad in archived_names:
                    raise AssertionError(f"Forbidden file leaked into review zip: {bad}")

            review_doc = sample_pcb_review_api_result_json()

            class _ReviewHandler(http.server.BaseHTTPRequestHandler):
                def log_message(self, format, *args):  # noqa: A002
                    pass

                def _json(self, code, obj):
                    raw = json.dumps(obj).encode("utf-8")
                    self.send_response(code)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)

                def do_POST(self):  # noqa: N802
                    cl = int(self.headers.get("Content-Length") or 0)
                    _ = self.rfile.read(cl)
                    self._json(202, {
                        "review_id": review_doc["review_id"],
                        "status": "queued",
                        "poll_url": f"/v1/reviews/{review_doc['review_id']}",
                        "result_url": f"/v1/reviews/{review_doc['review_id']}/result",
                    })

                def do_GET(self):  # noqa: N802
                    if self.path.endswith("/result"):
                        self._json(200, review_doc)
                    else:
                        self._json(200, {
                            "review_id": review_doc["review_id"],
                            "status": "succeeded",
                            "step": "done",
                            "progress": {"step": "done", "fraction": 1.0, "message": "Review complete"},
                            "verdict": review_doc["verdict"],
                            "hosted_report": review_doc["hosted_report"],
                        })

            srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), _ReviewHandler)
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                client = api_mod.CopprApiClient(f"http://127.0.0.1:{port}", "cpr_e2e_test_key")
                acc = client.submit_review(review_zip, mode="full", title="test_board")
                st = client.get_review(acc["review_id"])
                res_json = client.get_review_result(acc["review_id"])
                parsed_report = triage_mod.parse_pcb_review_api_result_json(res_json)
            finally:
                srv.shutdown()
                srv.server_close()

            if not parsed_report.hosted_report_url or not parsed_report.hosted_report_url.startswith("https://"):
                raise AssertionError(f"Missing hosted_report_url: {parsed_report.hosted_report_url}")
            # Verify click-to-focus on first finding component ("U1") on real pcbnew.BOARD
            target_ref = parsed_report.by_tier(1)[0].refdes[0]
            if not pcb_bridge_mod.focus_reference(reloaded, target_ref):
                raise AssertionError(f"focus_reference failed for Cloud review ref {target_ref}")
            if not reloaded.FindFootprintByReference(target_ref).IsSelected():
                raise AssertionError(f"{target_ref} not selected after Cloud review focus_reference")

            report["tests"]["test_e_cloud_review_e2e"] = {
                "passed": True,
                "zip_file_count": zip_summary["file_count"],
                "board_name": zip_summary["board_name"],
                "verdict": parsed_report.verdict,
                "hosted_report_url": parsed_report.hosted_report_url,
                "focused_ref": target_ref,
                "tier_counts": parsed_report.tier_counts,
            }
        finally:
            review_zip.unlink(missing_ok=True)

    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
