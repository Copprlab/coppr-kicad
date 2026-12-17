"""KiCad 11+ IPC API bridge powered by ``kicad-python`` (``kipy``).

Supports multi-scope integration across **PCB Editor**, **Schematic Editor**,
and **Project Manager**:
  - Active PCB / Schematic document and project directory discovery (``GetOpenDocuments``)
  - Document save and dirty-state checks (``SaveDocument``, ``GetDocumentModifiedState``)
  - Component lookup, selection, and focus/highlight (``GetItems``, ``ClearSelection``,
    ``AddToSelection``, ``FocusOnItems``) in **both** PCB Editor and Schematic Editor
  - Footprint placement (``PlaceFootprintFromLibrary`` with ``ParseAndCreateItemsFromString``
    fallback for ``.kicad_mod`` files)
  - Schematic symbol placement (``PlaceSymbolFromLibrary`` with live library table
    registration/reload)

Gracefully degrades when ``kicad-python`` is not installed (e.g. KiCad 8/9/10 SWIG
environments or stdlib-only unit tests).
"""
from __future__ import annotations

import os
import re
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .backend import (
    SCOPE_PCB,
    SCOPE_PROJECT,
    SCOPE_SCHEMATIC,
    VALID_SCOPES,
    KiCadBackend,
)
from .ipc_proto_compat import (
    DMS_MODIFIED,
    KOT_SCH_SYMBOL,
    LLS_LOADING,
    LT_FOOTPRINT,
    LT_SYMBOL,
    LTS_PROJECT,
    get_kicad11_protos,
)

try:
    import kipy  # type: ignore[import-not-found]
    from kipy import KiCad as _KipyKiCad  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover - exercised outside KiCad 11 venv
    kipy = None  # type: ignore[assignment]
    _KipyKiCad = None  # type: ignore[assignment]


_SCHEMATIC_GRID_MM = 1.27  # 50 mil standard KiCad schematic grid
_DEFAULT_PCB_POS_MM = (100.0, 100.0)
_DEFAULT_SCH_POS_MM = (101.6, 76.2)  # 4000 mil, 3000 mil (exact 50 mil grid)


def is_kipy_installed() -> bool:
    """Return True when the ``kicad-python`` (``kipy``) package is importable."""
    return kipy is not None


def is_ipc_available() -> bool:
    """Return True when ``kipy`` is installed and a KiCad IPC socket env/file exists."""
    if kipy is None:
        return False
    if os.environ.get("KICAD_API_SOCKET", "").strip():
        return True
    try:
        from kipy.kicad import _default_socket_path  # type: ignore[import-not-found]

        sock = str(_default_socket_path() or "").removeprefix("ipc://")
        return bool(sock) and Path(sock).exists()
    except Exception:
        return False


def _snap_to_grid(value_mm: float, grid_mm: float = _SCHEMATIC_GRID_MM) -> float:
    return round(round(float(value_mm) / grid_mm) * grid_mm, 4)


def _next_reference_from_used(used_refs: Iterable[str], prefix: str = "U") -> str:
    clean_prefix = re.sub(r"[^A-Za-z]", "", prefix or "U").upper() or "U"
    used = {str(r or "").strip().upper() for r in used_refs if str(r or "").strip()}
    idx = 1
    while f"{clean_prefix}{idx}" in used:
        idx += 1
    return f"{clean_prefix}{idx}"


def _extract_reference(item: Any) -> str:
    """Extract a component reference designator from a kipy Footprint or Symbol item."""
    if item is None:
        return ""
    # kipy SchematicSymbolInstance exposes `.reference` property directly
    ref_attr = getattr(item, "reference", None)
    if isinstance(ref_attr, str) and ref_attr.strip():
        return ref_attr.strip()
    # Both FootprintInstance and SchematicSymbolInstance expose `.reference_field.text.value` (kipy wrapper)
    # or `.reference_field.text.text` (raw protobuf kiapi.common.types.Text)
    ref_field = getattr(item, "reference_field", None)
    if ref_field is not None:
        text_obj = getattr(ref_field, "text", None)
        if text_obj is not None:
            for attr in ("value", "text"):
                val = getattr(text_obj, attr, None)
                if isinstance(val, str) and val.strip():
                    return val.strip()
        if isinstance(ref_field, str) and ref_field.strip():
            return ref_field.strip()
    # Fallback for raw protobuf or simple mocks
    getter = getattr(item, "GetReference", None)
    if callable(getter):
        try:
            return str(getter() or "").strip()
        except Exception:
            return ""
    return ""


def _set_item_reference_and_value(
    item: Any,
    reference: Optional[str] = None,
    value: Optional[str] = None,
) -> None:
    """Mutate reference and value fields on a kipy FootprintInstance or SchematicSymbolInstance."""
    if reference:
        clean_ref = reference.strip()
        ref_field = getattr(item, "reference_field", None)
        if ref_field is not None and getattr(ref_field, "text", None) is not None:
            ref_field.text.value = clean_ref
        elif hasattr(item, "reference"):
            try:
                item.reference = clean_ref
            except Exception:
                pass
    if value:
        clean_val = value.strip()
        val_field = getattr(item, "value_field", None)
        if val_field is not None and getattr(val_field, "text", None) is not None:
            val_field.text.value = clean_val
        elif hasattr(item, "value"):
            try:
                item.value = clean_val
            except Exception:
                pass


