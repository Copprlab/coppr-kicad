"""Optional Playground-style split-pane Datasheet & Verification Inspector dialog.

Pure wxPython + stdlib (zero third-party pip dependencies). Opened on demand
from Tab 2 ("Inspect Datasheet & Verification...") so the main plugin window
stays clean and compact.
"""
from __future__ import annotations

import io
import json
import threading
import webbrowser
from collections import OrderedDict
from typing import Any, Callable, Dict, List, Optional, Tuple

from .api import CopprApiClient, CopprApiError, format_cache_source, playground_run_url
from .cad_preview import (
    FootprintPreviewScene,
    SymbolPreviewScene,
    fit_bounds_to_viewport,
    format_mm_compact,
)
from .inspector_model import (
    BBoxNorm,
    InspectorPackage,
    InspectorPin,
    InspectorSnapshot,
    InspectorSpec,
    InspectorVerificationItem,
    build_agent_handoff_prompt,
    canonical_override_target,
    compute_fit_scale,
    filter_verification_items,
    format_verification_detail,
    normalize_inspector_snapshot,
    project_bbox_to_canvas,
)
from .theme import (
    PALETTE,
    PillBadge,
    build_brand_header,
    colour,
    escape_wx_label,
    make_accent_line,
    make_font,
    semantic_tone_for_status,
    style_list_row,
    style_primary_button,
    style_readonly_drawer,
)
from .version import CONSOLE_URL, PLUGIN_NAME

try:
    import wx  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover - exercised outside KiCad
    wx = None  # type: ignore[assignment]


def format_inspector_package_tab_label(package_count: Optional[int] = None) -> str:
    """Return a cross-platform wx.Notebook tab label for the Package / Footprint tab.

    Uses '/' instead of '&' because wxWidgets differs across platforms and methods:
    AddPage() parses '&' as a mnemonic on MSW and GTK3, whereas GTK3 SetPageText()
    renders literal '&&' without unescaping.
    """
    if package_count is None:
        return "Package / Footprint"
    return f"Package / Footprint ({int(package_count)})"


