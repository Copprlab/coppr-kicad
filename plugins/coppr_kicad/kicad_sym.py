"""Pure-Python KiCad 8/9/10 .kicad_sym generator, merger, and lib-table manager.

Generates IEEE/KiCad-idiomatic schematic symbols from verified Coppr Cloud part
JSON (GET /v1/parts) or Coppr Parser outputs, merges symbols idempotently into
<project>/<lib>.kicad_sym, and safely registers sym-lib-table / fp-lib-table
entries without disturbing existing user libraries.
"""
from __future__ import annotations

import dataclasses
import math
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .version import __version__

GRID_MM = 2.54
SYMBOL_LIB_VERSION = 20231120  # Compatible with KiCad 8, 9, and 10

KICAD_PIN_TYPES = frozenset({
    "input",
    "output",
    "bidirectional",
    "tri_state",
    "passive",
    "power_in",
    "power_out",
    "open_collector",
    "open_emitter",
    "no_connect",
    "free",
    "unspecified",
})

_PIN_TYPE_ALIASES = {
    "in": "input",
    "input": "input",
    "out": "output",
    "output": "output",
    "io": "bidirectional",
    "i/o": "bidirectional",
    "bidi": "bidirectional",
    "bidirectional": "bidirectional",
    "tristate": "tri_state",
    "tri-state": "tri_state",
    "tri_state": "tri_state",
    "3state": "tri_state",
    "passive": "passive",
    "power": "power_in",
    "pwr": "power_in",
    "pwr_in": "power_in",
    "power_in": "power_in",
    "power-in": "power_in",
    "pwr_out": "power_out",
    "power_out": "power_out",
    "power-out": "power_out",
    "oc": "open_collector",
    "open-collector": "open_collector",
    "open_collector": "open_collector",
    "open_drain": "open_collector",
    "open-drain": "open_collector",
    "oe": "open_emitter",
    "open-emitter": "open_emitter",
    "open_emitter": "open_emitter",
    "open_source": "open_emitter",
    "nc": "no_connect",
    "dnc": "no_connect",
    "no-connect": "no_connect",
    "no_connect": "no_connect",
    "free": "free",
    "unspecified": "unspecified",
    "unknown": "unspecified",
}

_GROUND_NAME_RE = re.compile(
    r"^(?:(A|D|P|S|RF|CHASSIS|EARTH|ISO)?(GND|VSS|VEE|VNEG|RETURN|RTN|SHIELD|SHELL|EP|EPAD|THERMAL|TAB|SLUG|CASE)(\d*|[ADPS]?)|COM\d*)$",
    re.IGNORECASE,
)
_POS_POWER_NAME_RE = re.compile(
    r"^(A|D|P|IO|CORE|RF)?(VCC|VDD|VDDIO|VDDA|VDDD|VDDQ|VBUS|VIN|VBAT|VSYS|VREG|VLOGIC|VREF|AVCC|DVCC|PVCC|3V3|5V|1V8|2V5|12V|V\+|VP)([A-Z0-9_]*)$",
    re.IGNORECASE,
)
_INPUT_CONTROL_NAME_RE = re.compile(
    r"^(EN|ENABLE|RST|RESET|NRST|NRESET|SHDN|SHUTDOWN|CE|CS|NCS|CSB|SS|NSS|CLK|SCLK|SCK|SPC|MCLK|BCLK|XTAL|OSC|BOOT|STRAP|MODE|ADDR|AD0|FSYNC|SDI|MOSI|RX|RXD|SIN|CC\d*|SBU\d*|CONFIG\d*|SEL\d*)$",
    re.IGNORECASE,
)
_OUTPUT_DATA_NAME_RE = re.compile(
    r"^(VOUT|SW|LX|PH|FB|PG|PGOOD|INT|INT\d*|IRQ|NIRQ|SDO|MISO|TX|TXD|SOUT|OUT\d*|D\+|D-|DP\d*|DN\d*|DM\d*|USB_D[PN]|SDA|SCL|GPIO\d*|IO\d*|PA\d+|PB\d+|PC\d+|PD\d+)$",
    re.IGNORECASE,
)
_NC_NAME_RE = re.compile(r"^(NC|DNC|N\.C\.|NO_CONNECT|RESV|RESERVED|NU)(\d*)$", re.IGNORECASE)

