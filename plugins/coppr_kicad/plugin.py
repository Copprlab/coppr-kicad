"""KiCad pcbnew.ActionPlugin registration for Coppr for KiCad."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

from . import pcb_bridge
from .backend import SwigBackend
from .version import PLUGIN_CATEGORY, PLUGIN_DESCRIPTION, PLUGIN_NAME

try:
    import pcbnew  # type: ignore[import-not-found]

    _BaseActionPlugin = pcbnew.ActionPlugin
except ImportError:  # pragma: no cover - exercised outside KiCad
    pcbnew = None  # type: ignore[assignment]

    class _BaseActionPlugin:  # type: ignore[no-redef]
        def __init__(self) -> None:
            self.name = ""
            self.category = ""
            self.description = ""
            self.show_toolbar_button = False
            self.icon_file_name = ""

        def register(self) -> None:
            pass


def _find_pcbnew_frame() -> Optional[Any]:
    try:
        import wx  # type: ignore[import-not-found]
    except ImportError:
        return None
    for win in wx.GetTopLevelWindows():
        title = ""
        try:
            title = win.GetTitle() or ""
        except Exception:
            continue
        if "PCB Editor" in title or "Pcbnew" in title:
            return win
    return wx.GetActiveWindow()


class CopprKiCadPlugin(_BaseActionPlugin):
    """KiCad 8/9/10 PCB Editor ActionPlugin for Coppr Cloud, Parser, and Pre-Fab Triage."""

    def defaults(self) -> None:
        self.name = PLUGIN_NAME
        self.category = PLUGIN_CATEGORY
        self.description = PLUGIN_DESCRIPTION
        self.show_toolbar_button = True
        icon_path = Path(__file__).resolve().parent.parent / "icon.png"
        self.icon_file_name = str(icon_path)

    def Run(self) -> None:  # noqa: N802 - KiCad ActionPlugin interface requires Run()
        import wx  # type: ignore[import-not-found]

        from .dialog import CopprDialog

        parent = _find_pcbnew_frame()
        try:
            board = pcb_bridge.get_active_board()
            backend = SwigBackend(board=board)
            with CopprDialog(parent, board=board, backend=backend) as dlg:
                dlg.ShowModal()
        except Exception as exc:  # noqa: BLE001
            wx.MessageBox(
                f"Coppr for KiCad encountered an error:\n\n{exc}",
                PLUGIN_NAME,
                wx.OK | wx.ICON_ERROR,
                parent=parent,
            )


def register_plugin() -> Optional[CopprKiCadPlugin]:
    """Instantiate and register CopprKiCadPlugin when running inside KiCad."""
    if pcbnew is None:
        return None
    plugin = CopprKiCadPlugin()
    plugin.register()
    return plugin