def _unwrap_footprint_lib_sexpr(raw_text: str) -> str:
    """Extract inner ``(footprint ...)`` from KiCad 11 ``(kicad_footprint_lib ...)`` if wrapped."""
    text = raw_text.strip()
    if not text.startswith("(kicad_footprint_lib"):
        return text
    idx = text.find("(footprint")
    if idx < 0:
        return text
    depth = 0
    in_str = False
    escaped = False
    for pos in range(idx, len(text)):
        ch = text[pos]
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
        else:
            if ch == '"':
                in_str = True
            elif ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    return text[idx : pos + 1]
    return text[idx:]


def _prepare_footprint_sexpr(
    mod_text: str,
    *,
    reference: str,
    value: Optional[str],
    x_mm: float,
    y_mm: float,
) -> str:
    """Prepare a `.kicad_mod` S-expression for ``ParseAndCreateItemsFromString`` placement."""
    sexpr = _unwrap_footprint_lib_sexpr(mod_text)
    esc_ref = reference.replace("\\", "\\\\").replace('"', '\\"')
    # Update Reference property (KiCad 8+ format) or fp_text reference (legacy format)
    sexpr = re.sub(
        r'(\(property\s+"Reference"\s+)"[^"]*"',
        rf'\1"{esc_ref}"',
        sexpr,
        count=1,
    )
    sexpr = re.sub(
        r'(\(fp_text\s+reference\s+)"[^"]*"',
        rf'\1"{esc_ref}"',
        sexpr,
        count=1,
    )
    if value:
        esc_val = value.replace("\\", "\\\\").replace('"', '\\"')
        sexpr = re.sub(
            r'(\(property\s+"Value"\s+)"[^"]*"',
            rf'\1"{esc_val}"',
            sexpr,
            count=1,
        )
        sexpr = re.sub(
            r'(\(fp_text\s+value\s+)"[^"]*"',
            rf'\1"{esc_val}"',
            sexpr,
            count=1,
        )

    # Ensure top-level placement coordinate is injected after `(layer ...)` if absent
    # Note: footprints in `.kicad_mod` normally omit top-level `(at x y)` so we inject it right
    # after the top-level `(layer "...")` token when missing.
    has_top_at = bool(re.match(r"^\(footprint\b[^{}]*?\n\s*\((?:at|transform)\b", sexpr))
    if not has_top_at:
        sexpr = re.sub(
            r'(\(layer\s+"[^"]+"\))',
            rf"\1\n\t(at {x_mm:.4f} {y_mm:.4f})",
            sexpr,
            count=1,
        )
    return sexpr


def _is_headless_api_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return "headless" in msg or "interactive mode" in msg or "not available in cli" in msg


def _doc_type_enum(name: str) -> Any:
    """Resolve ``kipy.proto.common.types.DocumentType.<name>`` cleanly."""
    try:
        from kipy.proto.common.types import DocumentType  # type: ignore[import-not-found]

        return getattr(DocumentType, name)
    except Exception:
        # Standard protobuf enum integers from api/proto/common/types/base_types.proto
        return {
            "DOCTYPE_SCHEMATIC": 1,
            "DOCTYPE_SYMBOL": 2,
            "DOCTYPE_PCB": 3,
            "DOCTYPE_FOOTPRINT": 4,
            "DOCTYPE_DRAWING_SHEET": 5,
            "DOCTYPE_PROJECT": 6,
        }[name]


def _make_vector2_mm(x_mm: float, y_mm: float) -> Any:
    """Build a ``kipy.geometry.Vector2`` from millimeter coordinates."""
    try:
        from kipy.geometry import Vector2  # type: ignore[import-not-found]

        if callable(getattr(Vector2, "from_xy_mm", None)):
            return Vector2.from_xy_mm(float(x_mm), float(y_mm))
        return Vector2.from_xy(int(round(float(x_mm) * 1_000_000)), int(round(float(y_mm) * 1_000_000)))
    except Exception:
        return {"x_nm": int(round(float(x_mm) * 1_000_000)), "y_nm": int(round(float(y_mm) * 1_000_000))}