_GROUND_ROLES = frozenset({"ground", "gnd", "vss", "shield", "chassis", "thermal_pad", "exposed_pad"})
_POWER_ROLES = frozenset({"power", "power_in", "power_out", "supply", "vbus", "rail", "voltage_reference"})
_LEFT_ROLES = frozenset({
    "clock", "clk", "reset", "enable", "control", "chip_select", "cs", "boot", "strap",
    "config", "configuration", "cc", "sbu", "analog_in", "input", "rx", "mosi", "sdi",
})
_RIGHT_ROLES = frozenset({
    "output", "gpio", "io", "bidirectional", "interrupt", "irq", "tx", "miso", "sdo",
    "data", "usb_dp", "usb_dn", "differential", "i2c", "spi", "uart", "pwm", "adc", "dac",
})


@dataclasses.dataclass
class SymbolPin:
    number: str
    name: str
    electrical_type: str = "unspecified"
    signal_roles: Tuple[str, ...] = ()


def sexpr_quote(text: Any) -> str:
    """Escape and quote a value as a KiCad S-expression double-quoted string."""
    s = "" if text is None else str(text)
    s = s.replace("\\", "\\\\").replace('"', '\\"').replace("\r\n", "\\n").replace("\r", "\\n").replace("\n", "\\n")
    return f'"{s}"'


def sanitize_symbol_name(name: str) -> str:
    """Convert an MPN into a valid KiCad symbol identifier (no ':' or spaces)."""
    cleaned = re.sub(r"[^A-Za-z0-9._+-]+", "_", (name or "").strip()).strip("_")
    return cleaned or "COPPR_PART"


def normalize_pin_type(raw: Optional[str]) -> str:
    """Normalize a Coppr/datasheet pin electrical type to KiCad's vocabulary."""
    if not raw:
        return "unspecified"
    key = str(raw).strip().lower().replace(" ", "_")
    mapped = _PIN_TYPE_ALIASES.get(key)
    if mapped in KICAD_PIN_TYPES:
        return mapped
    return "unspecified"


def natural_sort_key(text: str) -> Tuple[Any, ...]:
    """Natural human sort key ('IO2' < 'IO10', 'A2' < 'A12')."""
    parts = re.split(r"(\d+)", str(text or ""))
    return tuple((0, int(p)) if p.isdigit() else (1, p.lower()) for p in parts)


def infer_reference_prefix(part: Dict[str, Any]) -> str:
    """Infer standard IEEE/KiCad Reference prefix from Coppr categories/family."""
    tokens: List[str] = []
    for cat in part.get("categories") or []:
        if isinstance(cat, dict):
            tokens.append(str(cat.get("category_code") or "").lower())
        elif isinstance(cat, str):
            tokens.append(cat.lower())
    for field in ("category", "family", "description"):
        if part.get(field):
            tokens.append(str(part[field]).lower())
    hay = " ".join(tokens)

    if any(k in hay for k in ("resistor", "potentiometer", "thermistor", "varistor")):
        return "R"
    if "capacitor" in hay:
        return "C"
    if any(k in hay for k in ("inductor", "ferrite", "choke", "bead")):
        return "L"
    if any(k in hay for k in ("diode", "tvs", "esd", "rectifier", "led", "zener", "schottky")):
        return "D"
    if any(k in hay for k in ("mosfet", "transistor", "bjt", "igbt", "jfet")):
        return "Q"
    if any(k in hay for k in ("connector", "receptacle", "header", "usb-c", "usb_c", "usb type-c", "socket", "jack", "plug")):
        return "J"
    if any(k in hay for k in ("crystal", "oscillator", "resonator")):
        return "Y"
    if "fuse" in hay or "ptc" in hay:
        return "F"
    if "switch" in hay or "button" in hay:
        return "SW"
    if "relay" in hay:
        return "K"
    if "transformer" in hay:
        return "T"
    return "U"


def _snap_up(mm: float) -> float:
    return math.ceil(mm / GRID_MM - 1e-9) * GRID_MM


def _is_ground_pin(pin: SymbolPin) -> bool:
    roles = {r.lower() for r in pin.signal_roles}
    if roles & _GROUND_ROLES:
        return True
    base = pin.name.split("/")[0].strip()
    return bool(_GROUND_NAME_RE.match(base) or _GROUND_NAME_RE.match(pin.name.strip()))


