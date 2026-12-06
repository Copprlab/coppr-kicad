"""Headless unit tests for pure 2D CAD symbol & footprint preview projection."""
from __future__ import annotations

import unittest

from plugins.coppr_kicad.cad_preview import (
    BoundsMM,
    FootprintPadInput,
    RectMM,
    build_footprint_preview_scene,
    build_symbol_preview_scene,
    fit_bounds_to_viewport,
    format_mm_compact,
    nice_scale_length_mm,
    normalize_pad_shape,
    parse_raw_body_rect,
    parse_raw_pads,
)
from plugins.coppr_kicad.inspector_model import normalize_inspector_snapshot
from tests.fixtures import esp32_s3_wroom_1_part


def _so8ep_pads_raw() -> list[dict]:
    """Authentic SO-8EP / HSOIC-8 (3.9x4.9 mm, 1.27 mm pitch) land pattern with thermal pad."""
    pads = [
        {"pad_number": "1", "x_mm": -2.475, "y_mm": -1.905, "size_x_mm": 1.55, "size_y_mm": 0.60, "shape": "roundrect"},
        {"pad_number": "2", "x_mm": -2.475, "y_mm": -0.635, "size_x_mm": 1.55, "size_y_mm": 0.60, "shape": "roundrect"},
        {"pad_number": "3", "x_mm": -2.475, "y_mm": 0.635, "size_x_mm": 1.55, "size_y_mm": 0.60, "shape": "roundrect"},
        {"pad_number": "4", "x_mm": -2.475, "y_mm": 1.905, "size_x_mm": 1.55, "size_y_mm": 0.60, "shape": "roundrect"},
        {"pad_number": "5", "x_mm": 2.475, "y_mm": 1.905, "size_x_mm": 1.55, "size_y_mm": 0.60, "shape": "roundrect"},
        {"pad_number": "6", "x_mm": 2.475, "y_mm": 0.635, "size_x_mm": 1.55, "size_y_mm": 0.60, "shape": "roundrect"},
        {"pad_number": "7", "x_mm": 2.475, "y_mm": -0.635, "size_x_mm": 1.55, "size_y_mm": 0.60, "shape": "roundrect"},
        {"pad_number": "8", "x_mm": 2.475, "y_mm": -1.905, "size_x_mm": 1.55, "size_y_mm": 0.60, "shape": "roundrect"},
        {
            "pad_number": "9",
            "x_mm": 0.0,
            "y_mm": 0.0,
            "size_x_mm": 2.40,
            "size_y_mm": 3.30,
            "shape": "rect",
            "thermal_pad": True,
        },
    ]
    return pads


def _so8ep_pins_raw() -> list[dict]:
    return [
        {"number": "1", "name": "BOOT", "electrical_type": "passive", "signal_role": "boot"},
        {"number": "2", "name": "VIN", "electrical_type": "power_in", "signal_role": "power"},
        {"number": "3", "name": "EN", "electrical_type": "input", "signal_role": "enable"},
        {"number": "4", "name": "SS", "electrical_type": "passive", "signal_role": "control"},
        {"number": "5", "name": "VSENSE", "electrical_type": "input", "signal_role": "analog_in"},
        {"number": "6", "name": "COMP", "electrical_type": "output", "signal_role": "output"},
        {"number": "7", "name": "GND", "electrical_type": "power_in", "signal_role": "ground"},
        {"number": "8", "name": "SW", "electrical_type": "power_out", "signal_role": "output"},
        {"number": "9", "name": "EP", "electrical_type": "power_in", "signal_role": "thermal_pad"},
    ]