class _RawSchematicEditor:
    """Minimal protobuf-backed Schematic editor adapter for ``kicad-python 0.9.3``.

    ``kicad-python 0.9.3`` shipped an incomplete ``kipy/schematic.py`` that raises
    ``ImportError`` on import. This lightweight adapter speaks the exact KiCad 11
    schematic IPC commands directly over ``KiCadClient`` until ``kicad-python >= 0.10.0``
    is installed.
    """

    def __init__(self, raw_client: Any, doc: Any) -> None:
        self._kicad = raw_client
        self._doc = doc

    def save(self) -> None:
        from google.protobuf.empty_pb2 import Empty  # type: ignore[import-not-found]
        from kipy.proto.common.commands import editor_commands_pb2  # type: ignore[import-not-found]

        cmd = editor_commands_pb2.SaveDocument()
        cmd.document.CopyFrom(self._doc)
        self._kicad.send(cmd, Empty)

    def get_symbols(self) -> List[Any]:
        from kipy.proto.common.commands import editor_commands_pb2  # type: ignore[import-not-found]

        protos = get_kicad11_protos()
        if protos is None:
            return []
        cmd = editor_commands_pb2.GetItems()
        cmd.header.document.CopyFrom(self._doc)
        cmd.types.append(KOT_SCH_SYMBOL)
        resp = self._kicad.send(cmd, editor_commands_pb2.GetItemsResponse)
        out: List[Any] = []
        for any_item in resp.items:
            sym = protos.SchematicSymbolInstance()
            if any_item.Unpack(sym):
                out.append(sym)
        return out

    def clear_selection(self) -> None:
        from google.protobuf.empty_pb2 import Empty  # type: ignore[import-not-found]
        from kipy.proto.common.commands import editor_commands_pb2  # type: ignore[import-not-found]

        cmd = editor_commands_pb2.ClearSelection()
        cmd.header.document.CopyFrom(self._doc)
        self._kicad.send(cmd, Empty)

    def add_to_selection(self, items: Sequence[Any]) -> List[Any]:
        from kipy.proto.common.commands import editor_commands_pb2  # type: ignore[import-not-found]

        cmd = editor_commands_pb2.AddToSelection()
        cmd.header.document.CopyFrom(self._doc)
        for item in items:
            item_id = getattr(item, "id", None)
            if item_id is not None:
                cmd.items.append(item_id)
        self._kicad.send(cmd, editor_commands_pb2.SelectionResponse)
        return list(items)

    def _item_from_message(self, any_item: Any) -> Any:
        protos = get_kicad11_protos()
        if protos is None:
            return any_item
        sym = protos.SchematicSymbolInstance()
        if any_item.Unpack(sym):
            return sym
        return any_item