def _is_positive_power_pin(pin: SymbolPin) -> bool:
    if _is_ground_pin(pin):
        return False
    if pin.electrical_type in ("power_in", "power_out"):
        return True
    roles = {r.lower() for r in pin.signal_roles}
    if roles & _POWER_ROLES:
        return True
    base = pin.name.split("/")[0].strip()
    return bool(_POS_POWER_NAME_RE.match(base))


def _is_nc_pin(pin: SymbolPin) -> bool:
    if pin.electrical_type == "no_connect":
        return True
    return bool(_NC_NAME_RE.match(pin.name.strip()))


def _classify_pins(
    pins: Sequence[SymbolPin],
    ref_prefix: str,
) -> Dict[str, List[SymbolPin]]:
    """Group pins into top (power), bottom (GND), left (inputs/ctrl), right (outputs/IO)."""
    # Special clean layout for simple 2-pin passives/diodes
    if len(pins) == 2 and ref_prefix in ("R", "C", "L", "D", "F"):
        ordered = sorted(pins, key=lambda p: natural_sort_key(p.number))
        return {"top": [], "bottom": [], "left": [ordered[0]], "right": [ordered[1]]}

    top: List[SymbolPin] = []
    bottom: List[SymbolPin] = []
    left: List[SymbolPin] = []
    right: List[SymbolPin] = []
    nc_pins: List[SymbolPin] = []
    passives: List[SymbolPin] = []

    for pin in pins:
        roles = {r.lower() for r in pin.signal_roles}
        base_name = pin.name.split("/")[0].strip()

        if _is_nc_pin(pin):
            nc_pins.append(pin)
        elif _is_ground_pin(pin):
            bottom.append(pin)
        elif _is_positive_power_pin(pin):
            top.append(pin)
        elif pin.electrical_type == "input":
            left.append(pin)
        elif pin.electrical_type in ("output", "bidirectional", "tri_state", "open_collector", "open_emitter"):
            # Place dedicated clock/reset/select pins on the left even if marked bidi
            if (roles & _LEFT_ROLES) and not (roles & _RIGHT_ROLES):
                left.append(pin)
            elif _INPUT_CONTROL_NAME_RE.match(base_name) and pin.electrical_type == "bidirectional":
                left.append(pin)
            else:
                right.append(pin)
        else:
            # passive / free / unspecified: use role or name heuristics
            if roles & _LEFT_ROLES:
                left.append(pin)
            elif roles & _RIGHT_ROLES:
                right.append(pin)
            elif _INPUT_CONTROL_NAME_RE.match(base_name):
                left.append(pin)
            elif _OUTPUT_DATA_NAME_RE.match(base_name):
                right.append(pin)
            else:
                passives.append(pin)

    # Sort each functional bucket cleanly
    top.sort(key=lambda p: (0 if p.electrical_type == "power_in" else 1, natural_sort_key(p.name), natural_sort_key(p.number)))
    bottom.sort(key=lambda p: (0 if "gnd" in p.name.lower() or "vss" in p.name.lower() else 1, natural_sort_key(p.name), natural_sort_key(p.number)))
    left.sort(key=lambda p: (0 if "clk" in p.name.lower() else 1 if any(k in p.name.lower() for k in ("en", "rst", "boot")) else 2, natural_sort_key(p.name), natural_sort_key(p.number)))
    right.sort(key=lambda p: (natural_sort_key(p.name), natural_sort_key(p.number)))
    passives.sort(key=lambda p: (natural_sort_key(p.name), natural_sort_key(p.number)))
    nc_pins.sort(key=lambda p: natural_sort_key(p.number))

    # Distribute remaining generic passive/unspecified pins evenly between left & right
    for pin in passives:
        if len(left) <= len(right):
            left.append(pin)
        else:
            right.append(pin)

    # Group NC pins cleanly at the bottom of the shorter side
    if nc_pins:
        if len(left) <= len(right):
            left.extend(nc_pins)
        else:
            right.extend(nc_pins)

    return {"top": top, "bottom": bottom, "left": left, "right": right}


