"""Tests for KiCad 8/9/10 .kicad_sym generation, pin grouping, merging, and lib-tables."""
from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path

from plugins.coppr_kicad.kicad_sym import (
    KICAD_PIN_TYPES,
    build_symbol_from_cloud_part,
    extract_symbols_from_library,
    merge_symbol_into_library,
    normalize_pin_type,
    register_lib_table,
    sexpr_quote,
)
from tests.fixtures import esp32_s3_wroom_1_part, icm_42688_p_part, usb4105_gf_a_part


def _parse_pin_lines(sym_text: str) -> list[dict]:
    pattern = re.compile(
        r'\(pin\s+(\w+)\s+line\s+\(at\s+(-?[\d.]+)\s+(-?[\d.]+)\s+(\d+)\)\s+\(length\s+([\d.]+)\)\s+'
        r'\(name\s+"([^"]*)"[^\n]+\n\s+\(number\s+"([^"]*)"',
        re.MULTILINE,
    )
    out = []
    for m in pattern.finditer(sym_text):
        out.append({
            "type": m.group(1),
            "x": float(m.group(2)),
            "y": float(m.group(3)),
            "angle": int(m.group(4)),
            "length": float(m.group(5)),
            "name": m.group(6),
            "number": m.group(7),
        })
    return out


