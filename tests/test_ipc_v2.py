"""Comprehensive tests for Coppr for KiCad v2.0.0 (KiCadBackend, SwigBackend,
IpcBackend, multi-scope entrypoints, plugin.json api.v1 schema, and PCM v2 schema)."""
from __future__ import annotations

import json
import sys
import tempfile
import types
import unittest
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, List, Optional
from unittest import mock

from plugins import ipc_pcb, ipc_project, ipc_review, ipc_schematic
from plugins.coppr_kicad import ipc_entry, pcb_bridge
from plugins.coppr_kicad.backend import (
    SCOPE_PCB,
    SCOPE_PROJECT,
    SCOPE_SCHEMATIC,
    SwigBackend,
    create_backend,
)
from plugins.coppr_kicad.ipc_bridge import (
    IpcBackend,
    _prepare_footprint_sexpr,
    _snap_to_grid,
    _unwrap_footprint_lib_sexpr,
)
from scripts import build_pcm, build_pcm_repo

ROOT = Path(__file__).resolve().parent.parent
API_V1_SCHEMA_PATH = ROOT / "tests" / "schemas" / "api.v1.schema.json"
PCM_V2_SCHEMA_PATH = ROOT / "tests" / "schemas" / "pcm.v2.schema.json"


# -- Lightweight fakes for SWIG & IPC unit testing ----------------------------


class _FakeSwigFootprint:
    def __init__(self, ref: str, value: str = "VAL") -> None:
        self._ref = ref
        self._val = value
        self.selected = False
        self.pos = None

    def GetReference(self) -> str:
        return self._ref

    def SetReference(self, ref: str) -> None:
        self._ref = ref

    def GetValue(self) -> str:
        return self._val

    def SetValue(self, val: str) -> None:
        self._val = val

    def SetPosition(self, pos: Any) -> None:
        self.pos = pos

    def ClearSelected(self) -> None:
        self.selected = False

    def SetSelected(self) -> None:
        self.selected = True


class _FakeSwigBoard:
    def __init__(self, filename: str, *, modified: bool = False, footprints: Optional[List[_FakeSwigFootprint]] = None) -> None:
        self._filename = filename
        self._modified = modified
        self._footprints = list(footprints or [])
        self.saved_paths: List[str] = []

    def GetFileName(self) -> str:
        return self._filename

    def IsModified(self) -> bool:
        return self._modified

    def Save(self, filename: str) -> bool:
        self.saved_paths.append(filename)
        self._modified = False
        return True

    def GetFootprints(self) -> List[_FakeSwigFootprint]:
        return list(self._footprints)

    def FindFootprintByReference(self, ref: str) -> Optional[_FakeSwigFootprint]:
        for fp in self._footprints:
            if fp.GetReference() == ref:
                return fp
        return None

    def Add(self, fp: _FakeSwigFootprint) -> None:
        self._footprints.append(fp)


@dataclass
class _FakeText:
    value: str


@dataclass
class _FakeField:
    text: _FakeText


@dataclass
class _FakePos:
    x: int  # nm
    y: int  # nm


@dataclass
class _FakeIpcItem:
    id: str
    reference_field: _FakeField
    value_field: _FakeField
    position: _FakePos = field(default_factory=lambda: _FakePos(100_000_000, 100_000_000))

    @property
    def reference(self) -> str:
        return self.reference_field.text.value

    @reference.setter
    def reference(self, val: str) -> None:
        self.reference_field.text.value = val

    @property
    def value(self) -> str:
        return self.value_field.text.value

    @value.setter
    def value(self, val: str) -> None:
        self.value_field.text.value = val


@dataclass
class _FakeProjectSpec:
    name: str
    path: str


@dataclass
class _FakeDocSpec:
    type: int
    project: _FakeProjectSpec
    board_filename: str = ""