def _extract_pins_from_part(part: Dict[str, Any]) -> List[SymbolPin]:
    raw_pins = part.get("pins") or []
    result: List[SymbolPin] = []
    seen_numbers: set[str] = set()
    for idx, entry in enumerate(raw_pins, start=1):
        if not isinstance(entry, dict):
            continue
        num = str(entry.get("pin_number") or entry.get("number") or idx).strip()
        if not num or num in seen_numbers:
            continue
        seen_numbers.add(num)
        name = str(entry.get("pin_name") or entry.get("name") or num).strip() or "~"
        elec = normalize_pin_type(entry.get("electrical_type") or entry.get("electrical"))
        roles_raw = entry.get("signal_roles") or []
        if isinstance(roles_raw, str):
            roles = (roles_raw,)
        elif isinstance(roles_raw, list):
            roles = tuple(str(r) for r in roles_raw if r)
        else:
            roles = ()
        if not roles and entry.get("group"):
            roles = (str(entry["group"]),)
        result.append(SymbolPin(number=num, name=name, electrical_type=elec, signal_roles=roles))
    return result


def build_symbol_block(
    part: Dict[str, Any],
    *,
    footprint: str = "",
    datasheet: str = "",
    source_label: str = "Coppr Cloud",
) -> Tuple[str, str]:
    """Generate a single KiCad 8/9/10 `(symbol ...)` S-expression block.

    Returns (sanitized_symbol_name, symbol_block_text).
    """
    mpn = str(part.get("mpn") or "COPPR_PART").strip()
    manufacturer = str(part.get("manufacturer") or "").strip()
    description = str(part.get("description") or "").strip()
    if not description:
        description = f"{manufacturer} {mpn}".strip()

    sym_name = sanitize_symbol_name(mpn)
    ref_prefix = infer_reference_prefix(part)
    pins = _extract_pins_from_part(part)
    groups = _classify_pins(pins, ref_prefix)

    left_pins = groups["left"]
    right_pins = groups["right"]
    top_pins = groups["top"]
    bottom_pins = groups["bottom"]

    # Pin length snapped to 2.54 mm grid (5.08 mm if long alphanumeric pin numbers)
    max_num_len = max((len(p.number) for p in pins), default=1)
    pin_len = 5.08 if max_num_len >= 4 else 2.54

    # Estimate text widths (approx 1.15 mm per char at 1.27 mm font size)
    max_left_w = max((len(p.name) * 1.15 for p in left_pins), default=0.0)
    max_right_w = max((len(p.name) * 1.15 for p in right_pins), default=0.0)
    max_top_h = max((len(p.name) * 1.15 for p in top_pins), default=0.0)
    max_bot_h = max((len(p.name) * 1.15 for p in bottom_pins), default=0.0)

    min_half_w_text = (max_left_w + max_right_w + 6.0) / 2.0
    min_half_w_tb = (max(len(top_pins), len(bottom_pins)) + 1) * GRID_MM / 2.0 + GRID_MM
    half_w = max(5.08, _snap_up(max(min_half_w_text, min_half_w_tb)))

    # Vertical spacing: reserve room inside box for vertical top/bottom pin names
    top_pad = _snap_up(max_top_h + 2.54) if top_pins else GRID_MM
    bot_pad = _snap_up(max_bot_h + 2.54) if bottom_pins else GRID_MM
    side_count = max(len(left_pins), len(right_pins))
    side_span = max(0, side_count - 1) * GRID_MM
    total_h = side_span + top_pad + bot_pad
    half_h = max(5.08, _snap_up(total_h / 2.0))

    # Compute centered vertical band for left/right pins respecting top/bot pads
    lr_top_limit = half_h - top_pad
    lr_bot_limit = -half_h + bot_pad
    lr_center_y = round(((lr_top_limit + lr_bot_limit) / 2.0) / GRID_MM) * GRID_MM

    def side_y_positions(count: int) -> List[float]:
        if count == 0:
            return []
        top_y = lr_center_y + ((count - 1) * GRID_MM) / 2.0
        # Snap top_y to 2.54 mm grid
        top_y = round(top_y / GRID_MM) * GRID_MM
        return [round(top_y - i * GRID_MM, 4) for i in range(count)]

    def tb_x_positions(count: int) -> List[float]:
        if count == 0:
            return []
        left_x = -((count - 1) * GRID_MM) / 2.0
        left_x = round(left_x / GRID_MM) * GRID_MM
        return [round(left_x + i * GRID_MM, 4) for i in range(count)]

    # Extract provenance metadata
    revision = part.get("revision") if isinstance(part.get("revision"), dict) else {}
    rev_id = revision.get("id")
    rev_label = revision.get("label") or (f"rev-{rev_id}" if rev_id is not None else "")
    ver_status = (
        revision.get("verification_status")
        or part.get("verification_status")
        or "verified"
    )
    ds_url = (datasheet or part.get("datasheet_url") or "").strip()

    ref_y = half_h + (pin_len + GRID_MM if top_pins else GRID_MM)
    val_y = -(half_h + (pin_len + GRID_MM if bottom_pins else GRID_MM))

    lines: List[str] = [
        f"  (symbol {sexpr_quote(sym_name)}",
        "    (pin_names (offset 1.016))",
        "    (exclude_from_sim no)",
        "    (in_bom yes)",
        "    (on_board yes)",
        f'    (property "Reference" {sexpr_quote(ref_prefix)} (at 0 {ref_y:.2f} 0)',
        "      (effects (font (size 1.27 1.27)))",
        "    )",
        f'    (property "Value" {sexpr_quote(mpn)} (at 0 {val_y:.2f} 0)',
        "      (effects (font (size 1.27 1.27)))",
        "    )",
        f'    (property "Footprint" {sexpr_quote(footprint)} (at 0 0 0)',
        "      (effects (font (size 1.27 1.27)) (hide yes))",
        "    )",
        f'    (property "Datasheet" {sexpr_quote(ds_url)} (at 0 0 0)',
        "      (effects (font (size 1.27 1.27)) (hide yes))",
        "    )",
        f'    (property "Description" {sexpr_quote(description)} (at 0 0 0)',
        "      (effects (font (size 1.27 1.27)) (hide yes))",
        "    )",
        f'    (property "Manufacturer" {sexpr_quote(manufacturer)} (at 0 0 0)',
        "      (effects (font (size 1.27 1.27)) (hide yes))",
        "    )",
        f'    (property "MPN" {sexpr_quote(mpn)} (at 0 0 0)',
        "      (effects (font (size 1.27 1.27)) (hide yes))",
        "    )",
        f'    (property "Coppr_Revision" {sexpr_quote(rev_label)} (at 0 0 0)',
        "      (effects (font (size 1.27 1.27)) (hide yes))",
        "    )",
        f'    (property "Coppr_Verification" {sexpr_quote(ver_status)} (at 0 0 0)',
        "      (effects (font (size 1.27 1.27)) (hide yes))",
        "    )",
        f'    (property "Coppr_Source" {sexpr_quote(source_label)} (at 0 0 0)',
        "      (effects (font (size 1.27 1.27)) (hide yes))",
        "    )",
        f"    (symbol {sexpr_quote(f'{sym_name}_0_1')}",
        f"      (rectangle (start {-half_w:.2f} {half_h:.2f}) (end {half_w:.2f} {-half_h:.2f})",
        "        (stroke (width 0.254) (type default))",
        "        (fill (type background))",
        "      )",
        "    )",
        f"    (symbol {sexpr_quote(f'{sym_name}_1_1')}",
    ]

    def emit_pin(pin: SymbolPin, x: float, y: float, angle: int) -> None:
        lines.extend([
            f"      (pin {pin.electrical_type} line (at {x:.2f} {y:.2f} {angle}) (length {pin_len:.2f})",
            f"        (name {sexpr_quote(pin.name)} (effects (font (size 1.27 1.27))))",
            f"        (number {sexpr_quote(pin.number)} (effects (font (size 1.27 1.27))))",
            "      )",
        ])

    for pin, x in zip(top_pins, tb_x_positions(len(top_pins))):
        emit_pin(pin, x, half_h + pin_len, 270)
    for pin, x in zip(bottom_pins, tb_x_positions(len(bottom_pins))):
        emit_pin(pin, x, -(half_h + pin_len), 90)
    for pin, y in zip(left_pins, side_y_positions(len(left_pins))):
        emit_pin(pin, -(half_w + pin_len), y, 0)
    for pin, y in zip(right_pins, side_y_positions(len(right_pins))):
        emit_pin(pin, half_w + pin_len, y, 180)

    lines.append("    )")
    lines.append("  )")
    return sym_name, "\n".join(lines)


