"""Tests for v1.2.0 Datasheet Inspector model, coordinate projection, API asset/reverify/cache
methods, theme helpers, and cross-platform wxPython AST symbol audit."""
from __future__ import annotations

import ast
import http.server
import json
import os
import socketserver
import sys
import threading
import unittest
from pathlib import Path
from typing import Any, Dict, Tuple

from plugins.coppr_kicad.api import (
    CopprApiClient,
    CopprApiError,
    format_cache_source,
    is_cached_job,
    playground_run_url,
    validate_job_asset_path,
)
from plugins.coppr_kicad.dialog import format_cost_summary, format_job_progress
from plugins.coppr_kicad.inspector_dialog import (
    DatasheetInspectorDialog,
    format_inspector_package_tab_label,
)
from plugins.coppr_kicad.inspector_model import (
    build_agent_handoff_prompt,
    canonical_override_target,
    compute_fit_scale,
    filter_verification_items,
    format_job_cost_or_cache,
    format_spec_value,
    format_verification_detail,
    normalize_bbox,
    normalize_inspector_snapshot,
    project_bbox_to_canvas,
)
from plugins.coppr_kicad.theme import (
    PALETTE,
    escape_wx_label,
    icon_asset_path,
    semantic_tone_for_status,
)

ROOT = Path(__file__).resolve().parent.parent
PNG_1X1 = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xff\xff?"
    b"\x00\x05\xfe\x02\xfeA\xe2&\x05\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _sample_live_snapshot() -> Dict[str, Any]:
    return {
        "version": "live-v4-demo",
        "job": {
            "id": "job_9c4e1a2b8f01",
            "status": "succeeded",
            "step": "done",
            "pages": 42,
            "cached": False,
            "cache_source": None,
        },
        "cost": {
            "currency": "USD",
            "total_usd": 0.0842,
            "estimated": False,
            "breakdown": {"analysis_usd": 0.0710, "document_ocr_usd": 0.0132},
        },
        "identity": {
            "manufacturer": "Texas Instruments",
            "mpn": "TPS54331DR",
            "part_family": "power.regulator",
            "category_label": "Power Regulator",
            "models": ["TPS54331DR", "TPS54331DDA"],
            "detected_mpns": ["TPS54331DR", "TPS54331DDA"],
            "detected_packages": ["SOIC-8 (D)"],
        },
        "specs": [
            {
                "id": "spec:recommended_operating_conditions:001",
                "section": "recommended_operating_conditions",
                "parameter": "Input Voltage",
                "symbol": "VIN",
                "condition": "Operating range",
                "min": 3.5,
                "typ": None,
                "max": 28.0,
                "unit": "V",
                "page": 5,
                "bbox_norm": [0.10, 0.24, 0.90, 0.31],
                "state": "verified",
            },
            {
                "id": "spec:electrical_characteristics:002",
                "section": "electrical_characteristics",
                "parameter": "Switching Frequency",
                "symbol": "fSW",
                "condition": "TJ = 25 C",
                "min": 510,
                "typ": 570,
                "max": 630,
                "unit": "kHz",
                "page": 6,
                "bbox_norm": [0.10, 0.42, 0.90, 0.48],
                "state": "needs_review",
                "note": "Check tolerance footnote (1)",
            },
        ],
        "pins": [
            {
                "number": "1",
                "name": "BOOT",
                "electrical_type": "passive",
                "description": "Bootstrap capacitor node for high-side FET gate drive",
                "package": "SOIC-8 (D)",
                "page": 4,
                "state": "verified",
            },
            {
                "number": "2",
                "name": "VIN",
                "electrical_type": "power_in",
                "description": "Input supply voltage, 3.5 V to 28 V",
                "package": "SOIC-8 (D)",
                "page": 4,
                "state": "verified",
            },
        ],
        "verification": {
            "counts": {"verified": 84, "needs_review": 2, "withheld": 0, "rejected": 0, "pending": 0},
            "items": [
                {
                    "id": "spec:recommended_operating_conditions:001",
                    "kind": "spec_value",
                    "section": "recommended_operating_conditions",
                    "label": "Input Voltage",
                    "verdict": "verified",
                    "verified_by": "code",
                    "verified_by_label": "Deterministic code checks",
                    "page": 5,
                    "source": {
                        "page": 5,
                        "table": "p5.tbl1",
                        "table_title": "Table 6-3. Recommended Operating Conditions",
                        "printed_line": "VIN | Input voltage | 3.5 | 28 | V",
                        "value_summary": "3.5 to 28 V",
                        "bbox_norm": [0.10, 0.24, 0.90, 0.31],
                    },
                    "checks": [
                        {
                            "check": "domain.min_typ_max",
                            "status": "pass",
                            "detail": "3.5 V <= 28.0 V",
                            "formula": "min <= typ <= max",
                        },
                        {
                            "check": "table.printed",
                            "status": "pass",
                            "detail": "Tokens matched verbatim in PDF text layer",
                            "formula": "Exact token coverage",
                        },
                    ],
                    "history": [{"round": 1, "outcome": "Verified deterministically"}],
                    "detail": "All numeric and text-layer checks passed.",
                },
                {
                    "id": "spec:electrical_characteristics:002",
                    "kind": "spec_value",
                    "section": "electrical_characteristics",
                    "label": "Switching Frequency",
                    "verdict": "needs_review",
                    "verified_by_label": "Open verification check — review source",
                    "page": 6,
                    "source": {
                        "page": 6,
                        "table": "p6.tbl1",
                        "table_title": "Table 6-5. Electrical Characteristics",
                        "printed_line": "fSW | Switching frequency | 510 | 570 | 630 | kHz",
                        "value_summary": "510 / 570 / 630 kHz",
                        "bbox_norm": [0.10, 0.42, 0.90, 0.48],
                    },
                    "checks": [
                        {
                            "check": "table.footnote",
                            "status": "needs_review",
                            "detail": "Footnote (1) applies across -40 C to 125 C",
                            "formula": "Condition scope check",
                        }
                    ],
                    "history": [{"round": 1, "outcome": "Flagged footnote condition"}],
                    "detail": "Footnote (1) condition requires confirmation.",
                },
                {
                    "id": "pin:2",
                    "kind": "pin",
                    "label": "VIN",
                    "verdict": "verified",
                    "verified_by_label": "Deterministic code checks",
                    "page": 4,
                    "source": {
                        "page": 4,
                        "table": "p4.tbl1",
                        "table_title": "Table 5-1. Pin Functions",
                        "pin_number": "2",
                        "bbox_norm": [0.08, 0.30, 0.92, 0.36],
                    },
                    "checks": [],
                    "history": [],
                },
            ],
        },
        "package_geometry": {
            "status": "done",
            "packages": [
                {
                    "name": "SOIC-8 (D)",
                    "drawing_id": "MPBG089A",
                    "kind": "package_geometry",
                    "page": 39,
                    "crop_asset_url": "/v1/jobs/job_9c4e1a2b8f01/assets/package_geometry/soic8.png",
                    "status": "verified",
                    "body": {"length_mm": 4.9, "width_mm": 3.9, "height_mm": 1.75, "pitch_mm": 1.27},
                    "pads": [{"number": str(i)} for i in range(1, 9)],
                    "terminal_count": 8,
                    "open_checks": [],
                    "note": "Land pattern matches IPC-7351B and datasheet p. 39",
                }
            ],
        },
        "pdf_pages": [
            {
                "page": 4,
                "width": 1224,
                "height": 1584,
                "image_asset_url": "/v1/jobs/job_9c4e1a2b8f01/assets/pages/page_004.png",
                "regions": [],
            },
            {
                "page": 5,
                "width": 1224,
                "height": 1584,
                "image_asset_url": "/v1/jobs/job_9c4e1a2b8f01/assets/pages/page_005.png",
                "regions": [],
            },
        ],
    }