if wx is not None:

    class DatasheetPageCanvas(wx.ScrolledWindow):
        """Dark-slate datasheet page canvas with fit/zoom and copper bbox highlight."""

        def __init__(self, parent: wx.Window) -> None:
            super().__init__(parent, style=wx.HSCROLL | wx.VSCROLL | wx.NO_BORDER)
            self.SetBackgroundStyle(wx.BG_STYLE_PAINT)
            self.SetBackgroundColour(colour("viewer_bg"))
            self.SetScrollRate(18, 18)

            self._image: Optional[wx.Image] = None
            self._scaled_bmp: Optional[wx.Bitmap] = None
            self._scaled_size: Tuple[int, int] = (0, 0)
            self._last_scale: float = 0.0
            self._zoom_mode: str = "fit"  # "fit" or "manual"
            self._zoom_factor: float = 1.0
            self._highlight_bbox: Optional[BBoxNorm] = None
            self._highlight_label: str = ""
            self._placeholder_title: str = "Loading datasheet page..."
            self._placeholder_body: str = ""
            self._last_img_origin: Tuple[int, int] = (0, 0)

            self.Bind(wx.EVT_PAINT, self._on_paint)
            self.Bind(wx.EVT_SIZE, self._on_size)

        def set_loading(self, page_num: int) -> None:
            self._image = None
            self._scaled_bmp = None
            self._placeholder_title = f"Loading datasheet page {page_num}..."
            self._placeholder_body = "Fetching rendered page image from Coppr Parser API."
            self.SetVirtualSize(self.GetClientSize())
            self.Refresh()

        def set_placeholder(self, title: str, body: str = "") -> None:
            self._image = None
            self._scaled_bmp = None
            self._placeholder_title = title
            self._placeholder_body = body
            self.SetVirtualSize(self.GetClientSize())
            self.Refresh()

        def set_page_image(
            self,
            img: Optional[wx.Image],
            *,
            highlight_bbox: Optional[BBoxNorm] = None,
            highlight_label: str = "",
        ) -> None:
            self._image = img if (img is not None and img.IsOk()) else None
            self._scaled_bmp = None
            self._last_scale = 0.0
            self._highlight_bbox = highlight_bbox
            self._highlight_label = highlight_label
            self._rebuild_scaled_bitmap()
            self.Refresh()

        def set_highlight(self, bbox_norm: Optional[BBoxNorm], label: str = "") -> None:
            self._highlight_bbox = bbox_norm
            self._highlight_label = label
            self._scroll_highlight_into_view()
            self.Refresh()

        def set_zoom_fit(self) -> float:
            self._zoom_mode = "fit"
            self._zoom_factor = 1.0
            self._rebuild_scaled_bitmap()
            self.Refresh()
            return self.current_scale()

        def adjust_zoom(self, multiplier: float) -> float:
            base = self.current_scale()
            self._zoom_mode = "manual"
            self._zoom_factor = max(0.25, min(3.5, base * multiplier))
            self._rebuild_scaled_bitmap()
            self.Refresh()
            return self.current_scale()

        def current_scale(self) -> float:
            if self._image is None or not self._image.IsOk():
                return 1.0
            if self._zoom_mode == "fit":
                cw, ch = self.GetClientSize()
                return compute_fit_scale(self._image.GetWidth(), self._image.GetHeight(), cw, ch, padding=20)
            return self._zoom_factor

        def _on_size(self, event: Any) -> None:
            if self._zoom_mode == "fit" and self._image is not None:
                self._rebuild_scaled_bitmap()
                self.Refresh()
            event.Skip()

        def _rebuild_scaled_bitmap(self) -> None:
            if self._image is None or not self._image.IsOk():
                self._scaled_bmp = None
                self._scaled_size = (0, 0)
                return
            scale = self.current_scale()
            tw = max(40, int(round(self._image.GetWidth() * scale)))
            th = max(40, int(round(self._image.GetHeight() * scale)))
            if self._scaled_bmp is None or self._scaled_size != (tw, th):
                scaled = self._image.Scale(tw, th, wx.IMAGE_QUALITY_HIGH)
                self._scaled_bmp = wx.Bitmap(scaled)
                self._scaled_size = (tw, th)
                self._last_scale = scale

            cw, ch = self.GetClientSize()
            pad = 20
            vw = max(cw, tw + pad * 2)
            vh = max(ch, th + pad * 2)
            self.SetVirtualSize((vw, vh))
            self._scroll_highlight_into_view()

        def _scroll_highlight_into_view(self) -> None:
            if self._highlight_bbox is None or self._scaled_size == (0, 0):
                return
            cw, ch = self.GetClientSize()
            vw, vh = self.GetVirtualSize()
            tw, th = self._scaled_size
            ox = max(20, (vw - tw) // 2)
            oy = max(20, (vh - th) // 2)
            bx, by, bw, bh = project_bbox_to_canvas(self._highlight_bbox, ox, oy, tw, th)
            if vh > ch:
                target_y = max(0, by + bh // 2 - ch // 2)
                self.Scroll(max(0, (bx + bw // 2 - cw // 2) // 18) if vw > cw else 0, target_y // 18)

        def _on_paint(self, _event: Any) -> None:
            dc = wx.AutoBufferedPaintDC(self)
            self.DoPrepareDC(dc)

            cw, ch = self.GetClientSize()
            vw, vh = self.GetVirtualSize()
            bg_w = max(cw, vw)
            bg_h = max(ch, vh)
            dc.SetBrush(wx.Brush(colour("viewer_bg")))
            dc.SetPen(wx.TRANSPARENT_PEN)
            dc.DrawRectangle(0, 0, bg_w, bg_h)

            if self._scaled_bmp is None or not self._scaled_bmp.IsOk():
                self._paint_placeholder_card(dc, cw, ch)
                return

            tw, th = self._scaled_size
            ox = max(20, (max(cw, vw) - tw) // 2)
            oy = max(20, (max(ch, vh) - th) // 2)
            self._last_img_origin = (ox, oy)

            # Subtle dark drop shadow + crisp border framing white datasheet page
            dc.SetBrush(wx.Brush(wx.Colour(11, 13, 16)))
            dc.SetPen(wx.TRANSPARENT_PEN)
            dc.DrawRectangle(ox + 4, oy + 5, tw, th)

            dc.SetPen(wx.Pen(wx.Colour(70, 76, 86), 1))
            dc.SetBrush(wx.Brush(colour("card_bg")))
            dc.DrawRectangle(ox - 1, oy - 1, tw + 2, th + 2)
            dc.DrawBitmap(self._scaled_bmp, ox, oy, False)

            if self._highlight_bbox is not None:
                self._paint_copper_highlight(dc, ox, oy, tw, th)

        def _paint_copper_highlight(
            self,
            dc: wx.DC,
            ox: int,
            oy: int,
            tw: int,
            th: int,
        ) -> None:
            assert self._highlight_bbox is not None
            bx, by, bw, bh = project_bbox_to_canvas(self._highlight_bbox, ox, oy, tw, th, min_px=12)
            cr, cg, cb = PALETTE["copper_accent"]

            gc = wx.GraphicsContext.Create(dc)
            if gc is not None:
                gc.SetBrush(gc.CreateBrush(wx.Brush(wx.Colour(cr, cg, cb, 48))))
                gc.SetPen(gc.CreatePen(wx.Pen(wx.Colour(cr, cg, cb, 235), 2)))
                gc.DrawRoundedRectangle(float(bx), float(by), float(bw), float(bh), 3.0)

                # Corner accent bars for high visibility even over dense datasheet tables
                gc.SetPen(gc.CreatePen(wx.Pen(wx.Colour(164, 86, 32, 255), 3)))
                tick = min(10, bw // 3, bh // 3)
                if tick >= 4:
                    path = gc.CreatePath()
                    # Top-left & bottom-right L-ticks
                    path.MoveToPoint(bx, by + tick)
                    path.AddLineToPoint(bx, by)
                    path.AddLineToPoint(bx + tick, by)
                    path.MoveToPoint(bx + bw - tick, by + bh)
                    path.AddLineToPoint(bx + bw, by + bh)
                    path.AddLineToPoint(bx + bw, by + bh - tick)
                    gc.StrokePath(path)

                if self._highlight_label:
                    lbl_txt = self._highlight_label[:48]
                    font = make_font(self.GetFont(), delta=-1, bold=True)
                    gc.SetFont(font, wx.Colour(255, 252, 247))
                    text_w, text_h = gc.GetTextExtent(lbl_txt)
                    pill_w = int(text_w) + 14
                    pill_h = int(text_h) + 6
                    pill_x = max(ox, min(ox + tw - pill_w, bx))
                    pill_y = by - pill_h - 4 if (by - pill_h - 4) >= oy else (by + bh + 4)
                    gc.SetBrush(gc.CreateBrush(wx.Brush(wx.Colour(154, 78, 28, 240))))
                    gc.SetPen(gc.CreatePen(wx.Pen(wx.Colour(236, 174, 122, 230), 1)))
                    gc.DrawRoundedRectangle(float(pill_x), float(pill_y), float(pill_w), float(pill_h), 3.0)
                    gc.DrawText(lbl_txt, float(pill_x + 7), float(pill_y + 3))
            else:
                dc.SetBrush(wx.TRANSPARENT_BRUSH)
                dc.SetPen(wx.Pen(colour("copper_accent"), 2))
                dc.DrawRectangle(bx, by, bw, bh)

        def _paint_placeholder_card(self, dc: wx.DC, cw: int, ch: int) -> None:
            card_w = min(max(280, cw - 56), 440)
            card_h = 190
            cx = max(24, (cw - card_w) // 2)
            cy = max(28, (ch - card_h) // 2)

            dc.SetBrush(wx.Brush(wx.Colour(37, 41, 48)))
            dc.SetPen(wx.Pen(wx.Colour(74, 80, 92), 1))
            dc.DrawRoundedRectangle(cx, cy, card_w, card_h, 6)

            # Copper top rule on card
            dc.SetBrush(wx.Brush(colour("copper_accent")))
            dc.SetPen(wx.TRANSPARENT_PEN)
            dc.DrawRectangle(cx + 1, cy + 1, card_w - 2, 3)

            dc.SetFont(make_font(self.GetFont(), delta=1, bold=True))
            dc.SetTextForeground(colour("viewer_fg"))
            dc.DrawText(self._placeholder_title[:56], cx + 20, cy + 24)

            dc.SetFont(make_font(self.GetFont(), delta=-1))
            dc.SetTextForeground(colour("viewer_muted"))
            y_off = cy + 60
            for raw_line in (self._placeholder_body or "").splitlines():
                # Wrap gracefully inside card width
                words = raw_line.split()
                buf = ""
                for word in words:
                    cand = f"{buf} {word}".strip()
                    if len(cand) > 54 and buf:
                        dc.DrawText(buf, cx + 20, y_off)
                        y_off += 20
                        buf = word
                    else:
                        buf = cand
                if buf:
                    dc.DrawText(buf, cx + 20, y_off)
                    y_off += 22
                if y_off > cy + card_h - 24:
                    break


    def _paint_drafting_card_frame(
        dc: wx.DC,
        w: int,
        h: int,
        *,
        header_title: str,
        badge_text: str,
        badge_bg: Tuple[int, int, int],
        badge_fg: Tuple[int, int, int],
        base_font: wx.Font,
        header_h: int = 26,
    ) -> None:
        """Paint Coppr's calm drafting-paper card surface, dot grid, and header bar."""
        dc.SetBrush(wx.Brush(colour("card_alt")))
        dc.SetPen(wx.Pen(colour("rule"), 1))
        dc.DrawRectangle(0, 0, w, h)

        # Top header bar
        dc.SetBrush(wx.Brush(colour("canvas_bg")))
        dc.SetPen(wx.TRANSPARENT_PEN)
        dc.DrawRectangle(1, 1, max(0, w - 2), header_h - 1)
        dc.SetPen(wx.Pen(colour("rule"), 1))
        dc.DrawLine(1, header_h, max(1, w - 1), header_h)

        # Ultra-subtle drafting dot grid in the canvas body
        dc.SetPen(wx.Pen(wx.Colour(225, 219, 208), 1))
        step = 16
        y = header_h + 12
        while y < h - 18:
            x = 12
            while x < w - 8:
                dc.DrawPoint(x, y)
                x += step
            y += step

        # Header title (mono uppercase kicker)
        hdr_font = make_font(base_font, delta=-2, bold=True, mono=True)
        dc.SetFont(hdr_font)
        dc.SetTextForeground(colour("ink"))
        tw, th = dc.GetTextExtent(header_title)
        dc.DrawText(header_title, 10, max(3, (header_h - th) // 2))

        # Right status / count pill
        if badge_text:
            bw, bh = dc.GetTextExtent(badge_text)
            pill_w = bw + 12
            pill_h = min(header_h - 6, bh + 4)
            px = max(14 + tw, w - pill_w - 8)
            py = max(3, (header_h - pill_h) // 2)
            dc.SetBrush(wx.Brush(wx.Colour(*badge_bg)))
            dc.SetPen(wx.TRANSPARENT_PEN)
            dc.DrawRoundedRectangle(px, py, pill_w, pill_h, 3)
            dc.SetTextForeground(wx.Colour(*badge_fg))
            dc.DrawText(badge_text, px + 6, py + max(1, (pill_h - bh) // 2))


    class SymbolPreviewCanvas(wx.Panel):
        """Crisp 2D vector preview of the generated 2.54 mm KiCad schematic symbol."""

        _HEADER_H = 26
        _FOOTER_H = 20

        def __init__(self, parent: wx.Window, *, min_size: Tuple[int, int] = (260, 260)) -> None:
            super().__init__(parent, style=wx.NO_BORDER)
            self.SetBackgroundStyle(wx.BG_STYLE_PAINT)
            self.SetMinSize(min_size)
            self._scene: Optional[SymbolPreviewScene] = None
            self._selected_pin: Optional[str] = None
            self.Bind(wx.EVT_PAINT, self._on_paint)
            self.Bind(wx.EVT_SIZE, self._on_size)

        def set_scene(self, scene: Optional[SymbolPreviewScene]) -> None:
            self._scene = scene
            self.Refresh()

        def set_selected_pin(self, pin_number: Optional[str]) -> None:
            self._selected_pin = str(pin_number).strip() if pin_number else None
            self.Refresh()

        def _on_size(self, event: Any) -> None:
            self.Refresh()
            event.Skip()

        def _on_paint(self, _event: Any) -> None:
            dc = wx.AutoBufferedPaintDC(self)
            w, h = self.GetClientSize()
            if w < 20 or h < 20:
                return

            scene = self._scene
            if scene is None or not scene.has_pins or scene.body is None:
                _paint_drafting_card_frame(
                    dc,
                    w,
                    h,
                    header_title="KICAD SYMBOL · 2.54 MM",
                    badge_text="NO PINS",
                    badge_bg=PALETTE["rule"],
                    badge_fg=PALETTE["muted"],
                    base_font=self.GetFont(),
                    header_h=self._HEADER_H,
                )
                msg = scene.empty_reason if scene else "No symbol preview loaded yet."
                dc.SetFont(make_font(self.GetFont(), delta=-1))
                dc.SetTextForeground(colour("muted"))
                tw, th = dc.GetTextExtent(msg)
                dc.DrawText(msg, max(12, (w - tw) // 2), self._HEADER_H + max(16, (h - self._HEADER_H - th) // 2))
                return

            _paint_drafting_card_frame(
                dc,
                w,
                h,
                header_title="KICAD SYMBOL · 2.54 MM",
                badge_text=f"{scene.pin_count} PINS",
                badge_bg=PALETTE["header_bg"],
                badge_fg=PALETTE["header_fg"],
                base_font=self.GetFont(),
                header_h=self._HEADER_H,
            )

            canvas_top = self._HEADER_H + 4
            canvas_h = max(40, h - canvas_top - self._FOOTER_H - 2)
            xf = fit_bounds_to_viewport(scene.bounds, 4, canvas_top, max(40, w - 8), canvas_h, padding_px=12)

            gc = wx.GraphicsContext.Create(dc)
            bx, by, bw, bh = xf.rect(scene.body)

            # Body rectangle (editorial warm ivory + deep architectural charcoal stroke)
            if gc is not None:
                gc.SetBrush(gc.CreateBrush(wx.Brush(wx.Colour(255, 253, 248))))
                gc.SetPen(gc.CreatePen(wx.Pen(wx.Colour(38, 35, 32), 2)))
                gc.DrawRoundedRectangle(bx, by, bw, bh, 2.0)

                # Subtle Coppr hairline along top inside edge of symbol body
                gc.SetBrush(gc.CreateBrush(wx.Brush(colour("copper_accent"))))
                gc.SetPen(wx.NullGraphicsPen)
                gc.DrawRectangle(bx + 1.0, by + 1.0, max(0.0, bw - 2.0), 2.5)
            else:
                dc.SetBrush(wx.Brush(wx.Colour(255, 253, 248)))
                dc.SetPen(wx.Pen(wx.Colour(38, 35, 32), 2))
                dc.DrawRectangle(int(bx), int(by), int(bw), int(bh))

            # Dynamic legible font scaling clamped safely for all DPIs
            base_pt = self.GetFont().GetPointSize()
            pin_pt = max(7, min(base_pt - 1, int(round(xf.scale * 1.08))))
            num_pt = max(6, pin_pt - 1)
            hdr_pt = max(7, min(base_pt, pin_pt + 1))

            name_font = wx.Font(pin_pt, wx.FONTFAMILY_TELETYPE, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_BOLD)
            num_font = wx.Font(num_pt, wx.FONTFAMILY_TELETYPE, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL)
            num_bold_font = wx.Font(num_pt, wx.FONTFAMILY_TELETYPE, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_BOLD)
            ref_font = wx.Font(hdr_pt, wx.FONTFAMILY_TELETYPE, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_BOLD)

            term_r = max(2.0, min(3.4, xf.length(0.32)))

            # Draw pins (stems, terminal dots, names, and numbers)
            for pin in scene.pins:
                selected = bool(self._selected_pin and pin.number == self._selected_pin)
                if selected:
                    stem_col = colour("copper_accent")
                    name_col = colour("bronze_fg")
                    pen_w = 2
                elif pin.has_override:
                    stem_col = colour("indigo_fg")
                    name_col = colour("indigo_fg")
                    pen_w = 2
                elif pin.role_tone == "power":
                    stem_col = wx.Colour(138, 76, 32)
                    name_col = wx.Colour(122, 66, 26)
                    pen_w = 1
                elif pin.role_tone == "ground":
                    stem_col = wx.Colour(75, 85, 99)
                    name_col = wx.Colour(62, 70, 82)
                    pen_w = 1
                elif pin.role_tone == "nc":
                    stem_col = wx.Colour(156, 149, 139)
                    name_col = wx.Colour(135, 128, 118)
                    pen_w = 1
                else:
                    stem_col = wx.Colour(43, 38, 34)
                    name_col = colour("ink")
                    pen_w = 1

                tx, ty = xf.point(pin.tip_x_mm, pin.tip_y_mm)
                px_b, py_b = xf.point(pin.body_x_mm, pin.body_y_mm)

                if gc is not None:
                    gc.SetPen(gc.CreatePen(wx.Pen(stem_col, pen_w + (1 if selected else 0))))
                    path = gc.CreatePath()
                    path.MoveToPoint(tx, ty)
                    path.AddLineToPoint(px_b, py_b)
                    gc.StrokePath(path)

                    if pin.role_tone == "nc":
                        cross = term_r * 0.95
                        cpath = gc.CreatePath()
                        cpath.MoveToPoint(tx - cross, ty - cross)
                        cpath.AddLineToPoint(tx + cross, ty + cross)
                        cpath.MoveToPoint(tx - cross, ty + cross)
                        cpath.AddLineToPoint(tx + cross, ty - cross)
                        gc.StrokePath(cpath)
                    else:
                        gc.SetBrush(gc.CreateBrush(wx.Brush(colour("copper_accent") if selected else colour("card_alt"))))
                        gc.SetPen(gc.CreatePen(wx.Pen(stem_col, 1)))
                        gc.DrawEllipse(tx - term_r, ty - term_r, term_r * 2.0, term_r * 2.0)

                    # Pin name inside body
                    gc.SetFont(name_font, name_col)
                    nx, ny = xf.point(pin.name_x_mm, pin.name_y_mm)
                    ntw, nth = gc.GetTextExtent(pin.name)
                    if pin.side == "left":
                        gc.DrawText(pin.name, nx, ny - nth / 2.0)
                    elif pin.side == "right":
                        gc.DrawText(pin.name, nx - ntw, ny - nth / 2.0)
                    elif pin.side == "top":
                        gc.DrawText(pin.name, nx - ntw / 2.0, ny - nth / 2.0)
                    else:
                        gc.DrawText(pin.name, nx - ntw / 2.0, ny - nth / 2.0)

                    # Pin number outside body along stem
                    gc.SetFont(num_bold_font if selected else num_font, colour("bronze_fg") if selected else colour("muted"))
                    mx, my = xf.point(pin.num_x_mm, pin.num_y_mm)
                    mtw, mth = gc.GetTextExtent(pin.number)
                    if pin.side in ("left", "right"):
                        gc.DrawText(pin.number, mx - mtw / 2.0, my - mth)
                    else:
                        gc.DrawText(pin.number, mx, my - mth / 2.0)
                else:
                    dc.SetPen(wx.Pen(stem_col, pen_w))
                    dc.DrawLine(int(tx), int(ty), int(px_b), int(py_b))

            # Reference designator header (U?) and MPN value footer
            rx, ry = xf.point(*scene.ref_pos_mm)
            vx, vy = xf.point(*scene.val_pos_mm)
            ref_txt = f"{scene.ref_prefix}?"
            val_txt = scene.mpn

            if gc is not None:
                gc.SetFont(ref_font, colour("ink"))
                rtw, rth = gc.GetTextExtent(ref_txt)
                gc.DrawText(ref_txt, rx - rtw / 2.0, ry - rth / 2.0)

                gc.SetFont(ref_font, colour("bronze_fg"))
                vtw, vth = gc.GetTextExtent(val_txt)
                gc.DrawText(val_txt, vx - vtw / 2.0, vy - vth / 2.0)

            # Subtle micro-footer metadata
            foot_font = make_font(self.GetFont(), delta=-2, mono=True)
            dc.SetFont(foot_font)
            dc.SetTextForeground(colour("muted"))
            groups_map = dict(scene.group_counts)
            left_foot = f"{scene.ref_prefix}? · {scene.grid_mm:.2f}mm grid"
            right_foot = f"L:{groups_map.get('left', 0)} R:{groups_map.get('right', 0)} Pwr:{groups_map.get('top', 0)} GND:{groups_map.get('bottom', 0)}"
            _, fh = dc.GetTextExtent(left_foot)
            fy = h - self._FOOTER_H + max(1, (self._FOOTER_H - fh) // 2)
            dc.DrawText(left_foot, 9, fy)
            rfw, _ = dc.GetTextExtent(right_foot)
            if w - rfw - 9 > 140:
                dc.DrawText(right_foot, w - rfw - 9, fy)


    class FootprintPreviewCanvas(wx.Panel):
        """Crisp 2D vector preview of the generated KiCad PCB footprint in mm."""

        _HEADER_H = 26
        _FOOTER_H = 20

        def __init__(self, parent: wx.Window, *, min_size: Tuple[int, int] = (260, 260)) -> None:
            super().__init__(parent, style=wx.NO_BORDER)
            self.SetBackgroundStyle(wx.BG_STYLE_PAINT)
            self.SetMinSize(min_size)
            self._scene: Optional[FootprintPreviewScene] = None
            self.Bind(wx.EVT_PAINT, self._on_paint)
            self.Bind(wx.EVT_SIZE, self._on_size)

        def set_scene(self, scene: Optional[FootprintPreviewScene]) -> None:
            self._scene = scene
            self.Refresh()

        def _on_size(self, event: Any) -> None:
            self.Refresh()
            event.Skip()

        def _on_paint(self, _event: Any) -> None:
            dc = wx.AutoBufferedPaintDC(self)
            w, h = self.GetClientSize()
            if w < 20 or h < 20:
                return

            scene = self._scene
            if scene is None or not scene.has_geometry:
                pkg_lbl = (scene.package_name[:18].upper() if scene else "LAND PATTERN")
                _paint_drafting_card_frame(
                    dc,
                    w,
                    h,
                    header_title=f"PCB FOOTPRINT · {pkg_lbl}",
                    badge_text="NO LAND PATTERN",
                    badge_bg=PALETTE["bronze_bg"],
                    badge_fg=PALETTE["bronze_fg"],
                    base_font=self.GetFont(),
                    header_h=self._HEADER_H,
                )
                self._paint_empty_guard(dc, w, h, scene.empty_reason if scene else "No land pattern extracted.")
                return

            if scene.needs_review:
                badge_txt, b_bg, b_fg = "NEEDS REVIEW", PALETTE["bronze_bg"], PALETTE["bronze_fg"]
            else:
                badge_txt, b_bg, b_fg = "VERIFIED", PALETTE["green_bg"], PALETTE["green_fg"]

            _paint_drafting_card_frame(
                dc,
                w,
                h,
                header_title=f"PCB FOOTPRINT · {scene.package_name[:18].upper()}",
                badge_text=badge_txt,
                badge_bg=b_bg,
                badge_fg=b_fg,
                base_font=self.GetFont(),
                header_h=self._HEADER_H,
            )

            canvas_top = self._HEADER_H + 4
            canvas_h = max(40, h - canvas_top - self._FOOTER_H - 2)
            xf = fit_bounds_to_viewport(scene.bounds, 4, canvas_top, max(40, w - 8), canvas_h, padding_px=12)

            gc = wx.GraphicsContext.Create(dc)
            if gc is None:
                return

            # 1. Origin crosshair at (0, 0)
            ox, oy = xf.point(0.0, 0.0)
            gc.SetPen(gc.CreatePen(wx.Pen(wx.Colour(210, 203, 191), 1)))
            cpath = gc.CreatePath()
            cpath.MoveToPoint(ox - 7.0, oy)
            cpath.AddLineToPoint(ox + 7.0, oy)
            cpath.MoveToPoint(ox, oy - 7.0)
            cpath.AddLineToPoint(ox, oy + 7.0)
            gc.StrokePath(cpath)

            # 2. Courtyard dashed outline (F.CrtYd)
            if scene.courtyard is not None:
                cx, cy, cw, ch = xf.rect(scene.courtyard)
                gc.SetBrush(wx.NullGraphicsBrush)
                gc.SetPen(gc.CreatePen(wx.Pen(wx.Colour(138, 131, 121), 1, wx.PENSTYLE_SHORT_DASH)))
                gc.DrawRectangle(cx, cy, cw, ch)

            # 3. Package body outline (F.Fab / F.SilkS) with Pin-1 corner chamfer
            if scene.body is not None:
                bx, by, bw, bh = xf.rect(scene.body)
                chamfer = min(bw, bh) * 0.14
                bpath = gc.CreatePath()
                bpath.MoveToPoint(bx + chamfer, by)
                bpath.AddLineToPoint(bx + bw, by)
                bpath.AddLineToPoint(bx + bw, by + bh)
                bpath.AddLineToPoint(bx, by + bh)
                bpath.AddLineToPoint(bx, by + chamfer)
                bpath.CloseSubpath()
                gc.SetBrush(gc.CreateBrush(wx.Brush(wx.Colour(235, 229, 218, 155))))
                gc.SetPen(gc.CreatePen(wx.Pen(wx.Colour(46, 42, 38), 1)))
                gc.DrawPath(bpath)

                # Subtle silkscreen edge bars (top & bottom of body)
                silk_pad = max(2.0, xf.length(0.14))
                gc.SetPen(gc.CreatePen(wx.Pen(wx.Colour(65, 60, 54), 2)))
                spath = gc.CreatePath()
                spath.MoveToPoint(bx + chamfer, by - silk_pad)
                spath.AddLineToPoint(bx + bw, by - silk_pad)
                spath.MoveToPoint(bx, by + bh + silk_pad)
                spath.AddLineToPoint(bx + bw, by + bh + silk_pad)
                gc.StrokePath(spath)

            # 4. Copper pads (F.Cu): draw thermal pads first so perimeter pads never get obscured
            base_pt = self.GetFont().GetPointSize()
            pad_pt = max(6, min(base_pt - 1, int(round(xf.length(scene.pad_font_mm) * 0.85))))
            pad_font = wx.Font(pad_pt, wx.FONTFAMILY_TELETYPE, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_BOLD)
            cr, cg, cb = PALETTE["copper_accent"]

            ordered_pads = sorted(scene.pads, key=lambda p: (0 if p.thermal_pad else 1))
            for pad in ordered_pads:
                px, py, pw, ph = xf.rect(pad.rect)
                fill_col = wx.Colour(186, 110, 56, 215) if pad.thermal_pad else wx.Colour(cr, cg, cb, 232)
                edge_col = wx.Colour(125, 62, 23, 255)
                gc.SetBrush(gc.CreateBrush(wx.Brush(fill_col)))
                gc.SetPen(gc.CreatePen(wx.Pen(edge_col, 1)))

                if pad.shape == "circle":
                    d = min(pw, ph)
                    pcx, pcy = xf.point(pad.x_mm, pad.y_mm)
                    gc.DrawEllipse(pcx - d / 2.0, pcy - d / 2.0, d, d)
                elif pad.shape in ("roundrect", "oval") and pad.corner_radius_mm > 0.0:
                    rad = min(pw / 2.0, ph / 2.0, xf.length(pad.corner_radius_mm))
                    gc.DrawRoundedRectangle(px, py, pw, ph, rad)
                else:
                    gc.DrawRoundedRectangle(px, py, pw, ph, 1.0)

                # Thermal pad solder-paste stencil aperture windows (F.Paste)
                if pad.paste_windows:
                    gc.SetBrush(gc.CreateBrush(wx.Brush(wx.Colour(252, 248, 240, 115))))
                    gc.SetPen(gc.CreatePen(wx.Pen(wx.Colour(125, 62, 23, 150), 1)))
                    for win in pad.paste_windows:
                        wx0, wy0, ww0, wh0 = xf.rect(win)
                        gc.DrawRectangle(wx0, wy0, ww0, wh0)

                # Through-hole drill cutout
                if pad.drill_mm is not None and pad.drill_mm > 0.0:
                    dd = xf.length(pad.drill_mm)
                    pcx, pcy = xf.point(pad.x_mm, pad.y_mm)
                    gc.SetBrush(gc.CreateBrush(wx.Brush(colour("card_alt"))))
                    gc.SetPen(gc.CreatePen(wx.Pen(wx.Colour(46, 42, 38), 1)))
                    gc.DrawEllipse(pcx - dd / 2.0, pcy - dd / 2.0, dd, dd)

                # Pad number label (only if cleanly legible without clipping)
                lx, ly = xf.point(pad.label_x_mm, pad.label_y_mm)
                lbl_col = wx.Colour(255, 253, 249) if pad.label_inside else colour("ink")
                gc.SetFont(pad_font, lbl_col)
                ltw, lth = gc.GetTextExtent(pad.number)
                if not pad.label_inside or (ltw <= pw - 3.0 and lth <= ph - 2.0):
                    if pad.thermal_pad and pad.paste_windows:
                        # Crisp backing pill so thermal pad label pops cleanly over paste grid
                        gc.SetBrush(gc.CreateBrush(wx.Brush(wx.Colour(115, 56, 20, 225))))
                        gc.SetPen(wx.NullGraphicsPen)
                        gc.DrawRoundedRectangle(
                            lx - ltw / 2.0 - 4.0,
                            ly - lth / 2.0 - 1.5,
                            ltw + 8.0,
                            lth + 3.0,
                            2.5,
                        )
                    gc.DrawText(pad.number, lx - ltw / 2.0, ly - lth / 2.0)

            # 5. Pin-1 dot marker
            if scene.pin1 is not None:
                p1x, p1y = xf.point(scene.pin1.x_mm, scene.pin1.y_mm)
                r = max(3.2, min(6.0, xf.length(scene.pin1.radius_mm)))
                gc.SetBrush(gc.CreateBrush(wx.Brush(colour("bronze_fg"))))
                gc.SetPen(gc.CreatePen(wx.Pen(wx.Colour(38, 35, 32), 1)))
                gc.DrawEllipse(p1x - r, p1y - r, r * 2.0, r * 2.0)

            # 6. Calibrated scale bar in mm
            if scene.scale_bar is not None:
                sb = scene.scale_bar
                sx1, sy = xf.point(sb.x1_mm, sb.y_mm)
                sx2, _ = xf.point(sb.x2_mm, sb.y_mm)
                tk = max(3.0, min(6.0, xf.length(sb.tick_mm)))
                gc.SetPen(gc.CreatePen(wx.Pen(colour("ink"), 1)))
                spath = gc.CreatePath()
                spath.MoveToPoint(sx1, sy)
                spath.AddLineToPoint(sx2, sy)
                spath.MoveToPoint(sx1, sy - tk)
                spath.AddLineToPoint(sx1, sy + tk)
                spath.MoveToPoint(sx2, sy - tk)
                spath.AddLineToPoint(sx2, sy + tk)
                gc.StrokePath(spath)

                sc_font = make_font(self.GetFont(), delta=-2, bold=True, mono=True)
                gc.SetFont(sc_font, colour("ink"))
                _, sth = gc.GetTextExtent(sb.label)
                gc.DrawText(sb.label, sx1, sy + tk + 1.0)

            # 7. Subtle DRAFT watermark badge if NEEDS REVIEW
            if scene.needs_review:
                draft_txt = "DRAFT · CHECK VS DATASHEET"
                dfont = make_font(self.GetFont(), delta=-2, bold=True, mono=True)
                gc.SetFont(dfont, colour("bronze_fg"))
                dtw, dth = gc.GetTextExtent(draft_txt)
                dx0 = max(8.0, w - dtw - 18.0)
                dy0 = h - self._FOOTER_H - dth - 8.0
                gc.SetBrush(gc.CreateBrush(wx.Brush(colour("bronze_bg"))))
                gc.SetPen(gc.CreatePen(wx.Pen(colour("copper_accent"), 1)))
                gc.DrawRoundedRectangle(dx0, dy0, dtw + 10.0, dth + 4.0, 3.0)
                gc.DrawText(draft_txt, dx0 + 5.0, dy0 + 2.0)

            # 8. Micro-footer summary + calm legend
            foot_font = make_font(self.GetFont(), delta=-2, mono=True)
            dc.SetFont(foot_font)
            dc.SetTextForeground(colour("muted"))
            ep_tag = " (EP)" if scene.thermal_pad_count else ""
            left_foot = f"{len(scene.pads)} pads{ep_tag} · {format_mm_compact(scene.span_x_mm)}x{format_mm_compact(scene.span_y_mm)} mm"
            right_foot = "F.Cu · F.Fab · CrtYd"
            lfw, fh = dc.GetTextExtent(left_foot)
            fy = h - self._FOOTER_H + max(1, (self._FOOTER_H - fh) // 2)
            dc.DrawText(left_foot, 9, fy)
            rfw, _ = dc.GetTextExtent(right_foot)
            if w - rfw - 9 > lfw + 18:
                dc.DrawText(right_foot, w - rfw - 9, fy)

        def _paint_empty_guard(self, dc: wx.DC, w: int, h: int, reason: str) -> None:
            card_w = min(max(180, w - 32), 300)
            card_h = 84
            cx = max(12, (w - card_w) // 2)
            cy = self._HEADER_H + max(14, (h - self._HEADER_H - card_h) // 2)

            dc.SetBrush(wx.Brush(colour("card_bg")))
            dc.SetPen(wx.Pen(colour("rule"), 1))
            dc.DrawRoundedRectangle(cx, cy, card_w, card_h, 4)

            dc.SetFont(make_font(self.GetFont(), delta=-1, bold=True))
            dc.SetTextForeground(colour("ink"))
            title = "No Land Pattern Geometry"
            tw, _ = dc.GetTextExtent(title)
            dc.DrawText(title, cx + max(10, (card_w - tw) // 2), cy + 14)

            dc.SetFont(make_font(self.GetFont(), delta=-2))
            dc.SetTextForeground(colour("muted"))
            lines = ["Footprints are never fabricated.", "Verify package drawing or assign in KiCad."]
            y = cy + 38
            for ln in lines:
                lw, _ = dc.GetTextExtent(ln)
                dc.DrawText(ln, cx + max(8, (card_w - lw) // 2), y)
                y += 16


    class CadSplitPreviewPanel(wx.Panel):
        """Side-by-side Symbol | Footprint live preview panel with clean mode toggle."""

        def __init__(self, parent: wx.Window) -> None:
            super().__init__(parent)
            self.SetBackgroundColour(colour("card_bg"))
            self._mode: str = "both"  # "both" | "symbol" | "footprint"

            root = wx.BoxSizer(wx.VERTICAL)

            bar = wx.BoxSizer(wx.HORIZONTAL)
            lbl = wx.StaticText(self, label=escape_wx_label("Generated KiCad Preview"))
            lbl.SetFont(make_font(lbl.GetFont(), delta=-1, bold=True))
            lbl.SetForegroundColour(colour("ink"))
            bar.Add(lbl, 1, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)

            self._mode_btns: Dict[str, wx.Button] = {}
            for key, title in (("both", "Symbol && Footprint"), ("symbol", "Symbol"), ("footprint", "Footprint")):
                btn = wx.Button(self, label=title, size=(-1, 24))
                btn.SetFont(make_font(btn.GetFont(), delta=-2, bold=(key == "both")))
                btn.Bind(wx.EVT_BUTTON, lambda _e, m=key: self.set_mode(m))
                self._mode_btns[key] = btn
                bar.Add(btn, 0, wx.LEFT, 4)

            root.Add(bar, 0, wx.EXPAND | wx.BOTTOM, 6)

            self._canvas_row = wx.BoxSizer(wx.HORIZONTAL)
            self.symbol_canvas = SymbolPreviewCanvas(self, min_size=(240, 295))
            self.footprint_canvas = FootprintPreviewCanvas(self, min_size=(240, 295))
            self._canvas_row.Add(self.symbol_canvas, 1, wx.EXPAND | wx.RIGHT, 8)
            self._canvas_row.Add(self.footprint_canvas, 1, wx.EXPAND)
            root.Add(self._canvas_row, 1, wx.EXPAND)

            self.SetSizer(root)

        def set_mode(self, mode: str) -> None:
            if mode not in ("both", "symbol", "footprint"):
                return
            self._mode = mode
            for key, btn in self._mode_btns.items():
                btn.SetFont(make_font(btn.GetFont(), delta=-2, bold=(key == mode)))
            self.symbol_canvas.Show(mode in ("both", "symbol"))
            self.footprint_canvas.Show(mode in ("both", "footprint"))
            self._canvas_row.Layout()
            self.Layout()
            self.Refresh()

        def set_scenes(
            self,
            symbol_scene: Optional[SymbolPreviewScene],
            footprint_scene: Optional[FootprintPreviewScene],
        ) -> None:
            self.symbol_canvas.set_scene(symbol_scene)
            self.footprint_canvas.set_scene(footprint_scene)


    class DatasheetInspectorDialog(wx.Dialog):
        """Playground-style split-pane inspector: Datasheet Page Viewer + Verification Workbench."""

        _IMAGE_CACHE_MAX = 24

        def __init__(
            self,
            parent: Optional[wx.Window],
            *,
            api_client_factory: Callable[[], CopprApiClient],
            job_id: str,
            job_meta: Optional[Dict[str, Any]] = None,
            initial_live: Optional[Dict[str, Any]] = None,
            on_import_requested: Optional[Callable[[], None]] = None,
            console_url: str = CONSOLE_URL,
        ) -> None:
            mpn_hint = str((job_meta or {}).get("mpn") or job_id[:12])
            super().__init__(
                parent,
                title=f"{PLUGIN_NAME} — Datasheet & Verification Inspector ({mpn_hint})",
                style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER | wx.MAXIMIZE_BOX,
                size=(1280, 820),
            )
            self.SetMinSize((960, 620))
            self._api_factory = api_client_factory
            self._job_id = str(job_id or "").strip()
            self._job_meta = dict(job_meta or {})
            self._on_import_requested = on_import_requested
            self._console_url = console_url
            self._closed = False

            self._snapshot: InspectorSnapshot = normalize_inspector_snapshot(
                initial_live, job_meta=self._job_meta
            )
            self._page_numbers: List[int] = [1]
            self._current_page: int = 1
            self._pending_highlight: Optional[Tuple[int, Optional[BBoxNorm], str]] = None
            self._page_cache: "OrderedDict[int, wx.Image]" = OrderedDict()
            self._loading_pages: set = set()

            self._visible_specs: List[InspectorSpec] = []
            self._visible_pins: List[InspectorPin] = []
            self._visible_ver_items: List[InspectorVerificationItem] = []
            self._selected_ver_item: Optional[InspectorVerificationItem] = None
            self._ver_filter_mode: str = "all"

            self.Bind(wx.EVT_CLOSE, self._on_close)
            self._build_ui()
            self.CentreOnParent()

            if initial_live:
                self._apply_snapshot(self._snapshot)
            else:
                self._load_snapshot_async()

        def _on_close(self, event: Any) -> None:
            self._closed = True
            event.Skip()

        def _safe_ui(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> None:
            def _run() -> None:
                if self._closed or not self:
                    return
                fn(*args, **kwargs)

            wx.CallAfter(_run)

        def _run_async(
            self,
            name: str,
            task: Callable[[], Any],
            on_success: Callable[[Any], None],
            on_error: Callable[[Exception], None],
        ) -> None:
            def _worker() -> None:
                try:
                    value = task()
                except Exception as exc:  # noqa: BLE001
                    self._safe_ui(on_error, exc)
                    return
                self._safe_ui(on_success, value)

            threading.Thread(target=_worker, daemon=True, name=f"coppr-insp-{name}").start()

        # -- UI Construction --------------------------------------------------

        def _build_ui(self) -> None:
            root_panel = wx.Panel(self)
            root_panel.SetBackgroundColour(colour("canvas_bg"))
            root = wx.BoxSizer(wx.VERTICAL)

            # 1. Signature Charcoal Top Inspector Header
            hdr_panel, hdr_bar, hdr_right = build_brand_header(
                root_panel,
                title=self._snapshot.mpn,
                subtitle=self._header_subtitle(self._snapshot),
                version_tag=self._snapshot.category_label or "Datasheet Inspector",
                icon_size=28,
            )
            self._hdr_panel = hdr_panel

            # Status / cache / verification count / cost pills
            self._status_pill = PillBadge(
                hdr_bar,
                "LOADING",
                bg_name="dark_amber_bg",
                fg_name="dark_amber_fg",
            )
            self._counts_pill = PillBadge(
                hdr_bar,
                "0 verified · 0 review",
                bg_name="header_pill_bg",
                fg_name="header_pill_fg",
                mono=True,
            )
            self._cost_pill = PillBadge(
                hdr_bar,
                self._snapshot.cost_short or "-",
                bg_name="header_pill_bg",
                fg_name="copper_gold",
                mono=True,
            )
            self._reverify_btn = wx.Button(hdr_bar, label="Re-verify Unverified")
            self._reverify_btn.Bind(wx.EVT_BUTTON, self._on_reverify)
            self._playground_btn = wx.Button(hdr_bar, label="Open in Playground")
            self._playground_btn.Bind(wx.EVT_BUTTON, self._on_open_playground)
            self._refresh_btn = wx.Button(hdr_bar, label="Refresh")
            self._refresh_btn.Bind(wx.EVT_BUTTON, lambda _e: self._load_snapshot_async())

            hdr_right.Add(self._status_pill, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
            hdr_right.Add(self._counts_pill, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
            hdr_right.Add(self._cost_pill, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 10)
            hdr_right.AddStretchSpacer(1)
            hdr_right.Add(self._reverify_btn, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
            hdr_right.Add(self._playground_btn, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
            hdr_right.Add(self._refresh_btn, 0, wx.ALIGN_CENTER_VERTICAL)

            root.Add(hdr_panel, 0, wx.EXPAND)

            # 2. Split-Pane Main Area (~46% Datasheet Viewer | ~54% Verification Workbench)
            self._splitter = wx.SplitterWindow(
                root_panel,
                style=wx.SP_LIVE_UPDATE | wx.SP_3DSASH,
            )
            self._splitter.SetMinimumPaneSize(340)

            left_pane = self._build_viewer_pane(self._splitter)
            right_pane = self._build_workbench_pane(self._splitter)
            self._splitter.SplitVertically(left_pane, right_pane, sashPosition=585)
            root.Add(self._splitter, 1, wx.EXPAND | wx.ALL, 10)

            # 3. Clean Footer Strip
            footer = wx.BoxSizer(wx.HORIZONTAL)
            self._footer_status = wx.StaticText(root_panel, label="Ready.")
            self._footer_status.SetForegroundColour(colour("muted"))
            close_btn = wx.Button(root_panel, wx.ID_CLOSE, label="Close")
            close_btn.Bind(wx.EVT_BUTTON, lambda _e: self.Close())
            footer.Add(self._footer_status, 1, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 12)
            footer.Add(close_btn, 0)
            root.Add(footer, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)

            root_panel.SetSizer(root)
            dlg_sizer = wx.BoxSizer(wx.VERTICAL)
            dlg_sizer.Add(root_panel, 1, wx.EXPAND)
            self.SetSizer(dlg_sizer)
            # Lay out the dialog before setting initial sash position and gravity so
            # wxSplitterWindow does not apply gravity to the initial expansion and
            # crush the right workbench pane down to SetMinimumPaneSize().
            self.Layout()
            self._splitter.SetSashPosition(585)
            self._splitter.SetSashGravity(0.46)

        def _header_subtitle(self, snap: InspectorSnapshot) -> str:
            bits = [b for b in (snap.manufacturer, f"Job {snap.job_id[:12]}" if snap.job_id else "", f"{snap.pages_count} pages" if snap.pages_count else "") if b]
            return "  ·  ".join(bits)

        def _build_viewer_pane(self, parent: wx.Window) -> wx.Panel:
            pane = wx.Panel(parent)
            pane.SetBackgroundColour(colour("viewer_bg"))
            vbox = wx.BoxSizer(wx.VERTICAL)

            # Viewer toolbar
            tb = wx.Panel(pane)
            tb.SetBackgroundColour(colour("viewer_bar_bg"))
            tb_sizer = wx.BoxSizer(wx.HORIZONTAL)

            self._prev_pg_btn = wx.Button(tb, label="< Prev", size=(66, -1))
            self._prev_pg_btn.Bind(wx.EVT_BUTTON, lambda _e: self._step_page(-1))
            self._page_lbl = wx.StaticText(tb, label="Page 1 / 1")
            self._page_lbl.SetFont(make_font(self._page_lbl.GetFont(), bold=True, mono=True))
            self._page_lbl.SetForegroundColour(colour("viewer_fg"))
            self._next_pg_btn = wx.Button(tb, label="Next >", size=(66, -1))
            self._next_pg_btn.Bind(wx.EVT_BUTTON, lambda _e: self._step_page(1))

            self._zoom_out_btn = wx.Button(tb, label=" - ", size=(46, -1))
            self._zoom_out_btn.Bind(wx.EVT_BUTTON, lambda _e: self._on_zoom(0.82))
            self._zoom_fit_btn = wx.Button(tb, label="Fit", size=(52, -1))
            self._zoom_fit_btn.Bind(wx.EVT_BUTTON, lambda _e: self._on_zoom_fit())
            self._zoom_in_btn = wx.Button(tb, label=" + ", size=(46, -1))
            self._zoom_in_btn.Bind(wx.EVT_BUTTON, lambda _e: self._on_zoom(1.22))
            self._zoom_lbl = wx.StaticText(tb, label="Fit")
            self._zoom_lbl.SetFont(make_font(self._zoom_lbl.GetFont(), delta=-1, mono=True))
            self._zoom_lbl.SetForegroundColour(colour("viewer_muted"))

            tb_sizer.Add(self._prev_pg_btn, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
            tb_sizer.Add(self._page_lbl, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
            tb_sizer.Add(self._next_pg_btn, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 10)
            tb_sizer.AddStretchSpacer(1)
            tb_sizer.Add(self._zoom_out_btn, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 3)
            tb_sizer.Add(self._zoom_fit_btn, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 3)
            tb_sizer.Add(self._zoom_in_btn, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
            tb_sizer.Add(self._zoom_lbl, 0, wx.ALIGN_CENTER_VERTICAL)

            tb.SetSizer(tb_sizer)
            vbox.Add(tb, 0, wx.EXPAND | wx.ALL, 6)

            # Active citation strip right under viewer toolbar
            cite_bar = wx.Panel(pane)
            cite_bar.SetBackgroundColour(wx.Colour(30, 34, 40))
            cite_sizer = wx.BoxSizer(wx.HORIZONTAL)
            self._viewer_cite_lbl = wx.StaticText(
                cite_bar,
                label="Click any Spec, Pin, or Verification row on the right to jump to its cited datasheet region.",
            )
            self._viewer_cite_lbl.SetFont(make_font(self._viewer_cite_lbl.GetFont(), delta=-1))
            self._viewer_cite_lbl.SetForegroundColour(colour("copper_gold"))
            cite_sizer.Add(self._viewer_cite_lbl, 1, wx.ALIGN_CENTER_VERTICAL | wx.LEFT | wx.RIGHT | wx.TOP | wx.BOTTOM, 6)
            cite_bar.SetSizer(cite_sizer)
            vbox.Add(cite_bar, 0, wx.EXPAND)

            # Scrollable high-DPI page canvas
            self._canvas = DatasheetPageCanvas(pane)
            vbox.Add(self._canvas, 1, wx.EXPAND)

            pane.SetSizer(vbox)
            return pane

        def _build_workbench_pane(self, parent: wx.Window) -> wx.Panel:
            pane = wx.Panel(parent)
            pane.SetBackgroundColour(colour("canvas_bg"))
            vbox = wx.BoxSizer(wx.VERTICAL)

            self._nb = wx.Notebook(pane)
            self._nb.AddPage(self._build_specs_tab(self._nb), "Specs")
            self._nb.AddPage(self._build_pinout_tab(self._nb), "Pinout")
            self._nb.AddPage(self._build_verification_tab(self._nb), "Verification (481 Checks)")
            self._nb.AddPage(self._build_package_tab(self._nb), format_inspector_package_tab_label())
            self._nb.AddPage(self._build_orderables_tab(self._nb), "Orderables")
            self._nb.Bind(wx.EVT_NOTEBOOK_PAGE_CHANGED, self._on_tab_changed)
            vbox.Add(self._nb, 1, wx.EXPAND)

            pane.SetSizer(vbox)
            return pane

        # -- Right Workbench Tabs ---------------------------------------------

        def _build_specs_tab(self, parent: wx.Window) -> wx.Panel:
            tab = wx.Panel(parent)
            tab.SetBackgroundColour(colour("card_bg"))
            vbox = wx.BoxSizer(wx.VERTICAL)

            filt = wx.BoxSizer(wx.HORIZONTAL)
            sec_lbl = wx.StaticText(tab, label="Section:")
            sec_lbl.SetForegroundColour(colour("muted"))
            self._spec_sec_choice = wx.Choice(tab, choices=["All Sections"])
            self._spec_sec_choice.SetSelection(0)
            self._spec_sec_choice.Bind(wx.EVT_CHOICE, lambda _e: self._render_specs_table())
            self._spec_search = wx.TextCtrl(tab)
            self._spec_search.SetHint("Filter parameter, symbol, or condition...")
            self._spec_search.Bind(wx.EVT_TEXT, lambda _e: self._render_specs_table())
            filt.Add(sec_lbl, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
            filt.Add(self._spec_sec_choice, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 10)
            filt.Add(self._spec_search, 1, wx.EXPAND)
            vbox.Add(filt, 0, wx.EXPAND | wx.ALL, 8)

            self._specs_list = wx.ListCtrl(tab, style=wx.LC_REPORT | wx.LC_SINGLE_SEL)
            for idx, (head, width) in enumerate([
                ("Section", 145),
                ("Parameter", 190),
                ("Value", 130),
                ("Conditions", 145),
                ("Status", 95),
            ]):
                self._specs_list.InsertColumn(idx, head, width=width)
            self._specs_list.Bind(wx.EVT_LIST_ITEM_SELECTED, self._on_select_spec)
            vbox.Add(self._specs_list, 1, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)

            # Citation detail card
            cite_card = wx.Panel(tab)
            cite_card.SetBackgroundColour(colour("card_alt"))
            c_row = wx.BoxSizer(wx.HORIZONTAL)
            accent = wx.Panel(cite_card, size=(3, -1))
            accent.SetBackgroundColour(colour("copper_accent"))
            c_row.Add(accent, 0, wx.EXPAND | wx.RIGHT, 10)
            self._spec_cite_lbl = wx.StaticText(
                cite_card,
                label="Select a specification row to inspect its datasheet citation and highlight it on the page.",
            )
            self._spec_cite_lbl.SetForegroundColour(colour("ink"))
            self._spec_cite_lbl.SetFont(make_font(self._spec_cite_lbl.GetFont(), delta=-1))
            c_row.Add(self._spec_cite_lbl, 1, wx.ALIGN_CENTER_VERTICAL | wx.TOP | wx.BOTTOM | wx.RIGHT, 8)
            cite_card.SetSizer(c_row)
            vbox.Add(cite_card, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)

            tab.SetSizer(vbox)
            return tab

        def _build_pinout_tab(self, parent: wx.Window) -> wx.Panel:
            tab = wx.Panel(parent)
            tab.SetBackgroundColour(colour("card_bg"))
            vbox = wx.BoxSizer(wx.VERTICAL)

            self._pinout_sym_preview = SymbolPreviewCanvas(tab, min_size=(300, 210))
            vbox.Add(self._pinout_sym_preview, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 8)

            self._pins_list = wx.ListCtrl(tab, style=wx.LC_REPORT | wx.LC_SINGLE_SEL)
            for idx, (head, width) in enumerate([
                ("Pin #", 60),
                ("Name", 115),
                ("Electrical Type", 115),
                ("Signal Role", 105),
                ("Description", 205),
                ("Status", 90),
            ]):
                self._pins_list.InsertColumn(idx, head, width=width)
            self._pins_list.Bind(wx.EVT_LIST_ITEM_SELECTED, self._on_select_pin)
            vbox.Add(self._pins_list, 1, wx.EXPAND | wx.ALL, 8)

            self._pin_cite_lbl = wx.StaticText(
                tab,
                label="Click any pin row to highlight it on the generated symbol and jump to its datasheet page.",
            )
            self._pin_cite_lbl.SetForegroundColour(colour("muted"))
            vbox.Add(self._pin_cite_lbl, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)

            tab.SetSizer(vbox)
            return tab

        def _build_verification_tab(self, parent: wx.Window) -> wx.Panel:
            tab = wx.Panel(parent)
            tab.SetBackgroundColour(colour("card_bg"))
            vbox = wx.BoxSizer(wx.VERTICAL)

            # Filter pills bar
            fbar = wx.BoxSizer(wx.HORIZONTAL)
            self._ver_filter_btns: Dict[str, wx.Button] = {}
            for key, label in (
                ("all", "All"),
                ("verified", "Verified"),
                ("needs_review", "Needs Review"),
                ("failed", "Failed / Withheld"),
                ("org_override", "Org Overrides"),
            ):
                btn = wx.Button(tab, label=label)
                btn.Bind(wx.EVT_BUTTON, lambda _e, m=key: self._set_ver_filter(m))
                self._ver_filter_btns[key] = btn
                fbar.Add(btn, 0, wx.RIGHT, 6)
            vbox.Add(fbar, 0, wx.EXPAND | wx.ALL, 8)

            self._ver_list = wx.ListCtrl(tab, style=wx.LC_REPORT | wx.LC_SINGLE_SEL)
            for idx, (head, width) in enumerate([
                ("Status", 122),
                ("Item / Parameter", 200),
                ("Kind", 92),
                ("Formula / Explanation", 290),
            ]):
                self._ver_list.InsertColumn(idx, head, width=width)
            self._ver_list.Bind(wx.EVT_LIST_ITEM_SELECTED, self._on_select_ver_item)
            vbox.Add(self._ver_list, 1, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)

            # Evidence drawer header + compact Org Override & AI Agent handoff actions
            drawer_hdr = wx.BoxSizer(wx.HORIZONTAL)
            drawer_lbl = wx.StaticText(
                tab,
                label=escape_wx_label("Verification Evidence, Deterministic Formulas & Check History"),
            )
            drawer_lbl.SetFont(make_font(drawer_lbl.GetFont(), delta=-1, bold=True))
            drawer_lbl.SetForegroundColour(colour("ink"))

            self._resolve_override_btn = style_primary_button(
                wx.Button(tab, label="Resolve (Org Override)...")
            )
            self._resolve_override_btn.Disable()
            self._resolve_override_btn.Bind(wx.EVT_BUTTON, self._on_resolve_override)

            self._revert_override_btn = wx.Button(tab, label="Revert Override")
            self._revert_override_btn.Disable()
            self._revert_override_btn.Bind(wx.EVT_BUTTON, self._on_revert_override)

            self._copy_agent_btn = wx.Button(tab, label="Copy for AI Agent")
            self._copy_agent_btn.Disable()
            self._copy_agent_btn.Bind(wx.EVT_BUTTON, self._on_copy_for_agent)

            drawer_hdr.Add(drawer_lbl, 1, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
            drawer_hdr.Add(self._resolve_override_btn, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 5)
            drawer_hdr.Add(self._revert_override_btn, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 5)
            drawer_hdr.Add(self._copy_agent_btn, 0, wx.ALIGN_CENTER_VERTICAL)
            vbox.Add(drawer_hdr, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 6)

            self._ver_detail_txt = wx.TextCtrl(
                tab,
                style=wx.TE_MULTILINE | wx.TE_READONLY,
                size=(-1, 205),
            )
            style_readonly_drawer(self._ver_detail_txt, mono=True)
            vbox.Add(self._ver_detail_txt, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)

            tab.SetSizer(vbox)
            return tab

        def _build_package_tab(self, parent: wx.Window) -> wx.Panel:
            tab = wx.Panel(parent)
            tab.SetBackgroundColour(colour("card_bg"))
            vbox = wx.BoxSizer(wx.VERTICAL)

            # Verification / Draft Guard Banner
            self._pkg_banner = wx.Panel(tab)
            self._pkg_banner.SetBackgroundColour(colour("card_alt"))
            b_sizer = wx.BoxSizer(wx.HORIZONTAL)
            self._pkg_banner_lbl = wx.StaticText(
                self._pkg_banner,
                label="No package geometry extracted yet.",
            )
            self._pkg_banner_lbl.SetFont(make_font(self._pkg_banner_lbl.GetFont(), bold=True))
            self._pkg_banner_lbl.SetForegroundColour(colour("ink"))
            b_sizer.Add(self._pkg_banner_lbl, 1, wx.ALIGN_CENTER_VERTICAL | wx.ALL, 8)
            self._pkg_banner.SetSizer(b_sizer)
            vbox.Add(self._pkg_banner, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 8)

            # Side-by-side live Generated KiCad Symbol & PCB Footprint preview panel
            self._cad_preview_panel = CadSplitPreviewPanel(tab)
            vbox.Add(self._cad_preview_panel, 3, wx.EXPAND | wx.ALL, 8)

            self._pkg_summary_lbl = wx.StaticText(tab, label="")
            self._pkg_summary_lbl.SetFont(make_font(self._pkg_summary_lbl.GetFont(), delta=-1))
            self._pkg_summary_lbl.SetForegroundColour(colour("ink"))
            vbox.Add(self._pkg_summary_lbl, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 6)

            self._pkg_dims_list = wx.ListCtrl(tab, style=wx.LC_REPORT | wx.LC_SINGLE_SEL, size=(-1, 145))
            self._pkg_dims_list.InsertColumn(0, "Dimension / Check", width=220)
            self._pkg_dims_list.InsertColumn(1, "Value / Detail", width=410)
            vbox.Add(self._pkg_dims_list, 2, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)

            act = wx.BoxSizer(wx.HORIZONTAL)
            self._pkg_jump_btn = wx.Button(tab, label="Jump to Package Drawing Page")
            self._pkg_jump_btn.Disable()
            self._pkg_jump_btn.Bind(wx.EVT_BUTTON, self._on_jump_package_page)
            self._pkg_import_btn = style_primary_button(
                wx.Button(tab, label="Import Symbol && Footprint to Project")
            )
            self._pkg_import_btn.Enable(self._on_import_requested is not None)
            self._pkg_import_btn.Bind(wx.EVT_BUTTON, self._on_import_clicked)
            act.Add(self._pkg_jump_btn, 0, wx.RIGHT, 8)
            act.Add(self._pkg_import_btn, 0)
            vbox.Add(act, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)

            tab.SetSizer(vbox)
            return tab

        def _build_orderables_tab(self, parent: wx.Window) -> wx.Panel:
            tab = wx.Panel(parent)
            tab.SetBackgroundColour(colour("card_bg"))
            vbox = wx.BoxSizer(wx.VERTICAL)

            self._ords_list = wx.ListCtrl(tab, style=wx.LC_REPORT | wx.LC_SINGLE_SEL)
            for idx, (head, width) in enumerate([
                ("Ordering MPN", 220),
                ("Package Code", 170),
                ("Packaging / Temp", 170),
                ("Status", 110),
            ]):
                self._ords_list.InsertColumn(idx, head, width=width)
            vbox.Add(self._ords_list, 1, wx.EXPAND | wx.ALL, 8)

            tab.SetSizer(vbox)
            return tab

        # -- Async Snapshot & Page Loading ------------------------------------

        def _load_snapshot_async(self) -> None:
            self._refresh_btn.Disable()
            self._set_footer(f"Fetching live datasheet & verification snapshot for {self._job_id[:12]}...")

            def task() -> InspectorSnapshot:
                client = self._api_factory()
                live_doc: Optional[Dict[str, Any]] = None
                res_doc: Optional[Dict[str, Any]] = None
                meta = dict(self._job_meta)
                try:
                    meta = client.get_job(self._job_id, include_cost=True)
                except CopprApiError:
                    pass
                try:
                    _, live_doc = client.get_job_live(self._job_id)
                except CopprApiError:
                    live_doc = None
                if live_doc is None or not (live_doc.get("orderables") or live_doc.get("specs")):
                    try:
                        res_doc = client.get_job_result(self._job_id, include_cost=True)
                    except CopprApiError:
                        res_doc = None
                mpn_lookup = str(
                    ((live_doc or {}).get("identity") or {}).get("mpn")
                    or meta.get("mpn")
                    or (res_doc or {}).get("mpn")
                    or self._job_meta.get("mpn")
                    or ""
                ).strip()
                org_overrides_doc: Optional[Dict[str, Any]] = None
                if mpn_lookup:
                    try:
                        org_overrides_doc = client.list_org_overrides(mpn=mpn_lookup)
                    except CopprApiError:
                        org_overrides_doc = None
                return normalize_inspector_snapshot(
                    live_doc,
                    result_payload=res_doc,
                    job_meta=meta,
                    org_overrides=org_overrides_doc,
                )

            def on_ok(snap: InspectorSnapshot) -> None:
                self._refresh_btn.Enable()
                self._apply_snapshot(snap)
                self._set_footer(
                    f"Loaded {len(snap.specs)} specs, {len(snap.pins)} pins, "
                    f"{len(snap.verification_items)} verification items across {snap.pages_count or len(snap.pdf_pages)} page(s)."
                )

            def on_err(exc: Exception) -> None:
                self._refresh_btn.Enable()
                msg = exc.friendly_message if isinstance(exc, CopprApiError) else str(exc)
                self._set_footer(msg)
                self._canvas.set_placeholder("Could not load snapshot", msg)

            self._run_async("load-live", task, on_ok, on_err)

        def _apply_snapshot(self, snap: InspectorSnapshot) -> None:
            self._snapshot = snap
            self._page_numbers = snap.page_numbers()

            # Update header badges (keep status pill & cost pill non-redundant so actions never clip)
            if snap.needs_review_count > 0 and snap.status == "succeeded":
                self._status_pill.set_text("NEEDS REVIEW", bg_name="dark_amber_bg", fg_name="dark_amber_fg")
            elif snap.status == "succeeded":
                self._status_pill.set_text("VERIFIED", bg_name="dark_green_bg", fg_name="dark_green_fg")
            elif snap.status == "failed":
                self._status_pill.set_text("FAILED", bg_name="dark_crimson_bg", fg_name="dark_crimson_fg")
            elif snap.cached:
                src = format_cache_source(snap.cache_source)
                self._status_pill.set_text(
                    f"CACHED ({src})",
                    bg_name="dark_teal_bg",
                    fg_name="dark_teal_fg",
                )
            else:
                self._status_pill.set_text(
                    (snap.status or "RUNNING").upper(),
                    bg_name="dark_amber_bg",
                    fg_name="dark_amber_fg",
                )

            counts_txt = f"{snap.verified_count} verified · {snap.needs_review_count} review"
            if snap.org_override_count > 0:
                counts_txt += f" · {snap.org_override_count} org override"
            self._counts_pill.set_text(
                counts_txt,
                bg_name="dark_indigo_bg" if snap.org_override_count > 0 else "header_pill_bg",
                fg_name="dark_indigo_fg" if snap.org_override_count > 0 else "header_pill_fg",
            )
            cost_txt = "CACHED · $0.00" if snap.cached else (snap.cost_short or "-")
            self._cost_pill.set_text(
                cost_txt,
                bg_name="dark_teal_bg" if snap.cached else "header_pill_bg",
                fg_name="dark_teal_fg" if snap.cached else "copper_gold",
            )
            self._reverify_btn.Enable(snap.status == "succeeded")

            # Update notebook tab labels with crisp counts
            self._nb.SetPageText(0, f"Specs ({len(snap.specs)})")
            self._nb.SetPageText(1, f"Pinout ({len(snap.pins)})")
            total_v = snap.verified_count + snap.needs_review_count + snap.withheld_count + snap.rejected_count
            self._nb.SetPageText(
                2,
                f"Verification ({snap.verified_count}/{total_v})" if total_v else f"Verification ({len(snap.verification_items)})",
            )
            self._nb.SetPageText(3, format_inspector_package_tab_label(len(snap.packages)))
            self._nb.SetPageText(4, f"Orderables ({len(snap.orderables)})")

            # Populate Section choices for Specs tab
            sections = ["All Sections"]
            for sp in snap.specs:
                if sp.section_label not in sections:
                    sections.append(sp.section_label)
            self._spec_sec_choice.SetItems(sections)
            self._spec_sec_choice.SetSelection(0)

            self._render_specs_table()
            self._render_pins_table()
            self._update_ver_filter_labels()
            self._render_ver_table()
            self._render_package_tab()
            self._render_orderables_table()

            # Load first cited page (or first available rendered page)
            start_page = self._page_numbers[0]
            for pg in snap.pdf_pages:
                if pg.image_asset_url:
                    start_page = pg.page
                    break
            self._show_page(start_page)
            self._set_footer(
                f"Loaded {len(snap.specs)} specs, {len(snap.pins)} pins, "
                f"{snap.verified_count} verified / {snap.needs_review_count} needs review "
                f"across {snap.pages_count or len(snap.pdf_pages)} page(s)."
            )
            self.Layout()

        # -- Table Renderers --------------------------------------------------

        def _render_specs_table(self) -> None:
            self._specs_list.DeleteAllItems()
            self._visible_specs = []
            sec_sel = self._spec_sec_choice.GetStringSelection()
            query = self._spec_search.GetValue().strip().lower()

            for sp in self._snapshot.specs:
                if sec_sel and sec_sel != "All Sections" and sp.section_label != sec_sel:
                    continue
                if query:
                    hay = f"{sp.section_label} {sp.parameter} {sp.symbol} {sp.value_text} {sp.condition}".lower()
                    if query not in hay:
                        continue
                self._visible_specs.append(sp)
                row = self._specs_list.InsertItem(self._specs_list.GetItemCount(), sp.section_label)
                self._specs_list.SetItem(row, 1, sp.parameter)
                val_txt = sp.org_override.formatted_value() if sp.org_override is not None else sp.value_text
                self._specs_list.SetItem(row, 2, val_txt)
                self._specs_list.SetItem(row, 3, sp.condition or "-")
                self._specs_list.SetItem(row, 4, sp.display_status)
                style_list_row(
                    self._specs_list,
                    row,
                    tone=semantic_tone_for_status(sp.effective_status),
                    bold=(sp.org_override is not None),
                )

        def _render_pins_table(self) -> None:
            self._pins_list.DeleteAllItems()
            self._visible_pins = list(self._snapshot.pins)
            self._pinout_sym_preview.set_scene(self._snapshot.build_symbol_preview())
            self._pinout_sym_preview.set_selected_pin(None)
            for pin in self._visible_pins:
                row = self._pins_list.InsertItem(self._pins_list.GetItemCount(), pin.number)
                self._pins_list.SetItem(row, 1, pin.name)
                self._pins_list.SetItem(row, 2, pin.electrical_type)
                self._pins_list.SetItem(row, 3, pin.signal_role or pin.package or "-")
                self._pins_list.SetItem(row, 4, pin.description or "-")
                self._pins_list.SetItem(row, 5, pin.display_status)
                style_list_row(
                    self._pins_list,
                    row,
                    tone=semantic_tone_for_status(pin.effective_status),
                    bold=(pin.org_override is not None),
                )

        def _update_ver_filter_labels(self) -> None:
            items = self._snapshot.verification_items
            c_all = len(items)
            c_ver = sum(1 for x in items if x.verdict == "verified" and x.org_override is None)
            c_rev = sum(1 for x in items if x.verdict == "needs_review" and x.org_override is None)
            c_fail = sum(1 for x in items if x.verdict in ("withheld", "rejected") and x.org_override is None)
            c_ov = sum(1 for x in items if x.org_override is not None)
            labels = {
                "all": f"All ({c_all})",
                "verified": f"Verified ({c_ver})",
                "needs_review": f"Needs Review ({c_rev})",
                "failed": f"Failed ({c_fail})",
                "org_override": f"Org Overrides ({c_ov})",
            }
            for key, btn in self._ver_filter_btns.items():
                btn.SetLabel(labels[key])
                btn.SetFont(make_font(btn.GetFont(), bold=(key == self._ver_filter_mode)))

        def _set_ver_filter(self, mode: str) -> None:
            self._ver_filter_mode = mode
            self._update_ver_filter_labels()
            self._render_ver_table()

        def _render_ver_table(self) -> None:
            self._ver_list.DeleteAllItems()
            self._visible_ver_items = filter_verification_items(
                self._snapshot.verification_items, self._ver_filter_mode
            )
            for item in self._visible_ver_items:
                if item.org_override is not None:
                    ov = item.org_override
                    stale_note = " [STALE vs Cloud rev]" if ov.stale_against_cloud_revision else ""
                    summary = f"p. {ov.cited_page} · {ov.resolved_by_display()} · {ov.reason}{stale_note}"
                else:
                    summary = item.detail or item.verified_by_label or item.value_summary or "-"
                    if item.checks and not item.detail:
                        first_formula = next((c.formula for c in item.checks if c.formula), "")
                        if first_formula:
                            summary = first_formula
                row = self._ver_list.InsertItem(
                    self._ver_list.GetItemCount(),
                    item.display_status,
                )
                self._ver_list.SetItem(row, 1, item.label)
                self._ver_list.SetItem(row, 2, item.kind.replace("_", " "))
                self._ver_list.SetItem(row, 3, summary)
                style_list_row(
                    self._ver_list,
                    row,
                    tone=semantic_tone_for_status(item.effective_status),
                    bold=(item.org_override is not None or item.verdict in ("withheld", "rejected")),
                )
            if self._visible_ver_items:
                self._selected_ver_item = self._visible_ver_items[0]
                self._ver_detail_txt.SetValue(format_verification_detail(self._selected_ver_item))
            else:
                self._selected_ver_item = None
                self._ver_detail_txt.SetValue("No verification items match the active filter.")
            self._sync_ver_action_buttons()

        def _render_package_tab(self) -> None:
            self._pkg_dims_list.DeleteAllItems()
            sym_scene = self._snapshot.build_symbol_preview()
            fp_scene = self._snapshot.build_footprint_preview(0)
            self._cad_preview_panel.set_scenes(sym_scene, fp_scene)

            if not self._snapshot.packages:
                self._pkg_banner.SetBackgroundColour(colour("card_alt"))
                self._pkg_banner_lbl.SetForegroundColour(colour("muted"))
                self._pkg_banner_lbl.SetLabel("No verified land-pattern geometry extracted for this job.")
                self._pkg_summary_lbl.SetLabel("Schematic symbol can still be imported; footprint is never fabricated.")
                self._pkg_jump_btn.Disable()
                self._pkg_banner.Refresh()
                return

            pkg: InspectorPackage = self._snapshot.packages[0]
            if pkg.effective_status in ("verified", "org_override") and not pkg.open_checks and pkg.has_pad_geometry:
                self._pkg_banner.SetBackgroundColour(colour("green_bg"))
                self._pkg_banner_lbl.SetForegroundColour(colour("green_fg"))
                self._pkg_banner_lbl.SetLabel(
                    escape_wx_label(f"VERIFIED LAND PATTERN — {pkg.name} (ready for KiCad footprint import)")
                )
            elif pkg.status == "verified" and not pkg.open_checks:
                self._pkg_banner.SetBackgroundColour(colour("green_bg"))
                self._pkg_banner_lbl.SetForegroundColour(colour("green_fg"))
                self._pkg_banner_lbl.SetLabel(
                    escape_wx_label(f"VERIFIED LAND PATTERN — {pkg.name} (ready for KiCad footprint import)")
                )
            else:
                self._pkg_banner.SetBackgroundColour(colour("bronze_bg"))
                self._pkg_banner_lbl.SetForegroundColour(colour("bronze_fg"))
                self._pkg_banner_lbl.SetLabel(
                    escape_wx_label(
                        f"NEEDS REVIEW (DRAFT GUARD) — {pkg.name}: footprint imports stamped as DRAFT"
                    )
                )
            self._pkg_banner.Refresh()

            summary_bits = [pkg.name]
            if pkg.drawing_id and pkg.drawing_id.lower() not in pkg.name.lower():
                summary_bits.append(f"Drawing {pkg.drawing_id}")
            if pkg.pad_count:
                pad_lbl = f"{pkg.pad_count} pads"
                if fp_scene.thermal_pad_count:
                    pad_lbl += " (incl. EP)"
                summary_bits.append(pad_lbl)
            elif pkg.terminal_count:
                summary_bits.append(f"{pkg.terminal_count} terminals")
            if pkg.body_summary != "-":
                summary_bits.append(f"Body {pkg.body_summary}")
            if pkg.page:
                summary_bits.append(f"Datasheet p. {pkg.page}")
            self._pkg_summary_lbl.SetLabel(escape_wx_label("  ·  ".join(summary_bits)))
            self._pkg_jump_btn.Enable(bool(pkg.page))

            for k, v in pkg.dimensions:
                row = self._pkg_dims_list.InsertItem(self._pkg_dims_list.GetItemCount(), k)
                self._pkg_dims_list.SetItem(row, 1, v)
                style_list_row(self._pkg_dims_list, row, tone="neutral")
            for chk in pkg.open_checks:
                row = self._pkg_dims_list.InsertItem(self._pkg_dims_list.GetItemCount(), "Open Check (Draft Guard)")
                self._pkg_dims_list.SetItem(row, 1, chk)
                style_list_row(self._pkg_dims_list, row, tone="bronze")
            if pkg.note:
                row = self._pkg_dims_list.InsertItem(self._pkg_dims_list.GetItemCount(), "Verification Note")
                self._pkg_dims_list.SetItem(row, 1, pkg.note)
                style_list_row(self._pkg_dims_list, row, tone="muted")

        def _render_orderables_table(self) -> None:
            self._ords_list.DeleteAllItems()
            for o in self._snapshot.orderables:
                row = self._ords_list.InsertItem(self._ords_list.GetItemCount(), o.code)
                self._ords_list.SetItem(row, 1, o.package_code)
                self._ords_list.SetItem(row, 2, o.packaging)
                self._ords_list.SetItem(row, 3, o.status)
                style_list_row(self._ords_list, row, tone=semantic_tone_for_status(o.status))

        # -- Click-to-Jump & Page Rendering -----------------------------------

        def _on_select_spec(self, event: Any) -> None:
            idx = event.GetIndex()
            if idx < 0 or idx >= len(self._visible_specs):
                return
            sp = self._visible_specs[idx]
            cite = sp.citation or f"{sp.section_label} · {sp.parameter}"
            if sp.note:
                cite = f"{cite} — {sp.note}"
            self._spec_cite_lbl.SetLabel(escape_wx_label(cite))
            self._spec_cite_lbl.GetParent().Layout()
            if sp.page:
                lbl = f"p. {sp.page} · {sp.symbol or sp.parameter}"
                self._jump_to_citation(sp.page, sp.bbox_norm, lbl, cite)

        def _on_select_pin(self, event: Any) -> None:
            idx = event.GetIndex()
            if idx < 0 or idx >= len(self._visible_pins):
                return
            pin = self._visible_pins[idx]
            self._pinout_sym_preview.set_selected_pin(pin.number)
            cite = pin.citation or f"Pin {pin.number} ({pin.name}) — {pin.electrical_type}"
            self._pin_cite_lbl.SetLabel(escape_wx_label(cite))
            if pin.page:
                self._jump_to_citation(pin.page, pin.bbox_norm, f"Pin {pin.number} · {pin.name}", cite)

        def _on_select_ver_item(self, event: Any) -> None:
            idx = event.GetIndex()
            if idx < 0 or idx >= len(self._visible_ver_items):
                return
            item = self._visible_ver_items[idx]
            self._selected_ver_item = item
            self._sync_ver_action_buttons()
            self._ver_detail_txt.SetValue(format_verification_detail(item))
            self._ver_detail_txt.ShowPosition(0)
            if item.page:
                tag = item.display_status
                cite_parts = [f"p. {item.page}"]
                if item.table_title:
                    cite_parts.append(item.table_title)
                elif item.table_id:
                    cite_parts.append(item.table_id)
                cite_parts.append(item.label)
                self._jump_to_citation(
                    item.page,
                    item.bbox_norm,
                    f"p. {item.page} · {tag}",
                    " · ".join(cite_parts),
                )

        def _on_tab_changed(self, event: Any) -> None:
            sel = event.GetSelection()
            # Tab 3 is "Package & Footprint": auto-sync left viewer to the mechanical drawing page
            if sel == 3 and self._snapshot.packages:
                pkg = self._snapshot.packages[0]
                if pkg.page and self._current_page != pkg.page:
                    self._jump_to_citation(
                        pkg.page,
                        pkg.bbox_norm,
                        f"p. {pkg.page} · {pkg.name}",
                        f"Package & land pattern drawing {pkg.name} ({pkg.drawing_id or 'outline'}) · p. {pkg.page}",
                    )
            event.Skip()

        def _on_jump_package_page(self, _event: Any) -> None:
            if not self._snapshot.packages:
                return
            pkg = self._snapshot.packages[0]
            if pkg.page:
                self._jump_to_citation(
                    pkg.page,
                    pkg.bbox_norm,
                    f"p. {pkg.page} · {pkg.name}",
                    f"Package drawing {pkg.name} ({pkg.drawing_id or 'outline'}) · p. {pkg.page}",
                )

        def _jump_to_citation(
            self,
            page_num: int,
            bbox_norm: Optional[BBoxNorm],
            pill_label: str,
            cite_banner: str,
        ) -> None:
            self._viewer_cite_lbl.SetLabel(escape_wx_label(f"Highlighting: {cite_banner}"))
            self._pending_highlight = (page_num, bbox_norm, pill_label)
            if page_num == self._current_page and page_num in self._page_cache:
                self._canvas.set_highlight(bbox_norm, pill_label)
            else:
                self._show_page(page_num, highlight_bbox=bbox_norm, highlight_label=pill_label)

        def _step_page(self, delta: int) -> None:
            if not self._page_numbers:
                return
            try:
                cur_idx = self._page_numbers.index(self._current_page)
            except ValueError:
                cur_idx = 0
            nxt_idx = max(0, min(len(self._page_numbers) - 1, cur_idx + delta))
            self._pending_highlight = None
            self._show_page(self._page_numbers[nxt_idx])

        def _on_zoom(self, mult: float) -> None:
            sc = self._canvas.adjust_zoom(mult)
            self._zoom_lbl.SetLabel(f"{int(round(sc * 100))}%")

        def _on_zoom_fit(self) -> None:
            self._canvas.set_zoom_fit()
            self._zoom_lbl.SetLabel("Fit")

        def _show_page(
            self,
            page_num: int,
            *,
            highlight_bbox: Optional[BBoxNorm] = None,
            highlight_label: str = "",
        ) -> None:
            self._current_page = max(1, int(page_num))
            total = self._snapshot.pages_count or (self._page_numbers[-1] if self._page_numbers else 1)
            self._page_lbl.SetLabel(f"Page {self._current_page} / {total}")

            if self._current_page in self._page_cache:
                img = self._page_cache[self._current_page]
                self._page_cache.move_to_end(self._current_page)
                self._canvas.set_page_image(img, highlight_bbox=highlight_bbox, highlight_label=highlight_label)
                return

            pg = self._snapshot.get_page(self._current_page)
            asset_url = pg.image_asset_url if pg else ""
            if not asset_url:
                if self._snapshot.cached:
                    self._canvas.set_placeholder(
                        f"{self._snapshot.mpn} — Page {self._current_page} (Cached Hit · $0.00)",
                        "This job resolved instantaneously from Coppr Cloud / Parse Cache with $0.00 cost.\n"
                        "All verified specs, pins, and checks remain browsable on the right, or click\n"
                        "'Open in Playground' to view the full datasheet archive.",
                    )
                else:
                    self._canvas.set_placeholder(
                        f"{self._snapshot.mpn} — Page {self._current_page}",
                        "No rendered page PNG is available for this page yet.\n"
                        "If the parse job is still ingesting pages, click Refresh in a few seconds.",
                    )
                return

            if self._current_page in self._loading_pages:
                return
            self._loading_pages.add(self._current_page)
            self._canvas.set_loading(self._current_page)
            target_page = self._current_page

            def task() -> bytes:
                return self._api_factory().get_job_asset_bytes(self._job_id, asset_url)

            def on_ok(raw: bytes) -> None:
                self._loading_pages.discard(target_page)
                try:
                    img = wx.Image(io.BytesIO(raw), wx.BITMAP_TYPE_ANY)
                except Exception as exc:  # noqa: BLE001
                    self._canvas.set_placeholder(f"Could not decode Page {target_page}", str(exc))
                    return
                if not img.IsOk():
                    self._canvas.set_placeholder(
                        f"Unsupported image format on Page {target_page}",
                        "Received image bytes could not be decoded by wxPython.",
                    )
                    return
                self._page_cache[target_page] = img
                self._page_cache.move_to_end(target_page)
                while len(self._page_cache) > self._IMAGE_CACHE_MAX:
                    self._page_cache.popitem(last=False)

                if target_page == self._current_page:
                    hb, hl = highlight_bbox, highlight_label
                    if self._pending_highlight and self._pending_highlight[0] == target_page:
                        hb, hl = self._pending_highlight[1], self._pending_highlight[2]
                    self._canvas.set_page_image(img, highlight_bbox=hb, highlight_label=hl)

            def on_err(exc: Exception) -> None:
                self._loading_pages.discard(target_page)
                if target_page == self._current_page:
                    msg = exc.friendly_message if isinstance(exc, CopprApiError) else str(exc)
                    self._canvas.set_placeholder(f"Page {target_page} unavailable", msg)

            self._run_async(f"page-{target_page}", task, on_ok, on_err)

        # -- Actions: Org Overrides, AI Agent Handoff, Re-verify, Playground --

        def _sync_ver_action_buttons(self) -> None:
            item = self._selected_ver_item
            has_item = item is not None
            has_override = bool(item is not None and item.org_override is not None and item.org_override.override_id)
            self._resolve_override_btn.Enable(has_item)
            self._revert_override_btn.Enable(has_override)
            self._copy_agent_btn.Enable(has_item)

        def _on_resolve_override(self, _event: Any) -> None:
            item = self._selected_ver_item
            if item is None:
                return
            dlg = OrgOverrideModalDialog(self, snapshot=self._snapshot, item=item)
            try:
                if dlg.ShowModal() != wx.ID_OK:
                    return
                payload = dlg.get_payload()
            finally:
                dlg.Destroy()

            self._resolve_override_btn.Disable()
            self._set_footer(f"Saving private org override for {self._snapshot.mpn} ({payload['target_key']})...")

            def task() -> Dict[str, Any]:
                return self._api_factory().upsert_org_override(
                    mpn=self._snapshot.mpn,
                    target_kind=payload["target_kind"],
                    target_key=payload["target_key"],
                    override_value=payload["override_value"],
                    cited_page=payload["cited_page"],
                    datasheet_quote=payload["datasheet_quote"],
                    reason=payload["reason"],
                    resolved_by_type="user",
                    resolved_by_label=payload["resolved_by_label"],
                    manufacturer=self._snapshot.manufacturer or None,
                    base_part_revision_id=self._snapshot.cloud_revision_id,
                )

            def on_ok(_saved: Dict[str, Any]) -> None:
                self._set_footer("Saved private org override (global Coppr Cloud unchanged). Refreshing Inspector...")
                self._load_snapshot_async()

            def on_err(exc: Exception) -> None:
                self._sync_ver_action_buttons()
                msg = exc.friendly_message if isinstance(exc, CopprApiError) else str(exc)
                self._set_footer(msg)
                wx.MessageBox(msg, "Save Org Override Failed", wx.OK | wx.ICON_ERROR, parent=self)

            self._run_async("save-override", task, on_ok, on_err)

        def _on_revert_override(self, _event: Any) -> None:
            item = self._selected_ver_item
            if item is None or item.org_override is None or not item.org_override.override_id:
                return
            ov = item.org_override
            confirm = wx.MessageBox(
                f"Revert private org override for '{item.label}' ({ov.target_kind}: {ov.target_key})?\n\n"
                "This restores Coppr Cloud's base status for your organization.",
                "Revert Org Override",
                wx.YES_NO | wx.NO_DEFAULT | wx.ICON_QUESTION,
                parent=self,
            )
            if confirm != wx.YES:
                return

            self._revert_override_btn.Disable()
            self._set_footer(f"Reverting private org override for {item.label}...")

            def task() -> Dict[str, Any]:
                return self._api_factory().delete_org_override(
                    mpn=ov.mpn or self._snapshot.mpn,
                    override_id=ov.override_id,
                )

            def on_ok(_deleted: Dict[str, Any]) -> None:
                self._set_footer("Reverted org override — Coppr Cloud base status restored. Refreshing...")
                self._load_snapshot_async()

            def on_err(exc: Exception) -> None:
                self._sync_ver_action_buttons()
                msg = exc.friendly_message if isinstance(exc, CopprApiError) else str(exc)
                self._set_footer(msg)
                wx.MessageBox(msg, "Revert Org Override Failed", wx.OK | wx.ICON_ERROR, parent=self)

            self._run_async("delete-override", task, on_ok, on_err)

        def _on_copy_for_agent(self, _event: Any) -> None:
            item = self._selected_ver_item
            if item is None:
                return
            prompt_text = build_agent_handoff_prompt(self._snapshot, item)
            copied = False
            if wx.TheClipboard.Open():
                try:
                    wx.TheClipboard.SetData(wx.TextDataObject(prompt_text))
                    wx.TheClipboard.Flush()
                    copied = True
                finally:
                    wx.TheClipboard.Close()
            if copied:
                self._set_footer(
                    f"Copied AI Agent handoff prompt for '{item.label}' — paste into Claude Code, Cursor, or Codex."
                )
            else:
                wx.MessageBox(
                    "Could not open system clipboard.",
                    "Copy Failed",
                    wx.OK | wx.ICON_WARNING,
                    parent=self,
                )

        def _on_reverify(self, _event: Any) -> None:
            if not self._job_id:
                return
            self._reverify_btn.Disable()
            self._set_footer("Starting selective re-verification of open items...")

            def on_ok(resp: Dict[str, Any]) -> None:
                self._reverify_btn.Enable()
                step = resp.get("step") or "reverify"
                self._status_pill.set_text("RE-VERIFYING", bg_name="dark_amber_bg", fg_name="dark_amber_fg")
                self._set_footer(
                    f"Re-verification queued (step={step}). Click Refresh in a moment to view updated checks."
                )

            def on_err(exc: Exception) -> None:
                self._reverify_btn.Enable()
                msg = exc.friendly_message if isinstance(exc, CopprApiError) else str(exc)
                self._set_footer(msg)
                wx.MessageBox(msg, "Re-verify Failed", wx.OK | wx.ICON_ERROR, parent=self)

            self._run_async("reverify", lambda: self._api_factory().reverify_job(self._job_id), on_ok, on_err)

        def _on_open_playground(self, _event: Any) -> None:
            if not self._job_id:
                return
            webbrowser.open(playground_run_url(self._job_id, console_url=self._console_url))

        def _on_import_clicked(self, _event: Any) -> None:
            if self._on_import_requested is not None:
                self._on_import_requested()

        def _set_footer(self, text: str) -> None:
            self._footer_status.SetLabel(escape_wx_label(text))


    class OrgOverrideModalDialog(wx.Dialog):
        """Clean modal to record a page-cited private org override without mutating Coppr Cloud."""

        def __init__(
            self,
            parent: Optional[wx.Window],
            *,
            snapshot: InspectorSnapshot,
            item: InspectorVerificationItem,
        ) -> None:
            super().__init__(
                parent,
                title=f"Resolve (Org Override) — {snapshot.mpn}",
                style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER,
                size=(580, 480),
            )
            self.SetMinSize((480, 420))
            self._target_kind, self._target_key = canonical_override_target(item)
            self._payload: Dict[str, Any] = {}

            existing = item.org_override
            init_page = existing.cited_page if existing else (item.page or 1)
            if existing is not None:
                init_value = (
                    json.dumps(existing.override_value, ensure_ascii=False)
                    if isinstance(existing.override_value, (dict, list))
                    else str(existing.override_value)
                )
                init_quote = existing.datasheet_quote
                init_reason = existing.reason
                init_actor = existing.resolved_by_label or "kicad-inspector"
            else:
                init_value = item.value_summary or ""
                init_quote = item.printed_line or ""
                init_reason = ""
                init_actor = "kicad-inspector"

            panel = wx.Panel(self)
            panel.SetBackgroundColour(colour("canvas_bg"))
            root = wx.BoxSizer(wx.VERTICAL)

            banner = wx.Panel(panel)
            banner.SetBackgroundColour(colour("indigo_bg"))
            b_sizer = wx.BoxSizer(wx.VERTICAL)
            b_title = wx.StaticText(
                banner,
                label=escape_wx_label(f"Private Org Override: {item.label} ({self._target_kind}: {self._target_key})"),
            )
            b_title.SetFont(make_font(b_title.GetFont(), bold=True))
            b_title.SetForegroundColour(colour("indigo_fg"))
            b_sub = wx.StaticText(
                banner,
                label="Synced across your organization (KiCad, teammates, MCP). Global Coppr Cloud stays untouched.",
            )
            b_sub.SetFont(make_font(b_sub.GetFont(), delta=-1))
            b_sub.SetForegroundColour(colour("muted"))
            b_sizer.Add(b_title, 0, wx.LEFT | wx.RIGHT | wx.TOP, 10)
            b_sizer.Add(b_sub, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.TOP, 6)
            banner.SetSizer(b_sizer)
            root.Add(banner, 0, wx.EXPAND)
            root.Add(make_accent_line(panel, height=2, colour_name="indigo_fg"), 0, wx.EXPAND)

            form = wx.FlexGridSizer(cols=2, vgap=8, hgap=10)
            form.AddGrowableCol(1, 1)
            form.AddGrowableRow(2, 1)
            form.AddGrowableRow(3, 1)

            page_lbl = wx.StaticText(panel, label="Cited Datasheet Page (>= 1):")
            page_lbl.SetForegroundColour(colour("ink"))
            self._page_spin = wx.SpinCtrl(panel, min=1, max=9999, initial=max(1, int(init_page)))
            form.Add(page_lbl, 0, wx.ALIGN_CENTER_VERTICAL)
            form.Add(self._page_spin, 0)

            val_lbl = wx.StaticText(panel, label="Verified Value (text or JSON):")
            val_lbl.SetForegroundColour(colour("ink"))
            self._value_txt = wx.TextCtrl(panel, value=init_value)
            form.Add(val_lbl, 0, wx.ALIGN_CENTER_VERTICAL)
            form.Add(self._value_txt, 1, wx.EXPAND)

            quote_lbl = wx.StaticText(panel, label="Verbatim Datasheet Quote:")
            quote_lbl.SetForegroundColour(colour("ink"))
            self._quote_txt = wx.TextCtrl(panel, value=init_quote, style=wx.TE_MULTILINE, size=(-1, 76))
            form.Add(quote_lbl, 0, wx.TOP, 4)
            form.Add(self._quote_txt, 1, wx.EXPAND)

            reason_lbl = wx.StaticText(panel, label="Engineering Reason:")
            reason_lbl.SetForegroundColour(colour("ink"))
            self._reason_txt = wx.TextCtrl(panel, value=init_reason, style=wx.TE_MULTILINE, size=(-1, 68))
            form.Add(reason_lbl, 0, wx.TOP, 4)
            form.Add(self._reason_txt, 1, wx.EXPAND)

            actor_lbl = wx.StaticText(panel, label="Resolved By Label:")
            actor_lbl.SetForegroundColour(colour("ink"))
            self._actor_txt = wx.TextCtrl(panel, value=init_actor)
            form.Add(actor_lbl, 0, wx.ALIGN_CENTER_VERTICAL)
            form.Add(self._actor_txt, 1, wx.EXPAND)

            root.Add(form, 1, wx.EXPAND | wx.ALL, 12)

            btns = wx.BoxSizer(wx.HORIZONTAL)
            cancel_btn = wx.Button(panel, wx.ID_CANCEL, label="Cancel")
            save_btn = style_primary_button(wx.Button(panel, wx.ID_OK, label="Save Org Override"))
            save_btn.Bind(wx.EVT_BUTTON, self._on_save)
            btns.AddStretchSpacer(1)
            btns.Add(cancel_btn, 0, wx.RIGHT, 8)
            btns.Add(save_btn, 0)
            root.Add(btns, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)

            panel.SetSizer(root)
            self.CentreOnParent()

        def _on_save(self, _event: Any) -> None:
            page = int(self._page_spin.GetValue())
            raw_val = self._value_txt.GetValue().strip()
            quote = self._quote_txt.GetValue().strip()
            reason = self._reason_txt.GetValue().strip()
            actor = self._actor_txt.GetValue().strip()

            if page < 1:
                wx.MessageBox("Cited datasheet page must be >= 1.", "Validation Error", wx.OK | wx.ICON_WARNING, parent=self)
                return
            if not raw_val:
                wx.MessageBox("Enter the verified value from the datasheet.", "Validation Error", wx.OK | wx.ICON_WARNING, parent=self)
                return
            if not quote:
                wx.MessageBox("Enter the verbatim quote from the cited datasheet page.", "Validation Error", wx.OK | wx.ICON_WARNING, parent=self)
                return
            if not reason:
                wx.MessageBox("Enter a brief engineering reason for this override.", "Validation Error", wx.OK | wx.ICON_WARNING, parent=self)
                return

            try:
                parsed_value: Any = json.loads(raw_val)
            except ValueError:
                parsed_value = {"value": raw_val}

            self._payload = {
                "target_kind": self._target_kind,
                "target_key": self._target_key,
                "override_value": parsed_value,
                "cited_page": page,
                "datasheet_quote": quote,
                "reason": reason,
                "resolved_by_label": actor,
            }
            self.EndModal(wx.ID_OK)

        def get_payload(self) -> Dict[str, Any]:
            return dict(self._payload)
else:  # pragma: no cover - exercised outside KiCad
    DatasheetPageCanvas = None  # type: ignore[assignment]
    SymbolPreviewCanvas = None  # type: ignore[assignment]
    FootprintPreviewCanvas = None  # type: ignore[assignment]
    CadSplitPreviewPanel = None  # type: ignore[assignment]
    DatasheetInspectorDialog = None  # type: ignore[assignment]
    OrgOverrideModalDialog = None  # type: ignore[assignment]
