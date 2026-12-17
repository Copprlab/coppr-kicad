"""Real KiCad 11+ CLI, IPC api-server, and packaging E2E verification script.

Exercises Coppr for KiCad v2.0.0 against a live KiCad 11 installation without
requiring SWIG ``pcbnew``:
  - Test A: Generated `.kicad_sym` and `.kicad_mod` validated with real
    ``kicad-cli 11 sym export svg``, ``sym upgrade``, ``fp export svg``, and ``fp upgrade``.
  - Test B: Built ``coppr-kicad-2.0.0-pcm.zip`` validated with KiCad's official
    ``kipy.packaging.validate`` (zero errors).
  - Test C: Live ``kicad-cli 11 api-server`` IPC verification for BOTH PCB Editor
    and Schematic Editor documents via ``IpcBackend`` (``GetOpenDocuments``,
    ``GetItems``, ``focus_reference``, live footprint placement, ``SaveDocument``,
    and post-save ``kicad-cli pcb export svg`` + ``pcb drc``).
  - Test D: Real ``wxPython`` AST symbol audit + live multi-scope ``CopprDialog``
    instantiation across ``pcb``, ``schematic``, and ``project_manager`` scopes
    when ``wx`` is installed and GUI display is available.
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _run_cli(kicad_cli: str, args: List[str]) -> subprocess.CompletedProcess:
    proc = subprocess.run([kicad_cli, *args], capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(
            f"Command failed (exit {proc.returncode}): {kicad_cli} {' '.join(args)}\n"
            f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )
    return proc


def _minimal_kicad_pcb_with_u1() -> str:
    return (
        '(kicad_pcb (version 20241229) (generator "coppr-e2e") (generator_version "10.0")\n'
        '  (general (thickness 1.6) (legacy_teardrops no))\n'
        '  (paper "A4")\n'
        '  (layers\n'
        '    (0 "F.Cu" signal)\n'
        '    (31 "B.Cu" signal)\n'
        '    (36 "B.SilkS" user "B.Silkscreen")\n'
        '    (37 "F.SilkS" user "F.Silkscreen")\n'
        '    (38 "B.Mask" user)\n'
        '    (39 "F.Mask" user)\n'
        '    (44 "Edge.Cuts" user)\n'
        '    (48 "B.Fab" user)\n'
        '    (49 "F.Fab" user)\n'
        '  )\n'
        '  (setup (pad_to_mask_clearance 0))\n'
        '  (net 0 "")\n'
        '  (gr_rect (start 90 90) (end 120 115) (stroke (width 0.15) (type solid)) (fill none) (layer "Edge.Cuts"))\n'
        '  (footprint "Coppr:R_0603"\n'
        '    (layer "F.Cu")\n'
        '    (at 100 100)\n'
        '    (property "Reference" "U1" (at 0 -1.5 0) (layer "F.SilkS") (effects (font (size 1 1) (thickness 0.15))))\n'
        '    (property "Value" "STM32F405" (at 0 1.5 0) (layer "F.Fab") (effects (font (size 1 1) (thickness 0.15))))\n'
        '    (pad "1" smd roundrect (at -0.8 0) (size 0.8 0.9) (layers "F.Cu" "F.Paste" "F.Mask") (roundrect_rratio 0.25))\n'
        '    (pad "2" smd roundrect (at 0.8 0) (size 0.8 0.9) (layers "F.Cu" "F.Paste" "F.Mask") (roundrect_rratio 0.25))\n'
        '  )\n'
        ')\n'
    )


def _minimal_kicad_sch_with_u1() -> str:
    return (
        '(kicad_sch (version 20231120) (generator "coppr-e2e") (generator_version "10.0")\n'
        '  (uuid "11111111-1111-4111-8111-111111111111")\n'
        '  (paper "A4")\n'
        '  (lib_symbols\n'
        '    (symbol "Device:R"\n'
        '      (pin_numbers hide)\n'
        '      (pin_names (offset 0))\n'
        '      (exclude_from_sim no)\n'
        '      (in_bom yes)\n'
        '      (on_board yes)\n'
        '      (property "Reference" "R" (at 2.032 0 90) (effects (font (size 1.27 1.27))))\n'
        '      (property "Value" "R" (at 0 0 90) (effects (font (size 1.27 1.27))))\n'
        '      (property "Footprint" "" (at -1.778 0 90) (effects (font (size 1.27 1.27)) hide))\n'
        '      (property "Datasheet" "~" (at 0 0 0) (effects (font (size 1.27 1.27)) hide))\n'
        '      (symbol "R_0_1"\n'
        '        (rectangle (start -1.016 -2.54) (end 1.016 2.54) (stroke (width 0.254) (type default)) (fill (type none)))\n'
        '      )\n'
        '      (symbol "R_1_1"\n'
        '        (pin passive line (at 0 3.81 270) (length 1.27) (name "~" (effects (font (size 1.27 1.27)))) (number "1" (effects (font (size 1.27 1.27)))))\n'
        '        (pin passive line (at 0 -3.81 90) (length 1.27) (name "~" (effects (font (size 1.27 1.27)))) (number "2" (effects (font (size 1.27 1.27)))))\n'
        '      )\n'
        '    )\n'
        '  )\n'
        '  (symbol (lib_id "Device:R") (at 101.6 76.2 0) (unit 1)\n'
        '    (exclude_from_sim no) (in_bom yes) (on_board yes) (dnp no)\n'
        '    (uuid "22222222-2222-4222-8222-222222222222")\n'
        '    (property "Reference" "U1" (at 104.14 74.93 0) (effects (font (size 1.27 1.27))))\n'
        '    (property "Value" "10k" (at 104.14 77.47 0) (effects (font (size 1.27 1.27))))\n'
        '    (property "Footprint" "" (at 101.6 76.2 0) (effects (font (size 1.27 1.27)) hide))\n'
        '    (property "Datasheet" "~" (at 101.6 76.2 0) (effects (font (size 1.27 1.27)) hide))\n'
        '    (pin "1" (uuid "33333333-3333-4333-8333-333333333331"))\n'
        '    (pin "2" (uuid "33333333-3333-4333-8333-333333333332"))\n'
        '    (instances\n'
        '      (project "demo"\n'
        '        (path "/11111111-1111-4111-8111-111111111111" (reference "U1") (unit 1))\n'
        '      )\n'
        '    )\n'
        '  )\n'
        ')\n'
    )


def _start_api_server(kicad_cli: str, target_file: Path, sock_path: Path) -> subprocess.Popen:
    return subprocess.Popen(
        [kicad_cli, "api-server", "--socket", str(sock_path), str(target_file)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def _wait_for_ipc_backend(scope: str, sock_path: Path, timeout_s: float = 15.0) -> Any:
    from plugins.coppr_kicad.ipc_bridge import IpcBackend

    socket_url = f"ipc://{sock_path}"
    deadline = time.monotonic() + timeout_s
    last_err = ""
    while time.monotonic() < deadline:
        backend = IpcBackend(scope=scope, socket_path=socket_url, timeout_ms=2000)
        try:
            if backend.is_available():
                return backend
        except Exception as exc:
            last_err = str(exc)
        backend.close()
        time.sleep(0.25)
    raise TimeoutError(f"Timed out waiting for kicad-cli api-server at {socket_url}: {last_err}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify Coppr for KiCad v2.0.0 against live KiCad 11")
    parser.add_argument("--kicad-cli", default="kicad-cli", help="Path to KiCad 11 kicad-cli executable")
    parser.add_argument("--pcm-zip", type=Path, default=None, help="Optional built PCM zip path (built automatically if omitted)")
    parser.add_argument("--skip-ipc", action="store_true", help="Skip kipy / api-server IPC tests (CLI-only host)")
    args = parser.parse_args()

    from plugins.coppr_kicad import importer, kicad_sym
    from scripts.build_pcm import build_pcm
    from tests.fixtures import (
        build_sample_export_zip,
        esp32_s3_wroom_1_part,
        icm_42688_p_part,
        usb4105_gf_a_part,
    )

    cli_ver = _run_cli(args.kicad_cli, ["--version"]).stdout.strip()
    report: Dict[str, Any] = {
        "kicad_cli_version": cli_ver,
        "python_version": sys.version.split()[0],
        "tests": {},
    }

    with tempfile.TemporaryDirectory(prefix="coppr-kicad11-e2e-") as tmp:
        work = Path(tmp)
        pcm_zip = args.pcm_zip
        if pcm_zip is None:
            pcm_stats = build_pcm(work / "dist")
            pcm_zip = Path(pcm_stats["zip_path"])

        # ---- Test A: kicad-cli 11 sym export svg & fp export svg ----
        all_pin_types_part = {
            "mpn": "ALL-12-PIN-TYPES",
            "manufacturer": 'Coppr "Verification" \\ Lab',
            "description": "Tests all 12 KiCad electrical pin types and escaping",
            "revision": {"id": 9999, "label": "rev-1.0", "verification_status": "verified"},
            "pins": [
                {"pin_number": str(i + 1), "pin_name": f"PIN_{ptype}", "electrical_type": ptype, "signal_roles": []}
                for i, ptype in enumerate(sorted(kicad_sym.KICAD_PIN_TYPES))
            ],
        }
        proj_a = work / "proj_cad"
        proj_a.mkdir()
        for part in (esp32_s3_wroom_1_part(), icm_42688_p_part(), usb4105_gf_a_part(), all_pin_types_part):
            importer.import_cloud_part(part, proj_a, lib_name="coppr")

        sym_lib = proj_a / "coppr.kicad_sym"
        sym_svg_dir = work / "sym_svgs"
        sym_svg_dir.mkdir()
        _run_cli(args.kicad_cli, ["sym", "export", "svg", "-o", str(sym_svg_dir), str(sym_lib)])
        sym_svgs = sorted(p.name for p in sym_svg_dir.glob("*.svg") if p.stat().st_size > 200)
        if len(sym_svgs) != 4:
            raise AssertionError(f"Expected 4 symbol SVGs from KiCad 11, got {sym_svgs}")

        upgraded_sym = work / "coppr_v11_upgraded.kicad_sym"
        _run_cli(args.kicad_cli, ["sym", "upgrade", "--force", "-o", str(upgraded_sym), str(sym_lib)])
        sym_svg_dir2 = work / "sym_svgs_upgraded"
        sym_svg_dir2.mkdir()
        _run_cli(args.kicad_cli, ["sym", "export", "svg", "-o", str(sym_svg_dir2), str(upgraded_sym)])

        # Export zip footprint -> kicad-cli 11 fp export svg & fp upgrade
        export_zip = build_sample_export_zip(draft_footprint=False, include_kicad=True)
        imp_res = importer.import_export_zip(export_zip, proj_a, lib_name="coppr")
        if not imp_res.fp_lib_dir or not imp_res.footprint_files:
            raise AssertionError(f"Expected imported footprint in {imp_res}")

        fp_svg_dir = work / "fp_svgs"
        fp_svg_dir.mkdir()
        _run_cli(args.kicad_cli, ["fp", "export", "svg", "-o", str(fp_svg_dir), str(imp_res.fp_lib_dir)])
        fp_svgs = sorted(p.name for p in fp_svg_dir.glob("*.svg") if p.stat().st_size > 200)
        if not fp_svgs:
            raise AssertionError("Expected non-empty footprint SVG from kicad-cli 11 fp export svg")

        upgraded_fp_dir = work / "coppr_v11_upgraded.pretty"
        _run_cli(args.kicad_cli, ["fp", "upgrade", "--force", "-o", str(upgraded_fp_dir), str(imp_res.fp_lib_dir)])
        upgraded_mod_text = next(upgraded_fp_dir.glob("*.kicad_mod")).read_text(encoding="utf-8")

        report["tests"]["test_a_kicad11_sym_fp_cli"] = {
            "passed": True,
            "symbol_svgs": sym_svgs,
            "footprint_svgs": fp_svgs,
            "upgraded_mod_uses_v11_wrapper": upgraded_mod_text.lstrip().startswith("(kicad_footprint_lib"),
        }

        if not args.skip_ipc:
            # ---- Test B: Official kipy.packaging.validate on built v2.0.0 PCM zip ----
            from kipy.packaging import validate as kipy_validate  # type: ignore[import-not-found]

            val_fn = kipy_validate if callable(kipy_validate) else kipy_validate.validate
            val_report = val_fn(pcm_zip)
            val_errors = [
                {"path": m.path, "message": m.message}
                for m in val_report.messages
                if getattr(m, "level", "") == "error"
            ]
            val_warnings = [
                {"path": m.path, "message": m.message}
                for m in val_report.messages
                if getattr(m, "level", "") == "warning"
            ]
            if val_errors:
                raise AssertionError(f"kipy.packaging.validate failed on {pcm_zip}: {val_errors}")
            report["tests"]["test_b_kipy_packaging_validate"] = {
                "passed": True,
                "errors": val_errors,
                "warnings": val_warnings,
            }

            # ---- Test C1: Live kicad-cli 11 api-server (PCB Editor document) ----
            proj_ipc = work / "proj_ipc"
            proj_ipc.mkdir()
            (proj_ipc / "demo.kicad_pro").write_text('{"meta": {"filename": "demo.kicad_pro", "version": 4}}\n', encoding="utf-8")
            pcb_file = proj_ipc / "demo.kicad_pcb"
            pcb_file.write_text(_minimal_kicad_pcb_with_u1(), encoding="utf-8")
            sch_file = proj_ipc / "demo.kicad_sch"
            sch_file.write_text(_minimal_kicad_sch_with_u1(), encoding="utf-8")

            # Also import sample footprint AND ESP32-S3-WROOM-1 symbol into proj_ipc
            imp_ipc = importer.import_export_zip(export_zip, proj_ipc, lib_name="coppr")
            sym_imp_ipc = importer.import_cloud_part(esp32_s3_wroom_1_part(), proj_ipc, lib_name="coppr")

            pcb_sock = work / f"pcb-{uuid.uuid4().hex[:8]}.sock"
            pcb_srv = _start_api_server(args.kicad_cli, pcb_file, pcb_sock)
            try:
                pcb_be = _wait_for_ipc_backend("pcb", pcb_sock)
                try:
                    live_ver = pcb_be.get_kicad_version()
                    if not live_ver or not live_ver.startswith("11."):
                        raise AssertionError(f"Unexpected live KiCad version: {live_ver!r}")
                    if not pcb_be.has_active_pcb():
                        raise AssertionError("Expected active PCB document over IPC")
                    if pcb_be.get_project_dir() != proj_ipc.resolve():
                        raise AssertionError(
                            f"Project dir mismatch: {pcb_be.get_project_dir()} != {proj_ipc.resolve()}"
                        )
                    if pcb_be.get_active_board_path() != pcb_file.resolve():
                        raise AssertionError(
                            f"Board path mismatch: {pcb_be.get_active_board_path()} != {pcb_file.resolve()}"
                        )
                    dirty_before = pcb_be.is_board_modified()
                    refs_before = pcb_be.list_board_references()
                    if "U1" not in refs_before:
                        raise AssertionError(f"Expected U1 on live board, got {refs_before}")
                    if not pcb_be.focus_reference("U1"):
                        raise AssertionError("focus_reference('U1') returned False on live PCB")
                    if pcb_be.focus_reference("DOES_NOT_EXIST_99"):
                        raise AssertionError("focus_reference returned True for non-existent component")

                    placed = pcb_be.load_and_place_footprint(
                        imp_ipc.fp_lib_dir,
                        imp_ipc.footprint_files[0].stem,
                        lib_name="coppr",
                        ref_prefix="L",
                        value="NRS4018T2R2MDGJ",
                        x_mm=108.0,
                        y_mm=100.0,
                    )
                    dirty_after_place = pcb_be.is_board_modified()
                    refs_after = pcb_be.list_board_references()
                    if placed["reference"] not in refs_after:
                        raise AssertionError(f"Placed footprint {placed['reference']} missing from {refs_after}")

                    saved_ok, saved_detail = pcb_be.save_active_board()
                    if not saved_ok:
                        raise AssertionError(f"save_active_board failed over IPC: {saved_detail}")
                    dirty_after_save = pcb_be.is_board_modified()
                finally:
                    pcb_be.close()
            finally:
                pcb_srv.terminate()
                pcb_srv.wait(timeout=5)

            saved_pcb_text = pcb_file.read_text(encoding="utf-8")
            if placed["reference"] not in saved_pcb_text:
                raise AssertionError(f"Saved .kicad_pcb does not contain placed reference {placed['reference']}")

            pcb_svg = work / "ipc_saved_board.svg"
            _run_cli(
                args.kicad_cli,
                ["pcb", "export", "svg", "--layers", "F.Cu,F.SilkS,F.Fab,Edge.Cuts", "-o", str(pcb_svg), str(pcb_file)],
            )
            drc_json = work / "ipc_saved_drc.json"
            _run_cli(args.kicad_cli, ["pcb", "drc", "--format", "json", "-o", str(drc_json), str(pcb_file)])
            drc_data = json.loads(drc_json.read_text(encoding="utf-8"))

            report["tests"]["test_c1_live_ipc_pcb"] = {
                "passed": True,
                "live_kicad_version": live_ver,
                "dirty_before": dirty_before,
                "dirty_after_place": dirty_after_place,
                "dirty_after_save": dirty_after_save,
                "refs_before": refs_before,
                "placed": placed,
                "refs_after": refs_after,
                "saved_has_v11_transform": "(transform " in saved_pcb_text,
                "pcb_svg_bytes": pcb_svg.stat().st_size,
                "drc_violations": len(drc_data.get("violations") or []),
            }

            # ---- Test C2: Live kicad-cli 11 api-server (Schematic Editor document) ----
            sch_sock = work / f"sch-{uuid.uuid4().hex[:8]}.sock"
            sch_srv = _start_api_server(args.kicad_cli, sch_file, sch_sock)
            try:
                sch_be = _wait_for_ipc_backend("schematic", sch_sock)
                try:
                    has_sch = sch_be.has_active_schematic()
                    if not has_sch:
                        raise AssertionError("Expected active Schematic document over IPC")
                    if sch_be.get_project_dir() != proj_ipc.resolve():
                        raise AssertionError(
                            f"Schematic project dir mismatch: {sch_be.get_project_dir()} != {proj_ipc.resolve()}"
                        )
                    sch_dirty_before = sch_be.is_schematic_modified()
                    sch_refs_before = sch_be.list_schematic_references()
                    if "U1" not in sch_refs_before:
                        raise AssertionError(f"Expected U1 in live schematic symbols, got {sch_refs_before}")
                    if not sch_be.focus_reference("U1"):
                        raise AssertionError("focus_reference('U1') returned False on live Schematic")

                    lib_nick, _, sym_entry = sym_imp_ipc.symbol_ids[0].partition(":")
                    placed_sym = sch_be.place_symbol(
                        lib_nick,
                        sym_entry,
                        sym_lib_path=sym_imp_ipc.sym_lib_path,
                        ref_prefix="U",
                        value="ESP32-S3-WROOM-1",
                        x_mm=152.4,
                        y_mm=76.2,
                    )
                    sch_dirty_after_place = sch_be.is_schematic_modified()
                    sch_refs_after = sch_be.list_schematic_references()
                    if placed_sym["reference"] not in sch_refs_after:
                        raise AssertionError(
                            f"Placed symbol {placed_sym['reference']} missing from {sch_refs_after}"
                        )
                    sch_saved_ok, sch_saved_detail = sch_be.save_active_schematic()
                    if not sch_saved_ok:
                        raise AssertionError(f"save_active_schematic failed over IPC: {sch_saved_detail}")
                    sch_dirty_after_save = sch_be.is_schematic_modified()
                finally:
                    sch_be.close()
            finally:
                sch_srv.terminate()
                sch_srv.wait(timeout=5)

            sch_svg_dir = work / "ipc_saved_sch_svg"
            sch_svg_dir.mkdir()
            _run_cli(args.kicad_cli, ["sch", "export", "svg", "-o", str(sch_svg_dir), str(sch_file)])
            sch_svgs = sorted(p.name for p in sch_svg_dir.glob("*.svg") if p.stat().st_size > 200)
            if not sch_svgs:
                raise AssertionError("Expected SVG from kicad-cli 11 sch export svg after live IPC placement")

            report["tests"]["test_c2_live_ipc_schematic"] = {
                "passed": True,
                "schematic_path": str(sch_file.resolve()),
                "dirty_before": sch_dirty_before,
                "dirty_after_place": sch_dirty_after_place,
                "dirty_after_save": sch_dirty_after_save,
                "refs_before": sch_refs_before,
                "placed_symbol": placed_sym,
                "refs_after": sch_refs_after,
                "sch_svgs": sch_svgs,
            }

        # ---- Test D: Real wxPython 4.4.0 AST audit + multi-scope CopprDialog check ----
        try:
            import wx  # type: ignore[import-not-found]
        except ImportError:
            wx = None

        if wx is not None:
            pkg_dir = ROOT / "plugins" / "coppr_kicad"
            used_wx_attrs: set[str] = set()
            for py_file in sorted(pkg_dir.glob("*.py")):
                tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
                for node in ast.walk(tree):
                    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "wx":
                        used_wx_attrs.add(node.attr)
            missing_wx = sorted(a for a in used_wx_attrs if not hasattr(wx, a))
            if missing_wx:
                raise AssertionError(f"Missing wxPython attributes on wx {wx.__version__}: {missing_wx}")

            gui_scopes_tested: List[str] = []
            if sys.platform == "win32" or os.environ.get("DISPLAY"):
                from plugins.coppr_kicad.dialog import CopprDialog
                from plugins.coppr_kicad.ipc_bridge import IpcBackend

                app = wx.App(False)
                try:
                    for scope_name in ("pcb", "schematic", "project_manager"):
                        be = IpcBackend(scope=scope_name, kicad=object(), project_dir=work)
                        dlg = CopprDialog(None, backend=be)
                        if not dlg.GetTitle().startswith("Coppr for KiCad v2.0.0"):
                            raise AssertionError(f"Unexpected dialog title: {dlg.GetTitle()!r}")
                        gui_scopes_tested.append(scope_name)
                        dlg.Destroy()
                finally:
                    app.Destroy()

            report["tests"]["test_d_wxpython_gui_and_audit"] = {
                "passed": True,
                "wx_version": wx.__version__,
                "wx_api_symbols_verified": len(used_wx_attrs),
                "gui_scopes_instantiated": gui_scopes_tested,
            }

    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