class InspectorAndApiV12Tests(unittest.TestCase):
    def test_validate_job_asset_path_security_boundary(self) -> None:
        # Valid relative and same-job prefixed paths
        self.assertEqual(
            validate_job_asset_path("job_abc", "pages/page_001.png"),
            "pages/page_001.png",
        )
        self.assertEqual(
            validate_job_asset_path("job_abc", "/v1/jobs/job_abc/assets/pages/page_001.png"),
            "pages/page_001.png",
        )
        self.assertEqual(
            validate_job_asset_path("job_abc", "verification/evidence/item_1.table.png"),
            "verification/evidence/item_1.table.png",
        )

        # Reject traversal, absolute/external URLs, cross-job paths, disallowed dirs & extensions
        bad_paths = [
            "",
            "../secret.png",
            "pages/../../etc/passwd.png",
            "pages\\page_001.png",
            "pages/page_001.png\x00.txt",
            "https://evil.example/pages/page_001.png",
            "http://127.0.0.1/pages/page_001.png",
            "//evil.example/pages/page_001.png",
            "file:///etc/passwd.png",
            "/v1/jobs/other_job/assets/pages/page_001.png",
            "/etc/passwd.png",
            "C:/Windows/win.png",
            "logs/worker.png",
            "pages/page_001.json",
            "pages/page_001.png?foo=bar",
            "page_001.png",
        ]
        for bad in bad_paths:
            with self.subTest(bad=bad):
                with self.assertRaises(CopprApiError) as ctx:
                    validate_job_asset_path("job_abc", bad)
                self.assertEqual(ctx.exception.reason, "invalid_asset_path")

    def test_playground_url_and_cached_formatting(self) -> None:
        self.assertEqual(
            playground_run_url("job_9c4e1a2b8f01"),
            "https://copprlab.com/console/playground/runs/job_9c4e1a2b8f01",
        )
        self.assertEqual(
            playground_run_url("job_123", console_url="https://staging.copprlab.com/console///"),
            "https://staging.copprlab.com/console/playground/runs/job_123",
        )
        with self.assertRaises(ValueError):
            playground_run_url("   ")

        cached_job = {
            "id": "job_cached_1",
            "status": "succeeded",
            "step": "done",
            "cached": True,
            "cache_source": "coppr_cloud",
            "cost": {"total_usd": 0.0},
        }
        self.assertTrue(is_cached_job(cached_job))
        self.assertEqual(format_cache_source("coppr_cloud"), "Coppr Cloud")
        self.assertEqual(format_cache_source("parse_cache"), "Parse Cache")
        self.assertEqual(format_job_cost_or_cache(cached_job, verbose=True), "CACHED ($0.00 · Coppr Cloud)")
        self.assertEqual(format_job_cost_or_cache(cached_job, verbose=False), "CACHED ($0.00)")
        self.assertEqual(format_cost_summary(None, cached=True, cache_source="parse_cache"), "CACHED ($0.00 · Parse Cache)")
        pct, line = format_job_progress(cached_job)
        self.assertEqual(pct, 100)
        self.assertIn("CACHED ($0.00 · Coppr Cloud)", line)

    def test_api_asset_bytes_reverify_and_cached_submit_integration(self) -> None:
        calls: Dict[str, int] = {"reverify": 0, "assets": 0}

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                pass

            def do_GET(self) -> None:  # noqa: N802
                if self.headers.get("Authorization") != "Bearer cpr_valid_key":
                    self.send_response(401)
                    self.end_headers()
                    return
                if self.path == "/v1/jobs/job_9c4e1a2b8f01/assets/pages/page_005.png":
                    calls["assets"] += 1
                    self.send_response(200)
                    self.send_header("Content-Type", "image/png")
                    self.send_header("Content-Length", str(len(PNG_1X1)))
                    self.end_headers()
                    self.wfile.write(PNG_1X1)
                    return
                if self.path == "/v1/jobs/job_9c4e1a2b8f01/live":
                    raw = json.dumps(_sample_live_snapshot()).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("ETag", '"live-v4-demo"')
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self) -> None:  # noqa: N802
                cl = int(self.headers.get("Content-Length") or 0)
                _ = self.rfile.read(cl)
                if self.path == "/v1/jobs/job_9c4e1a2b8f01/reverify":
                    calls["reverify"] += 1
                    raw = json.dumps({
                        "job_id": "job_9c4e1a2b8f01",
                        "status": "running",
                        "step": "reverify",
                        "status_url": "/v1/jobs/job_9c4e1a2b8f01",
                    }).encode("utf-8")
                    self.send_response(202)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                if self.path == "/v1/jobs":
                    raw = json.dumps({
                        "job_id": "job_cached_99",
                        "status": "succeeded",
                        "status_url": "/v1/jobs/job_cached_99",
                        "cached": True,
                        "cache_source": "coppr_cloud",
                        "cached_revision_id": 9002,
                    }).encode("utf-8")
                    self.send_response(202)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                self.send_response(404)
                self.end_headers()

        srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            client = CopprApiClient(f"http://127.0.0.1:{port}", "cpr_valid_key", max_retries=0)
            etag, live = client.get_job_live("job_9c4e1a2b8f01")
            self.assertEqual(etag, '"live-v4-demo"')
            self.assertIsNotNone(live)

            png = client.get_job_asset_bytes(
                "job_9c4e1a2b8f01",
                "/v1/jobs/job_9c4e1a2b8f01/assets/pages/page_005.png",
            )
            self.assertEqual(png, PNG_1X1)
            self.assertEqual(calls["assets"], 1)

            rev = client.reverify_job("job_9c4e1a2b8f01")
            self.assertEqual(rev["step"], "reverify")
            self.assertEqual(calls["reverify"], 1)

            accepted = client.submit_job_url(
                datasheet_url="https://example.com/tps54331.pdf",
                manufacturer="Texas Instruments",
                mpn="TPS54331DR",
            )
            self.assertTrue(is_cached_job(accepted))
            self.assertEqual(accepted["cache_source"], "coppr_cloud")
        finally:
            srv.shutdown()
            srv.server_close()

    def test_inspector_snapshot_normalization_and_bbox_projection(self) -> None:
        snap = normalize_inspector_snapshot(_sample_live_snapshot())
        self.assertEqual(snap.mpn, "TPS54331DR")
        self.assertEqual(snap.manufacturer, "Texas Instruments")
        self.assertEqual(snap.verified_count, 84)
        self.assertEqual(snap.needs_review_count, 2)
        self.assertEqual(len(snap.specs), 2)
        self.assertEqual(snap.specs[0].page, 5)
        self.assertEqual(snap.specs[0].bbox_norm, (0.1, 0.24, 0.9, 0.31))
        self.assertIn("Table 6-3", snap.specs[0].citation)

        # Pin #2 inherits bbox_norm & table citation from matching verification pin item!
        pin2 = [p for p in snap.pins if p.number == "2"][0]
        self.assertEqual(pin2.bbox_norm, (0.08, 0.3, 0.92, 0.36))
        self.assertIn("Table 5-1", pin2.citation)

        # Package & Orderables
        self.assertEqual(len(snap.packages), 1)
        self.assertEqual(snap.packages[0].status, "verified")
        self.assertEqual(snap.packages[0].pad_count, 8)
        self.assertEqual(len(snap.orderables), 2)
        self.assertEqual(snap.page_numbers(), [4, 5])

        # Verification filtering & detail formatting
        self.assertEqual(len(filter_verification_items(snap.verification_items, "all")), 3)
        self.assertEqual(len(filter_verification_items(snap.verification_items, "verified")), 2)
        self.assertEqual(len(filter_verification_items(snap.verification_items, "needs_review")), 1)
        self.assertEqual(len(filter_verification_items(snap.verification_items, "failed")), 0)

        detail = format_verification_detail(snap.verification_items[0])
        self.assertIn("VERIFIED", detail)
        self.assertIn("Table 6-3", detail)
        self.assertIn("min <= typ <= max", detail)
        self.assertIn("Round 1: Verified deterministically", detail)

        # Coordinate projection & fit scale math
        self.assertEqual(normalize_bbox([60, 100, 300, 200], 600, 800), (0.1, 0.125, 0.5, 0.25))
        self.assertEqual(normalize_bbox({"x0": 0.2, "y0": 0.1, "x1": 0.8, "y1": 0.3}), (0.2, 0.1, 0.8, 0.3))
        self.assertIsNone(normalize_bbox([0.5, 0.5, 0.5, 0.6]))

        scale = compute_fit_scale(1200, 1600, 648, 848, padding=24)
        self.assertAlmostEqual(scale, 0.5, places=4)

        bx, by, bw, bh = project_bbox_to_canvas((0.1, 0.25, 0.9, 0.5), 40, 20, 500, 800)
        self.assertEqual((bx, by, bw, bh), (90, 220, 400, 200))

        # Edge clamp for tiny box near bottom-right corner
        cx, cy, cw, ch = project_bbox_to_canvas((0.995, 0.995, 1.0, 1.0), 10, 10, 200, 200, min_px=10)
        self.assertGreaterEqual(cw, 10)
        self.assertGreaterEqual(ch, 10)
        self.assertLessEqual(cx + cw, 210)
        self.assertLessEqual(cy + ch, 210)

        self.assertEqual(format_spec_value({"min": 3.0, "typ": 3.3, "max": 3.6, "unit": "V"}), "min 3 / typ 3.3 / max 3.6 V")

    def test_theme_helpers_and_wx_symbol_audit(self) -> None:
        self.assertTrue(icon_asset_path().is_file())
        self.assertEqual(escape_wx_label("Symbol & Footprint"), "Symbol && Footprint")
        self.assertEqual(semantic_tone_for_status("verified"), "green")
        self.assertEqual(semantic_tone_for_status("cached"), "teal")
        self.assertEqual(semantic_tone_for_status("org_override"), "indigo")
        self.assertEqual(semantic_tone_for_status("ORG OVERRIDE"), "indigo")
        self.assertNotEqual(semantic_tone_for_status("org_override"), "green")
        self.assertEqual(semantic_tone_for_status("needs_review"), "bronze")
        self.assertEqual(semantic_tone_for_status("do_not_fab"), "crimson")
        self.assertIn("copper_accent", PALETTE)
        self.assertIn("indigo_fg", PALETTE)
        self.assertIn("indigo_bg", PALETTE)
        self.assertIn("dark_indigo_bg", PALETTE)
        self.assertIn("dark_indigo_fg", PALETTE)

        # Static AST audit: collect every wx.<ATTR> referenced across plugins/coppr_kicad/*.py
        pkg_dir = ROOT / "plugins" / "coppr_kicad"
        used_wx_attrs: set = set()
        for py_file in sorted(pkg_dir.glob("*.py")):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "wx":
                    used_wx_attrs.add(node.attr)

        # Must include core v1.2.0 split-inspector & theme symbols
        for expected in (
            "SplitterWindow",
            "ScrolledWindow",
            "AutoBufferedPaintDC",
            "GraphicsContext",
            "StaticBitmap",
            "BG_STYLE_PAINT",
            "SP_LIVE_UPDATE",
            "IMAGE_QUALITY_HIGH",
            "SpinCtrl",
            "TheClipboard",
            "TextDataObject",
            "PENSTYLE_SHORT_DASH",
            "NullGraphicsBrush",
            "NullGraphicsPen",
            "EVT_NOTEBOOK_PAGE_CHANGED",
        ):
            self.assertIn(expected, used_wx_attrs)

        # If running inside KiCad (real wxPython available), verify EVERY SINGLE wx.<ATTR> exists!
        try:
            import wx as real_wx  # type: ignore[import-not-found]
        except ImportError:
            real_wx = None

        if real_wx is not None:
            missing = sorted(attr for attr in used_wx_attrs if not hasattr(real_wx, attr))
            self.assertEqual(missing, [], f"Missing wxPython symbols on wx {real_wx.__version__}: {missing}")

    def test_org_override_provenance_stale_warning_and_agent_handoff_prompt(self) -> None:
        live = _sample_live_snapshot()
        live["job"]["cached_revision_id"] = 311

        org_overrides_resp = {
            "organization_id": "11111111-1111-4111-8111-111111111111",
            "mpn": "TPS54331DR",
            "count": 2,
            "overrides": [
                {
                    "id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
                    "mpn": "TPS54331DR",
                    "target_kind": "spec",
                    "target_key": "spec:electrical_characteristics:002",
                    "override_value": {"min": 510, "typ": 570, "max": 630, "unit": "kHz"},
                    "cited_page": 6,
                    "datasheet_quote": "fSW | Switching frequency | 510 | 570 | 630 | kHz (TJ = 25 C)",
                    "reason": "Verified against Table 6-5 footnote (1) on datasheet p. 6",
                    "resolved_by_type": "agent",
                    "resolved_by_label": "claude-code",
                    "base_part_revision_id": 299,  # older than rev 311 -> stale!
                },
                {
                    "id": "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
                    "mpn": "TPS54331DR",
                    "target_kind": "pin",
                    "target_key": "2",
                    "override_value": {"pin_name": "VIN", "electrical_type": "power_in"},
                    "cited_page": 4,
                    "datasheet_quote": "Pin 2 | VIN | Power | 3.5 V to 28 V input supply",
                    "reason": "Confirmed VIN pin type on p. 4",
                    "resolved_by_type": "user",
                    "resolved_by_label": "alice@acme.test",
                    "base_part_revision_id": 311,  # matches rev 311 -> fresh
                },
            ],
        }

        snap = normalize_inspector_snapshot(live, org_overrides=org_overrides_resp)
        self.assertEqual(snap.org_override_count, 2)
        self.assertEqual(snap.cloud_revision_id, 311)

        # Switching frequency item gets ORG OVERRIDE display status while base verdict stays needs_review!
        fsw_item = [it for it in snap.verification_items if it.item_id == "spec:electrical_characteristics:002"][0]
        self.assertEqual(fsw_item.verdict, "needs_review")
        self.assertEqual(fsw_item.effective_status, "org_override")
        self.assertEqual(fsw_item.display_status, "ORG OVERRIDE")
        self.assertIsNotNone(fsw_item.org_override)
        assert fsw_item.org_override is not None
        self.assertTrue(fsw_item.org_override.stale_against_cloud_revision)

        # Matching spec row and pin row also carry org_override without mutating Coppr base status
        fsw_spec = [s for s in snap.specs if s.item_id == "spec:electrical_characteristics:002"][0]
        self.assertEqual(fsw_spec.status, "needs_review")
        self.assertEqual(fsw_spec.effective_status, "org_override")
        self.assertEqual(fsw_spec.display_status, "ORG OVERRIDE")

        pin2 = [p for p in snap.pins if p.number == "2"][0]
        self.assertEqual(pin2.status, "verified")
        self.assertEqual(pin2.effective_status, "org_override")
        self.assertIsNotNone(pin2.org_override)
        assert pin2.org_override is not None
        self.assertFalse(pin2.org_override.stale_against_cloud_revision)

        # Filter modes keep ORG OVERRIDE distinct from Coppr VERIFIED and NEEDS REVIEW
        self.assertEqual(len(filter_verification_items(snap.verification_items, "org_override")), 2)
        self.assertEqual(len(filter_verification_items(snap.verification_items, "verified")), 1)
        self.assertEqual(len(filter_verification_items(snap.verification_items, "needs_review")), 0)
        self.assertEqual(len(filter_verification_items(snap.verification_items, "all")), 3)

        # format_verification_detail includes ORG OVERRIDE provenance, quote, resolver, and stale notice
        detail = format_verification_detail(fsw_item)
        self.assertIn("[ORG OVERRIDE]", detail)
        self.assertIn("Coppr Cloud Base Status: NEEDS REVIEW", detail)
        self.assertIn("Resolved By: agent (claude-code)", detail)
        self.assertIn("Cited Datasheet Page: Page 6", detail)
        self.assertIn("fSW | Switching frequency | 510 | 570 | 630 | kHz (TJ = 25 C)", detail)
        self.assertIn("Verified against Table 6-5 footnote (1)", detail)
        self.assertIn("STALE REVISION WARNING", detail)
        self.assertIn("rev #299", detail)

        # canonical_override_target + build_agent_handoff_prompt
        self.assertEqual(canonical_override_target(fsw_item), ("spec", "spec:electrical_characteristics:002"))
        prompt = build_agent_handoff_prompt(snap, fsw_item, pdf_path="/datasheets/tps54331.pdf")
        self.assertIn("TPS54331DR", prompt)
        self.assertIn("Texas Instruments", prompt)
        self.assertIn("Target Kind: spec", prompt)
        self.assertIn("Target Key: spec:electrical_characteristics:002", prompt)
        self.assertIn("Page 6", prompt)
        self.assertIn("/datasheets/tps54331.pdf", prompt)
        self.assertIn("table.footnote", prompt)
        self.assertIn("coppr_set_org_override", prompt)
        self.assertIn(".kicad_sym", prompt)
        self.assertIn(".kicad_mod", prompt)
        self.assertIn("Do NOT attempt to mutate global Coppr Cloud", prompt)

    def test_inspector_package_tab_label_avoids_wx_mnemonic_ambiguity(self) -> None:
        self.assertEqual(format_inspector_package_tab_label(), "Package / Footprint")
        self.assertEqual(format_inspector_package_tab_label(0), "Package / Footprint (0)")
        self.assertEqual(format_inspector_package_tab_label(2), "Package / Footprint (2)")
        self.assertNotIn("&", format_inspector_package_tab_label(1))

    def test_inspector_dialog_splitter_sash_and_tab_label_under_wx(self) -> None:
        try:
            import wx as real_wx  # type: ignore[import-not-found]
        except ImportError:
            self.skipTest("wxPython not installed in headless test environment")
        if DatasheetInspectorDialog is None:
            self.skipTest("DatasheetInspectorDialog unavailable without wxPython")
        if sys.platform.startswith("linux") and not os.environ.get("DISPLAY"):
            self.skipTest("No X11 DISPLAY available for wx GUI test")

        created_app = False
        app = real_wx.GetApp()
        if app is None:
            app = real_wx.App(False)
            created_app = True
        prev_assert_mode = app.GetAssertMode()
        app.SetAssertMode(real_wx.APP_ASSERT_EXCEPTION)

        live = _sample_live_snapshot()
        # Keep page asset URLs blank so the test stays 100% offline.
        live["pdf_pages"] = [
            {"page": 4, "width": 920, "height": 1190, "image_asset_url": "", "regions": []},
            {"page": 5, "width": 920, "height": 1190, "image_asset_url": "", "regions": []},
        ]
        insp = DatasheetInspectorDialog(
            None,
            api_client_factory=lambda: None,  # type: ignore[return-value]
            job_id="job_9c4e1a2b8f01",
            job_meta={"id": "job_9c4e1a2b8f01", "mpn": "TPS54331DR", "status": "succeeded"},
            initial_live=live,
        )
        try:
            # Initial open must honor the ~46%/54% split (~585 px left, >=600 px right workbench)
            init_sash = insp._splitter.GetSashPosition()
            init_w1 = insp._splitter.GetWindow1().GetSize().GetWidth()
            init_w2 = insp._splitter.GetWindow2().GetSize().GetWidth()
            self.assertGreaterEqual(init_sash, 540, f"Unexpected initial sash: {init_sash}")
            self.assertLessEqual(init_sash, 620, f"Initial sash crushed right pane: {init_sash}")
            self.assertGreaterEqual(init_w1, 540)
            self.assertGreaterEqual(init_w2, 600, f"Right workbench pane crushed to {init_w2} px")

            # Package / Footprint tab must render identically on MSW & GTK3 without '&' mnemonic quirks
            pkg_tab_text = insp._nb.GetPageText(3)
            self.assertEqual(pkg_tab_text, "Package / Footprint (1)")
            self.assertNotIn("&", pkg_tab_text)

            # Resizing the dialog should move the sash smoothly via SetSashGravity(0.46)
            insp.SetSize((1500, 900))
            insp.Layout()
            grown_sash = insp._splitter.GetSashPosition()
            grown_w2 = insp._splitter.GetWindow2().GetSize().GetWidth()
            self.assertGreater(grown_sash, init_sash + 40)
            self.assertGreaterEqual(grown_w2, 720)

            insp.SetSize((1000, 700))
            insp.Layout()
            shrunk_sash = insp._splitter.GetSashPosition()
            shrunk_w2 = insp._splitter.GetWindow2().GetSize().GetWidth()
            self.assertLess(shrunk_sash, init_sash - 40)
            self.assertGreaterEqual(shrunk_w2, 460)
        finally:
            insp.Destroy()
            app.SetAssertMode(prev_assert_mode)
            if created_app:
                app.Destroy()


if __name__ == "__main__":
    unittest.main()
