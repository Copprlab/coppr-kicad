"""Editorial Coppr visual theme and cross-platform wxPython helpers.

Pure wxPython + stdlib (zero third-party dependencies). Every custom-styled
surface pairs explicit background and foreground colours so light and dark OS
themes on Windows, macOS, and Linux (GTK3 / KiCad 8, 9, 10) always render with
high contrast and crisp typography.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Optional, Tuple

try:
    import wx  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover - exercised outside KiCad
    wx = None  # type: ignore[assignment]


# -- Coppr Editorial Palette (RGB hex strings & tuples) -----------------------

PALETTE = {
    # Surfaces
    "header_bg": (22, 21, 20),        # #161514 rich charcoal ink
    "header_fg": (250, 248, 244),     # #FAF8F4 warm paper white
    "header_muted": (196, 189, 178),  # #C4BDB2 warm stone
    "header_pill_bg": (41, 38, 35),   # #292623 dark pill surface
    "header_pill_fg": (235, 229, 220),
    "copper_accent": (201, 128, 74),  # #C9804A signature Coppr hairline & highlight
    "copper_gold": (236, 174, 122),   # #ECAE7A warm copper on charcoal

    "canvas_bg": (246, 244, 239),     # #F6F4EF editorial archival paper
    "card_bg": (255, 255, 255),       # #FFFFFF crisp card surface
    "card_alt": (250, 248, 244),      # #FAF8F4 subtle alternating row / drawer
    "rule": (219, 213, 202),          # #DBD5CA hairline divider
    "ink": (31, 29, 26),              # #1F1D1A primary readable ink
    "muted": (107, 101, 93),          # #6B655D secondary captions

    # Viewer dark slate surround
    "viewer_bg": (27, 30, 35),        # #1B1E23 dark PDF viewer canvas
    "viewer_bar_bg": (37, 41, 48),    # #252930 viewer toolbar strip
    "viewer_fg": (236, 233, 227),     # #ECE9E3 viewer crisp text
    "viewer_muted": (158, 165, 176),  # #9EA5B0 viewer secondary text

    # Semantic status foregrounds (on light surfaces)
    "green_fg": (30, 107, 69),        # #1E6B45 verified / succeeded / SHIP
    "green_bg": (232, 245, 238),      # #E8F5EE
    "teal_fg": (15, 109, 110),        # #0F6D6E cached ($0.00)
    "teal_bg": (228, 245, 245),       # #E4F5F5
    "indigo_fg": (44, 70, 148),       # #2C4694 ORG OVERRIDE (distinct from Coppr VERIFIED green)
    "indigo_bg": (235, 240, 253),     # #EBF0FD
    "bronze_fg": (154, 78, 28),       # #9A4E1C needs_review / running / FIX BEFORE FAB / Tier 2
    "bronze_bg": (252, 242, 232),     # #FCF2E8
    "crimson_fg": (166, 30, 52),      # #A61E34 failed / withheld / DO NOT FAB / Tier 1
    "crimson_bg": (253, 236, 239),    # #FDECEF

    # Semantic status pills on dark charcoal header
    "dark_green_bg": (23, 54, 38),    # #173626
    "dark_green_fg": (122, 231, 169), # #7AE7A9
    "dark_teal_bg": (19, 54, 58),     # #13363A
    "dark_teal_fg": (118, 226, 228),  # #76E2E4
    "dark_indigo_bg": (28, 38, 74),   # #1C264A
    "dark_indigo_fg": (157, 188, 255),# #9DBCFF
    "dark_amber_bg": (61, 41, 22),    # #3D2916
    "dark_amber_fg": (247, 190, 126), # #F7BE7E
    "dark_crimson_bg": (66, 23, 30),  # #42171E
    "dark_crimson_fg": (248, 146, 162),
}


def escape_wx_label(text: Any) -> str:
    """Escape ampersands so wxStaticText / wxButton never swallow '&' as a mnemonic."""
    return str(text or "").replace("&", "&&")


def icon_asset_path() -> Path:
    """Locate the packaged official Coppr squircle icon (plugins/icon.png)."""
    return Path(__file__).resolve().parent.parent / "icon.png"


def semantic_tone_for_status(status: str) -> str:
    """Map status / verdict / tier labels to a semantic palette key."""
    s = str(status or "").strip().lower()
    if s in ("cached",):
        return "teal"
    if s in ("org_override", "org override"):
        return "indigo"
    if s in ("verified", "succeeded", "ship", "active", "pass", "passed", "done", "connected"):
        return "green"
    if s in ("needs_review", "running", "queued", "fix_before_fab", "tier 2", "high_risk", "pending"):
        return "bronze"
    if s in ("failed", "withheld", "rejected", "do_not_fab", "tier 1", "board_killer", "error"):
        return "crimson"
    return "neutral"


if wx is not None:

    def colour(name: str) -> wx.Colour:
        r, g, b = PALETTE[name]
        return wx.Colour(r, g, b)

    def make_font(
        base: wx.Font,
        *,
        delta: int = 0,
        bold: bool = False,
        mono: bool = False,
    ) -> wx.Font:
        size = max(8, base.GetPointSize() + int(delta))
        family = wx.FONTFAMILY_TELETYPE if mono else base.GetFamily()
        weight = wx.FONTWEIGHT_BOLD if bold else wx.FONTWEIGHT_NORMAL
        return wx.Font(size, family, wx.FONTSTYLE_NORMAL, weight)

    def load_brand_bitmap(size: int = 30) -> Optional[wx.Bitmap]:
        """Load and smoothly scale the official Coppr squircle PNG icon."""
        path = icon_asset_path()
        if not path.is_file():
            return None
        try:
            img = wx.Image(str(path), wx.BITMAP_TYPE_PNG)
            if not img.IsOk():
                return None
            if img.GetWidth() != size or img.GetHeight() != size:
                img = img.Scale(size, size, wx.IMAGE_QUALITY_HIGH)
            return wx.Bitmap(img)
        except Exception:  # noqa: BLE001
            return None

    def make_accent_line(parent: wx.Window, *, height: int = 2, colour_name: str = "copper_accent") -> wx.Panel:
        bar = wx.Panel(parent, size=(-1, height))
        bar.SetMinSize((-1, height))
        bar.SetBackgroundColour(colour(colour_name))
        return bar

    def make_section_label(parent: wx.Window, text: str) -> wx.StaticText:
        lbl = wx.StaticText(parent, label=escape_wx_label(text))
        lbl.SetFont(make_font(lbl.GetFont(), delta=0, bold=True))
        lbl.SetForegroundColour(colour("ink"))
        return lbl

    def style_primary_button(btn: wx.Button) -> wx.Button:
        btn.SetFont(make_font(btn.GetFont(), bold=True))
        return btn

    def style_readonly_drawer(ctrl: wx.TextCtrl, *, mono: bool = True) -> wx.TextCtrl:
        ctrl.SetBackgroundColour(colour("card_alt"))
        ctrl.SetForegroundColour(colour("ink"))
        if mono:
            ctrl.SetFont(make_font(ctrl.GetFont(), delta=-1, mono=True))
        return ctrl

    def style_list_row(
        list_ctrl: wx.ListCtrl,
        row: int,
        *,
        tone: str = "neutral",
        bold: bool = False,
    ) -> None:
        """Apply crisp alternating zebra row background + semantic foreground colour."""
        bg = colour("card_bg") if (row % 2 == 0) else colour("card_alt")
        if tone == "green":
            fg = colour("green_fg")
        elif tone == "teal":
            fg = colour("teal_fg")
        elif tone == "indigo":
            fg = colour("indigo_fg")
        elif tone == "bronze":
            fg = colour("bronze_fg")
        elif tone == "crimson":
            fg = colour("crimson_fg")
        elif tone == "muted":
            fg = colour("muted")
        else:
            fg = colour("ink")
        list_ctrl.SetItemBackgroundColour(row, bg)
        list_ctrl.SetItemTextColour(row, fg)
        if bold:
            font = make_font(list_ctrl.GetFont(), bold=True)
            list_ctrl.SetItemFont(row, font)

    class PillBadge(wx.Panel):
        """Compact, high-contrast status/version pill with paired bg & fg colours."""

        def __init__(
            self,
            parent: wx.Window,
            text: str,
            *,
            bg_name: str = "header_pill_bg",
            fg_name: str = "header_pill_fg",
            bold: bool = True,
            mono: bool = False,
            delta: int = -1,
        ) -> None:
            super().__init__(parent)
            self._lbl = wx.StaticText(self, label=escape_wx_label(text))
            self._lbl.SetFont(make_font(self._lbl.GetFont(), delta=delta, bold=bold, mono=mono))
            sizer = wx.BoxSizer(wx.HORIZONTAL)
            sizer.Add(self._lbl, 0, wx.ALIGN_CENTER_VERTICAL | wx.LEFT | wx.RIGHT, 8)
            outer = wx.BoxSizer(wx.VERTICAL)
            outer.Add(sizer, 0, wx.TOP | wx.BOTTOM, 3)
            self.SetSizer(outer)
            self.set_style(bg_name, fg_name)

        def set_style(self, bg_name: str, fg_name: str) -> None:
            bg = colour(bg_name)
            fg = colour(fg_name)
            self.SetBackgroundColour(bg)
            self._lbl.SetBackgroundColour(bg)
            self._lbl.SetForegroundColour(fg)
            self.Refresh()

        def set_text(self, text: str, *, bg_name: Optional[str] = None, fg_name: Optional[str] = None) -> None:
            self._lbl.SetLabel(escape_wx_label(text))
            if bg_name and fg_name:
                self.set_style(bg_name, fg_name)
            self.InvalidateBestSize()
            if self.GetParent():
                self.GetParent().Layout()

    def build_brand_header(
        parent: wx.Window,
        *,
        title: str,
        subtitle: str = "",
        version_tag: str = "",
        icon_size: int = 30,
    ) -> Tuple[wx.Panel, wx.Panel, wx.BoxSizer]:
        """Build the signature Coppr charcoal editorial header strip + copper accent rule.

        Returns ``(wrapper_panel, inner_bar_panel, right_controls_sizer)`` so
        callers can parent pills and action buttons directly on ``inner_bar_panel``.
        """
        wrapper = wx.Panel(parent)
        wrapper.SetBackgroundColour(colour("header_bg"))
        wrap_sizer = wx.BoxSizer(wx.VERTICAL)

        bar = wx.Panel(wrapper)
        bar.SetBackgroundColour(colour("header_bg"))
        bar_sizer = wx.BoxSizer(wx.HORIZONTAL)

        bmp = load_brand_bitmap(icon_size)
        if bmp is not None:
            icon_frame = wx.Panel(bar)
            icon_frame.SetBackgroundColour(wx.Colour(58, 54, 49))
            if_sizer = wx.BoxSizer(wx.HORIZONTAL)
            icon_ctrl = wx.StaticBitmap(icon_frame, bitmap=bmp)
            if_sizer.Add(icon_ctrl, 0, wx.ALL, 1)
            icon_frame.SetSizer(if_sizer)
            bar_sizer.Add(icon_frame, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 11)

        title_stack = wx.BoxSizer(wx.VERTICAL)
        title_row = wx.BoxSizer(wx.HORIZONTAL)
        title_lbl = wx.StaticText(bar, label=escape_wx_label(title))
        title_lbl.SetFont(make_font(title_lbl.GetFont(), delta=2, bold=True))
        title_lbl.SetForegroundColour(colour("header_fg"))
        title_row.Add(title_lbl, 0, wx.ALIGN_CENTER_VERTICAL)

        if version_tag:
            ver_pill = PillBadge(
                bar,
                version_tag,
                bg_name="header_pill_bg",
                fg_name="copper_gold",
                bold=True,
                mono=True,
                delta=-1,
            )
            title_row.Add(ver_pill, 0, wx.ALIGN_CENTER_VERTICAL | wx.LEFT, 9)

        title_stack.Add(title_row, 0, wx.ALIGN_LEFT)
        if subtitle:
            sub_lbl = wx.StaticText(bar, label=escape_wx_label(subtitle))
            sub_lbl.SetFont(make_font(sub_lbl.GetFont(), delta=-1))
            sub_lbl.SetForegroundColour(colour("header_muted"))
            title_stack.Add(sub_lbl, 0, wx.TOP, 2)

        bar_sizer.Add(title_stack, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 14)

        right_sizer = wx.BoxSizer(wx.HORIZONTAL)
        bar_sizer.Add(right_sizer, 1, wx.ALIGN_CENTER_VERTICAL)

        bar.SetSizer(bar_sizer)
        wrap_sizer.Add(bar, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP | wx.BOTTOM, 12)
        wrap_sizer.Add(make_accent_line(wrapper, height=2, colour_name="copper_accent"), 0, wx.EXPAND)
        wrapper.SetSizer(wrap_sizer)
        return wrapper, bar, right_sizer
else:  # pragma: no cover - exercised outside KiCad
    colour = None  # type: ignore[assignment]
    make_font = None  # type: ignore[assignment]
    load_brand_bitmap = None  # type: ignore[assignment]
    make_accent_line = None  # type: ignore[assignment]
    make_section_label = None  # type: ignore[assignment]
    style_primary_button = None  # type: ignore[assignment]
    style_readonly_drawer = None  # type: ignore[assignment]
    style_list_row = None  # type: ignore[assignment]
    PillBadge = None  # type: ignore[assignment]
    build_brand_header = None  # type: ignore[assignment]