class CadPreviewTests(unittest.TestCase):
    def test_symbol_preview_grouping_grid_and_bounds(self) -> None:
        scene = build_symbol_preview_scene(
            mpn="LMR16030PDDAR",
            pins=_so8ep_pins_raw(),
            category="power.regulator",
            manufacturer="Texas Instruments",
        )
        self.assertTrue(scene.has_pins)
        self.assertEqual(scene.ref_prefix, "U")
        self.assertEqual(scene.pin_count, 9)
        self.assertAlmostEqual(scene.grid_mm, 2.54)
        self.assertIsNotNone(scene.body)
        assert scene.body is not None

        # Power pins on top, ground & EP on bottom, inputs on left, outputs on right
        by_name = {p.name: p for p in scene.pins}
        self.assertEqual(by_name["VIN"].side, "top")
        self.assertEqual(by_name["VIN"].role_tone, "power")
        self.assertEqual(by_name["GND"].side, "bottom")
        self.assertEqual(by_name["GND"].role_tone, "ground")
        self.assertEqual(by_name["EP"].side, "bottom")
        self.assertEqual(by_name["EN"].side, "left")
        self.assertEqual(by_name["COMP"].side, "right")

        # Every pin tip and body attachment must lie strictly inside scene.bounds
        for p in scene.pins:
            self.assertGreaterEqual(p.tip_x_mm, scene.bounds.min_x)
            self.assertLessEqual(p.tip_x_mm, scene.bounds.max_x)
            self.assertGreaterEqual(p.tip_y_mm, scene.bounds.min_y)
            self.assertLessEqual(p.tip_y_mm, scene.bounds.max_y)

        # Viewport projection preserves 1:1 aspect ratio and clamps cleanly inside target box
        xf = fit_bounds_to_viewport(scene.bounds, 10, 30, 320, 260, padding_px=12)
        self.assertGreater(xf.scale, 0.0)
        bx, by, bw, bh = xf.rect(scene.body)
        self.assertGreaterEqual(bx, 10.0)
        self.assertGreaterEqual(by, 30.0)
        self.assertLessEqual(bx + bw, 330.0)
        self.assertLessEqual(by + bh, 290.0)

    def test_symbol_preview_handles_large_ic_and_empty_pins(self) -> None:
        esp = esp32_s3_wroom_1_part()
        scene = build_symbol_preview_scene(
            mpn=esp["mpn"],
            pins=esp["pins"],
            category="mcu.wireless",
            manufacturer=esp["manufacturer"],
        )
        self.assertTrue(scene.has_pins)
        self.assertEqual(scene.pin_count, 41)
        self.assertEqual(scene.ref_prefix, "U")
        sides = dict(scene.group_counts)
        self.assertGreaterEqual(sides["top"], 1)
        self.assertGreaterEqual(sides["bottom"], 3)
        self.assertGreater(sides["right"], 10)

        empty = build_symbol_preview_scene(mpn="EMPTY-IC", pins=[])
        self.assertFalse(empty.has_pins)
        self.assertEqual(empty.pin_count, 0)
        self.assertEqual(empty.pins, ())
        self.assertIn("No verified pinout", empty.empty_reason)

    def test_footprint_preview_so8ep_with_thermal_pad_pin1_and_courtyard(self) -> None:
        pads = parse_raw_pads(_so8ep_pads_raw())
        self.assertEqual(len(pads), 9)
        body = parse_raw_body_rect({"length_mm": 4.9, "width_mm": 3.9, "height_mm": 1.75}, pads)
        self.assertIsNotNone(body)
        assert body is not None
        # Dual-row vertical SOIC-8: width 3.9 mm across X, length 4.9 mm along Y
        self.assertAlmostEqual(body.w, 3.9, places=2)
        self.assertAlmostEqual(body.h, 4.9, places=2)

        scene = build_footprint_preview_scene(
            package_name="HSOIC-8 (DDA)",
            pads=pads,
            body=body,
            drawing_id="DDA0008B",
            status="verified",
            open_checks=(),
        )
        self.assertTrue(scene.has_geometry)
        self.assertFalse(scene.needs_review)
        self.assertEqual(len(scene.pads), 9)
        self.assertEqual(scene.thermal_pad_count, 1)

        ep_pad = [p for p in scene.pads if p.number == "9"][0]
        self.assertTrue(ep_pad.thermal_pad)
        self.assertGreaterEqual(len(ep_pad.paste_windows), 4)
        for win in ep_pad.paste_windows:
            self.assertGreater(win.x, ep_pad.rect.x)
            self.assertLess(win.right, ep_pad.rect.right)
            self.assertGreater(win.y, ep_pad.rect.y)
            self.assertLess(win.bottom, ep_pad.rect.bottom)

        # Pin-1 dot must sit to the left of Pad 1 (away from center x=0)
        self.assertIsNotNone(scene.pin1)
        assert scene.pin1 is not None
        self.assertEqual(scene.pin1.pad_number, "1")
        pad1 = [p for p in scene.pads if p.number == "1"][0]
        self.assertTrue(pad1.is_pin1)
        self.assertLess(scene.pin1.x_mm, pad1.rect.x)

        # Courtyard strictly encloses body and all pads
        self.assertIsNotNone(scene.courtyard)
        assert scene.courtyard is not None
        self.assertLess(scene.courtyard.x, body.x)
        self.assertGreater(scene.courtyard.right, body.right)
        for p in scene.pads:
            self.assertLess(scene.courtyard.x, p.rect.x)
            self.assertGreater(scene.courtyard.right, p.rect.right)
            self.assertLess(scene.courtyard.y, p.rect.y)
            self.assertGreater(scene.courtyard.bottom, p.rect.bottom)

        # Calibrated scale bar & viewport projection stay strictly in bounds
        self.assertIsNotNone(scene.scale_bar)
        assert scene.scale_bar is not None
        self.assertIn("mm", scene.scale_bar.label)
        xf = fit_bounds_to_viewport(scene.bounds, 0, 26, 300, 260, padding_px=12)
        for p in scene.pads:
            px, py, pw, ph = xf.rect(p.rect)
            self.assertGreaterEqual(px, 0.0)
            self.assertLessEqual(px + pw, 300.0)
            self.assertGreaterEqual(py, 26.0)
            self.assertLessEqual(py + ph, 286.0)

    def test_footprint_heuristic_thermal_detection_unit_conversion_and_tht(self) -> None:
        # Without explicit thermal_pad flag, centered oversized pad 9 is auto-detected
        raw = [dict(p) for p in _so8ep_pads_raw()]
        raw[-1].pop("thermal_pad", None)
        pads = parse_raw_pads(raw)
        ep = [p for p in pads if p.number == "9"][0]
        self.assertTrue(ep.thermal_pad)

        # Through-hole pads in mil units with drill hole put label outside pad
        tht_raw = [
            {"number": "1", "x": -50, "y": 0, "width": 60, "height": 60, "shape": "circle", "drill": 32},
            {"number": "2", "x": 50, "y": 0, "width": 60, "height": 60, "shape": "oval", "drill": 32},
        ]
        tht_pads = parse_raw_pads(tht_raw, unit="mil")
        self.assertEqual(len(tht_pads), 2)
        self.assertAlmostEqual(tht_pads[0].x_mm, -1.27, places=2)
        self.assertAlmostEqual(tht_pads[0].drill_mm or 0.0, 0.813, places=2)
        scene = build_footprint_preview_scene(package_name="DIP-2", pads=tht_pads, status="needs_review")
        self.assertTrue(scene.has_geometry)
        self.assertTrue(scene.needs_review)
        self.assertFalse(scene.pads[0].label_inside)
        self.assertGreater(scene.pads[1].corner_radius_mm, 0.0)

    def test_footprint_never_fabricates_when_pads_missing_or_unpositioned(self) -> None:
        # Pads without numeric coordinates (e.g. topology-only extraction)
        topology_only = [{"number": str(i)} for i in range(1, 9)]
        self.assertEqual(parse_raw_pads(topology_only), ())

        scene = build_footprint_preview_scene(package_name="SOIC-8", pads=(), status="verified")
        self.assertFalse(scene.has_geometry)
        self.assertEqual(scene.pads, ())
        self.assertTrue(scene.needs_review)
        self.assertIsNone(scene.courtyard)
        self.assertIsNone(scene.pin1)
        self.assertIn("never fabricated", scene.empty_reason.lower())

        # Open checks force needs_review=True even if status claims verified
        valid_pads = parse_raw_pads(_so8ep_pads_raw())
        draft = build_footprint_preview_scene(
            package_name="HSOIC-8",
            pads=valid_pads,
            status="verified",
            open_checks=("Pad span tolerance +/-0.15 mm unresolved",),
        )
        self.assertTrue(draft.has_geometry)
        self.assertTrue(draft.needs_review)

    def test_snapshot_integration_and_package_bbox_inheritance(self) -> None:
        live = {
            "job": {"id": "job_preview_1", "status": "succeeded", "step": "done", "pages": 36},
            "identity": {"manufacturer": "Texas Instruments", "mpn": "LMR16030PDDAR", "category_label": "Buck Converter"},
            "pins": _so8ep_pins_raw(),
            "package_geometry": {
                "status": "done",
                "packages": [
                    {
                        "name": "HSOIC-8 (DDA)",
                        "drawing_id": "DDA0008B",
                        "status": "verified",
                        "page": 33,
                        "body": {"length_mm": 4.9, "width_mm": 3.9, "height_mm": 1.7, "pitch_mm": 1.27},
                        "pads": _so8ep_pads_raw(),
                    }
                ],
            },
            "pdf_pages": [
                {
                    "page": 33,
                    "width": 1224,
                    "height": 1584,
                    "image_asset_url": "/v1/jobs/job_preview_1/assets/pages/page_033.png",
                    "regions": [
                        {
                            "id": "reg_pkg_33",
                            "kind": "mechanical",
                            "tab": "package",
                            "bbox_norm": [0.10, 0.14, 0.90, 0.86],
                        }
                    ],
                }
            ],
        }
        snap = normalize_inspector_snapshot(live)
        self.assertEqual(len(snap.packages), 1)
        pkg = snap.packages[0]
        self.assertTrue(pkg.has_pad_geometry)
        self.assertEqual(len(pkg.pads), 9)
        self.assertEqual(pkg.bbox_norm, (0.1, 0.14, 0.9, 0.86))

        sym_scene = snap.build_symbol_preview()
        fp_scene = snap.build_footprint_preview()
        self.assertTrue(sym_scene.has_pins)
        self.assertEqual(sym_scene.pin_count, 9)
        self.assertTrue(fp_scene.has_geometry)
        self.assertFalse(fp_scene.needs_review)
        self.assertEqual(fp_scene.thermal_pad_count, 1)

    def test_helpers_scale_format_and_shape(self) -> None:
        self.assertEqual(nice_scale_length_mm(3.1), 2.5)
        self.assertEqual(nice_scale_length_mm(2.0), 2.0)
        self.assertEqual(format_mm_compact(2.0), "2")
        self.assertEqual(format_mm_compact(2.5), "2.5")
        self.assertEqual(normalize_pad_shape("round_rect"), "roundrect")
        self.assertEqual(normalize_pad_shape("obround"), "oval")
        self.assertEqual(normalize_pad_shape("round"), "circle")
        self.assertEqual(normalize_pad_shape("unknown"), "rect")
        self.assertAlmostEqual(BoundsMM(-1, -2, 3, 4).width, 4.0)
        self.assertAlmostEqual(RectMM(1, 2, 3, 4).cx, 2.5)


if __name__ == "__main__":
    unittest.main()