def build_symbol_library_text(symbol_blocks: Sequence[str]) -> str:
    """Wrap one or more `(symbol ...)` blocks in a valid KiCad 8/9/10 `.kicad_sym`."""
    header = (
        "(kicad_symbol_lib\n"
        f"  (version {SYMBOL_LIB_VERSION})\n"
        '  (generator "coppr-kicad")\n'
        f"  (generator_version {sexpr_quote(__version__)})\n"
    )
    body = "\n".join(b.rstrip("\n") for b in symbol_blocks if b.strip())
    if body:
        return f"{header}{body}\n)\n"
    return f"{header})\n"


def build_symbol_from_cloud_part(
    part: Dict[str, Any],
    *,
    footprint: str = "",
    datasheet: str = "",
    source_label: str = "Coppr Cloud",
) -> Tuple[str, str, str]:
    """Generate a complete `.kicad_sym` document and single block for a Cloud part.

    Returns (symbol_name, symbol_block, full_library_text).
    """
    sym_name, block = build_symbol_block(
        part,
        footprint=footprint,
        datasheet=datasheet,
        source_label=source_label,
    )
    return sym_name, block, build_symbol_library_text([block])


# -- Minimal, exact S-expression span parser (for idempotent merges & lib-tables)

def _skip_ws(text: str, pos: int) -> int:
    n = len(text)
    while pos < n and text[pos] in " \t\r\n":
        pos += 1
    return pos