class KicadSymTests(unittest.TestCase):
    def test_esp32_pin_grouping_grid_and_provenance(self) -> None:
        part = esp32_s3_wroom_1_part()
        sym_name, _, lib_text = build_symbol_from_cloud_part(part)
        self.assertEqual(sym_name, "ESP32-S3-WROOM-1")

        pins = _parse_pin_lines(lib_text)
        self.assertEqual(len(pins), 41)

        by_num = {p["number"]: p for p in pins}
        # 3V3 positive power on TOP (angle 270)
        self.assertEqual(by_num["2"]["angle"], 270)
        self.assertEqual(by_num["2"]["type"], "power_in")
        # GND & EP on BOTTOM (angle 90)
        for num in ("1", "40", "41"):
            self.assertEqual(by_num[num]["angle"], 90, f"Pin {num} should be on bottom")
        # EN and RXD0 inputs on LEFT (angle 0)
        self.assertEqual(by_num["3"]["angle"], 0)
        self.assertEqual(by_num["36"]["angle"], 0)
        # TXD0 output and GPIOs on RIGHT (angle 180)
        self.assertEqual(by_num["37"]["angle"], 180)
        self.assertEqual(by_num["4"]["angle"], 180)

        # Every pin coordinate lies cleanly on the 2.54 mm grid
        for p in pins:
            self.assertAlmostEqual(round(p["x"] / 2.54) * 2.54, p["x"], places=2)
            self.assertAlmostEqual(round(p["y"] / 2.54) * 2.54, p["y"], places=2)

        # Standard + Coppr provenance properties present
        for prop in (
            '(property "Reference" "U"',
            '(property "Value" "ESP32-S3-WROOM-1"',
            '(property "Manufacturer" "Espressif Systems"',
            '(property "MPN" "ESP32-S3-WROOM-1"',
            '(property "Coppr_Revision" "rev-2.1"',
            '(property "Coppr_Verification" "verified"',
            '(property "Coppr_Source" "Coppr Cloud"',
        ):
            self.assertIn(prop, lib_text)

    def test_icm42688_and_usb4105_grouping(self) -> None:
        _, _, icm_lib = build_symbol_from_cloud_part(icm_42688_p_part())
        icm_pins = {p["number"]: p for p in _parse_pin_lines(icm_lib)}
        self.assertEqual(len(icm_pins), 14)
        self.assertEqual(icm_pins["5"]["angle"], 270)  # VDDIO top
        self.assertEqual(icm_pins["8"]["angle"], 270)  # VDD top
        self.assertEqual(icm_pins["6"]["angle"], 90)   # GND bottom
        self.assertEqual(icm_pins["12"]["angle"], 0)   # AP_CS left
        self.assertEqual(icm_pins["13"]["angle"], 0)   # AP_SCL left
        self.assertEqual(icm_pins["4"]["angle"], 180)  # INT1 right

        _, _, usb_lib = build_symbol_from_cloud_part(usb4105_gf_a_part())
        self.assertIn('(property "Reference" "J"', usb_lib)
        usb_pins = {p["number"]: p for p in _parse_pin_lines(usb_lib)}
        self.assertEqual(len(usb_pins), 17)
        self.assertEqual(usb_pins["A4/B9"]["angle"], 270)  # VBUS top
        self.assertEqual(usb_pins["A1/B12"]["angle"], 90)  # GND bottom
        self.assertEqual(usb_pins["S1"]["angle"], 90)      # SHIELD bottom
        self.assertEqual(usb_pins["A5"]["angle"], 0)       # CC1 left
        self.assertEqual(usb_pins["A6"]["angle"], 180)     # DP1 right

    def test_all_kicad_electrical_pin_types_and_escaping(self) -> None:
        all_types = sorted(KICAD_PIN_TYPES)
        part = {
            "mpn": "TEST/PART:1 \"A\"",
            "manufacturer": 'ACME "Labs" \\ Co',
            "description": "Line1\nLine2 with \"quotes\" and \\slash\\",
            "pins": [
                {"pin_number": str(i + 1), "pin_name": f"P_{t}", "electrical_type": t, "signal_roles": []}
                for i, t in enumerate(all_types)
            ],
        }
        sym_name, _, lib_text = build_symbol_from_cloud_part(part)
        self.assertNotIn(":", sym_name)
        self.assertNotIn('"', sym_name)
        self.assertIn(sexpr_quote('ACME "Labs" \\ Co'), lib_text)
        self.assertIn("Line1\\nLine2", lib_text)

        pins = _parse_pin_lines(lib_text)
        emitted_types = {p["type"] for p in pins}
        self.assertEqual(emitted_types, KICAD_PIN_TYPES)
        self.assertEqual(normalize_pin_type("open-drain"), "open_collector")
        self.assertEqual(normalize_pin_type("nonsense_type"), "unspecified")

    def test_idempotent_symbol_library_merge_preserves_other_symbols(self) -> None:
        esp_name, esp_block, _ = build_symbol_from_cloud_part(esp32_s3_wroom_1_part())
        icm_name, icm_block, _ = build_symbol_from_cloud_part(icm_42688_p_part())

        lib1 = merge_symbol_into_library(None, esp_block, esp_name)
        lib2 = merge_symbol_into_library(lib1, icm_block, icm_name)
        syms2 = extract_symbols_from_library(lib2)
        self.assertEqual([s[0] for s in syms2], [esp_name, icm_name])

        # Update ESP32 description and re-merge: ICM must remain intact, count stays 2
        esp_v2 = esp32_s3_wroom_1_part()
        esp_v2["description"] = "Updated Rev 2.2 Description"
        _, esp_block_v2, _ = build_symbol_from_cloud_part(esp_v2)
        lib3 = merge_symbol_into_library(lib2, esp_block_v2, esp_name)
        syms3 = dict(extract_symbols_from_library(lib3))
        self.assertEqual(len(syms3), 2)
        self.assertIn("Updated Rev 2.2 Description", syms3[esp_name])
        self.assertEqual(syms3[icm_name], dict(syms2)[icm_name])

    def test_idempotent_sym_and_fp_lib_table_registration(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sym_table = Path(tmp) / "sym-lib-table"
            # Existing user table with custom library
            sym_table.write_text(
                '(sym_lib_table\n'
                '  (version 7)\n'
                '  (lib (name "MyCustomLib") (type "KiCad") (uri "${KIPRJMOD}/custom.kicad_sym") (options "") (descr "User lib"))\n'
                ')\n',
                encoding="utf-8",
            )
            changed1 = register_lib_table(
                sym_table, "sym_lib_table", "coppr", "${KIPRJMOD}/coppr.kicad_sym", "Coppr symbols"
            )
            self.assertTrue(changed1)
            text1 = sym_table.read_text(encoding="utf-8")
            self.assertIn('(name "MyCustomLib")', text1)
            self.assertIn('(name "coppr")', text1)

            # Second registration is a pure no-op
            changed2 = register_lib_table(
                sym_table, "sym_lib_table", "coppr", "${KIPRJMOD}/coppr.kicad_sym", "Coppr symbols"
            )
            self.assertFalse(changed2)
            self.assertEqual(sym_table.read_text(encoding="utf-8"), text1)

            # Fresh fp-lib-table creation
            fp_table = Path(tmp) / "fp-lib-table"
            self.assertTrue(
                register_lib_table(fp_table, "fp_lib_table", "coppr", "${KIPRJMOD}/coppr.pretty", "Coppr footprints")
            )
            fp_text = fp_table.read_text(encoding="utf-8")
            self.assertIn("(fp_lib_table", fp_text)
            self.assertIn("${KIPRJMOD}/coppr.pretty", fp_text)
            self.assertFalse(
                register_lib_table(fp_table, "fp_lib_table", "coppr", "${KIPRJMOD}/coppr.pretty", "Coppr footprints")
            )


if __name__ == "__main__":
    unittest.main()