class _FakeIpcBoard:
    def __init__(
        self,
        doc: _FakeDocSpec,
        *,
        modified: bool = False,
        footprints: Optional[List[_FakeIpcItem]] = None,
        support_library_place: bool = True,
        headless_selection: bool = False,
    ) -> None:
        self._doc = doc
        self._modified = modified
        self._footprints = list(footprints or [])
        self._support_library_place = support_library_place
        self._headless_selection = headless_selection
        self.saved = 0
        self.cleared_selection = 0
        self.selected: List[str] = []
        self.focused: List[str] = []
        self.updated: List[str] = []
        self.placed_from_lib: List[tuple] = []
        self.parsed_strings: List[str] = []

    def is_document_modified(self) -> bool:
        return self._modified

    def save(self) -> None:
        self.saved += 1
        self._modified = False

    def get_footprints(self) -> List[_FakeIpcItem]:
        return list(self._footprints)

    def clear_selection(self) -> None:
        if self._headless_selection:
            raise RuntimeError("ClearSelection is not available in headless mode")
        self.cleared_selection += 1
        self.selected.clear()

    def add_to_selection(self, items: List[_FakeIpcItem]) -> List[_FakeIpcItem]:
        if self._headless_selection:
            raise RuntimeError("AddToSelection is not available in headless mode")
        self.selected = [it.reference for it in items]
        return list(items)

    def focus_on_items(self, items: List[_FakeIpcItem]) -> None:
        if self._headless_selection:
            raise RuntimeError("FocusOnItems is not available in headless mode")
        self.focused = [it.reference for it in items]

    def update_items(self, items: List[_FakeIpcItem]) -> List[_FakeIpcItem]:
        self.updated.extend(it.reference for it in items)
        return list(items)

    def place_footprint_from_library(self, lib_id: str, position: Any = None, **kwargs: Any) -> _FakeIpcItem:
        if not self._support_library_place:
            raise RuntimeError("Footprint library not loaded")
        self.placed_from_lib.append((lib_id, position, kwargs))
        item = _FakeIpcItem(
            id=f"fp-{len(self._footprints) + 1}",
            reference_field=_FakeField(_FakeText("REF**")),
            value_field=_FakeField(_FakeText(lib_id.split(":")[-1])),
        )
        self._footprints.append(item)
        return item

    def parse_and_create_items_from_string(self, contents: str) -> List[_FakeIpcItem]:
        self.parsed_strings.append(contents)
        item = _FakeIpcItem(
            id=f"fp-str-{len(self._footprints) + 1}",
            reference_field=_FakeField(_FakeText("U2")),
            value_field=_FakeField(_FakeText("PARSED")),
        )
        self._footprints.append(item)
        return [item]


class _FakeIpcSchematic:
    def __init__(
        self,
        doc: _FakeDocSpec,
        *,
        modified: bool = False,
        symbols: Optional[List[_FakeIpcItem]] = None,
        enable_place_symbol: bool = True,
    ) -> None:
        self._doc = doc
        self._modified = modified
        self._symbols = list(symbols or [])
        self.saved = 0
        self.cleared_selection = 0
        self.selected: List[str] = []
        self.focused: List[str] = []
        self.updated: List[str] = []
        self.placed_symbols: List[tuple] = []
        if enable_place_symbol:
            self.place_symbol_from_library = self._place_symbol_from_library

    def is_document_modified(self) -> bool:
        return self._modified

    def save(self) -> None:
        self.saved += 1
        self._modified = False

    def get_symbols(self) -> List[_FakeIpcItem]:
        return list(self._symbols)

    def clear_selection(self) -> None:
        self.cleared_selection += 1
        self.selected.clear()

    def add_to_selection(self, items: List[_FakeIpcItem]) -> List[_FakeIpcItem]:
        self.selected = [it.reference for it in items]
        return list(items)

    def focus_on_items(self, items: List[_FakeIpcItem]) -> None:
        self.focused = [it.reference for it in items]

    def update_items(self, items: List[_FakeIpcItem]) -> List[_FakeIpcItem]:
        self.updated.extend(it.reference for it in items)
        return list(items)

    def _place_symbol_from_library(
        self,
        lib_id: str,
        position: Any = None,
        reference: Optional[str] = None,
        **kwargs: Any,
    ) -> _FakeIpcItem:
        self.placed_symbols.append((lib_id, position, reference, kwargs))
        item = _FakeIpcItem(
            id=f"sym-{len(self._symbols) + 1}",
            reference_field=_FakeField(_FakeText(reference or "U?")),
            value_field=_FakeField(_FakeText(lib_id.split(":")[-1])),
        )
        self._symbols.append(item)
        return item


