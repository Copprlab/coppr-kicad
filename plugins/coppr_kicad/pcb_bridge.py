"""Safe bridge to KiCad's pcbnew Python API (KiCad 8, 9, and 10).

Gracefully degrades when imported outside KiCad (e.g. unit tests).
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

try:
    import pcbnew  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover - exercised outside KiCad
    pcbnew = None  # type: ignore[assignment]


def is_pcbnew_available() -> bool:
    return pcbnew is not None


def get_kicad_version() -> Optional[str]:
    if pcbnew is None:
        return None
    for fn_name in ("GetBuildVersion", "Version"):
        fn = getattr(pcbnew, fn_name, None)
        if callable(fn):
            try:
                return str(fn())
            except Exception:
                continue
    return None


def get_active_board() -> Any:
    """Return the currently open pcbnew.BOARD, or None if unavailable."""
    if pcbnew is None:
        return None
    try:
        return pcbnew.GetBoard()
    except Exception:
        return None


def get_active_board_path(board: Any = None) -> Optional[Path]:
    """Return the resolved file path of the active or supplied board, or None."""
    active = board if board is not None else get_active_board()
    if active is None:
        return None
    try:
        filename = str(active.GetFileName() or "").strip()
    except Exception:
        return None
    if not filename:
        return None
    try:
        return Path(filename).resolve()
    except OSError:
        return Path(filename)


def get_project_dir(board: Any = None) -> Optional[Path]:
    """Return the KiCad project directory for the active or supplied board."""
    board_path = get_active_board_path(board)
    return board_path.parent if board_path is not None else None


def is_board_modified(board: Any = None) -> bool:
    """Return True when the active or supplied KiCad board has unsaved changes."""
    active = board if board is not None else get_active_board()
    if active is None:
        return False
    checker = getattr(active, "IsModified", None)
    if callable(checker):
        try:
            return bool(checker())
        except Exception:
            return False
    return False


def save_active_board(board: Any = None) -> Tuple[bool, str]:
    """Save the open board to its current `.kicad_pcb` path on disk.

    Returns ``(True, saved_path_str)`` on success or ``(False, error_message)``.
    Works across KiCad 8, 9, and 10 (and gracefully with headless mock boards).
    """
    active = board if board is not None else get_active_board()
    if active is None:
        return False, "No active KiCad board is open."
    try:
        raw_filename = str(active.GetFileName() or "").strip()
    except Exception as exc:  # noqa: BLE001
        return False, f"Could not inspect active board filename: {exc}"
    if not raw_filename:
        return (
            False,
            "The open board has not been saved to a file yet. Use File -> Save As in PCB Editor first.",
        )

    errors: List[str] = []
    saved = False

    # Prefer pcbnew.SaveBoard when running inside real KiCad; fall back to board.Save(filename)
    if pcbnew is not None and callable(getattr(pcbnew, "SaveBoard", None)):
        try:
            res = pcbnew.SaveBoard(raw_filename, active)
            if res is False:
                errors.append("pcbnew.SaveBoard returned False")
            else:
                saved = True
        except Exception as exc:  # noqa: BLE001
            errors.append(f"pcbnew.SaveBoard failed: {exc}")

    if not saved and callable(getattr(active, "Save", None)):
        try:
            res = active.Save(raw_filename)
            if res is False:
                errors.append("board.Save returned False")
            else:
                saved = True
        except Exception as exc:  # noqa: BLE001
            errors.append(f"board.Save failed: {exc}")

    if not saved:
        detail = "; ".join(errors) if errors else "pcbnew save API is unavailable outside KiCad"
        return False, f"Could not save {Path(raw_filename).name}: {detail}"

    _safe_refresh()
    try:
        resolved = str(Path(raw_filename).resolve())
    except OSError:
        resolved = raw_filename
    return True, resolved


def _make_point_mm(x_mm: float, y_mm: float) -> Any:
    x_iu = pcbnew.FromMM(float(x_mm))
    y_iu = pcbnew.FromMM(float(y_mm))
    if hasattr(pcbnew, "VECTOR2I"):
        return pcbnew.VECTOR2I(int(x_iu), int(y_iu))
    return pcbnew.wxPoint(int(x_iu), int(y_iu))


def _next_reference(board: Any, prefix: str = "U") -> str:
    clean_prefix = re.sub(r"[^A-Za-z]", "", prefix or "U").upper() or "U"
    used: set[str] = set()
    try:
        for fp in board.GetFootprints():
            used.add(str(fp.GetReference()).strip().upper())
    except Exception:
        pass
    index = 1
    while f"{clean_prefix}{index}" in used:
        index += 1
    return f"{clean_prefix}{index}"


def _choose_placement_mm(board: Any) -> Tuple[float, float]:
    """Choose a clean placement position near the board origin/edge."""
    default_x, default_y = 100.0, 100.0
    try:
        bbox = board.GetBoardEdgesBoundingBox()
        if bbox.GetWidth() <= 0 or bbox.GetHeight() <= 0:
            bbox = board.ComputeBoundingBox()
        if bbox.GetWidth() > 0 or bbox.GetHeight() > 0:
            to_mm = getattr(pcbnew, "ToMM", lambda v: v / 1_000_000.0)
            right_mm = float(to_mm(bbox.GetRight()))
            top_mm = float(to_mm(bbox.GetTop()))
            return round(right_mm + 10.0, 3), round(top_mm + 5.0, 3)
    except Exception:
        pass
    return default_x, default_y


def _safe_refresh() -> None:
    if pcbnew is None:
        return
    for fn_name in ("Refresh", "UpdateUserInterface"):
        fn = getattr(pcbnew, fn_name, None)
        if callable(fn):
            try:
                fn()
            except Exception:
                # Expected in headless / CLI test runs without a GUI frame
                pass


def load_and_place_footprint(
    board: Any,
    pretty_dir: Path,
    fp_name: str,
    *,
    reference: Optional[str] = None,
    ref_prefix: str = "U",
    value: Optional[str] = None,
    x_mm: Optional[float] = None,
    y_mm: Optional[float] = None,
) -> Dict[str, Any]:
    """Load a `.kicad_mod` from `pretty_dir` and place it onto `board`."""
    if pcbnew is None:
        raise RuntimeError("pcbnew is not available outside KiCad.")
    if board is None:
        raise RuntimeError("No active KiCad board is open.")

    pretty = Path(pretty_dir).resolve()
    clean_name = Path(fp_name).stem if fp_name.endswith(".kicad_mod") else fp_name
    fp = pcbnew.FootprintLoad(str(pretty), clean_name)
    if fp is None:
        raise RuntimeError(
            f"pcbnew.FootprintLoad failed for footprint {clean_name!r} in {pretty}."
        )

    pos_x, pos_y = (
        (float(x_mm), float(y_mm))
        if (x_mm is not None and y_mm is not None)
        else _choose_placement_mm(board)
    )
    fp.SetPosition(_make_point_mm(pos_x, pos_y))

    cur_ref = ""
    try:
        cur_ref = str(fp.GetReference() or "").strip()
    except Exception:
        cur_ref = ""
    if reference:
        assigned_ref = reference.strip()
    elif not cur_ref or cur_ref.upper().startswith("REF") or cur_ref.endswith("?"):
        assigned_ref = _next_reference(board, ref_prefix)
    else:
        assigned_ref = cur_ref
    fp.SetReference(assigned_ref)

    if value:
        fp.SetValue(str(value).strip())

    board.Add(fp)
    _safe_refresh()
    return {
        "reference": assigned_ref,
        "value": str(fp.GetValue()),
        "footprint": clean_name,
        "position_mm": (pos_x, pos_y),
    }


def list_board_references(board: Any) -> List[str]:
    """Return sorted component reference designators present on `board`."""
    if board is None:
        return []
    refs: List[str] = []
    try:
        for fp in board.GetFootprints():
            ref = str(fp.GetReference() or "").strip()
            if ref:
                refs.append(ref)
    except Exception:
        return []
    return sorted(set(refs))


def focus_reference(board: Any, refdes: str) -> bool:
    """Select and focus a footprint by reference designator in pcbnew.

    Returns True if the footprint was found and selected, False otherwise.
    """
    if board is None:
        return False
    needle = (refdes or "").strip()
    if not needle:
        return False

    target = None
    finder = getattr(board, "FindFootprintByReference", None)
    if callable(finder):
        try:
            target = finder(needle)
        except Exception:
            target = None

    footprints = []
    try:
        footprints = list(board.GetFootprints())
    except Exception:
        footprints = []

    if target is None:
        needle_upper = needle.upper()
        for fp in footprints:
            try:
                if str(fp.GetReference() or "").strip().upper() == needle_upper:
                    target = fp
                    break
            except Exception:
                continue

    if target is None:
        return False

    for fp in footprints:
        clear = getattr(fp, "ClearSelected", None)
        if callable(clear):
            try:
                clear()
            except Exception:
                pass

    setter = getattr(target, "SetSelected", None)
    if callable(setter):
        try:
            setter()
        except Exception:
            pass

    if pcbnew is not None:
        focus_fn = getattr(pcbnew, "FocusOnItem", None)
        if callable(focus_fn):
            try:
                focus_fn(target)
            except Exception:
                # Headless / no GUI frame
                pass

    _safe_refresh()
    return True