def _read_atom_or_string(text: str, pos: int) -> Tuple[str, int]:
    pos = _skip_ws(text, pos)
    n = len(text)
    if pos >= n:
        return "", pos
    if text[pos] == '"':
        pos += 1
        chars: List[str] = []
        while pos < n:
            ch = text[pos]
            if ch == "\\" and pos + 1 < n:
                nxt = text[pos + 1]
                if nxt == "n":
                    chars.append("\n")
                elif nxt == "t":
                    chars.append("\t")
                else:
                    chars.append(nxt)
                pos += 2
            elif ch == '"':
                pos += 1
                break
            else:
                chars.append(ch)
                pos += 1
        return "".join(chars), pos
    start = pos
    while pos < n and text[pos] not in ' \t\r\n()"':
        pos += 1
    return text[start:pos], pos


def _find_matching_paren(text: str, open_pos: int) -> int:
    """Return index of the matching ')' for '(' at open_pos, respecting strings."""
    n = len(text)
    depth = 0
    in_str = False
    escaped = False
    for i in range(open_pos, n):
        ch = text[i]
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
                    return i
    raise ValueError("Unbalanced parentheses in KiCad S-expression file.")


def _iter_root_children(text: str, expected_root: str) -> Tuple[int, List[Tuple[str, str, int, int]]]:
    """Return (root_close_index, [(head, first_arg, start, end_excl), ...])."""
    pos = _skip_ws(text, 0)
    if pos >= len(text) or text[pos] != "(":
        raise ValueError(f"Expected S-expression starting with '({expected_root}'")
    root_end = _find_matching_paren(text, pos)
    root_head, cursor = _read_atom_or_string(text, pos + 1)
    if root_head != expected_root:
        raise ValueError(f"Expected root '({expected_root}', found '({root_head}'")

    children: List[Tuple[str, str, int, int]] = []
    while True:
        cursor = _skip_ws(text, cursor)
        if cursor >= root_end:
            break
        if text[cursor] == "(":
            child_end = _find_matching_paren(text, cursor)
            child_head, after_head = _read_atom_or_string(text, cursor + 1)
            first_arg, _ = _read_atom_or_string(text, after_head)
            children.append((child_head, first_arg, cursor, child_end + 1))
            cursor = child_end + 1
        else:
            _, cursor = _read_atom_or_string(text, cursor)
    return root_end, children


def extract_symbols_from_library(lib_text: str) -> List[Tuple[str, str]]:
    """Extract all top-level `(symbol "<name>" ...)` blocks from a `.kicad_sym`."""
    _, children = _iter_root_children(lib_text, "kicad_symbol_lib")
    symbols: List[Tuple[str, str]] = []
    for head, name, start, end in children:
        if head == "symbol" and name:
            symbols.append((name, lib_text[start:end]))
    return symbols