class _FakeKipyKiCad:
    def __init__(
        self,
        *,
        version: str = "11.0.0-rc1",
        board: Optional[_FakeIpcBoard] = None,
        schematic: Optional[_FakeIpcSchematic] = None,
    ) -> None:
        self._version = version
        self._board = board
        self._schematic = schematic
        self.closed = False
        self.ping_count = 0

    def ping(self) -> None:
        self.ping_count += 1

    def get_version(self) -> Any:
        return types.SimpleNamespace(major=11, minor=0, patch=0, full_version=self._version)

    def get_open_documents(self, doc_type: int) -> List[_FakeDocSpec]:
        if doc_type == 3 and self._board is not None:
            return [self._board._doc]
        if doc_type == 1 and self._schematic is not None:
            return [self._schematic._doc]
        return []

    def get_board(self) -> _FakeIpcBoard:
        if self._board is None:
            raise RuntimeError("No board open")
        return self._board

    def get_schematic(self) -> _FakeIpcSchematic:
        if self._schematic is None:
            raise RuntimeError("No schematic open")
        return self._schematic

    def close(self) -> None:
        self.closed = True


# -- Test Suites --------------------------------------------------------------


class SwigBackendTests(unittest.TestCase):
    def test_swig_backend_preserves_pcb_bridge_parity_zero_regressions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pcb_path = Path(tmp) / "controller.kicad_pcb"
            pcb_path.write_text("(kicad_pcb)\n", encoding="utf-8")
            fp_u1 = _FakeSwigFootprint("U1", "STM32F405")
            fp_r1 = _FakeSwigFootprint("R1", "10k")
            board = _FakeSwigBoard(str(pcb_path), modified=True, footprints=[fp_u1, fp_r1])

            backend = SwigBackend(board=board)
            self.assertEqual(backend.backend_name, "swig")
            self.assertEqual(backend.scope, SCOPE_PCB)
            self.assertTrue(backend.has_active_pcb())
            self.assertFalse(backend.has_active_schematic())
            self.assertTrue(backend.has_active_document())
            self.assertEqual(backend.get_active_board_path(), pcb_path.resolve())
            self.assertIsNone(backend.get_active_schematic_path())
            self.assertEqual(backend.get_project_dir(), pcb_path.resolve().parent)
            self.assertTrue(backend.is_board_modified())
            self.assertFalse(backend.is_schematic_modified())
            self.assertEqual(backend.list_board_references(), ["R1", "U1"])
            self.assertEqual(backend.list_schematic_references(), [])
            self.assertEqual(backend.focus_button_label(), "Focus Component in PCB")

            # Save board through SwigBackend
            ok, saved_path = backend.save_active_board()
            self.assertTrue(ok)
            self.assertEqual(Path(saved_path), pcb_path.resolve())
            self.assertFalse(backend.is_board_modified())

            # Focus selects exact target and clears previous selection
            self.assertTrue(backend.focus_reference("u1"))
            self.assertTrue(fp_u1.selected)
            self.assertFalse(fp_r1.selected)
            self.assertFalse(backend.focus_reference("U1", target=SCOPE_SCHEMATIC))

            # Schematic placement gives clear KiCad 11 IPC guidance
            self.assertFalse(backend.supports_symbol_placement())
            with self.assertRaises(RuntimeError) as ctx:
                backend.place_symbol("coppr", "ESP32-S3-WROOM-1")
            self.assertIn("KiCad 11", str(ctx.exception))

            # create_backend with explicit board returns SwigBackend
            auto_be = create_backend(board=board)
            self.assertIsInstance(auto_be, SwigBackend)
            self.assertIs(auto_be.board, board)

    def test_swig_backend_load_and_place_footprint_delegates_to_pcbnew(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pretty = Path(tmp) / "coppr.pretty"
            pretty.mkdir()
            board = _FakeSwigBoard(str(Path(tmp) / "demo.kicad_pcb"), footprints=[_FakeSwigFootprint("U1")])
            fake_fp = _FakeSwigFootprint("REF**", "OLD")
            fake_pcbnew = mock.MagicMock()
            fake_pcbnew.FootprintLoad.return_value = fake_fp
            fake_pcbnew.FromMM.side_effect = lambda v: int(v * 1_000_000)

            backend = SwigBackend(board=board)
            with mock.patch.object(pcb_bridge, "pcbnew", fake_pcbnew):
                placed = backend.load_and_place_footprint(
                    pretty,
                    "QFN24.kicad_mod",
                    ref_prefix="U",
                    value="TPS54331",
                    x_mm=50.0,
                    y_mm=60.0,
                )
            self.assertEqual(placed["reference"], "U2")
            self.assertEqual(placed["value"], "TPS54331")
            self.assertEqual(placed["footprint"], "QFN24")
            self.assertEqual(placed["position_mm"], (50.0, 60.0))


class IpcBackendTests(unittest.TestCase):
    def _make_ipc_fixture(
        self,
        tmp: Path,
        *,
        scope: str = SCOPE_PCB,
        with_pcb: bool = True,
        with_sch: bool = True,
        pcb_modified: bool = False,
        sch_modified: bool = False,
        support_fp_lib: bool = True,
        support_sym_place: bool = True,
        headless_selection: bool = False,
    ) -> tuple[IpcBackend, _FakeKipyKiCad, Optional[_FakeIpcBoard], Optional[_FakeIpcSchematic]]:
        proj_spec = _FakeProjectSpec(name="flight_ctrl", path=str(tmp))
        board = None
        if with_pcb:
            pcb_doc = _FakeDocSpec(type=3, project=proj_spec, board_filename="flight_ctrl.kicad_pcb")
            board = _FakeIpcBoard(
                pcb_doc,
                modified=pcb_modified,
                footprints=[
                    _FakeIpcItem("fp-1", _FakeField(_FakeText("U1")), _FakeField(_FakeText("STM32F405"))),
                    _FakeIpcItem("fp-2", _FakeField(_FakeText("C4")), _FakeField(_FakeText("100nF"))),
                ],
                support_library_place=support_fp_lib,
                headless_selection=headless_selection,
            )
        sch = None
        if with_sch:
            sch_doc = _FakeDocSpec(type=1, project=proj_spec)
            sch = _FakeIpcSchematic(
                sch_doc,
                modified=sch_modified,
                symbols=[
                    _FakeIpcItem("sym-1", _FakeField(_FakeText("U1")), _FakeField(_FakeText("STM32F405"))),
                    _FakeIpcItem("sym-2", _FakeField(_FakeText("R1")), _FakeField(_FakeText("10k"))),
                ],
                enable_place_symbol=support_sym_place,
            )
        kicad = _FakeKipyKiCad(board=board, schematic=sch)
        backend = IpcBackend(scope=scope, kicad=kicad)
        return backend, kicad, board, sch

    def test_open_documents_project_path_version_and_dirty_save_both_editors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp)
            backend, kicad, board, sch = self._make_ipc_fixture(
                proj,
                scope=SCOPE_SCHEMATIC,
                pcb_modified=True,
                sch_modified=True,
            )
            assert board is not None and sch is not None

            self.assertEqual(backend.backend_name, "ipc")
            self.assertEqual(backend.scope, SCOPE_SCHEMATIC)
            self.assertTrue(backend.is_available())
            self.assertEqual(backend.get_kicad_version(), "11.0.0-rc1")
            self.assertTrue(backend.has_active_pcb())
            self.assertTrue(backend.has_active_schematic())
            self.assertEqual(backend.get_project_dir(), proj.resolve())
            self.assertEqual(backend.get_active_board_path(), (proj / "flight_ctrl.kicad_pcb").resolve())
            self.assertEqual(backend.get_active_schematic_path(), (proj / "flight_ctrl.kicad_sch").resolve())
            self.assertEqual(backend.focus_button_label(), "Focus Component in KiCad")

            # Dirty state & save on both PCB and Schematic
            self.assertTrue(backend.is_board_modified())
            self.assertTrue(backend.is_schematic_modified())

            ok_pcb, saved_pcb = backend.save_active_board()
            self.assertTrue(ok_pcb)
            self.assertEqual(Path(saved_pcb), (proj / "flight_ctrl.kicad_pcb").resolve())
            self.assertEqual(board.saved, 1)
            self.assertFalse(backend.is_board_modified())

            ok_sch, saved_sch = backend.save_active_schematic()
            self.assertTrue(ok_sch)
            self.assertEqual(Path(saved_sch), (proj / "flight_ctrl.kicad_sch").resolve())
            self.assertEqual(sch.saved, 1)
            self.assertFalse(backend.is_schematic_modified())

            # Reference lists
            self.assertEqual(backend.list_board_references(), ["C4", "U1"])
            self.assertEqual(backend.list_schematic_references(), ["R1", "U1"])

    def test_focus_reference_across_pcb_schematic_auto_both_and_headless(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp)
            backend, _kicad, board, sch = self._make_ipc_fixture(proj, scope=SCOPE_SCHEMATIC)
            assert board is not None and sch is not None

            # Auto in schematic scope prioritizes Schematic, then falls back to PCB for C4
            self.assertTrue(backend.focus_reference("u1", target="auto"))
            self.assertEqual(sch.selected, ["U1"])
            self.assertEqual(sch.focused, ["U1"])
            self.assertEqual(board.selected, [])

            # C4 exists only on PCB -> auto falls back to PCB cleanly
            self.assertTrue(backend.focus_reference("C4", target="auto"))
            self.assertEqual(board.selected, ["C4"])
            self.assertEqual(board.focused, ["C4"])

            # Synchronized cross-probe ("both") highlights U1 in both Schematic and PCB
            self.assertTrue(backend.focus_reference("U1", target="both"))
            self.assertEqual(sch.selected, ["U1"])
            self.assertEqual(sch.focused, ["U1"])
            self.assertEqual(board.selected, ["U1"])
            self.assertEqual(board.focused, ["U1"])

            # Non-existent component returns False
            self.assertFalse(backend.focus_reference("U999", target="both"))

            # Headless api-server selection error handled gracefully when item exists
            hl_backend, _, _, _ = self._make_ipc_fixture(
                proj, scope=SCOPE_PCB, with_sch=False, headless_selection=True
            )
            self.assertTrue(hl_backend.focus_reference("U1"))
            self.assertFalse(hl_backend.focus_reference("NO_SUCH_REF"))

    def test_footprint_placement_library_primary_and_string_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp)
            pretty = proj / "coppr.pretty"
            pretty.mkdir()
            mod_file = pretty / "QFN24.kicad_mod"
            # Wrap in KiCad 11 (kicad_footprint_lib ...) to prove unwrapping works too!
            mod_file.write_text(
                '(kicad_footprint_lib (version 20261031) (generator "kicad_footprint_editor")\n'
                '  (footprint "QFN24"\n'
                '    (layer "F.Cu")\n'
                '    (property "Reference" "REF**" (at 0 -2 0) (layer "F.SilkS"))\n'
                '    (property "Value" "QFN24" (at 0 2 0) (layer "F.Fab"))\n'
                '  )\n'
                ')\n',
                encoding="utf-8",
            )

            # 1. Primary KiCad 11 PlaceFootprintFromLibrary path
            be_lib, _, board_lib, _ = self._make_ipc_fixture(proj, support_fp_lib=True)
            assert board_lib is not None
            placed = be_lib.load_and_place_footprint(
                pretty,
                "QFN24",
                lib_name="coppr",
                ref_prefix="U",
                value="TPS54331",
                x_mm=120.0,
                y_mm=80.0,
            )
            self.assertEqual(placed["method"], "place_footprint_from_library")
            self.assertEqual(placed["reference"], "U2")
            self.assertEqual(placed["value"], "TPS54331")
            self.assertEqual(placed["position_mm"], (120.0, 80.0))
            self.assertEqual(board_lib.placed_from_lib[0][0], "coppr:QFN24")
            self.assertIn("U2", board_lib.updated)

            # 2. Fallback ParseAndCreateItemsFromString path (e.g. kicad-python 0.9.3 or unloaded lib)
            be_str, _, board_str, _ = self._make_ipc_fixture(proj, support_fp_lib=False)
            assert board_str is not None
            placed_fb = be_str.load_and_place_footprint(
                pretty,
                "QFN24.kicad_mod",
                lib_name="coppr",
                ref_prefix="U",
                value="TPS54331",
                x_mm=125.0,
                y_mm=85.0,
            )
            self.assertEqual(placed_fb["method"], "parse_and_create_items_from_string")
            self.assertEqual(placed_fb["reference"], "U2")
            self.assertEqual(len(board_str.parsed_strings), 1)
            sexpr = board_str.parsed_strings[0]
            self.assertTrue(sexpr.startswith('(footprint "QFN24"'))
            self.assertIn('(property "Reference" "U2"', sexpr)
            self.assertIn('(property "Value" "TPS54331"', sexpr)
            self.assertIn("(at 125.0000 85.0000)", sexpr)

    def test_schematic_symbol_placement_and_grid_snap_and_0_9_degradation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp)
            be, _, _, sch = self._make_ipc_fixture(proj, scope=SCOPE_SCHEMATIC, support_sym_place=True)
            assert sch is not None
            self.assertTrue(be.supports_symbol_placement())

            placed = be.place_symbol(
                "coppr",
                "ESP32-S3-WROOM-1",
                sym_lib_path=proj / "coppr.kicad_sym",
                ref_prefix="U",
                value="ESP32-S3-WROOM-1",
                x_mm=100.2,
                y_mm=75.1,
            )
            self.assertEqual(placed["method"], "place_symbol_from_library")
            self.assertEqual(placed["reference"], "U2")
            self.assertEqual(placed["symbol"], "coppr:ESP32-S3-WROOM-1")
            # Snapped cleanly to 1.27 mm (50 mil) schematic grid
            self.assertEqual(placed["position_mm"], (_snap_to_grid(100.2), _snap_to_grid(75.1)))
            self.assertEqual(sch.placed_symbols[0][0], "coppr:ESP32-S3-WROOM-1")
            self.assertEqual(sch.placed_symbols[0][2], "U2")

            # Without PlaceSymbolFromLibrary or raw kipy client, raises clear guidance
            be_old, _, _, _ = self._make_ipc_fixture(proj, scope=SCOPE_SCHEMATIC, support_sym_place=False)
            self.assertFalse(be_old.supports_symbol_placement())
            with self.assertRaises(RuntimeError) as ctx:
                be_old.place_symbol("coppr", "ESP32-S3-WROOM-1")
            self.assertIn("KiCad 11 IPC bindings", str(ctx.exception))

    def test_sexpr_unwrapper_and_prepare_helpers(self) -> None:
        wrapped = '(kicad_footprint_lib (version 20261031)\n  (footprint "R_0603" (layer "F.Cu") (property "Reference" "REF**"))\n)'
        unwrapped = _unwrap_footprint_lib_sexpr(wrapped)
        self.assertTrue(unwrapped.startswith('(footprint "R_0603"'))
        self.assertTrue(unwrapped.endswith(")"))

        prepped = _prepare_footprint_sexpr(wrapped, reference="R42", value="10k", x_mm=10.5, y_mm=20.25)
        self.assertIn('(property "Reference" "R42")', prepped)
        self.assertIn("(at 10.5000 20.2500)", prepped)