class IpcBackend(KiCadBackend):
    """KiCad 11+ IPC API backend supporting PCB Editor, Schematic Editor, and Project Manager."""

    def __init__(
        self,
        *,
        scope: str = SCOPE_PCB,
        kicad: Any = None,
        socket_path: Optional[str] = None,
        kicad_token: Optional[str] = None,
        client_name: str = "com.copprlab.kicad",
        timeout_ms: int = 5000,
        project_dir: Optional[Path] = None,
    ) -> None:
        if scope not in VALID_SCOPES:
            raise ValueError(f"Unsupported KiCad IPC scope {scope!r}; expected one of {sorted(VALID_SCOPES)}")
        self._scope = scope
        self._kicad = kicad
        self._socket_path = socket_path if socket_path is not None else os.environ.get("KICAD_API_SOCKET")
        self._kicad_token = kicad_token if kicad_token is not None else os.environ.get("KICAD_API_TOKEN")
        self._client_name = client_name
        self._timeout_ms = int(timeout_ms)
        self._fallback_project_dir = Path(project_dir).resolve() if project_dir is not None else None
        self._owns_client = kicad is None

    @property
    def backend_name(self) -> str:
        return "ipc"

    @property
    def scope(self) -> str:
        return self._scope

    def _ensure_client(self) -> Any:
        if self._kicad is not None:
            return self._kicad
        if _KipyKiCad is None:
            raise RuntimeError(
                "kicad-python (kipy) is not installed. KiCad 11 installs it automatically from "
                "requirements.txt into the plugin virtual environment."
            )
        kwargs: Dict[str, Any] = {
            "client_name": self._client_name,
            "timeout_ms": self._timeout_ms,
        }
        if self._socket_path:
            kwargs["socket_path"] = self._socket_path
        if self._kicad_token:
            kwargs["kicad_token"] = self._kicad_token
        self._kicad = _KipyKiCad(**kwargs)
        self._owns_client = True
        return self._kicad

    def _raw_client(self, editor_or_kicad: Any) -> Any:
        """Return underlying ``KiCadClient`` for sending protobuf commands directly."""
        for attr in ("_client", "_kicad", "client"):
            val = getattr(editor_or_kicad, attr, None)
            if callable(val):
                try:
                    val = val()
                except Exception:
                    val = None
            if val is not None and callable(getattr(val, "send", None)):
                return val
        if callable(getattr(editor_or_kicad, "send", None)):
            return editor_or_kicad
        return None

    def _get_open_documents(self, doc_type_name: str) -> List[Any]:
        try:
            client = self._ensure_client()
            docs = client.get_open_documents(_doc_type_enum(doc_type_name))
            return list(docs or [])
        except Exception:
            return []

    def _get_board(self) -> Any:
        try:
            client = self._ensure_client()
            return client.get_board()
        except Exception:
            return None

    def _get_schematic(self) -> Any:
        try:
            client = self._ensure_client()
            getter = getattr(client, "get_schematic", None)
            if callable(getter):
                try:
                    return getter()
                except ImportError:
                    pass
            docs = self._get_open_documents("DOCTYPE_SCHEMATIC")
            if not docs:
                return None
            raw = self._raw_client(client)
            if raw is None:
                return None
            try:
                from kipy.schematic import Schematic  # type: ignore[import-not-found]

                return Schematic(raw, docs[0])
            except Exception:
                return _RawSchematicEditor(raw, docs[0])
        except Exception:
            return None

    def _doc_spec_of(self, editor: Any, fallback_doc_type: str) -> Any:
        doc = getattr(editor, "_doc", None)
        if doc is not None:
            return doc
        doc_fn = getattr(editor, "document", None)
        if callable(doc_fn):
            try:
                return doc_fn()
            except Exception:
                pass
        docs = self._get_open_documents(fallback_doc_type)
        return docs[0] if docs else None

    # -- Availability & version -----------------------------------------------

    def is_available(self) -> bool:
        try:
            client = self._ensure_client()
            ping = getattr(client, "ping", None)
            if callable(ping):
                ping()
                return True
            ver = getattr(client, "get_version", None)
            if callable(ver):
                return ver() is not None
            return True
        except Exception:
            return False

    def get_kicad_version(self) -> Optional[str]:
        try:
            client = self._ensure_client()
            ver = client.get_version()
            if ver is None:
                return None
            full = getattr(ver, "full_version", None)
            return str(full) if full else str(ver)
        except Exception:
            return None

    # -- Open documents & project path ----------------------------------------

    def has_active_pcb(self) -> bool:
        return bool(self._get_open_documents("DOCTYPE_PCB"))

    def has_active_schematic(self) -> bool:
        return bool(self._get_open_documents("DOCTYPE_SCHEMATIC"))

    @staticmethod
    def _extract_project_path(doc: Any) -> Optional[Path]:
        if doc is None:
            return None
        proj = getattr(doc, "project", None)
        raw_path = str(getattr(proj, "path", "") or "").strip() if proj is not None else ""
        if not raw_path:
            return None
        try:
            return Path(raw_path).resolve()
        except OSError:
            return Path(raw_path)

    def get_active_board_path(self) -> Optional[Path]:
        docs = self._get_open_documents("DOCTYPE_PCB")
        if not docs:
            return None
        doc = docs[0]
        board_fn = str(getattr(doc, "board_filename", "") or "").strip()
        proj_dir = self._extract_project_path(doc)
        if not board_fn:
            return None
        candidate = Path(board_fn)
        if not candidate.is_absolute() and proj_dir is not None:
            candidate = proj_dir / candidate
        try:
            return candidate.resolve()
        except OSError:
            return candidate

    def get_active_schematic_path(self) -> Optional[Path]:
        docs = self._get_open_documents("DOCTYPE_SCHEMATIC")
        if not docs:
            return None
        doc = docs[0]
        proj = getattr(doc, "project", None)
        proj_dir = self._extract_project_path(doc)
        proj_name = str(getattr(proj, "name", "") or "").strip() if proj is not None else ""
        if proj_dir is not None and proj_name:
            cand = proj_dir / (proj_name if proj_name.endswith(".kicad_sch") else f"{proj_name}.kicad_sch")
            try:
                return cand.resolve()
            except OSError:
                return cand
        return None

    def get_project_dir(self) -> Optional[Path]:
        search_order = (
            ("DOCTYPE_SCHEMATIC", "DOCTYPE_PCB", "DOCTYPE_PROJECT")
            if self._scope == SCOPE_SCHEMATIC
            else ("DOCTYPE_PCB", "DOCTYPE_SCHEMATIC", "DOCTYPE_PROJECT")
        )
        for dtype in search_order:
            docs = self._get_open_documents(dtype)
            for doc in docs:
                proj_dir = self._extract_project_path(doc)
                if proj_dir is not None:
                    return proj_dir
                if dtype == "DOCTYPE_PCB":
                    bpath = self.get_active_board_path()
                    if bpath is not None:
                        return bpath.parent
        return self._fallback_project_dir

    # -- Save & dirty state ---------------------------------------------------

    def _is_editor_modified(self, editor: Any, doc_type: str) -> bool:
        if editor is None:
            return False
        checker = getattr(editor, "is_document_modified", None)
        if callable(checker):
            try:
                return bool(checker())
            except Exception:
                pass
        # Direct protobuf fallback for KiCad 11 GetDocumentModifiedState (works on kipy 0.9.3+ and 0.10+)
        try:
            protos = get_kicad11_protos()
            if protos is not None:
                doc_spec = self._doc_spec_of(editor, doc_type)
                raw = self._raw_client(editor) or self._raw_client(self._ensure_client())
                if doc_spec is not None and raw is not None:
                    cmd = protos.GetDocumentModifiedState()
                    cmd.document.CopyFrom(doc_spec)
                    resp = raw.send(cmd, protos.GetDocumentModifiedStateResponse)
                    return bool(resp.state == DMS_MODIFIED)
        except Exception:
            pass
        return False

    def is_board_modified(self) -> bool:
        return self._is_editor_modified(self._get_board(), "DOCTYPE_PCB")

    def is_schematic_modified(self) -> bool:
        return self._is_editor_modified(self._get_schematic(), "DOCTYPE_SCHEMATIC")

    def save_active_board(self) -> Tuple[bool, str]:
        board = self._get_board()
        if board is None:
            return False, "No active KiCad board is open."
        board_path = self.get_active_board_path()
        if board_path is None:
            return (
                False,
                "The open board has not been saved to a file yet. Use File -> Save As in PCB Editor first.",
            )
        try:
            board.save()
            return True, str(board_path)
        except Exception as exc:  # noqa: BLE001
            return False, f"Could not save {board_path.name}: {exc}"

    def save_active_schematic(self) -> Tuple[bool, str]:
        sch = self._get_schematic()
        if sch is None:
            return False, "No active KiCad schematic is open."
        sch_path = self.get_active_schematic_path()
        if sch_path is None:
            return (
                False,
                "The open schematic has not been saved to a file yet. Use File -> Save As in Schematic Editor first.",
            )
        try:
            sch.save()
            return True, str(sch_path)
        except Exception as exc:  # noqa: BLE001
            return False, f"Could not save {sch_path.name}: {exc}"

    # -- Reference listing & focus/highlight ----------------------------------

    def list_board_references(self) -> List[str]:
        board = self._get_board()
        if board is None:
            return []
        try:
            footprints = list(board.get_footprints() or [])
        except Exception:
            return []
        refs = [_extract_reference(fp) for fp in footprints]
        return sorted({r for r in refs if r})

    def list_schematic_references(self) -> List[str]:
        sch = self._get_schematic()
        if sch is None:
            return []
        try:
            symbols = list(sch.get_symbols() or [])
        except Exception:
            return []
        refs = [_extract_reference(sym) for sym in symbols]
        return sorted({r for r in refs if r})

    def _send_focus_on_items(self, editor: Any, doc_type: str, target_items: Sequence[Any]) -> bool:
        """Invoke KiCad 11 ``FocusOnItems`` for the matched items."""
        if not target_items:
            return False
        # High-level wrapper if present on future kicad-python
        focus_fn = getattr(editor, "focus_on_items", None)
        if callable(focus_fn):
            try:
                focus_fn(list(target_items))
                return True
            except Exception as exc:
                if _is_headless_api_error(exc):
                    return False
                raise
        # Direct protobuf call (KiCad 11 FocusOnItems; works on kipy 0.9.3+ and 0.10+)
        try:
            from google.protobuf.empty_pb2 import Empty  # type: ignore[import-not-found]

            protos = get_kicad11_protos()
            if protos is not None:
                doc_spec = self._doc_spec_of(editor, doc_type)
                raw = self._raw_client(editor) or self._raw_client(self._ensure_client())
                if doc_spec is not None and raw is not None:
                    cmd = protos.FocusOnItems()
                    cmd.document.CopyFrom(doc_spec)
                    for item in target_items:
                        item_id = getattr(item, "id", None)
                        if item_id is not None:
                            cmd.items.append(item_id)
                    if len(cmd.items) > 0:
                        raw.send(cmd, Empty)
                        return True
        except Exception as exc:
            if _is_headless_api_error(exc):
                return False
        return False

    def _find_matching_items(self, items: Sequence[Any], refdes: str) -> List[Any]:
        needle = (refdes or "").strip()
        if not needle:
            return []
        exact = [it for it in items if _extract_reference(it) == needle]
        if exact:
            return exact
        needle_upper = needle.upper()
        return [it for it in items if _extract_reference(it).upper() == needle_upper]

    def _select_and_focus_in_editor(self, editor: Any, doc_type: str, items: Sequence[Any], refdes: str) -> bool:
        matches = self._find_matching_items(items, refdes)
        if not matches:
            return False
        # Clear selection -> Add to selection -> Focus viewport on item(s)
        clear_fn = getattr(editor, "clear_selection", None)
        add_fn = getattr(editor, "add_to_selection", None)
        headless_selection = False
        if callable(clear_fn):
            try:
                clear_fn()
            except Exception as exc:
                if _is_headless_api_error(exc):
                    headless_selection = True
                else:
                    raise
        if callable(add_fn) and not headless_selection:
            try:
                add_fn(matches)
            except Exception as exc:
                if _is_headless_api_error(exc):
                    headless_selection = True
                else:
                    raise
        self._send_focus_on_items(editor, doc_type, matches)
        return True

    def focus_board_reference(self, refdes: str) -> bool:
        """Select and focus a footprint by reference designator in PCB Editor."""
        board = self._get_board()
        if board is None:
            return False
        try:
            footprints = list(board.get_footprints() or [])
        except Exception:
            return False
        return self._select_and_focus_in_editor(board, "DOCTYPE_PCB", footprints, refdes)

    def focus_schematic_reference(self, refdes: str) -> bool:
        """Select and focus a symbol by reference designator in Schematic Editor."""
        sch = self._get_schematic()
        if sch is None:
            return False
        try:
            symbols = list(sch.get_symbols() or [])
        except Exception:
            return False
        return self._select_and_focus_in_editor(sch, "DOCTYPE_SCHEMATIC", symbols, refdes)

    def focus_reference(self, refdes: str, *, target: str = "auto") -> bool:
        needle = (refdes or "").strip()
        if not needle:
            return False
        if target == SCOPE_PCB:
            return self.focus_board_reference(needle)
        if target == SCOPE_SCHEMATIC:
            return self.focus_schematic_reference(needle)
        if target == "both":
            sch_ok = self.focus_schematic_reference(needle)
            pcb_ok = self.focus_board_reference(needle)
            return sch_ok or pcb_ok

        # target == "auto": prioritize the scope that launched Coppr, fall back to the other open editor
        if self._scope == SCOPE_SCHEMATIC:
            if self.focus_schematic_reference(needle):
                return True
            return self.focus_board_reference(needle)
        if self.focus_board_reference(needle):
            return True
        return self.focus_schematic_reference(needle)

    # -- Live library registration / reload helper ----------------------------

    def _ensure_project_library_loaded(self, lib_type_name: str, lib_name: str, uri: str) -> None:
        """Best-effort register/load/reload a project library over KiCad 11 IPC before placement."""
        try:
            client = self._ensure_client()
            raw = self._raw_client(client)
            protos = get_kicad11_protos()
            if raw is None or protos is None:
                return

            lib_type = LT_SYMBOL if lib_type_name == "LT_SYMBOL" else LT_FOOTPRINT
            scope_proj = LTS_PROJECT

            # 1. Ensure library row exists in KiCad's live project library table
            try:
                add_cmd = protos.AddLibraryTableEntry()
                add_cmd.scope = scope_proj
                add_cmd.entry.nickname = lib_name
                add_cmd.entry.uri = uri
                add_cmd.entry.type = lib_type
                add_cmd.entry.scope = scope_proj
                add_cmd.entry.description = "Coppr verified project library"
                raw.send(add_cmd, protos.LibraryCommandStatus)
            except Exception:
                # Entry may already exist in sym-lib-table / fp-lib-table; continue to load/reload
                pass

            # 2. Trigger library loading (required in headless api-server) + reload target nickname
            try:
                load_cmd = protos.LoadAllLibraries()
                load_cmd.type.append(lib_type)
                raw.send(load_cmd, protos.LibraryCommandStatus)
            except Exception:
                pass
            try:
                reload_cmd = protos.ReloadLibrary()
                reload_cmd.type = lib_type
                reload_cmd.scope = scope_proj
                reload_cmd.nickname.append(lib_name)
                raw.send(reload_cmd, protos.LibraryCommandStatus)
            except Exception:
                pass

            # 3. Poll GetLibraryStatuses until async loading completes (<= 5s)
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                try:
                    st_cmd = protos.GetLibraryStatuses()
                    st_cmd.types.append(lib_type)
                    st_cmd.scope = scope_proj
                    resp = raw.send(st_cmd, protos.LibraryStatusResponse)
                    entries = list(getattr(resp, "libraries", []) or [])
                    if not any(getattr(e, "status", 0) == LLS_LOADING for e in entries):
                        break
                except Exception:
                    break
                time.sleep(0.05)
        except Exception:
            return

    # -- Placement capabilities & placement methods ---------------------------

    def supports_footprint_placement(self) -> bool:
        return self.has_active_pcb()

    def supports_symbol_placement(self) -> bool:
        if not self.has_active_schematic():
            return False
        sch = self._get_schematic()
        if sch is None:
            return False
        if callable(getattr(sch, "place_symbol_from_library", None)):
            return True
        return get_kicad11_protos() is not None and self._raw_client(sch) is not None

    def _choose_pcb_placement_mm(self, board: Any) -> Tuple[float, float]:
        try:
            existing = list(board.get_footprints() or [])
            if existing:
                xs: List[float] = []
                ys: List[float] = []
                for fp in existing:
                    pos = getattr(fp, "position", None)
                    if pos is not None and hasattr(pos, "x") and hasattr(pos, "y"):
                        xs.append(float(pos.x) / 1_000_000.0)
                        ys.append(float(pos.y) / 1_000_000.0)
                if xs and ys:
                    return round(max(xs) + 12.0, 3), round(min(ys), 3)
        except Exception:
            pass
        return _DEFAULT_PCB_POS_MM

    def _choose_schematic_placement_mm(self, sch: Any) -> Tuple[float, float]:
        try:
            existing = list(sch.get_symbols() or [])
            if existing:
                xs: List[float] = []
                ys: List[float] = []
                for sym in existing:
                    pos = getattr(sym, "position", None)
                    if pos is not None and hasattr(pos, "x") and hasattr(pos, "y"):
                        xs.append(float(pos.x) / 1_000_000.0)
                        ys.append(float(pos.y) / 1_000_000.0)
                if xs and ys:
                    return _snap_to_grid(max(xs) + 25.4), _snap_to_grid(min(ys))
        except Exception:
            pass
        return _DEFAULT_SCH_POS_MM

    def _place_footprint_via_string(
        self,
        board: Any,
        mod_file: Path,
        *,
        assigned_ref: str,
        value: Optional[str],
        x_mm: float,
        y_mm: float,
    ) -> Any:
        if not mod_file.is_file():
            raise FileNotFoundError(f"Footprint file not found: {mod_file}")
        raw_sexpr = mod_file.read_text(encoding="utf-8")
        prepared = _prepare_footprint_sexpr(
            raw_sexpr,
            reference=assigned_ref,
            value=value,
            x_mm=x_mm,
            y_mm=y_mm,
        )

        # High-level helper if exposed on Board
        parse_fn = getattr(board, "parse_and_create_items_from_string", None)
        if callable(parse_fn):
            created = list(parse_fn(prepared) or [])
            if not created:
                raise RuntimeError(f"KiCad returned no created items for {mod_file.name}.")
            return created[0]

        from kipy.proto.common.commands import editor_commands_pb2  # type: ignore[import-not-found]

        doc_spec = self._doc_spec_of(board, "DOCTYPE_PCB")
        raw = self._raw_client(board) or self._raw_client(self._ensure_client())
        if doc_spec is None or raw is None:
            raise RuntimeError("No active KiCad PCB IPC connection available.")
        cmd = editor_commands_pb2.ParseAndCreateItemsFromString()
        cmd.document.CopyFrom(doc_spec)
        cmd.contents = prepared
        resp = raw.send(cmd, editor_commands_pb2.CreateItemsResponse)
        created_items = getattr(resp, "created_items", None) or []
        if not created_items:
            raise RuntimeError(f"ParseAndCreateItemsFromString created no items for {mod_file.name}.")
        first_res = created_items[0]
        status = getattr(first_res, "status", None)
        if status is not None and getattr(status, "code", 0) not in (0, 1):
            # ISC_OK == 1 in editor_commands.proto
            err_msg = getattr(status, "error_message", "") or f"code={status.code}"
            raise RuntimeError(f"ParseAndCreateItemsFromString failed: {err_msg}")
        unwrap_fn = getattr(board, "_item_from_message", None)
        if callable(unwrap_fn) and getattr(first_res, "item", None) is not None:
            return unwrap_fn(first_res.item)
        return first_res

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
        board = self._get_board()
        if board is None:
            raise RuntimeError("No active KiCad board is open in PCB Editor.")

        pretty = Path(pretty_dir).resolve()
        clean_name = Path(fp_name).stem if str(fp_name).endswith(".kicad_mod") else str(fp_name)
        nickname = (lib_name or pretty.stem or "coppr").strip()
        pos_x, pos_y = (
            (float(x_mm), float(y_mm))
            if (x_mm is not None and y_mm is not None)
            else self._choose_pcb_placement_mm(board)
        )
        assigned_ref = (
            reference.strip()
            if reference and reference.strip()
            else _next_reference_from_used(self.list_board_references(), ref_prefix)
        )
        final_value = (value or clean_name).strip()

        placed_item = None
        method_used = ""
        lib_place_error: Optional[Exception] = None
        place_fn = getattr(board, "place_footprint_from_library", None)
        if callable(place_fn):
            self._ensure_project_library_loaded("LT_FOOTPRINT", nickname, f"${{KIPRJMOD}}/{nickname}.pretty")
            try:
                placed_item = place_fn(f"{nickname}:{clean_name}", position=_make_vector2_mm(pos_x, pos_y))
                method_used = "place_footprint_from_library"
                _set_item_reference_and_value(placed_item, reference=assigned_ref, value=final_value)
                updater = getattr(board, "update_items", None)
                if callable(updater):
                    updater([placed_item])
            except Exception as exc:
                lib_place_error = exc
                placed_item = None

        if placed_item is None:
            protos = get_kicad11_protos()
            raw = self._raw_client(board) or self._raw_client(self._ensure_client())
            doc_spec = self._doc_spec_of(board, "DOCTYPE_PCB")
            if protos is not None and raw is not None and doc_spec is not None:
                self._ensure_project_library_loaded("LT_FOOTPRINT", nickname, f"${{KIPRJMOD}}/{nickname}.pretty")
                try:
                    cmd = protos.PlaceFootprintFromLibrary()
                    cmd.header.document.CopyFrom(doc_spec)
                    cmd.lib_id.library_nickname = nickname
                    cmd.lib_id.entry_name = clean_name
                    vec = _make_vector2_mm(pos_x, pos_y)
                    cmd.position.CopyFrom(getattr(vec, "proto", vec))
                    resp = raw.send(cmd, protos.PlaceFromLibraryResponse)
                    method_used = "place_footprint_from_library"
                    unwrap_fn = getattr(board, "_item_from_message", None)
                    if not callable(unwrap_fn):
                        try:
                            from kipy.board_types import unwrap as unwrap_board_item  # type: ignore[import-not-found]

                            unwrap_fn = unwrap_board_item
                        except Exception:
                            unwrap_fn = None
                    if callable(unwrap_fn) and getattr(resp, "item", None) is not None:
                        placed_item = unwrap_fn(resp.item)
                        _set_item_reference_and_value(placed_item, reference=assigned_ref, value=final_value)
                        updater = getattr(board, "update_items", None)
                        if callable(updater):
                            updater([placed_item])
                    else:
                        placed_item = resp
                except Exception as exc:
                    lib_place_error = exc
                    placed_item = None

        if placed_item is None:
            mod_file = pretty / f"{clean_name}.kicad_mod"
            try:
                placed_item = self._place_footprint_via_string(
                    board,
                    mod_file,
                    assigned_ref=assigned_ref,
                    value=final_value,
                    x_mm=pos_x,
                    y_mm=pos_y,
                )
                method_used = "parse_and_create_items_from_string"
            except Exception as str_exc:
                if lib_place_error is not None:
                    raise RuntimeError(
                        f"PlaceFootprintFromLibrary failed ({lib_place_error}) and "
                        f"ParseAndCreateItemsFromString fallback failed ({str_exc})"
                    ) from str_exc
                raise

        return {
            "reference": _extract_reference(placed_item) or assigned_ref,
            "value": final_value,
            "footprint": clean_name,
            "position_mm": (pos_x, pos_y),
            "method": method_used,
        }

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
        sch = self._get_schematic()
        if sch is None:
            raise RuntimeError("No active KiCad schematic is open in Schematic Editor.")

        nickname = (lib_name or "").strip()
        entry = (symbol_name or "").strip()
        if ":" in entry and not nickname:
            nickname, _, entry = entry.partition(":")
        if not nickname or not entry:
            raise ValueError("Both library nickname and symbol name are required (e.g. 'coppr:ESP32-S3').")

        pos_x, pos_y = (
            (_snap_to_grid(x_mm), _snap_to_grid(y_mm))
            if (x_mm is not None and y_mm is not None)
            else self._choose_schematic_placement_mm(sch)
        )
        assigned_ref = (
            reference.strip()
            if reference and reference.strip()
            else _next_reference_from_used(self.list_schematic_references(), ref_prefix)
        )
        final_value = (value or entry).strip()

        uri = f"${{KIPRJMOD}}/{sym_lib_path.name}" if sym_lib_path is not None else f"${{KIPRJMOD}}/{nickname}.kicad_sym"
        self._ensure_project_library_loaded("LT_SYMBOL", nickname, uri)

        place_fn = getattr(sch, "place_symbol_from_library", None)
        if callable(place_fn):
            placed = place_fn(
                f"{nickname}:{entry}",
                position=_make_vector2_mm(pos_x, pos_y),
                reference=assigned_ref,
            )
            if final_value and getattr(placed, "value", None) != final_value:
                _set_item_reference_and_value(placed, value=final_value)
                updater = getattr(sch, "update_items", None)
                if callable(updater):
                    try:
                        updater([placed])
                    except Exception:
                        pass
            return {
                "reference": _extract_reference(placed) or assigned_ref,
                "value": final_value,
                "symbol": f"{nickname}:{entry}",
                "position_mm": (pos_x, pos_y),
                "method": "place_symbol_from_library",
            }

        # Direct protobuf path (KiCad 11 PlaceSymbolFromLibrary; works on kipy 0.9.3+ and 0.10+)
        protos = get_kicad11_protos()
        raw = self._raw_client(sch) or self._raw_client(self._ensure_client())
        if protos is None or raw is None:
            raise RuntimeError(
                "Live schematic symbol placement requires kicad-python (KiCad 11 IPC bindings). "
                f"The symbol '{nickname}:{entry}' has already been installed in your project library — "
                "press 'A' in Schematic Editor to place it."
            )

        # Preserve active sheet_path returned by GetOpenDocuments(DOCTYPE_SCHEMATIC)
        open_sch_docs = self._get_open_documents("DOCTYPE_SCHEMATIC")
        doc_spec = open_sch_docs[0] if open_sch_docs else self._doc_spec_of(sch, "DOCTYPE_SCHEMATIC")
        if doc_spec is None:
            raise RuntimeError("No active KiCad Schematic document specifier available.")
        cmd = protos.PlaceSymbolFromLibrary()
        cmd.header.document.CopyFrom(doc_spec)
        cmd.lib_id.library_nickname = nickname
        cmd.lib_id.entry_name = entry
        vec = _make_vector2_mm(pos_x, pos_y)
        cmd.position.CopyFrom(getattr(vec, "proto", vec))
        cmd.reference = assigned_ref
        resp = raw.send(cmd, protos.PlaceFromLibraryResponse)
        placed_ref = assigned_ref
        unwrap_fn = getattr(sch, "_item_from_message", None)
        if not callable(unwrap_fn):
            try:
                from kipy.schematic_types import unwrap as unwrap_sch_item  # type: ignore[import-not-found]

                unwrap_fn = unwrap_sch_item
            except Exception:
                unwrap_fn = None
        if callable(unwrap_fn) and getattr(resp, "item", None) is not None:
            try:
                unwrapped = unwrap_fn(resp.item)
                placed_ref = _extract_reference(unwrapped) or assigned_ref
                if final_value and _extract_reference(unwrapped) != final_value:
                    _set_item_reference_and_value(unwrapped, value=final_value)
                    updater = getattr(sch, "update_items", None)
                    if callable(updater):
                        updater([unwrapped])
            except Exception:
                pass
        return {
            "reference": placed_ref,
            "value": final_value,
            "symbol": f"{nickname}:{entry}",
            "position_mm": (pos_x, pos_y),
            "method": "place_symbol_from_library",
        }

    def close(self) -> None:
        if self._kicad is not None and self._owns_client:
            closer = getattr(self._kicad, "close", None)
            if callable(closer):
                try:
                    closer()
                except Exception:
                    pass
        self._kicad = None
