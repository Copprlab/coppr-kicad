"""Out-of-process KiCad 11+ IPC API action runner for Coppr for KiCad.

Launched by KiCad 11's ``API_PLUGIN_MANAGER`` via thin scope entrypoint scripts
(``ipc_pcb.py``, ``ipc_schematic.py``, ``ipc_project.py``, ``ipc_review.py``).
KiCad injects ``KICAD_API_SOCKET`` and ``KICAD_API_TOKEN`` into the child
process environment automatically.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import List, Optional

from .backend import SCOPE_PCB, SCOPE_PROJECT, SCOPE_SCHEMATIC, VALID_SCOPES
from .ipc_bridge import IpcBackend
from .version import PLUGIN_NAME

TAB_CLOUD_PARTS = 0
TAB_PARSE_DATASHEET = 1
TAB_PREFAB_TRIAGE = 2


def run_ipc_action(
    scope: str = SCOPE_PCB,
    *,
    initial_tab: Optional[int] = None,
    socket_path: Optional[str] = None,
    kicad_token: Optional[str] = None,
    project_dir: Optional[Path] = None,
    config_path: Optional[Path] = None,
) -> int:
    """Launch CopprDialog connected to KiCad 11+ over IPC and return an exit code."""
    if scope not in VALID_SCOPES:
        print(f"[{PLUGIN_NAME}] Unsupported IPC scope: {scope!r}", file=sys.stderr)
        return 2

    try:
        import wx  # type: ignore[import-not-found]
    except ImportError as exc:
        print(
            f"[{PLUGIN_NAME}] wxPython is required for the KiCad 11 IPC GUI ({exc}).\n"
            "Ensure requirements.txt installed cleanly in KiCad's plugin virtual environment "
            "(on Linux with glibc < 2.39, install system python3-wxgtk4.0 or a matching wxPython wheel).",
            file=sys.stderr,
        )
        return 2

    from .dialog import CopprDialog

    created_app = False
    app = wx.GetApp()
    if app is None:
        app = wx.App(False)
        created_app = True

    backend = IpcBackend(
        scope=scope,
        socket_path=socket_path,
        kicad_token=kicad_token,
        project_dir=project_dir,
    )
    try:
        with CopprDialog(
            None,
            backend=backend,
            initial_tab=initial_tab,
            config_path=config_path,
        ) as dlg:
            dlg.ShowModal()
        return 0
    except Exception as exc:  # noqa: BLE001
        try:
            wx.MessageBox(
                f"{PLUGIN_NAME} encountered an error:\n\n{exc}",
                PLUGIN_NAME,
                wx.OK | wx.ICON_ERROR,
            )
        except Exception:
            print(f"[{PLUGIN_NAME}] Error: {exc}", file=sys.stderr)
        return 1
    finally:
        backend.close()
        if created_app and app is not None:
            try:
                app.Destroy()
            except Exception:
                pass


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Run Coppr for KiCad via KiCad 11+ IPC API")
    parser.add_argument(
        "--scope",
        choices=sorted(VALID_SCOPES),
        default=SCOPE_PCB,
        help="KiCad editor scope (pcb, schematic, project_manager)",
    )
    parser.add_argument(
        "--tab",
        type=int,
        choices=(TAB_CLOUD_PARTS, TAB_PARSE_DATASHEET, TAB_PREFAB_TRIAGE),
        default=None,
        help="Optional initial tab index (0=Cloud Parts, 1=Parse Datasheet, 2=Pre-Fab Triage)",
    )
    parser.add_argument("--socket", default=None, help="Override KICAD_API_SOCKET path")
    parser.add_argument("--token", default=None, help="Override KICAD_API_TOKEN")
    parser.add_argument("--project", type=Path, default=None, help="Fallback KiCad project directory")
    args = parser.parse_args(argv)
    return run_ipc_action(
        scope=args.scope,
        initial_tab=args.tab,
        socket_path=args.socket,
        kicad_token=args.token,
        project_dir=args.project,
    )


if __name__ == "__main__":
    raise SystemExit(main())