class MultiScopeEntrypointTests(unittest.TestCase):
    def test_thin_scope_entrypoints_dispatch_exact_scope_and_tab(self) -> None:
        with mock.patch.object(ipc_pcb, "run_ipc_action", return_value=0) as m_pcb:
            self.assertEqual(ipc_pcb.main(), 0)
            m_pcb.assert_called_once_with(scope=SCOPE_PCB)

        with mock.patch.object(ipc_schematic, "run_ipc_action", return_value=0) as m_sch:
            self.assertEqual(ipc_schematic.main(), 0)
            m_sch.assert_called_once_with(scope=SCOPE_SCHEMATIC)

        with mock.patch.object(ipc_project, "run_ipc_action", return_value=0) as m_prj:
            self.assertEqual(ipc_project.main(), 0)
            m_prj.assert_called_once_with(scope=SCOPE_PROJECT)

        with mock.patch.object(ipc_review, "run_ipc_action", return_value=0) as m_rev:
            self.assertEqual(ipc_review.main(), 0)
            m_rev.assert_called_once_with(scope=SCOPE_PCB, initial_tab=ipc_entry.TAB_PREFAB_TRIAGE)

    def test_ipc_entry_cli_parser_and_missing_wx_exit_code(self) -> None:
        with mock.patch.object(ipc_entry, "run_ipc_action", return_value=0) as m_run:
            rc = ipc_entry.main(["--scope", "schematic", "--tab", "2", "--socket", "ipc:///tmp/k.sock"])
            self.assertEqual(rc, 0)
            m_run.assert_called_once_with(
                scope="schematic",
                initial_tab=2,
                socket_path="ipc:///tmp/k.sock",
                kicad_token=None,
                project_dir=None,
            )

        self.assertEqual(ipc_entry.run_ipc_action(scope="invalid_scope"), 2)
        with mock.patch.dict(sys.modules, {"wx": None}):
            self.assertEqual(ipc_entry.run_ipc_action(scope=SCOPE_PCB), 2)


