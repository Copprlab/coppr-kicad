"""Abstract KiCad editor backend interface and KiCad 8/9/10 SWIG implementation.

Separates Coppr's UI and business logic from the underlying KiCad runtime so
that the same dialogs, importer, inspector, and pre-fab review workflows work
seamlessly across:
  - KiCad 8, 9, and 10 (in-process SWIG ``pcbnew.ActionPlugin`` via ``SwigBackend``)
  - KiCad 11+ (out-of-process IPC API via ``kicad-python`` / ``IpcBackend``)
"""
from __future__ import annotations

import abc
import dataclasses
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import pcb_bridge

SCOPE_PCB = "pcb"
SCOPE_SCHEMATIC = "schematic"
SCOPE_PROJECT = "project_manager"
VALID_SCOPES = frozenset({SCOPE_PCB, SCOPE_SCHEMATIC, SCOPE_PROJECT})


@dataclasses.dataclass(frozen=True)
class DocumentInfo:
    """Metadata for an open KiCad document discovered via SWIG or IPC."""

    scope: str
    path: Optional[Path] = None
    project_dir: Optional[Path] = None
    modified: bool = False
    title: str = ""


class KiCadBackend(abc.ABC):
    """Abstract interface between Coppr UI/workflows and a running KiCad instance."""

    @property
    @abc.abstractmethod
    def backend_name(self) -> str:
        """Short backend identifier: ``'swig'`` or ``'ipc'``."""

    @property
    @abc.abstractmethod
    def scope(self) -> str:
        """Primary editor scope that launched Coppr (``'pcb'``, ``'schematic'``, or ``'project_manager'``)."""

    @abc.abstractmethod
    def is_available(self) -> bool:
        """Return True when connected to a live KiCad runtime."""

    @abc.abstractmethod
    def get_kicad_version(self) -> Optional[str]:
        """Return the connected KiCad build version string, or None."""

    @abc.abstractmethod
    def has_active_pcb(self) -> bool:
        """Return True if a PCB document is currently open."""

    @abc.abstractmethod
    def has_active_schematic(self) -> bool:
        """Return True if a Schematic document is currently open."""

    def has_active_document(self) -> bool:
        """Return True if either a PCB or Schematic document is currently open."""
        return self.has_active_pcb() or self.has_active_schematic()

    @abc.abstractmethod
    def get_active_board_path(self) -> Optional[Path]:
        """Return the resolved path to the currently open ``.kicad_pcb``, or None."""

    @abc.abstractmethod
    def get_active_schematic_path(self) -> Optional[Path]:
        """Return the resolved path to the currently open ``.kicad_sch``, or None."""

    @abc.abstractmethod
    def get_project_dir(self) -> Optional[Path]:
        """Return the resolved KiCad project directory, or None."""

    @abc.abstractmethod
    def is_board_modified(self) -> bool:
        """Return True when the open PCB document has unsaved changes."""

    @abc.abstractmethod
    def is_schematic_modified(self) -> bool:
        """Return True when the open Schematic document has unsaved changes."""

    @abc.abstractmethod
    def save_active_board(self) -> Tuple[bool, str]:
        """Save the open PCB document to disk. Returns ``(ok, path_or_error)``."""

    @abc.abstractmethod
    def save_active_schematic(self) -> Tuple[bool, str]:
        """Save the open Schematic document to disk. Returns ``(ok, path_or_error)``."""

    @abc.abstractmethod
    def list_board_references(self) -> List[str]:
        """Return sorted component reference designators present on the active PCB."""

    @abc.abstractmethod
    def list_schematic_references(self) -> List[str]:
        """Return sorted component reference designators present in the active Schematic."""

    @abc.abstractmethod
    def focus_reference(self, refdes: str, *, target: str = "auto") -> bool:
        """Select and focus a component by reference designator.

        ``target`` may be ``'auto'`` (follows ``self.scope`` and falls back to the
        other open editor), ``'pcb'``, ``'schematic'``, or ``'both'``.
        """

    @abc.abstractmethod
    def supports_footprint_placement(self) -> bool:
        """Return True when live footprint placement onto an open PCB is supported."""

    @abc.abstractmethod
    def supports_symbol_placement(self) -> bool:
        """Return True when live symbol placement onto an open Schematic is supported."""

    @abc.abstractmethod
    def load_and_place_footprint(
        self,
        pretty_dir: Path,
        fp_name: str,
        *,
        lib_name: Optional[str] = None,
        reference: Optional[str] = None,
        ref_prefix: str = "U",
        value: Optional[str] = None,
        x_mm: Optional[float] = None,
        y_mm: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Load and place a footprint onto the active PCB."""

    @abc.abstractmethod
    def place_symbol(
        self,
        lib_name: str,
        symbol_name: str,
        *,
        sym_lib_path: Optional[Path] = None,
        reference: Optional[str] = None,
        ref_prefix: str = "U",
        value: Optional[str] = None,
        x_mm: Optional[float] = None,
        y_mm: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Place a schematic symbol from a project library onto the active Schematic."""

    def focus_button_label(self) -> str:
        """Return a clear context-aware button label for cross-probing findings."""
        has_pcb = self.has_active_pcb()
        has_sch = self.has_active_schematic()
        if has_pcb and has_sch:
            return "Focus Component in KiCad"
        if has_sch and not has_pcb:
            return "Focus Component in Schematic"
        return "Focus Component in PCB"

    def close(self) -> None:
        """Release any underlying transport resources (no-op for SWIG)."""


class SwigBackend(KiCadBackend):
    """KiCad 8/9/10 backend delegating 1:1 to ``pcb_bridge`` and ``pcbnew``."""

    def __init__(self, board: Any = None, *, resolve_active: bool = True) -> None:
        if board is not None:
            self._board = board
        elif resolve_active:
            self._board = pcb_bridge.get_active_board()
        else:
            self._board = None

    @property
    def board(self) -> Any:
        return self._board

    @property
    def backend_name(self) -> str:
        return "swig"

    @property
    def scope(self) -> str:
        return SCOPE_PCB

    def is_available(self) -> bool:
        return pcb_bridge.is_pcbnew_available() or self._board is not None

    def get_kicad_version(self) -> Optional[str]:
        return pcb_bridge.get_kicad_version()

    def has_active_pcb(self) -> bool:
        return self._board is not None

    def has_active_schematic(self) -> bool:
        return False

    def get_active_board_path(self) -> Optional[Path]:
        if self._board is None:
            return None
        return pcb_bridge.get_active_board_path(self._board)

    def get_active_schematic_path(self) -> Optional[Path]:
        return None

    def get_project_dir(self) -> Optional[Path]:
        if self._board is None:
            return None
        return pcb_bridge.get_project_dir(self._board)

    def is_board_modified(self) -> bool:
        if self._board is None:
            return False
        return pcb_bridge.is_board_modified(self._board)

    def is_schematic_modified(self) -> bool:
        return False

    def save_active_board(self) -> Tuple[bool, str]:
        return pcb_bridge.save_active_board(self._board)

    def save_active_schematic(self) -> Tuple[bool, str]:
        return False, "Saving the Schematic Editor requires KiCad 11+ IPC API."

    def list_board_references(self) -> List[str]:
        return pcb_bridge.list_board_references(self._board)

    def list_schematic_references(self) -> List[str]:
        return []

    def focus_reference(self, refdes: str, *, target: str = "auto") -> bool:
        if target == SCOPE_SCHEMATIC or self._board is None:
            return False
        return pcb_bridge.focus_reference(self._board, refdes)

    def supports_footprint_placement(self) -> bool:
        return self._board is not None

    def supports_symbol_placement(self) -> bool:
        return False

    def load_and_place_footprint(
        self,
        pretty_dir: Path,
        fp_name: str,
        *,
        lib_name: Optional[str] = None,
        reference: Optional[str] = None,
        ref_prefix: str = "U",
        value: Optional[str] = None,
        x_mm: Optional[float] = None,
        y_mm: Optional[float] = None,
    ) -> Dict[str, Any]:
        _ = lib_name
        return pcb_bridge.load_and_place_footprint(
            self._board,
            pretty_dir,
            fp_name,
            reference=reference,
            ref_prefix=ref_prefix,
            value=value,
            x_mm=x_mm,
            y_mm=y_mm,
        )

    def place_symbol(
        self,
        lib_name: str,
        symbol_name: str,
        *,
        sym_lib_path: Optional[Path] = None,
        reference: Optional[str] = None,
        ref_prefix: str = "U",
        value: Optional[str] = None,
        x_mm: Optional[float] = None,
        y_mm: Optional[float] = None,
    ) -> Dict[str, Any]:
        _ = (lib_name, symbol_name, sym_lib_path, reference, ref_prefix, value, x_mm, y_mm)
        raise RuntimeError(
            "Live schematic symbol placement requires KiCad 11+ IPC API. "
            "The symbol has been installed into your project library — press 'A' in Schematic Editor to place it."
        )


def create_backend(
    *,
    board: Any = None,
    backend: Optional[KiCadBackend] = None,
    scope: str = SCOPE_PCB,
    prefer_ipc: bool = False,
    ipc_socket: Optional[str] = None,
    ipc_token: Optional[str] = None,
    project_dir: Optional[Path] = None,
) -> KiCadBackend:
    """Resolve the active KiCad backend cleanly for SWIG (v8-10) or IPC (v11+)."""
    if backend is not None:
        return backend
    if board is not None:
        return SwigBackend(board=board)
    if prefer_ipc or ipc_socket or ipc_token or not pcb_bridge.is_pcbnew_available():
        from .ipc_bridge import IpcBackend, is_ipc_available

        if prefer_ipc or ipc_socket or ipc_token or is_ipc_available():
            try:
                ipc = IpcBackend(
                    scope=scope,
                    socket_path=ipc_socket,
                    kicad_token=ipc_token,
                    project_dir=project_dir,
                )
                if prefer_ipc or ipc_socket or ipc_token or ipc.is_available():
                    return ipc
            except Exception:
                if prefer_ipc:
                    raise
    return SwigBackend(board=None)
