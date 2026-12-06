"""Pure-Python, headless 2D CAD preview projection engine for Coppr for KiCad.

Zero wxPython or third-party dependencies — 100% unit-testable headlessly.

Computes deterministic, aspect-preserving 2D drawing primitives in millimetres
and viewport pixel projections for:
  1. Generated KiCad Schematic Symbols (reusing ``kicad_sym`` pin grouping &
     2.54 mm grid rules so the preview matches the exported ``.kicad_sym`` 1:1).
  2. Generated KiCad PCB Footprints from parsed ``package_geometry`` pads
     (body silkscreen/fab outline, copper pads, thermal pad paste apertures,
     drills, courtyard clearance envelope, pin-1 dot, calibrated mm scale bar,
     and explicit NEEDS REVIEW draft guard). Never fabricates pads when no
     geometric land-pattern coordinates exist.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .kicad_sym import (
    GRID_MM,
    SymbolPin,
    _classify_pins,
    _is_ground_pin,
    _is_nc_pin,
    _is_positive_power_pin,
    _snap_up,
    infer_reference_prefix,
    normalize_pin_type,
)

NICE_SCALE_MM: Tuple[float, ...] = (
    0.05, 0.1, 0.2, 0.25, 0.5, 1.0, 2.0, 2.5, 5.0, 10.0, 20.0, 25.0, 50.0, 100.0,
)

_THERMAL_PAD_NAMES = frozenset({
    "EP", "EPAD", "EXPOSED", "THERMAL", "TH", "TP", "TAB", "SLUG", "DAP", "PAD",
})

_MM_PER_UNIT: Dict[str, float] = {
    "mm": 1.0,
    "um": 0.001,
    "mil": 0.0254,
    "in": 25.4,
}


def _round3(val: float) -> float:
    return round(float(val), 3)


def _clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, val))


def _float_or_none(val: Any) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    try:
        out = float(val)
        return out if math.isfinite(out) else None
    except (TypeError, ValueError):
        return None


def _pos_float(val: Any) -> Optional[float]:
    out = _float_or_none(val)
    return out if (out is not None and out > 0.0) else None


def normalize_pad_shape(raw: Any) -> str:
    s = str(raw or "").strip().lower().replace("-", "_").replace(" ", "_")
    if s in ("roundrect", "round_rect", "rounded", "rounded_rect", "rounded_rectangle"):
        return "roundrect"
    if s in ("circle", "round"):
        return "circle"
    if s in ("oval", "obround", "stadium"):
        return "oval"
    return "rect"


def nice_scale_length_mm(max_length_mm: float) -> float:
    """Return the largest human-friendly scale bar length <= max_length_mm."""
    best = NICE_SCALE_MM[0]
    for candidate in NICE_SCALE_MM:
        if candidate <= max_length_mm:
            best = candidate
    return best


def format_mm_compact(val: float) -> str:
    """Format a millimetre measurement cleanly without trailing zeros."""
    rounded = round(float(val), 3)
    if abs(rounded - round(rounded)) < 1e-6:
        return str(int(round(rounded)))
    return f"{rounded:g}"


# -- Common Geometry Primitives -----------------------------------------------

@dataclass(frozen=True)
class BoundsMM:
    min_x: float
    min_y: float
    max_x: float
    max_y: float

    @property
    def width(self) -> float:
        return max(0.0, self.max_x - self.min_x)

    @property
    def height(self) -> float:
        return max(0.0, self.max_y - self.min_y)


@dataclass(frozen=True)
class RectMM:
    x: float
    y: float
    w: float
    h: float

    @property
    def right(self) -> float:
        return self.x + self.w

    @property
    def bottom(self) -> float:
        return self.y + self.h

    @property
    def cx(self) -> float:
        return self.x + self.w / 2.0

    @property
    def cy(self) -> float:
        return self.y + self.h / 2.0


@dataclass(frozen=True)
class ViewportTransform:
    """Aspect-preserving mm -> pixel transform (y points downward in both)."""

    scale: float
    origin_x: float
    origin_y: float
    bounds: BoundsMM
    view_x: int
    view_y: int
    view_w: int
    view_h: int

    def point(self, x_mm: float, y_mm: float) -> Tuple[float, float]:
        return (
            self.origin_x + (x_mm - self.bounds.min_x) * self.scale,
            self.origin_y + (y_mm - self.bounds.min_y) * self.scale,
        )

    def rect(self, r: RectMM) -> Tuple[float, float, float, float]:
        px, py = self.point(r.x, r.y)
        return (px, py, r.w * self.scale, r.h * self.scale)

    def length(self, mm: float) -> float:
        return mm * self.scale


def fit_bounds_to_viewport(
    bounds: BoundsMM,
    view_x: int,
    view_y: int,
    view_w: int,
    view_h: int,
    *,
    padding_px: int = 16,
) -> ViewportTransform:
    """Compute a centered, 1:1 aspect-ratio mm -> px transform inside a box."""
    avail_w = max(24.0, float(view_w) - 2.0 * padding_px)
    avail_h = max(24.0, float(view_h) - 2.0 * padding_px)
    bw = max(1e-3, bounds.width)
    bh = max(1e-3, bounds.height)
    scale = min(avail_w / bw, avail_h / bh)
    drawn_w = bw * scale
    drawn_h = bh * scale
    origin_x = float(view_x) + (float(view_w) - drawn_w) / 2.0
    origin_y = float(view_y) + (float(view_h) - drawn_h) / 2.0
    return ViewportTransform(
        scale=scale,
        origin_x=origin_x,
        origin_y=origin_y,
        bounds=bounds,
        view_x=view_x,
        view_y=view_y,
        view_w=view_w,
        view_h=view_h,
    )


# -- Generated KiCad Symbol Preview Primitives --------------------------------

@dataclass(frozen=True)
class SymbolPreviewPin:
    number: str
    name: str
    electrical_type: str
    side: str  # "left" | "right" | "top" | "bottom"
    tip_x_mm: float
    tip_y_mm: float
    body_x_mm: float
    body_y_mm: float
    name_x_mm: float
    name_y_mm: float
    num_x_mm: float
    num_y_mm: float
    role_tone: str  # "power" | "ground" | "nc" | "signal"
    has_override: bool = False


@dataclass(frozen=True)
class SymbolPreviewScene:
    mpn: str
    ref_prefix: str
    pin_count: int
    grid_mm: float
    body: Optional[RectMM]
    pins: Tuple[SymbolPreviewPin, ...]
    ref_pos_mm: Tuple[float, float]
    val_pos_mm: Tuple[float, float]
    pin_len_mm: float
    bounds: BoundsMM
    has_pins: bool
    empty_reason: str = ""
    group_counts: Tuple[Tuple[str, int], ...] = ()


def _coerce_symbol_pins(pins: Sequence[Any]) -> Tuple[List[SymbolPin], set]:
    """Accept InspectorPin dataclasses, SymbolPin objects, or raw dicts."""
    out: List[SymbolPin] = []
    override_nums: set = set()
    seen: set = set()

    for idx, p in enumerate(pins, start=1):
        if isinstance(p, SymbolPin):
            num = p.number
            if not num or num in seen:
                continue
            seen.add(num)
            out.append(p)
            continue

        if isinstance(p, dict):
            num = str(p.get("pin_number") or p.get("number") or idx).strip()
            name = str(p.get("pin_name") or p.get("name") or num).strip() or "~"
            etype = normalize_pin_type(p.get("electrical_type") or p.get("electrical"))
            roles_raw = p.get("signal_roles") or p.get("signal_role") or p.get("role") or ()
            has_ov = bool(p.get("org_override"))
        else:
            num = str(getattr(p, "number", "") or getattr(p, "pin_number", "") or idx).strip()
            name = str(getattr(p, "name", "") or getattr(p, "pin_name", "") or num).strip() or "~"
            etype = normalize_pin_type(getattr(p, "electrical_type", None))
            roles_raw = getattr(p, "signal_roles", None) or getattr(p, "signal_role", "") or ()
            has_ov = getattr(p, "org_override", None) is not None

        if not num or num in seen:
            continue
        seen.add(num)

        if isinstance(roles_raw, str):
            roles = tuple(r.strip() for r in roles_raw.split(",") if r.strip())
        elif isinstance(roles_raw, (list, tuple)):
            roles = tuple(str(r).strip() for r in roles_raw if str(r).strip())
        else:
            roles = ()

        if has_ov:
            override_nums.add(num)
        out.append(SymbolPin(number=num, name=name, electrical_type=etype, signal_roles=roles))

    return out, override_nums


def build_symbol_preview_scene(
    *,
    mpn: str,
    pins: Sequence[Any],
    category: str = "",
    manufacturer: str = "",
    description: str = "",
) -> SymbolPreviewScene:
    """Compute a 2.54 mm grid KiCad symbol preview matching ``kicad_sym.py``.

    Screen-friendly coordinates: origin at symbol body centre, +x right, +y down.
    """
    clean_mpn = str(mpn or "COPPR_PART").strip() or "COPPR_PART"
    ref_prefix = infer_reference_prefix({
        "mpn": clean_mpn,
        "manufacturer": manufacturer,
        "category": category,
        "description": description,
    })
    sym_pins, override_nums = _coerce_symbol_pins(pins)

    if not sym_pins:
        empty_body = RectMM(-5.08, -3.81, 10.16, 7.62)
        return SymbolPreviewScene(
            mpn=clean_mpn,
            ref_prefix=ref_prefix,
            pin_count=0,
            grid_mm=GRID_MM,
            body=empty_body,
            pins=(),
            ref_pos_mm=(0.0, -5.8),
            val_pos_mm=(0.0, 5.8),
            pin_len_mm=GRID_MM,
            bounds=BoundsMM(-9.0, -8.5, 9.0, 8.5),
            has_pins=False,
            empty_reason="No verified pinout extracted yet.",
            group_counts=(("left", 0), ("right", 0), ("top", 0), ("bottom", 0)),
        )

    groups = _classify_pins(sym_pins, ref_prefix)
    left_pins = groups["left"]
    right_pins = groups["right"]
    top_pins = groups["top"]
    bottom_pins = groups["bottom"]

    # Match kicad_sym.py sizing & 2.54 mm grid snapping with generous label breathing room
    max_num_len = max((len(p.number) for p in sym_pins), default=1)
    pin_len = 5.08 if max_num_len >= 4 else 3.175

    max_left_w = max((len(p.name) * 1.25 for p in left_pins), default=0.0)
    max_right_w = max((len(p.name) * 1.25 for p in right_pins), default=0.0)
    max_top_h = max((len(p.name) * 1.15 for p in top_pins), default=0.0)
    max_bot_h = max((len(p.name) * 1.15 for p in bottom_pins), default=0.0)

    min_half_w_text = (max_left_w + max_right_w + 7.6) / 2.0
    # Give horizontal top/bottom pins breathing room so short names don't collide
    tb_pitch = GRID_MM * (2.0 if max(len(top_pins), len(bottom_pins)) <= 4 else 1.0)
    min_half_w_tb = (max(len(top_pins), len(bottom_pins)) * tb_pitch) / 2.0 + GRID_MM
    half_w = max(7.62, _snap_up(max(min_half_w_text, min_half_w_tb)))

    top_pad = _snap_up(max(3.2, min(max_top_h, 5.08) + 1.8)) if top_pins else GRID_MM
    bot_pad = _snap_up(max(3.2, min(max_bot_h, 5.08) + 1.8)) if bottom_pins else GRID_MM
    side_count = max(len(left_pins), len(right_pins))
    side_span = max(0, side_count - 1) * GRID_MM
    total_h = side_span + top_pad + bot_pad
    half_h = max(6.35, _snap_up(total_h / 2.0))

    # In KiCad +y is UP; convert to screen +y DOWN (negate y)
    lr_top_limit_up = half_h - top_pad
    lr_bot_limit_up = -half_h + bot_pad
    lr_center_y_up = round(((lr_top_limit_up + lr_bot_limit_up) / 2.0) / GRID_MM) * GRID_MM

    def side_y_screen(count: int) -> List[float]:
        if count == 0:
            return []
        top_y_up = lr_center_y_up + ((count - 1) * GRID_MM) / 2.0
        top_y_up = round(top_y_up / GRID_MM) * GRID_MM
        return [_round3(-(top_y_up - i * GRID_MM)) for i in range(count)]

    def tb_x_screen(count: int) -> List[float]:
        if count == 0:
            return []
        left_x = -((count - 1) * tb_pitch) / 2.0
        left_x = round(left_x / GRID_MM) * GRID_MM
        return [_round3(left_x + i * tb_pitch) for i in range(count)]

    def pin_tone(p: SymbolPin) -> str:
        if _is_nc_pin(p):
            return "nc"
        if _is_ground_pin(p):
            return "ground"
        if _is_positive_power_pin(p):
            return "power"
        return "signal"

    preview_pins: List[SymbolPreviewPin] = []
    name_inset = 1.1
    num_offset = 0.22

    for p, x in zip(top_pins, tb_x_screen(len(top_pins))):
        preview_pins.append(
            SymbolPreviewPin(
                number=p.number,
                name=p.name,
                electrical_type=p.electrical_type,
                side="top",
                tip_x_mm=x,
                tip_y_mm=_round3(-(half_h + pin_len)),
                body_x_mm=x,
                body_y_mm=_round3(-half_h),
                name_x_mm=x,
                name_y_mm=_round3(-half_h + name_inset + 0.75),
                num_x_mm=_round3(x + 0.55),
                num_y_mm=_round3(-(half_h + pin_len * 0.55)),
                role_tone=pin_tone(p),
                has_override=(p.number in override_nums),
            )
        )

    for p, x in zip(bottom_pins, tb_x_screen(len(bottom_pins))):
        preview_pins.append(
            SymbolPreviewPin(
                number=p.number,
                name=p.name,
                electrical_type=p.electrical_type,
                side="bottom",
                tip_x_mm=x,
                tip_y_mm=_round3(half_h + pin_len),
                body_x_mm=x,
                body_y_mm=_round3(half_h),
                name_x_mm=x,
                name_y_mm=_round3(half_h - name_inset - 0.75),
                num_x_mm=_round3(x + 0.55),
                num_y_mm=_round3(half_h + pin_len * 0.55),
                role_tone=pin_tone(p),
                has_override=(p.number in override_nums),
            )
        )

    for p, y in zip(left_pins, side_y_screen(len(left_pins))):
        preview_pins.append(
            SymbolPreviewPin(
                number=p.number,
                name=p.name,
                electrical_type=p.electrical_type,
                side="left",
                tip_x_mm=_round3(-(half_w + pin_len)),
                tip_y_mm=y,
                body_x_mm=_round3(-half_w),
                body_y_mm=y,
                name_x_mm=_round3(-half_w + name_inset),
                name_y_mm=y,
                num_x_mm=_round3(-(half_w + pin_len * 0.48)),
                num_y_mm=_round3(y - num_offset),
                role_tone=pin_tone(p),
                has_override=(p.number in override_nums),
            )
        )

    for p, y in zip(right_pins, side_y_screen(len(right_pins))):
        preview_pins.append(
            SymbolPreviewPin(
                number=p.number,
                name=p.name,
                electrical_type=p.electrical_type,
                side="right",
                tip_x_mm=_round3(half_w + pin_len),
                tip_y_mm=y,
                body_x_mm=_round3(half_w),
                body_y_mm=y,
                name_x_mm=_round3(half_w - name_inset),
                name_y_mm=y,
                num_x_mm=_round3(half_w + pin_len * 0.48),
                num_y_mm=_round3(y - num_offset),
                role_tone=pin_tone(p),
                has_override=(p.number in override_nums),
            )
        )

    body = RectMM(
        x=_round3(-half_w),
        y=_round3(-half_h),
        w=_round3(2.0 * half_w),
        h=_round3(2.0 * half_h),
    )

    ref_y = -(half_h + (pin_len + 2.2 if top_pins else 2.2))
    val_y = half_h + (pin_len + 2.2 if bottom_pins else 2.2)

    # Outer bounds include pin tips, RefDes header, and MPN footer with breathing room
    extra_x = pin_len + 2.4
    min_x = -half_w - extra_x
    max_x = half_w + extra_x
    # Ensure long MPN label never clips horizontally
    mpn_half = max(len(clean_mpn) * 0.62, 6.0)
    min_x = min(min_x, -mpn_half)
    max_x = max(max_x, mpn_half)
    min_y = ref_y - 2.2
    max_y = val_y + 2.4

    return SymbolPreviewScene(
        mpn=clean_mpn,
        ref_prefix=ref_prefix,
        pin_count=len(sym_pins),
        grid_mm=GRID_MM,
        body=body,
        pins=tuple(preview_pins),
        ref_pos_mm=(0.0, _round3(ref_y)),
        val_pos_mm=(0.0, _round3(val_y)),
        pin_len_mm=pin_len,
        bounds=BoundsMM(_round3(min_x), _round3(min_y), _round3(max_x), _round3(max_y)),
        has_pins=True,
        empty_reason="",
        group_counts=(
            ("left", len(left_pins)),
            ("right", len(right_pins)),
            ("top", len(top_pins)),
            ("bottom", len(bottom_pins)),
        ),
    )


# -- Generated KiCad PCB Footprint Preview Primitives -------------------------

@dataclass(frozen=True)
class FootprintPadInput:
    """Normalized land-pattern pad geometry in millimetres (+y down, KiCad convention)."""

    number: str
    x_mm: float
    y_mm: float
    size_x_mm: float
    size_y_mm: float
    shape: str = "rect"  # "rect" | "roundrect" | "circle" | "oval"
    drill_mm: Optional[float] = None
    thermal_pad: bool = False
    status: str = ""


@dataclass(frozen=True)
class FootprintPreviewPad:
    number: str
    x_mm: float
    y_mm: float
    size_x_mm: float
    size_y_mm: float
    shape: str
    corner_radius_mm: float
    drill_mm: Optional[float]
    thermal_pad: bool
    is_pin1: bool
    label_x_mm: float
    label_y_mm: float
    label_inside: bool
    paste_windows: Tuple[RectMM, ...] = ()

    @property
    def rect(self) -> RectMM:
        return RectMM(
            x=_round3(self.x_mm - self.size_x_mm / 2.0),
            y=_round3(self.y_mm - self.size_y_mm / 2.0),
            w=_round3(self.size_x_mm),
            h=_round3(self.size_y_mm),
        )


@dataclass(frozen=True)
class Pin1MarkerMM:
    x_mm: float
    y_mm: float
    radius_mm: float
    pad_number: str


@dataclass(frozen=True)
class ScaleBarMM:
    x1_mm: float
    x2_mm: float
    y_mm: float
    tick_mm: float
    length_mm: float
    label: str
    text_x_mm: float
    text_y_mm: float


@dataclass(frozen=True)
class FootprintPreviewScene:
    package_name: str
    drawing_id: str
    status: str
    needs_review: bool
    has_geometry: bool
    pads: Tuple[FootprintPreviewPad, ...]
    body: Optional[RectMM]
    courtyard: Optional[RectMM]
    pin1: Optional[Pin1MarkerMM]
    scale_bar: Optional[ScaleBarMM]
    pad_font_mm: float
    scale_font_mm: float
    span_x_mm: float
    span_y_mm: float
    bounds: BoundsMM
    empty_reason: str = ""
    thermal_pad_count: int = 0


def parse_raw_pads(raw_pads: Any, *, unit: str = "mm") -> Tuple[FootprintPadInput, ...]:
    """Parse Coppr Parser API pad arrays (both `x_mm`/`size_x_mm`/`width_mm` & legacy `x`/`width`).

    Never fabricates coordinates: pads missing valid numeric centre & size are skipped.
    """
    if not isinstance(raw_pads, (list, tuple)):
        return ()
    unit_scale = _MM_PER_UNIT.get(str(unit or "mm").strip().lower(), 1.0)

    parsed: List[FootprintPadInput] = []
    for item in raw_pads:
        if isinstance(item, FootprintPadInput):
            parsed.append(item)
            continue
        if not isinstance(item, dict):
            continue

        num = str(
            item.get("number")
            or item.get("pad_number")
            or item.get("pin")
            or item.get("name")
            or ""
        ).strip()
        if not num:
            continue

        # Support both *_mm explicit fields (always mm) and unit-scaled legacy fields
        x_mm = _float_or_none(item.get("x_mm"))
        y_mm = _float_or_none(item.get("y_mm"))
        if x_mm is None:
            raw_x = _float_or_none(item.get("x"))
            x_mm = raw_x * unit_scale if raw_x is not None else None
        if y_mm is None:
            raw_y = _float_or_none(item.get("y"))
            y_mm = raw_y * unit_scale if raw_y is not None else None

        sx_mm = _pos_float(item.get("size_x_mm")) or _pos_float(item.get("width_mm"))
        sy_mm = _pos_float(item.get("size_y_mm")) or _pos_float(item.get("height_mm"))
        if sx_mm is None:
            raw_w = _pos_float(item.get("width")) or _pos_float(item.get("size_x"))
            sx_mm = raw_w * unit_scale if raw_w is not None else None
        if sy_mm is None:
            raw_h = _pos_float(item.get("height")) or _pos_float(item.get("size_y"))
            sy_mm = raw_h * unit_scale if raw_h is not None else None

        if x_mm is None or y_mm is None or sx_mm is None or sy_mm is None:
            continue

        drill_mm = _pos_float(item.get("drill_mm"))
        if drill_mm is None:
            raw_d = _pos_float(item.get("drill"))
            drill_mm = raw_d * unit_scale if raw_d is not None else None

        shape = normalize_pad_shape(item.get("shape"))
        role = str(item.get("role") or item.get("kind") or "").strip().lower()
        explicit_thermal = item.get("thermal_pad")
        if explicit_thermal is None:
            explicit_thermal = item.get("is_thermal_pad")
        if explicit_thermal is None:
            explicit_thermal = item.get("exposed_pad")
        is_thermal = bool(explicit_thermal) or role in ("thermal", "thermal_pad", "exposed_pad", "ep")
        if not is_thermal and num.upper() in _THERMAL_PAD_NAMES:
            is_thermal = True

        parsed.append(
            FootprintPadInput(
                number=num,
                x_mm=_round3(x_mm),
                y_mm=_round3(y_mm),
                size_x_mm=_round3(sx_mm),
                size_y_mm=_round3(sy_mm),
                shape=shape,
                drill_mm=_round3(drill_mm) if drill_mm is not None else None,
                thermal_pad=is_thermal,
                status=str(item.get("status") or "").strip().lower(),
            )
        )

    # Secondary thermal-pad heuristic: a single centered pad whose area is >= 2.5x
    # the median perimeter pad area (e.g., Pad 9 in SO-8EP / Pad 17 in QFN-16)
    if len(parsed) >= 5 and not any(p.thermal_pad for p in parsed):
        areas = sorted(p.size_x_mm * p.size_y_mm for p in parsed)
        median_area = areas[len(areas) // 2]
        xs = [p.x_mm for p in parsed]
        ys = [p.y_mm for p in parsed]
        mid_x = (min(xs) + max(xs)) / 2.0
        mid_y = (min(ys) + max(ys)) / 2.0
        span_x = max(1e-3, max(xs) - min(xs))
        span_y = max(1e-3, max(ys) - min(ys))
        refined: List[FootprintPadInput] = []
        for p in parsed:
            near_center = abs(p.x_mm - mid_x) <= span_x * 0.15 and abs(p.y_mm - mid_y) <= span_y * 0.15
            big_area = (p.size_x_mm * p.size_y_mm) >= median_area * 2.5
            if near_center and big_area:
                refined.append(
                    FootprintPadInput(
                        number=p.number,
                        x_mm=p.x_mm,
                        y_mm=p.y_mm,
                        size_x_mm=p.size_x_mm,
                        size_y_mm=p.size_y_mm,
                        shape=p.shape,
                        drill_mm=p.drill_mm,
                        thermal_pad=True,
                        status=p.status,
                    )
                )
            else:
                refined.append(p)
        parsed = refined

    return tuple(parsed)


def parse_raw_body_rect(
    raw_body: Any,
    pads: Sequence[FootprintPadInput],
    *,
    unit: str = "mm",
) -> Optional[RectMM]:
    """Parse package body outline into a centred RectMM aligned with pad layout."""
    if not isinstance(raw_body, dict):
        return None
    unit_scale = _MM_PER_UNIT.get(str(unit or "mm").strip().lower(), 1.0)

    cx = _float_or_none(raw_body.get("cx_mm"))
    cy = _float_or_none(raw_body.get("cy_mm"))
    if cx is None and isinstance(raw_body.get("centre"), (list, tuple)) and len(raw_body["centre"]) >= 2:
        cx = _float_or_none(raw_body["centre"][0])
        cy = _float_or_none(raw_body["centre"][1])
    if cx is None:
        raw_cx = _float_or_none(raw_body.get("cx"))
        cx = raw_cx * unit_scale if raw_cx is not None else 0.0
    if cy is None:
        raw_cy = _float_or_none(raw_body.get("cy"))
        cy = raw_cy * unit_scale if raw_cy is not None else 0.0

    # Explicit screen-aligned dimensions take precedence
    bx = _pos_float(raw_body.get("size_x_mm")) or _pos_float(raw_body.get("body_x_mm"))
    by = _pos_float(raw_body.get("size_y_mm")) or _pos_float(raw_body.get("body_y_mm"))
    if bx is not None and by is not None:
        return RectMM(_round3(cx - bx / 2.0), _round3(cy - by / 2.0), _round3(bx), _round3(by))

    # Legacy width / height (already X / Y in Playground's normalizePackage)
    legacy_w = _pos_float(raw_body.get("width"))
    legacy_h = _pos_float(raw_body.get("height"))
    if legacy_w is not None and legacy_h is not None:
        bw = legacy_w * unit_scale
        bh = legacy_h * unit_scale
        return RectMM(_round3(cx - bw / 2.0), _round3(cy - bh / 2.0), _round3(bw), _round3(bh))

    # Standard API fields: length_mm and width_mm
    length_mm = _pos_float(raw_body.get("length_mm")) or _pos_float(raw_body.get("nominal_length_mm"))
    width_mm = _pos_float(raw_body.get("width_mm")) or _pos_float(raw_body.get("nominal_width_mm"))
    if length_mm is None or width_mm is None:
        return None

    # Determine orientation cleanly from perimeter pads:
    # - 2-terminal passives have terminals along X => length_mm along X, width_mm along Y
    # - Dual-row vertical ICs (SOIC/SSOP/SOT-23) have left & right vertical columns =>
    #   narrower dimension (width_mm) fits between columns (X), longer dimension (length_mm) runs vertically (Y)
    perim = [p for p in pads if not p.thermal_pad]
    bw, bh = length_mm, width_mm
    if len(perim) >= 3:
        distinct_x = len({round(p.x_mm, 1) for p in perim})
        distinct_y = len({round(p.y_mm, 1) for p in perim})
        if distinct_x == 2 and distinct_y > 2:
            # Classic dual-row vertical columns (left/right leads, e.g. SOIC-8, SOT-23-5)
            bw, bh = min(width_mm, length_mm), max(width_mm, length_mm)
        elif distinct_y == 2 and distinct_x > 2:
            # Horizontal dual-row (top/bottom leads)
            bw, bh = max(width_mm, length_mm), min(width_mm, length_mm)
        else:
            # Quad / BGA / arbitrary: align body aspect ratio with pad envelope aspect ratio
            p_span_x = max(p.x_mm + p.size_x_mm / 2.0 for p in perim) - min(p.x_mm - p.size_x_mm / 2.0 for p in perim)
            p_span_y = max(p.y_mm + p.size_y_mm / 2.0 for p in perim) - min(p.y_mm - p.size_y_mm / 2.0 for p in perim)
            if p_span_y > p_span_x * 1.05:
                bw, bh = min(width_mm, length_mm), max(width_mm, length_mm)
            elif p_span_x > p_span_y * 1.05:
                bw, bh = max(width_mm, length_mm), min(width_mm, length_mm)

    return RectMM(_round3(cx - bw / 2.0), _round3(cy - bh / 2.0), _round3(bw), _round3(bh))


def find_pin1_index(pads: Sequence[FootprintPadInput]) -> int:
    """Return index of Pin 1 ('1', else 'A1', else first non-thermal pad)."""
    for idx, p in enumerate(pads):
        if p.number == "1":
            return idx
    for idx, p in enumerate(pads):
        if p.number.upper() == "A1":
            return idx
    for idx, p in enumerate(pads):
        if not p.thermal_pad:
            return idx
    return 0


def _thermal_paste_windows(pad: FootprintPadInput) -> Tuple[RectMM, ...]:
    """Compute crisp segmented solder-paste aperture rectangles inside a thermal pad."""
    if not pad.thermal_pad or pad.size_x_mm < 1.0 or pad.size_y_mm < 1.0:
        return ()
    cols = 2 if pad.size_x_mm < 4.0 else 3
    rows = 2 if pad.size_y_mm < 4.0 else 3
    margin_x = pad.size_x_mm * 0.10
    margin_y = pad.size_y_mm * 0.10
    gap_x = pad.size_x_mm * 0.08
    gap_y = pad.size_y_mm * 0.08
    cell_w = (pad.size_x_mm - 2.0 * margin_x - (cols - 1) * gap_x) / cols
    cell_h = (pad.size_y_mm - 2.0 * margin_y - (rows - 1) * gap_y) / rows
    if cell_w <= 0.1 or cell_h <= 0.1:
        return ()

    x0 = pad.x_mm - pad.size_x_mm / 2.0 + margin_x
    y0 = pad.y_mm - pad.size_y_mm / 2.0 + margin_y
    windows: List[RectMM] = []
    for r in range(rows):
        for c in range(cols):
            windows.append(
                RectMM(
                    x=_round3(x0 + c * (cell_w + gap_x)),
                    y=_round3(y0 + r * (cell_h + gap_y)),
                    w=_round3(cell_w),
                    h=_round3(cell_h),
                )
            )
    return tuple(windows)


def build_footprint_preview_scene(
    *,
    package_name: str,
    pads: Sequence[FootprintPadInput],
    body: Optional[RectMM] = None,
    drawing_id: str = "",
    status: str = "verified",
    open_checks: Sequence[str] = (),
    courtyard_margin_mm: float = 0.25,
) -> FootprintPreviewScene:
    """Compute deterministic 2D PCB footprint primitives in millimetres (+y down).

    Strictly honors Coppr's no-fabrication guard: when ``pads`` is empty, returns
    ``has_geometry=False`` with zero pads and an honest empty reason.
    """
    clean_name = str(package_name or "Package").strip() or "Package"
    clean_status = str(status or "needs_review").strip().lower()
    needs_review = (clean_status not in ("verified", "org_override")) or bool(open_checks)

    if not pads:
        return FootprintPreviewScene(
            package_name=clean_name,
            drawing_id=str(drawing_id or "").strip(),
            status=clean_status,
            needs_review=True,
            has_geometry=False,
            pads=(),
            body=body,
            courtyard=None,
            pin1=None,
            scale_bar=None,
            pad_font_mm=0.35,
            scale_font_mm=0.35,
            span_x_mm=body.w if body else 0.0,
            span_y_mm=body.h if body else 0.0,
            bounds=BoundsMM(-3.0, -3.0, 3.0, 3.0),
            empty_reason="No verified land-pattern pad geometry extracted — footprints are never fabricated.",
            thermal_pad_count=0,
        )

    min_x = math.inf
    min_y = math.inf
    max_x = -math.inf
    max_y = -math.inf

    def grow(x0: float, y0: float, x1: float, y1: float) -> None:
        nonlocal min_x, min_y, max_x, max_y
        min_x = min(min_x, x0)
        min_y = min(min_y, y0)
        max_x = max(max_x, x1)
        max_y = max(max_y, y1)

    if body is not None:
        grow(body.x, body.y, body.right, body.bottom)
    for p in pads:
        grow(
            p.x_mm - p.size_x_mm / 2.0,
            p.y_mm - p.size_y_mm / 2.0,
            p.x_mm + p.size_x_mm / 2.0,
            p.y_mm + p.size_y_mm / 2.0,
        )

    geom_min_x, geom_min_y, geom_max_x, geom_max_y = min_x, min_y, max_x, max_y
    span_x0 = max(1e-3, geom_max_x - geom_min_x)
    span_y0 = max(1e-3, geom_max_y - geom_min_y)
    span0 = max(span_x0, span_y0)

    # IPC-7351B courtyard clearance around pads & body
    cy_margin = max(0.15, float(courtyard_margin_mm))
    courtyard = RectMM(
        x=_round3(geom_min_x - cy_margin),
        y=_round3(geom_min_y - cy_margin),
        w=_round3(span_x0 + 2.0 * cy_margin),
        h=_round3(span_y0 + 2.0 * cy_margin),
    )
    grow(courtyard.x, courtyard.y, courtyard.right, courtyard.bottom)

    min_pad_dim = min(min(p.size_x_mm, p.size_y_mm) for p in pads)
    pad_font_mm = _clamp(min_pad_dim * 0.65, span0 * 0.03, span0 * 0.065)

    pin1_idx = find_pin1_index(pads)
    preview_pads: List[FootprintPreviewPad] = []
    thermal_count = 0

    for idx, p in enumerate(pads):
        if p.thermal_pad:
            thermal_count += 1
        has_hole = p.drill_mm is not None and p.drill_mm > 0.0
        if has_hole:
            lbl_x = p.x_mm
            lbl_y = p.y_mm - p.size_y_mm / 2.0 - pad_font_mm * 0.85
            lbl_in = False
            half_lbl = (pad_font_mm * 0.62 * len(p.number)) / 2.0
            grow(lbl_x - half_lbl, lbl_y - pad_font_mm * 0.6, lbl_x + half_lbl, lbl_y + pad_font_mm * 0.6)
        else:
            lbl_x = p.x_mm
            lbl_y = p.y_mm
            lbl_in = True

        if p.shape == "roundrect":
            cr = _round3(0.25 * min(p.size_x_mm, p.size_y_mm))
        elif p.shape == "oval":
            cr = _round3(0.5 * min(p.size_x_mm, p.size_y_mm))
        else:
            cr = 0.0

        preview_pads.append(
            FootprintPreviewPad(
                number=p.number,
                x_mm=p.x_mm,
                y_mm=p.y_mm,
                size_x_mm=p.size_x_mm,
                size_y_mm=p.size_y_mm,
                shape=p.shape,
                corner_radius_mm=cr,
                drill_mm=p.drill_mm,
                thermal_pad=p.thermal_pad,
                is_pin1=(idx == pin1_idx),
                label_x_mm=_round3(lbl_x),
                label_y_mm=_round3(lbl_y),
                label_inside=lbl_in,
                paste_windows=_thermal_paste_windows(p),
            )
        )

    # Pin 1 indicator dot positioned outside Pin 1 facing away from package center
    p1 = pads[pin1_idx]
    pin1_r = _clamp(0.036 * span0, 0.12, 0.34)
    center_x = (geom_min_x + geom_max_x) / 2.0
    center_y = (geom_min_y + geom_max_y) / 2.0
    dx = p1.x_mm - center_x
    dy = p1.y_mm - center_y
    gap = pin1_r * 1.9
    if abs(dx) >= abs(dy) and dx != 0.0:
        dot_x = p1.x_mm + math.copysign(1.0, dx) * (p1.size_x_mm / 2.0 + gap)
        dot_y = p1.y_mm
    elif dy != 0.0:
        dot_x = p1.x_mm
        dot_y = p1.y_mm + math.copysign(1.0, dy) * (p1.size_y_mm / 2.0 + gap)
    else:
        dot_x = p1.x_mm
        dot_y = p1.y_mm - (p1.size_y_mm / 2.0 + gap)

    pin1 = Pin1MarkerMM(
        x_mm=_round3(dot_x),
        y_mm=_round3(dot_y),
        radius_mm=_round3(pin1_r),
        pad_number=p1.number,
    )
    grow(dot_x - pin1_r, dot_y - pin1_r, dot_x + pin1_r, dot_y + pin1_r)

    span_x = max(1e-3, max_x - min_x)
    span_y = max(1e-3, max_y - min_y)
    span = max(span_x, span_y)

    margin = max(0.35, 0.09 * span)
    scale_font = _clamp(span * 0.048, 0.18, 1.1)

    # Calibrated engineering scale bar below the courtyard
    bar_len = nice_scale_length_mm(span_x * 0.45)
    bar_x1 = courtyard.x
    bar_x2 = bar_x1 + bar_len
    bar_y = max_y + margin * 0.72
    tick = scale_font * 0.48
    text_y = bar_y + tick + scale_font * 0.95
    bar_label = f"{format_mm_compact(bar_len)} mm"
    scale_bar = ScaleBarMM(
        x1_mm=_round3(bar_x1),
        x2_mm=_round3(bar_x2),
        y_mm=_round3(bar_y),
        tick_mm=_round3(tick),
        length_mm=bar_len,
        label=bar_label,
        text_x_mm=_round3(bar_x1),
        text_y_mm=_round3(text_y),
    )

    vb_min_x = min_x - margin
    vb_min_y = min_y - margin
    vb_max_x = max(max_x + margin, bar_x2 + margin)
    vb_max_y = text_y + scale_font * 0.75 + margin * 0.35

    return FootprintPreviewScene(
        package_name=clean_name,
        drawing_id=str(drawing_id or "").strip(),
        status=clean_status,
        needs_review=needs_review,
        has_geometry=True,
        pads=tuple(preview_pads),
        body=body,
        courtyard=courtyard,
        pin1=pin1,
        scale_bar=scale_bar,
        pad_font_mm=_round3(pad_font_mm),
        scale_font_mm=_round3(scale_font),
        span_x_mm=_round3(span_x0),
        span_y_mm=_round3(span_y0),
        bounds=BoundsMM(_round3(vb_min_x), _round3(vb_min_y), _round3(vb_max_x), _round3(vb_max_y)),
        empty_reason="",
        thermal_pad_count=thermal_count,
    )
