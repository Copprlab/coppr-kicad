"""Tests for Pre-Review Save Guard, Active-Board Scoping, and BOM Disambiguation."""
from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from plugins.coppr_kicad import pcb_bridge
from plugins.coppr_kicad.dialog import (
    format_bytes_human,
    review_mode_display_label,
)
from plugins.coppr_kicad.triage import (
    discover_adjacent_boms,
    discover_project_boards,
    plan_review_package,
    run_prefab_triage,
    zip_kicad_project,
)
from tests.fixtures import sample_board_review_bundle_json


class _FakeBoard:
    def __init__(
        self,
        filename: str = "",
        *,
        modified: bool = False,
        save_return: object = True,
        save_exc: Exception | None = None,
    ) -> None:
        self._filename = filename
        self._modified = modified
        self._save_return = save_return
        self._save_exc = save_exc
        self.saved_paths: list[str] = []

    def GetFileName(self) -> str:
        return self._filename

    def IsModified(self) -> bool:
        return self._modified

    def Save(self, filename: str) -> object:
        self.saved_paths.append(filename)
        if self._save_exc is not None:
            raise self._save_exc
        return self._save_return


class PcbBridgeSaveGuardTests(unittest.TestCase):
    def test_get_active_board_path_and_dirty_flag(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pcb = Path(tmp) / "main.kicad_pcb"
            pcb.write_text("(kicad_pcb)\n", encoding="utf-8")

            clean = _FakeBoard(str(pcb), modified=False)
            dirty = _FakeBoard(str(pcb), modified=True)
            unnamed = _FakeBoard("", modified=True)

            self.assertEqual(pcb_bridge.get_active_board_path(clean), pcb.resolve())
            self.assertEqual(pcb_bridge.get_project_dir(clean), pcb.resolve().parent)
            self.assertFalse(pcb_bridge.is_board_modified(clean))
            self.assertTrue(pcb_bridge.is_board_modified(dirty))
            self.assertIsNone(pcb_bridge.get_active_board_path(unnamed))
            self.assertIsNone(pcb_bridge.get_active_board_path(None))
            self.assertFalse(pcb_bridge.is_board_modified(None))

    def test_save_active_board_handles_success_failure_and_unsaved_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pcb = Path(tmp) / "controller.kicad_pcb"
            pcb.write_text("(kicad_pcb)\n", encoding="utf-8")

            ok_none, msg_none = pcb_bridge.save_active_board(None)
            self.assertFalse(ok_none)
            self.assertIn("No active KiCad board", msg_none)

            ok_empty, msg_empty = pcb_bridge.save_active_board(_FakeBoard(""))
            self.assertFalse(ok_empty)
            self.assertIn("Save As", msg_empty)

            # Fallback to board.Save when pcbnew is None (headless)
            board = _FakeBoard(str(pcb), modified=True)
            ok, saved = pcb_bridge.save_active_board(board)
            self.assertTrue(ok)
            self.assertEqual(Path(saved), pcb.resolve())
            self.assertEqual(board.saved_paths, [str(pcb)])

            # Failure when board.Save raises
            failing = _FakeBoard(str(pcb), save_exc=OSError("disk full"))
            ok_fail, msg_fail = pcb_bridge.save_active_board(failing)
            self.assertFalse(ok_fail)
            self.assertIn("disk full", msg_fail)

            # Real pcbnew.SaveBoard preferred when pcbnew is present
            fake_pcbnew = mock.MagicMock()
            fake_pcbnew.SaveBoard.return_value = True
            board2 = _FakeBoard(str(pcb), modified=True)
            with mock.patch.object(pcb_bridge, "pcbnew", fake_pcbnew):
                ok_p, saved_p = pcb_bridge.save_active_board(board2)
            self.assertTrue(ok_p)
            self.assertEqual(Path(saved_p), pcb.resolve())
            fake_pcbnew.SaveBoard.assert_called_once_with(str(pcb), board2)
            self.assertEqual(board2.saved_paths, [])


class MultiBoardAndBomScopingTests(unittest.TestCase):
    def _create_multi_board_repo(self, root: Path) -> dict[str, Path]:
        root.mkdir(parents=True, exist_ok=True)
        # Main board + hierarchical sub-sheet + libraries
        main_pcb = root / "flight_ctrl.kicad_pcb"
        main_pcb.write_text("(kicad_pcb (version 20241229))\n", encoding="utf-8")
        main_sch = root / "flight_ctrl.kicad_sch"
        main_sch.write_text(
            '(kicad_sch (version 20231120)\n'
            '  (sheet (at 10 10) (size 20 20)\n'
            '    (property "Sheetname" "Power")\n'
            '    (property "Sheetfile" "power_stage.kicad_sch")\n'
            '  )\n'
            ')\n',
            encoding="utf-8",
        )
        sub_sheet = root / "power_stage.kicad_sch"
        sub_sheet.write_text("(kicad_sch (version 20231120))\n", encoding="utf-8")
        main_pro = root / "flight_ctrl.kicad_pro"
        main_pro.write_text('{"board": "flight_ctrl"}\n', encoding="utf-8")
        main_dru = root / "flight_ctrl.kicad_dru"
        main_dru.write_text("(version 1)\n", encoding="utf-8")

        # Sibling board in same directory
        sib_pcb = root / "debug_dongle.kicad_pcb"
        sib_pcb.write_text("(kicad_pcb (version 20241229))\n", encoding="utf-8")
        sib_sch = root / "debug_dongle.kicad_sch"
        sib_sch.write_text("(kicad_sch (version 20231120))\n", encoding="utf-8")
        sib_pro = root / "debug_dongle.kicad_pro"
        sib_pro.write_text('{"board": "debug_dongle"}\n', encoding="utf-8")

        # Sub-board in child directory
        sub_dir = root / "sensor_pod"
        sub_dir.mkdir()
        sub_pcb = sub_dir / "sensor_pod.kicad_pcb"
        sub_pcb.write_text("(kicad_pcb (version 20241229))\n", encoding="utf-8")
        sub_sch = sub_dir / "sensor_pod.kicad_sch"
        sub_sch.write_text("(kicad_sch (version 20231120))\n", encoding="utf-8")

        # Shared project libraries
        (root / "sym-lib-table").write_text("(sym_lib_table (version 7))\n", encoding="utf-8")
        (root / "fp-lib-table").write_text("(fp_lib_table (version 7))\n", encoding="utf-8")
        (root / "coppr.pretty").mkdir()
        (root / "coppr.pretty" / "QFN24.kicad_mod").write_text('(footprint "QFN24")\n', encoding="utf-8")

        # Competing BOM variants + CPL + non-BOM CSV
        bom_std = root / "flight_ctrl_bom_std.csv"
        bom_std.write_text("Reference,Value,MPN\nU1,STM32F405,STM32F405RGT6\n", encoding="utf-8")
        bom_ext = root / "flight_ctrl_bom_ext_temp.csv"
        bom_ext.write_text("Reference,Value,MPN\nU1,STM32F405,STM32F405RGT7\n", encoding="utf-8")
        bom_hdr = root / "parts_list_rev2.csv"
        bom_hdr.write_text("Designator,Comment,LCSC Part\nC1,100nF,C14663\n", encoding="utf-8")
        cpl_named = root / "flight_ctrl_pos.csv"
        cpl_named.write_text("Ref,Val,Package,PosX,PosY,Rot,Side\nU1,STM32,LQFP64,10.0,20.0,0,top\n", encoding="utf-8")
        cpl_hdr = root / "assembly_coords.csv"
        cpl_hdr.write_text("Designator,Mid X,Mid Y,Layer,Rotation\nU1,10.0mm,20.0mm,Top,0\n", encoding="utf-8")
        notes_csv = root / "test_points.csv"
        notes_csv.write_text("Net,ExpectedVoltage,Notes\n3V3,3.3,Check ripple\n", encoding="utf-8")

        # Excluded backups / VCS / secrets
        (root / "flight_ctrl-backups").mkdir()
        (root / "flight_ctrl-backups" / "old.kicad_pcb").write_text("(kicad_pcb)\n", encoding="utf-8")
        (root / ".git").mkdir()
        (root / ".git" / "config").write_text("[core]\n", encoding="utf-8")
        (root / ".env").write_text("API_KEY=secret\n", encoding="utf-8")

        return {
            "main_pcb": main_pcb,
            "main_sch": main_sch,
            "sub_sheet": sub_sheet,
            "main_pro": main_pro,
            "main_dru": main_dru,
            "sib_pcb": sib_pcb,
            "sib_sch": sib_sch,
            "sib_pro": sib_pro,
            "sub_pcb": sub_pcb,
            "sub_sch": sub_sch,
            "bom_std": bom_std,
            "bom_ext": bom_ext,
            "bom_hdr": bom_hdr,
            "cpl_named": cpl_named,
            "cpl_hdr": cpl_hdr,
            "notes_csv": notes_csv,
        }

    def test_discover_project_boards_puts_active_board_first_and_skips_backups(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "workspace"
            files = self._create_multi_board_repo(root)

            boards_default = discover_project_boards(root)
            self.assertEqual(
                [b["rel_path"] for b in boards_default],
                ["debug_dongle.kicad_pcb", "flight_ctrl.kicad_pcb", "sensor_pod/sensor_pod.kicad_pcb"],
            )
            self.assertFalse(any(b["is_active"] for b in boards_default))

            boards_active = discover_project_boards(root, active_board=files["sub_pcb"])
            self.assertEqual(boards_active[0]["rel_path"], "sensor_pod/sensor_pod.kicad_pcb")
            self.assertTrue(boards_active[0]["is_active"])
            self.assertEqual(
                [b["rel_path"] for b in boards_active[1:]],
                ["debug_dongle.kicad_pcb", "flight_ctrl.kicad_pcb"],
            )

    def test_discover_adjacent_boms_matches_rust_importer_classification_1_to_1(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "workspace"
            files = self._create_multi_board_repo(root)

            boms = discover_adjacent_boms(files["main_pcb"])
            bom_names = [p.name for p in boms]
            # Prefix-matched BOMs come before generic header-classified BOM; CPLs and unrelated CSV excluded!
            self.assertEqual(
                bom_names,
                ["flight_ctrl_bom_ext_temp.csv", "flight_ctrl_bom_std.csv", "parts_list_rev2.csv"],
            )
            self.assertNotIn("flight_ctrl_pos.csv", bom_names)
            self.assertNotIn("assembly_coords.csv", bom_names)
            self.assertNotIn("test_points.csv", bom_names)

            # Sub-board has no adjacent BOMs
            self.assertEqual(discover_adjacent_boms(files["sub_pcb"]), [])

    def test_multi_board_scoping_and_bom_variant_plan_zip_parity(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "workspace"
            files = self._create_multi_board_repo(root)

            # 1. Scope to flight_ctrl + choose high-temp BOM variant
            plan = plan_review_package(
                root,
                target_pcb=files["main_pcb"],
                selected_bom=files["bom_ext"],
                include_boms=True,
            )
            zpath, summary = zip_kicad_project(
                root,
                target_pcb=files["main_pcb"],
                selected_bom=files["bom_ext"],
                include_boms=True,
            )
            try:
                with zipfile.ZipFile(zpath, "r") as zf:
                    zip_names = zf.namelist()
                # Exact 1:1 parity between preview plan and uploaded zip
                self.assertEqual(plan["files"], zip_names)
                self.assertEqual(plan["file_count"], summary["file_count"])
                self.assertEqual(plan["uncompressed_bytes"], summary["uncompressed_bytes"])
                self.assertEqual(plan["board_name"], "flight_ctrl")
                self.assertEqual(len(plan["other_boards"]), 2)

                names_set = set(zip_names)
                # Target board + hierarchical sub-sheet + libs + chosen BOM + CPL preserved
                for expected in (
                    "flight_ctrl.kicad_pcb",
                    "flight_ctrl.kicad_sch",
                    "power_stage.kicad_sch",
                    "flight_ctrl.kicad_pro",
                    "flight_ctrl.kicad_dru",
                    "sym-lib-table",
                    "fp-lib-table",
                    "coppr.pretty/QFN24.kicad_mod",
                    "flight_ctrl_bom_ext_temp.csv",
                    "flight_ctrl_pos.csv",
                    "assembly_coords.csv",
                ):
                    self.assertIn(expected, names_set)

                # Sibling board, sub-board dir, competing BOMs, backups, secrets strictly excluded
                for forbidden in (
                    "debug_dongle.kicad_pcb",
                    "debug_dongle.kicad_sch",
                    "debug_dongle.kicad_pro",
                    "sensor_pod/sensor_pod.kicad_pcb",
                    "sensor_pod/sensor_pod.kicad_sch",
                    "flight_ctrl_bom_std.csv",
                    "parts_list_rev2.csv",
                    ".env",
                    ".git/config",
                    "flight_ctrl-backups/old.kicad_pcb",
                ):
                    self.assertNotIn(forbidden, names_set)
            finally:
                zpath.unlink(missing_ok=True)

            # 2. Exclude all BOM CSVs (schematic/PCB DNP flags only)
            zpath_nobom, summary_nobom = zip_kicad_project(
                root,
                target_pcb=files["main_pcb"],
                include_boms=False,
            )
            try:
                with zipfile.ZipFile(zpath_nobom, "r") as zf:
                    nobom_names = set(zf.namelist())
                self.assertIn("flight_ctrl.kicad_pcb", nobom_names)
                self.assertIn("flight_ctrl_pos.csv", nobom_names)
                self.assertNotIn("flight_ctrl_bom_std.csv", nobom_names)
                self.assertNotIn("flight_ctrl_bom_ext_temp.csv", nobom_names)
                self.assertNotIn("parts_list_rev2.csv", nobom_names)
                self.assertEqual(summary_nobom["board_name"], "flight_ctrl")
            finally:
                zpath_nobom.unlink(missing_ok=True)

            # 3. Scope to child subdirectory board (sensor_pod)
            zpath_sub, summary_sub = zip_kicad_project(root, target_pcb=files["sub_pcb"])
            try:
                with zipfile.ZipFile(zpath_sub, "r") as zf:
                    sub_names = set(zf.namelist())
                self.assertEqual(sub_names, {"sensor_pod.kicad_pcb", "sensor_pod.kicad_sch"})
                self.assertEqual(summary_sub["board_name"], "sensor_pod")
            finally:
                zpath_sub.unlink(missing_ok=True)

    def test_referenced_sibling_sheet_is_never_dropped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "shared_sheet_proj"
            root.mkdir()
            main_pcb = root / "carrier.kicad_pcb"
            main_pcb.write_text("(kicad_pcb)\n", encoding="utf-8")
            (root / "carrier.kicad_sch").write_text(
                '(kicad_sch (sheet (property "Sheetfile" "mezzanine.kicad_sch")))\n',
                encoding="utf-8",
            )
            (root / "mezzanine.kicad_pcb").write_text("(kicad_pcb)\n", encoding="utf-8")
            (root / "mezzanine.kicad_sch").write_text("(kicad_sch)\n", encoding="utf-8")

            plan = plan_review_package(root, target_pcb=main_pcb)
            self.assertIn("carrier.kicad_pcb", plan["files"])
            self.assertIn("mezzanine.kicad_sch", plan["files"])
            self.assertNotIn("mezzanine.kicad_pcb", plan["files"])

    def test_run_prefab_triage_passes_target_pcb_path_in_local_cli_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            proj = tmp_path / "multi_proj"
            proj.mkdir()
            pcb_a = proj / "board_a.kicad_pcb"
            pcb_b = proj / "board_b.kicad_pcb"
            pcb_a.write_text("(kicad_pcb)\n", encoding="utf-8")
            pcb_b.write_text("(kicad_pcb)\n", encoding="utf-8")

            seen_args_file = tmp_path / "seen_args.json"
            shim_py = tmp_path / "fake_copper.py"
            shim_py.write_text(
                "import json, sys\n"
                "from pathlib import Path\n"
                "args = sys.argv[1:]\n"
                f"Path({json.dumps(str(seen_args_file))}).write_text(json.dumps(args), encoding='utf-8')\n"
                "out = Path(args[args.index('--out') + 1])\n"
                "out.mkdir(parents=True, exist_ok=True)\n"
                f"(out / 'board_review_bundle.json').write_text({json.dumps(json.dumps(sample_board_review_bundle_json()))}, encoding='utf-8')\n",
                encoding="utf-8",
            )
            if os.name == "nt":
                shim_exec = tmp_path / "copper.cmd"
                shim_exec.write_text(f'@echo off\r\n"{sys.executable}" "{shim_py}" %*\r\n', encoding="utf-8")
            else:
                shim_exec = tmp_path / "copper"
                shim_exec.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{shim_py}" "$@"\n', encoding="utf-8")
                os.chmod(shim_exec, stat.S_IRWXU)

            res = run_prefab_triage(proj, configured_cli=str(shim_exec), target_pcb=pcb_b)
            self.assertTrue(res.available, res.error)
            self.assertEqual(res.error, "")
            seen = json.loads(seen_args_file.read_text(encoding="utf-8"))
            input_arg = seen[seen.index("--input") + 1]
            self.assertEqual(Path(input_arg).resolve(), pcb_b.resolve())

    def test_dialog_pre_review_format_helpers(self) -> None:
        self.assertEqual(format_bytes_human(0), "0 B")
        self.assertEqual(format_bytes_human(512), "512 B")
        self.assertEqual(format_bytes_human(1536), "1.5 KB")
        self.assertEqual(format_bytes_human(2 * 1024 * 1024), "2.0 MB")
        self.assertEqual(review_mode_display_label("cloud_full"), "Coppr Cloud (Full)")
        self.assertEqual(review_mode_display_label("cloud_deterministic"), "Coppr Cloud (Fast Deterministic)")
        self.assertEqual(review_mode_display_label("local_cli"), "Local CLI (Offline)")


class OutsideSelectedBomTests(unittest.TestCase):
    """A BOM selected from outside the board's folder is uploaded beside the board."""

    def _layout(self, root: Path) -> dict:
        board_dir = root / "2 Board design"
        factory = root / "3 Factory files"
        (board_dir / "lib").mkdir(parents=True)
        factory.mkdir(parents=True)
        pcb = board_dir / "ring.kicad_pcb"
        pcb.write_text("(kicad_pcb (version 20260206))", encoding="utf-8")
        (board_dir / "ring.kicad_pro").write_text("{}", encoding="utf-8")
        (board_dir / "lib" / "part.kicad_mod").write_text("(footprint x)", encoding="utf-8")
        bom = factory / "bom_jlc.csv"
        bom.write_text("Comment,Designator,Footprint,LCSC Part #\n1u,C1,C_0402,C52923\n", encoding="utf-8")
        return {"board_dir": board_dir, "pcb": pcb, "bom": bom}

    def test_outside_bom_is_packaged_beside_the_board_with_plan_zip_parity(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            files = self._layout(Path(tmp))
            plan = plan_review_package(files["board_dir"], target_pcb=files["pcb"], selected_bom=files["bom"])
            self.assertIn("bom_jlc.csv", plan["files"])
            self.assertEqual(plan["selected_bom"], files["bom"].resolve())
            zpath, summary = zip_kicad_project(files["board_dir"], target_pcb=files["pcb"], selected_bom=files["bom"])
            try:
                with zipfile.ZipFile(zpath, "r") as zf:
                    self.assertEqual(plan["files"], zf.namelist())
                    self.assertEqual(zf.read("bom_jlc.csv"), files["bom"].read_bytes())
                self.assertEqual(plan["file_count"], summary["file_count"])
            finally:
                zpath.unlink(missing_ok=True)

    def test_outside_bom_is_left_out_when_boms_are_excluded(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            files = self._layout(Path(tmp))
            plan = plan_review_package(
                files["board_dir"], target_pcb=files["pcb"], selected_bom=files["bom"], include_boms=False
            )
            self.assertNotIn("bom_jlc.csv", plan["files"])

    def test_selected_outside_bom_replaces_a_same_named_unselected_variant(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            files = self._layout(Path(tmp))
            # Another BOM of the same name beside the board is an unselected variant: the upload
            # carries the selected file's bytes under that name, never both.
            (files["board_dir"] / "bom_jlc.csv").write_text(
                "Comment,Designator,Footprint,LCSC Part #\nold,C9,C_0402,C1\n", encoding="utf-8"
            )
            zpath, _ = zip_kicad_project(files["board_dir"], target_pcb=files["pcb"], selected_bom=files["bom"])
            try:
                with zipfile.ZipFile(zpath, "r") as zf:
                    self.assertEqual(zf.namelist().count("bom_jlc.csv"), 1)
                    self.assertEqual(zf.read("bom_jlc.csv"), files["bom"].read_bytes())
            finally:
                zpath.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