def _indent_symbol_block(block: str) -> str:
    stripped = block.strip("\r\n")
    if stripped.startswith("("):
        return "  " + stripped
    return stripped


def merge_symbol_into_library(
    existing_lib_text: Optional[str],
    symbol_block: str,
    symbol_name: str,
) -> str:
    """Idempotently merge or replace a single symbol inside a `.kicad_sym` file.

    Preserves all other existing symbols and library headers intact.
    """
    formatted = _indent_symbol_block(symbol_block)
    if not existing_lib_text or not existing_lib_text.strip():
        return build_symbol_library_text([formatted])

    root_end, children = _iter_root_children(existing_lib_text, "kicad_symbol_lib")
    for head, name, start, end in children:
        if head == "symbol" and name == symbol_name:
            # Preserve exact leading indentation before the replaced span
            line_start = existing_lib_text.rfind("\n", 0, start)
            prefix_end = line_start + 1 if line_start != -1 else start
            return (
                existing_lib_text[:prefix_end]
                + formatted
                + existing_lib_text[end:]
            )

    # Not present yet: insert cleanly right before the final closing ')'
    before = existing_lib_text[:root_end].rstrip()
    after = existing_lib_text[root_end:]
    return f"{before}\n{formatted}\n{after}"


def upsert_symbol_in_file(sym_lib_path: Path, symbol_block: str, symbol_name: str) -> None:
    """Read, idempotently merge, and write a `.kicad_sym` library file."""
    existing = sym_lib_path.read_text(encoding="utf-8") if sym_lib_path.is_file() else None
    merged = merge_symbol_into_library(existing, symbol_block, symbol_name)
    sym_lib_path.parent.mkdir(parents=True, exist_ok=True)
    sym_lib_path.write_text(merged, encoding="utf-8")


def _extract_lib_entry_fields(entry_text: str) -> Tuple[str, str]:
    """Extract (name, uri) from a `(lib (name "...") ... (uri "...") ...)` node."""
    _, children = _iter_root_children(entry_text, "lib")
    name = ""
    uri = ""
    for head, arg, _, _ in children:
        if head == "name":
            name = arg
        elif head == "uri":
            uri = arg
    return name, uri


def register_lib_table(
    table_path: Path,
    table_kind: str,
    lib_name: str,
    uri: str,
    descr: str = "Coppr verified KiCad library",
) -> bool:
    """Idempotently register a library entry in `sym-lib-table` or `fp-lib-table`.

    Creates the table if absent; preserves all unrelated user entries if present.
    Returns True if the file was created or modified, False if already up to date.
    """
    if table_kind not in ("sym_lib_table", "fp_lib_table"):
        raise ValueError(f"Unsupported table_kind {table_kind!r}")

    entry = (
        f"  (lib (name {sexpr_quote(lib_name)}) (type \"KiCad\") "
        f"(uri {sexpr_quote(uri)}) (options \"\") (descr {sexpr_quote(descr)}))"
    )
    if not table_path.is_file():
        content = f"({table_kind}\n  (version 7)\n{entry}\n)\n"
        table_path.parent.mkdir(parents=True, exist_ok=True)
        table_path.write_text(content, encoding="utf-8")
        return True

    existing = table_path.read_text(encoding="utf-8")
    if not existing.strip():
        content = f"({table_kind}\n  (version 7)\n{entry}\n)\n"
        table_path.write_text(content, encoding="utf-8")
        return True

    root_end, children = _iter_root_children(existing, table_kind)
    for head, _, start, end in children:
        if head != "lib":
            continue
        found_name, found_uri = _extract_lib_entry_fields(existing[start:end])
        if found_name == lib_name:
            if found_uri == uri:
                return False
            line_start = existing.rfind("\n", 0, start)
            prefix_end = line_start + 1 if line_start != -1 else start
            updated = existing[:prefix_end] + entry + existing[end:]
            table_path.write_text(updated, encoding="utf-8")
            return True

    before = existing[:root_end].rstrip()
    after = existing[root_end:]
    updated = f"{before}\n{entry}\n{after}"
    table_path.write_text(updated, encoding="utf-8")
    return True