class KiCad11SchemaAndPackagingTests(unittest.TestCase):
    def test_plugin_json_validates_strictly_against_official_api_v1_schema(self) -> None:
        plugin_json_path = ROOT / "plugins" / "plugin.json"
        self.assertTrue(plugin_json_path.is_file())
        manifest = json.loads(plugin_json_path.read_text(encoding="utf-8"))
        schema = json.loads(API_V1_SCHEMA_PATH.read_text(encoding="utf-8"))

        try:
            from jsonschema import Draft7Validator
        except ImportError:
            Draft7Validator = None

        if Draft7Validator is not None:
            validator = Draft7Validator(schema)
            errors = [f"{list(e.path)}: {e.message}" for e in validator.iter_errors(manifest)]
            self.assertEqual(errors, [], f"plugin.json failed official api.v1.schema.json: {errors}")

        # Validate internal script references, icons, and requirements.txt
        info = build_pcm.validate_plugin_json(ROOT / "plugins")
        self.assertEqual(manifest["identifier"], "com.copprlab.kicad")
        self.assertEqual(manifest["runtime"]["type"], "python")

        # Multi-scope coverage: pcb, schematic, project_manager all represented with zero pre-script args
        all_scopes = {s for a in manifest["actions"] for s in a.get("scopes", [])}
        self.assertEqual(all_scopes, {"pcb", "schematic", "project_manager"})
        for action in manifest["actions"]:
            # KiCad 11 passes action.args BEFORE the script filename to Python, so scripts must not pass script flags in args
            self.assertFalse(action.get("args"), f"Action {action['identifier']} should not pass pre-script args")
            self.assertTrue((ROOT / "plugins" / action["entrypoint"]).is_file())
            for icon in action.get("icons-light", []) + action.get("icons-dark", []):
                self.assertTrue((ROOT / "plugins" / icon).is_file())
        self.assertIn("ipc_pcb.py", info["referenced_files"])
        self.assertIn("ipc_schematic.py", info["referenced_files"])
        self.assertIn("ipc_project.py", info["referenced_files"])

    def test_archive_and_staged_pcm_v2_metadata_validate_against_official_pcm_v2_schema(self) -> None:
        schema = json.loads(PCM_V2_SCHEMA_PATH.read_text(encoding="utf-8"))
        archive_meta = json.loads((ROOT / "metadata.json").read_text(encoding="utf-8"))
        staged_path = ROOT / "pcm-v2-staging" / "com.copprlab.kicad" / "metadata.json"
        self.assertTrue(staged_path.is_file())
        staged_meta = json.loads(staged_path.read_text(encoding="utf-8"))

        try:
            from jsonschema import Draft7Validator
        except ImportError:
            Draft7Validator = None

        if Draft7Validator is not None:
            pkg_validator = Draft7Validator(schema)
            for label, doc in (("archive metadata.json", archive_meta), ("staged PCM v2 metadata.json", staged_meta)):
                errors = [f"{list(e.path)}: {e.message}" for e in pkg_validator.iter_errors(doc)]
                self.assertEqual(errors, [], f"{label} failed official pcm.v2.schema.json: {errors}")

        # Verify dual-version coexistence in staged PCM v2 metadata
        versions = {v["version"]: v for v in staged_meta["versions"]}
        self.assertIn("2.0.0", versions)
        self.assertEqual(versions["2.0.0"]["runtime"], "ipc")
        self.assertEqual(versions["2.0.0"]["kicad_version"], "11.0")
        self.assertNotIn("kicad_version_max", versions["2.0.0"])

        for legacy_ver in ("1.3.0", "1.2.1", "1.2.0", "1.1.0", "1.0.0"):
            self.assertIn(legacy_ver, versions)
            self.assertEqual(versions[legacy_ver]["runtime"], "swig")
            self.assertEqual(versions[legacy_ver]["kicad_version"], "8.0")
            self.assertEqual(versions[legacy_ver]["kicad_version_max"], "10.99")

        # Build a complete PCM v2 custom repository from pcm-v2-staging and validate Repository + PackageArray
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "pcm-v2-repo"
            build_pcm_repo.build_pcm_repo(out_dir, registry_dir=ROOT / "pcm-v2-staging")
            repo_doc = json.loads((out_dir / "repository.json").read_text(encoding="utf-8"))
            pkgs_doc = json.loads((out_dir / "packages.json").read_text(encoding="utf-8"))
            self.assertEqual(pkgs_doc["packages"][0]["$schema"], "https://go.kicad.org/pcm/schemas/v2")
            if Draft7Validator is not None:
                repo_schema = dict(schema)
                repo_schema["$ref"] = "#/definitions/Repository"
                arr_schema = dict(schema)
                arr_schema["$ref"] = "#/definitions/PackageArray"
                self.assertEqual(list(Draft7Validator(repo_schema).iter_errors(repo_doc)), [])
                self.assertEqual(list(Draft7Validator(arr_schema).iter_errors(pkgs_doc)), [])

    def test_built_v2_pcm_zip_contains_complete_ipc_and_swig_tree(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            stats = build_pcm.build_pcm(Path(tmp))
            self.assertEqual(stats["version"], "2.0.0")
            self.assertEqual(stats["runtime"], "ipc")
            with zipfile.ZipFile(stats["zip_path"], "r") as zf:
                names = set(zf.namelist())
            for expected in (
                "metadata.json",
                "resources/icon.png",
                "plugins/__init__.py",
                "plugins/icon.png",
                "plugins/plugin.json",
                "plugins/requirements.txt",
                "plugins/ipc_pcb.py",
                "plugins/ipc_schematic.py",
                "plugins/ipc_project.py",
                "plugins/ipc_review.py",
                "plugins/coppr_kicad/backend.py",
                "plugins/coppr_kicad/ipc_bridge.py",
                "plugins/coppr_kicad/ipc_entry.py",
                "plugins/coppr_kicad/ipc_proto_compat.py",
                "plugins/coppr_kicad/pcb_bridge.py",
                "plugins/coppr_kicad/plugin.py",
                "plugins/coppr_kicad/dialog.py",
            ):
                self.assertIn(expected, names)

            # Staged PCM v2 manifest 2.0.0 hash matches deterministic build_pcm() output
            staged = json.loads((ROOT / "pcm-v2-staging" / "com.copprlab.kicad" / "metadata.json").read_text(encoding="utf-8"))
            v200 = staged["versions"][0]
            self.assertEqual(v200["version"], "2.0.0")
            self.assertEqual(v200["download_sha256"], stats["download_sha256"])
            self.assertEqual(v200["download_size"], stats["download_size"])
            self.assertEqual(v200["install_size"], stats["install_size"])


if __name__ == "__main__":
    unittest.main()
