"""Integration tests for CopprApiClient against a real local mock HTTP server
implementing exact service/app.py routes, auth, headers, and error envelopes."""
from __future__ import annotations

import http.server
import json
import socketserver
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any, Dict, List
from urllib.parse import parse_qs, unquote, urlparse
import uuid

from plugins.coppr_kicad.api import CopprApiClient, CopprApiError
from tests.fixtures import (
    build_sample_export_zip,
    esp32_s3_wroom_1_part,
    icm_42688_p_part,
    sample_pcb_review_api_result_json,
)

VALID_KEY = "cpr_testkey_valid_0000000000000000000000000000000"
REVOKED_KEY = "cpr_testkey_revoked_00000000000000000000000000000"
READ_ONLY_KEY = "cpr_testkey_readonly_0000000000000000000000000000"
NO_CREDITS_KEY = "cpr_testkey_nocredits_000000000000000000000000000"
QUOTA_KEY = "cpr_testkey_quota_0000000000000000000000000000000"


class _MockCopprState:
    def __init__(self) -> None:
        self.parts = {
            "ESP32-S3-WROOM-1": esp32_s3_wroom_1_part(),
            "ICM-42688-P": icm_42688_p_part(),
        }
        self.jobs: Dict[str, Dict[str, Any]] = {
            "job1234567890abcdef": {
                "id": "job1234567890abcdef",
                "status": "succeeded",
                "step": "done",
                "steps": ["ingest", "extract", "figures", "verify", "package_geometry"],
                "manufacturer": "Taiyo Yuden",
                "mpn": "NRS4018T2R2MDGJ",
                "category": "passive.inductor.power",
                "source_filename": "NRS4018T2R2MDGJ.pdf",
                "pages": 4,
                "created_at": "2026-12-03T17:30:00Z",
                "finished_at": "2026-12-03T18:00:00Z",
                "progress": {"fraction": 1.0, "estimated_seconds_remaining": 0, "basis": "done"},
                "completed_steps": [
                    {"step": "ingest", "seconds": 12.0},
                    {"step": "verify", "seconds": 8.0},
                ],
                "events": [{"at": "2026-12-03T17:59:00Z", "step": "verify", "text": "verified 12 specs"}],
                "cost": {
                    "currency": "USD",
                    "total_usd": 0.1425,
                    "cost_usd_raw": 0.1425,
                    "complete": True,
                    "estimated": False,
                    "chargeable": True,
                    "breakdown": {"analysis_usd": 0.1200, "document_ocr_usd": 0.0225},
                    "metrics": {"analysis_calls": 9, "ocr_calls": 4, "ocr_seconds": 18.2, "tokens_in": 45000, "tokens_cached": 12000, "tokens_out": 3200},
                },
                "result_url": "/v1/jobs/job1234567890abcdef/result",
                "export_url": "/v1/jobs/job1234567890abcdef/export",
            },
            "job_running_001": {
                "id": "job_running_001",
                "status": "running",
                "step": "verify",
                "steps": ["ingest", "extract", "figures", "verify", "package_geometry"],
                "manufacturer": "Espressif",
                "mpn": "ESP32-C6",
                "pages": 32,
                "created_at": "2026-12-03T18:05:00Z",
                "progress": {"fraction": 0.65, "estimated_seconds_remaining": 90, "basis": "pages"},
                "completed_steps": [{"step": "ingest", "seconds": 25.0}],
                "events": [{"at": "2026-12-03T18:06:00Z", "step": "extract", "text": "found 14 tables"}],
                "cost": {"currency": "USD", "total_usd": 0.08, "cost_usd_raw": 0.08, "complete": True, "estimated": True, "chargeable": False, "breakdown": {"analysis_usd": 0.06, "document_ocr_usd": 0.02}, "metrics": {}},
            },
        }
        self.transient_503_remaining = 0
        self.post_jobs_count = 0
        self.post_reviews_count = 0
        self.last_multipart_body = b""
        self.last_review_multipart_body = b""
        self.export_zip = build_sample_export_zip(draft_footprint=False, include_kicad=True)
        self.org_overrides: Dict[tuple, Dict[str, Any]] = {}
        self.review_result_doc = sample_pcb_review_api_result_json()
        self.reviews: Dict[str, Dict[str, Any]] = {
            "rev_a1b2c3d4e5f6789012345678": {
                "review_id": "rev_a1b2c3d4e5f6789012345678",
                "id": "rev_a1b2c3d4e5f6789012345678",
                "status": "succeeded",
                "step": "done",
                "progress": {"step": "done", "fraction": 1.0, "message": "Review complete"},
                "mode": "full",
                "board_name": "sensor_node_rev_a",
                "verdict": "fix_before_fab",
                "counts": self.review_result_doc["counts"],
                "hosted_report": self.review_result_doc["hosted_report"],
                "error": None,
                "created_at": "2026-12-04T04:00:00+00:00",
                "cost": {"currency": "USD", "total_usd": 0.05, "cost_usd_raw": 0.05, "complete": True, "estimated": False, "chargeable": True, "breakdown": {"analysis_usd": 0.05, "document_ocr_usd": 0.0}, "metrics": {}},
                "poll_url": "/v1/reviews/rev_a1b2c3d4e5f6789012345678",
                "result_url": "/v1/reviews/rev_a1b2c3d4e5f6789012345678/result",
            },
            "rev_running_001": {
                "review_id": "rev_running_001",
                "id": "rev_running_001",
                "status": "running",
                "step": "analyzing",
                "progress": {"step": "analyzing", "fraction": 0.4, "message": "Running Coppr PCB design review checks"},
                "mode": "deterministic",
                "board_name": "carrier_v2",
                "verdict": None,
                "counts": None,
                "hosted_report": None,
                "error": None,
                "created_at": "2026-12-04T04:10:00+00:00",
                "cost": {"currency": "USD", "total_usd": 0.0, "cost_usd_raw": 0.0, "complete": True, "estimated": True, "chargeable": False, "breakdown": {"analysis_usd": 0.0, "document_ocr_usd": 0.0}, "metrics": {}},
                "poll_url": "/v1/reviews/rev_running_001",
                "result_url": None,
            },
        }


def _make_handler(state: _MockCopprState):
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            pass

        def _send_json(self, status: int, body: Any, headers: Dict[str, str] | None = None) -> None:
            raw = json.dumps(body).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(raw)

        def _check_auth(self, scope: str) -> str | None:
            auth = self.headers.get("Authorization", "")
            token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
            if token == REVOKED_KEY:
                self._send_json(401, {"detail": "key is revoked", "reason": "revoked"})
                return None
            if token not in (VALID_KEY, READ_ONLY_KEY, NO_CREDITS_KEY, QUOTA_KEY):
                self._send_json(401, {"detail": "a valid API key is required", "reason": "invalid"})
                return None
            if token == READ_ONLY_KEY and scope == "jobs:write":
                self._send_json(403, {"detail": "this key does not have the jobs:write scope", "reason": "insufficient_scope"})
                return None
            return token

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)

            if path == "/health":
                if state.transient_503_remaining > 0:
                    state.transient_503_remaining -= 1
                    self._send_json(503, {"detail": "starting up", "reason": "catalogue_unavailable"})
                    return
                self._send_json(200, {"status": "ok", "version": "0.1.0", "workers": 2})
                return

            if path == "/v1/overrides":
                if not self._check_auth("parts:read"):
                    return
                mpn_q = (qs.get("mpn") or [""])[0].strip().upper()
                rows = [
                    r for r in state.org_overrides.values()
                    if not mpn_q or r["mpn"].upper() == mpn_q
                ]
                self._send_json(200, {"organization_id": "11111111-1111-4111-8111-111111111111", "mpn": mpn_q or None, "overrides": rows, "count": len(rows)})
                return

            if path.startswith("/v1/parts/") and path.endswith("/overrides"):
                if not self._check_auth("parts:read"):
                    return
                parts_seg = path.strip("/").split("/")
                if len(parts_seg) == 4:
                    mpn_p = unquote(parts_seg[2]).strip()
                    rows = [r for r in state.org_overrides.values() if r["mpn"].upper() == mpn_p.upper()]
                    self._send_json(200, {"organization_id": "11111111-1111-4111-8111-111111111111", "mpn": mpn_p, "overrides": rows, "count": len(rows)})
                    return

            if path == "/v1/parts":
                if not self._check_auth("parts:read"):
                    return
                mpn = (qs.get("mpn") or [""])[0]
                part = state.parts.get(mpn)
                if not part:
                    self._send_json(404, {"detail": f"no published part {mpn!r}", "reason": "not_found"})
                    return
                self._send_json(200, part)
                return

            if path == "/v1/jobs":
                if not self._check_auth("jobs:write"):
                    return
                jobs_list = list(state.jobs.values())
                self._send_json(200, {"jobs": jobs_list, "count": len(jobs_list)})
                return

            if path.startswith("/v1/jobs/"):
                if not self._check_auth("jobs:write"):
                    return
                parts = path.strip("/").split("/")
                job_id = parts[2]
                job = state.jobs.get(job_id)
                if not job:
                    self._send_json(404, {"detail": "no such job for this key", "reason": "not_found"})
                    return
                if len(parts) == 3:
                    self._send_json(200, job)
                    return
                sub = parts[3]
                if sub == "cost":
                    self._send_json(200, {"job_id": job_id, "status": job["status"], "cost": job["cost"]})
                    return
                if sub == "live":
                    etag = '"live-v1-abc"'
                    if self.headers.get("If-None-Match") == etag:
                        self.send_response(304)
                        self.send_header("ETag", etag)
                        self.end_headers()
                        return
                    self._send_json(
                        200,
                        {
                            "version": "live-v1-abc",
                            "job": {"id": job_id, "status": job["status"], "step": job["step"]},
                            "cost": job["cost"],
                            "specs": [{"parameter": "Inductance"}],
                            "pins": [{"number": "1"}, {"number": "2"}],
                            "verification": {"summary": {"verified": 12, "needs_review": 0, "withheld": 0}},
                        },
                        headers={"ETag": etag},
                    )
                    return
                if sub == "result":
                    if job["status"] != "succeeded":
                        self._send_json(409, {"detail": f"the job is {job['status']}", "reason": "job_not_finished"})
                        return
                    self._send_json(
                        200,
                        {
                            "schema": "copper-parser-api-result/v1",
                            "mpn": job["mpn"],
                            "manufacturer": job["manufacturer"],
                            "labels": {"verified": 12},
                            "spec_values": [],
                            "pins": [{"number": "1", "name": "1", "status": "verified"}],
                            "orderables": [],
                            "packages": [],
                            "note": "verified",
                        },
                    )
                    return
                if sub == "export":
                    if job["status"] != "succeeded":
                        self._send_json(409, {"detail": f"the job is {job['status']}", "reason": "job_not_finished"})
                        return
                    data = state.export_zip
                    self.send_response(200)
                    self.send_header("Content-Type", "application/zip")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return

            if path == "/v1/reviews":
                if not self._check_auth("jobs:write"):
                    return
                items = list(state.reviews.values())
                self._send_json(200, {"reviews": items, "count": len(items)})
                return

            if path.startswith("/v1/reviews/"):
                if not self._check_auth("jobs:write"):
                    return
                parts = path.strip("/").split("/")
                rid = parts[2]
                rev = state.reviews.get(rid)
                if not rev:
                    self._send_json(404, {"detail": "no such review for this organization or key", "reason": "not_found"})
                    return
                if len(parts) == 3:
                    self._send_json(200, rev)
                    return
                if parts[3] == "result":
                    if rev["status"] != "succeeded":
                        self._send_json(409, {"detail": f"the review is {rev['status']}", "reason": "review_not_finished"})
                        return
                    self._send_json(200, state.review_result_doc)
                    return

            self._send_json(404, {"detail": "not found", "reason": "not_found"})

        def do_POST(self) -> None:  # noqa: N802
            cl = self.headers.get("Content-Length")
            if cl is None or not cl.isdigit():
                self._send_json(411, {"detail": "a request body needs its Content-Length", "reason": "length_required"})
                return
            raw = self.rfile.read(int(cl))
            path = urlparse(self.path).path

            if path == "/v1/search":
                if not self._check_auth("parts:read"):
                    return
                body = json.loads(raw.decode("utf-8"))
                cat = body.get("category")
                rows: List[Dict[str, Any]] = []
                for p in state.parts.values():
                    if not cat or any(c["category_code"].startswith(cat) for c in p["categories"]):
                        rows.append({
                            "mpn": p["mpn"],
                            "manufacturer": p["manufacturer"],
                            "description": p["description"],
                            "lifecycle_status": p["lifecycle_status"],
                            "revision_id": p["revision"]["id"],
                            "categories": p["categories"],
                            "evaluation": [],
                        })
                self._send_json(200, {"count": len(rows), "results": rows})
                return

            if path == "/v1/requirements/validate":
                if not self._check_auth("parts:read"):
                    return
                body = json.loads(raw.decode("utf-8"))
                reqs = body.get("requirements") or []
                self._send_json(
                    200,
                    {
                        "valid": True,
                        "requirement_count": len(reqs),
                        "invalid_count": 0,
                        "requirements": [],
                        "schema_version": "1",
                    },
                )
                return

            if path == "/v1/jobs":
                state.post_jobs_count += 1
                token = self._check_auth("jobs:write")
                if not token:
                    return
                if token == NO_CREDITS_KEY:
                    self._send_json(
                        402,
                        {"detail": "this parse needs a hold of $1.20; the balance is $0.10", "reason": "insufficient_credits"},
                    )
                    return
                if token == QUOTA_KEY:
                    self._send_json(
                        429,
                        {"detail": "job quota: 10 jobs per day for this key", "reason": "quota_jobs"},
                        headers={"Retry-After": "3600"},
                    )
                    return
                if state.transient_503_remaining > 0:
                    state.transient_503_remaining -= 1
                    self._send_json(503, {"detail": "key check unavailable", "reason": "key_check_unavailable"})
                    return

                ctype = self.headers.get("Content-Type", "")
                if ctype.startswith("application/json"):
                    body = json.loads(raw.decode("utf-8"))
                    if not body.get("datasheet_url") or not body.get("mpn") or not body.get("manufacturer"):
                        self._send_json(400, {"detail": "missing fields", "reason": "bad_request"})
                        return
                    jid = "job_url_submitted_001"
                elif ctype.startswith("multipart/form-data"):
                    state.last_multipart_body = raw
                    if b"%PDF" not in raw or b'name="manufacturer"' not in raw or b'name="mpn"' not in raw:
                        self._send_json(400, {"detail": "invalid multipart pdf", "reason": "bad_pdf"})
                        return
                    jid = "job_pdf_submitted_001"
                else:
                    self._send_json(400, {"detail": "unsupported content-type", "reason": "bad_request"})
                    return
                self._send_json(202, {"job_id": jid, "status": "queued", "status_url": f"/v1/jobs/{jid}"})
                return

            if path == "/v1/reviews":
                state.post_reviews_count += 1
                token = self._check_auth("jobs:write")
                if not token:
                    return
                if token == NO_CREDITS_KEY:
                    self._send_json(
                        402,
                        {"detail": "insufficient credits for PCB review", "reason": "insufficient_credits"},
                    )
                    return
                if token == QUOTA_KEY:
                    self._send_json(
                        429,
                        {"detail": "review quota: 10 jobs per day for this key", "reason": "quota_jobs"},
                        headers={"Retry-After": "1800"},
                    )
                    return
                if state.transient_503_remaining > 0:
                    state.transient_503_remaining -= 1
                    self._send_json(503, {"detail": "review worker unavailable", "reason": "key_check_unavailable"})
                    return
                ctype = self.headers.get("Content-Type", "")
                if not ctype.startswith("multipart/form-data"):
                    self._send_json(400, {"detail": "multipart/form-data required", "reason": "bad_request"})
                    return
                state.last_review_multipart_body = raw
                if b"PK" not in raw or b'name="file"' not in raw or b'name="mode"' not in raw:
                    self._send_json(400, {"detail": "invalid project zip upload", "reason": "bad_zip"})
                    return
                rid = "rev_a1b2c3d4e5f6789012345678"
                self._send_json(
                    202,
                    {
                        "review_id": rid,
                        "status": "queued",
                        "poll_url": f"/v1/reviews/{rid}",
                        "result_url": f"/v1/reviews/{rid}/result",
                        "created_at": "2026-12-04T04:00:00+00:00",
                    },
                )
                return

            self._send_json(404, {"detail": "not found", "reason": "not_found"})

        def do_PUT(self) -> None:  # noqa: N802
            cl = self.headers.get("Content-Length")
            if cl is None or not cl.isdigit():
                self._send_json(411, {"detail": "a request body needs its Content-Length", "reason": "length_required"})
                return
            raw = self.rfile.read(int(cl))
            path = urlparse(self.path).path
            if path.startswith("/v1/parts/") and path.endswith("/overrides"):
                if not self._check_auth("jobs:write"):
                    return
                parts_seg = path.strip("/").split("/")
                if len(parts_seg) == 4:
                    mpn_p = unquote(parts_seg[2]).strip()
                    body = json.loads(raw.decode("utf-8"))
                    key = (mpn_p.upper(), body["target_kind"], body["target_key"])
                    existing = state.org_overrides.get(key)
                    rec = {
                        "id": existing["id"] if existing else str(uuid.uuid4()),
                        "organization_id": "11111111-1111-4111-8111-111111111111",
                        "mpn": mpn_p,
                        "manufacturer": body.get("manufacturer"),
                        "base_part_revision_id": body.get("base_part_revision_id"),
                        "target_kind": body["target_kind"],
                        "target_key": body["target_key"],
                        "override_value": body["override_value"],
                        "cited_page": body["cited_page"],
                        "datasheet_quote": body["datasheet_quote"],
                        "reason": body["reason"],
                        "resolved_by_type": body.get("resolved_by_type", "user"),
                        "resolved_by_label": body.get("resolved_by_label", ""),
                        "created_at": "2026-12-05T06:00:00+00:00",
                        "updated_at": "2026-12-05T06:00:00+00:00",
                    }
                    state.org_overrides[key] = rec
                    self._send_json(200, rec)
                    return
            self._send_json(404, {"detail": "not found", "reason": "not_found"})

        def do_DELETE(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            parts_seg = path.strip("/").split("/")
            if len(parts_seg) == 5 and parts_seg[0] == "v1" and parts_seg[1] == "parts" and parts_seg[3] == "overrides":
                if not self._check_auth("jobs:write"):
                    return
                mpn_p = unquote(parts_seg[2]).strip().upper()
                oid = unquote(parts_seg[4]).strip()
                for k, rec in list(state.org_overrides.items()):
                    if rec["mpn"].upper() == mpn_p and rec["id"] == oid:
                        del state.org_overrides[k]
                        self._send_json(200, {"deleted": True, "id": oid})
                        return
                self._send_json(404, {"detail": "override not found", "reason": "not_found"})
                return
            self._send_json(404, {"detail": "not found", "reason": "not_found"})

    return Handler


class ApiClientIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.state = _MockCopprState()
        cls.server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), _make_handler(cls.state))
        cls.port = cls.server.server_address[1]
        cls.base_url = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self) -> None:
        self.state.transient_503_remaining = 0
        self.state.post_jobs_count = 0
        self.state.post_reviews_count = 0

    def _client(self, key: str = VALID_KEY) -> CopprApiClient:
        return CopprApiClient(self.base_url, key, max_retries=2, retry_backoff_s=0.01)

    def test_health_and_connection_test_scopes(self) -> None:
        h = self._client("").health()
        self.assertEqual(h["status"], "ok")

        res = self._client(VALID_KEY).test_connection()
        self.assertTrue(res["ok"])
        self.assertTrue(res["authenticated"])
        self.assertIn("parts:read", res["scopes"])
        self.assertIn("jobs:write", res["scopes"])

        ro_res = self._client(READ_ONLY_KEY).test_connection()
        self.assertTrue(ro_res["authenticated"])
        self.assertEqual(ro_res["scopes"], ["parts:read"])

    def test_cloud_part_lookup_and_category_search(self) -> None:
        client = self._client()
        part = client.get_part("ESP32-S3-WROOM-1")
        self.assertEqual(part["mpn"], "ESP32-S3-WROOM-1")
        self.assertEqual(len(part["pins"]), 41)

        with self.assertRaises(CopprApiError) as ctx:
            client.get_part("NONEXISTENT-PART")
        self.assertEqual(ctx.exception.status_code, 404)
        self.assertEqual(ctx.exception.reason, "not_found")

        sr = client.search_parts(category="sensor", include_review=True)
        self.assertEqual(sr["count"], 1)
        self.assertEqual(sr["results"][0]["mpn"], "ICM-42688-P")

    def test_submit_url_and_multipart_pdf_upload(self) -> None:
        client = self._client()
        acc = client.submit_job_url(
            datasheet_url="https://example.com/part.pdf",
            manufacturer="Espressif",
            mpn="ESP32-S3-WROOM-1",
            category="mcu",
        )
        self.assertEqual(acc["job_id"], "job_url_submitted_001")
        self.assertEqual(acc["status"], "queued")

        with tempfile.TemporaryDirectory() as tmp:
            pdf = Path(tmp) / "test_datasheet.pdf"
            pdf.write_bytes(b"%PDF-1.7\n1 0 obj\n<<>>\nendobj\n%%EOF\n")
            acc_pdf = client.submit_job_pdf(
                pdf_path=pdf,
                manufacturer="Taiyo Yuden",
                mpn="NRS4018T2R2MDGJ",
                category="passive.inductor.power",
            )
            self.assertEqual(acc_pdf["job_id"], "job_pdf_submitted_001")
            self.assertIn(b"test_datasheet.pdf", self.state.last_multipart_body)

            # Reject non-PDF locally before upload
            bad = Path(tmp) / "not_a_pdf.txt"
            bad.write_text("hello world", encoding="utf-8")
            with self.assertRaises(CopprApiError) as ctx:
                client.submit_job_pdf(pdf_path=bad, manufacturer="ACME", mpn="X1")
            self.assertEqual(ctx.exception.reason, "bad_pdf")

    def test_job_polling_live_etag_cost_result_and_export(self) -> None:
        client = self._client()
        listed = client.list_jobs(limit=10)
        self.assertEqual(listed["count"], 2)

        status = client.get_job("job1234567890abcdef")
        self.assertEqual(status["status"], "succeeded")

        cost = client.get_job_cost("job1234567890abcdef")
        self.assertAlmostEqual(cost["cost"]["total_usd"], 0.1425)

        etag1, live1 = client.get_job_live("job1234567890abcdef")
        self.assertIsNotNone(etag1)
        self.assertIsNotNone(live1)
        self.assertEqual(live1["verification"]["summary"]["verified"], 12)

        # Conditional 304 Not Modified
        etag2, live2 = client.get_job_live("job1234567890abcdef", etag=etag1)
        self.assertEqual(etag2, etag1)
        self.assertIsNone(live2)

        res = client.get_job_result("job1234567890abcdef")
        self.assertEqual(res["mpn"], "NRS4018T2R2MDGJ")

        raw_zip = client.download_job_export("job1234567890abcdef")
        self.assertTrue(raw_zip.startswith(b"PK"))

        # Running job returns 409 on /result and /export
        with self.assertRaises(CopprApiError) as ctx:
            client.get_job_result("job_running_001")
        self.assertEqual(ctx.exception.status_code, 409)
        self.assertEqual(ctx.exception.reason, "job_not_finished")

    def test_error_mapping_401_402_403_429_and_retry_safety(self) -> None:
        with self.assertRaises(CopprApiError) as ctx:
            self._client(REVOKED_KEY).get_part("ESP32-S3-WROOM-1")
        self.assertEqual(ctx.exception.status_code, 401)
        self.assertIn("revoked", ctx.exception.friendly_message.lower())

        with self.assertRaises(CopprApiError) as ctx:
            self._client(READ_ONLY_KEY).list_jobs()
        self.assertEqual(ctx.exception.status_code, 403)
        self.assertIn("scope", ctx.exception.friendly_message.lower())

        with self.assertRaises(CopprApiError) as ctx:
            self._client(NO_CREDITS_KEY).submit_job_url(
                datasheet_url="https://example.com/a.pdf", manufacturer="TI", mpn="TPS54302"
            )
        self.assertEqual(ctx.exception.status_code, 402)
        self.assertIn("credit", ctx.exception.friendly_message.lower())

        with self.assertRaises(CopprApiError) as ctx:
            self._client(QUOTA_KEY).submit_job_url(
                datasheet_url="https://example.com/a.pdf", manufacturer="TI", mpn="TPS54302"
            )
        self.assertEqual(ctx.exception.status_code, 429)
        self.assertEqual(ctx.exception.retry_after, 3600)
        self.assertIn("3600s", ctx.exception.friendly_message)

        # Transient 503 retries cleanly on GET /health
        self.state.transient_503_remaining = 1
        self.assertEqual(self._client("").health()["status"], "ok")

        # POST /v1/jobs NEVER auto-retries on 503 (prevents double submission/charges)
        self.state.transient_503_remaining = 1
        self.state.post_jobs_count = 0
        with self.assertRaises(CopprApiError) as ctx:
            self._client(VALID_KEY).submit_job_url(
                datasheet_url="https://example.com/a.pdf", manufacturer="TI", mpn="TPS54302"
            )
        self.assertEqual(ctx.exception.status_code, 503)
        self.assertEqual(self.state.post_jobs_count, 1)

    def test_cloud_pcb_review_submit_poll_result_and_errors(self) -> None:
        import zipfile

        client = self._client(VALID_KEY)
        with tempfile.TemporaryDirectory() as tmp:
            zpath = Path(tmp) / "sensor_node.zip"
            with zipfile.ZipFile(zpath, "w") as zf:
                zf.writestr("sensor_node.kicad_pcb", "(kicad_pcb (version 20241229))\n")

            accepted = client.submit_review(
                zpath,
                mode="full",
                title="Sensor Node Rev A",
                include_hosted_page=True,
                share_mode="private_token",
            )
            self.assertEqual(accepted["review_id"], "rev_a1b2c3d4e5f6789012345678")
            self.assertEqual(accepted["status"], "queued")
            self.assertIn(b'name="mode"\r\n\r\nfull', self.state.last_review_multipart_body)
            self.assertIn(b'name="include_hosted_page"\r\n\r\ntrue', self.state.last_review_multipart_body)
            self.assertIn(b'name="share_mode"\r\n\r\nprivate_token', self.state.last_review_multipart_body)
            self.assertIn(b'name="title"\r\n\r\nSensor Node Rev A', self.state.last_review_multipart_body)

            listed = client.list_reviews(limit=20)
            self.assertEqual(listed["count"], 2)

            status = client.get_review(accepted["review_id"])
            self.assertEqual(status["status"], "succeeded")
            self.assertEqual(status["verdict"], "fix_before_fab")

            result = client.get_review_result(accepted["review_id"])
            self.assertEqual(result["schema"], "coppr.pcb_review_api_result/1")
            self.assertTrue(result["hosted_report"]["url"].startswith("https://copprlab.com/r/"))

            # Running review returns 409 review_not_finished
            with self.assertRaises(CopprApiError) as ctx:
                client.get_review_result("rev_running_001")
            self.assertEqual(ctx.exception.status_code, 409)
            self.assertEqual(ctx.exception.reason, "review_not_finished")

            # Error mappings: 401, 402, 403, 429, and NO auto-retry on POST /v1/reviews
            with self.assertRaises(CopprApiError) as ctx401:
                self._client(REVOKED_KEY).submit_review(zpath)
            self.assertEqual(ctx401.exception.status_code, 401)

            with self.assertRaises(CopprApiError) as ctx402:
                self._client(NO_CREDITS_KEY).submit_review(zpath)
            self.assertEqual(ctx402.exception.status_code, 402)

            with self.assertRaises(CopprApiError) as ctx403:
                self._client(READ_ONLY_KEY).submit_review(zpath)
            self.assertEqual(ctx403.exception.status_code, 403)

            with self.assertRaises(CopprApiError) as ctx429:
                self._client(QUOTA_KEY).submit_review(zpath)
            self.assertEqual(ctx429.exception.status_code, 429)
            self.assertEqual(ctx429.exception.retry_after, 1800)

            self.state.transient_503_remaining = 1
            self.state.post_reviews_count = 0
            with self.assertRaises(CopprApiError) as ctx503:
                client.submit_review(zpath, mode="deterministic")
            self.assertEqual(ctx503.exception.status_code, 503)
            self.assertEqual(self.state.post_reviews_count, 1)

            # Reject non-zip locally before upload
            bad = Path(tmp) / "not_zip.zip"
            bad.write_text("not a zip", encoding="utf-8")
            with self.assertRaises(CopprApiError) as ctx_bad:
                client.submit_review(bad)
            self.assertEqual(ctx_bad.exception.reason, "bad_zip")

    def test_org_overrides_list_upsert_delete_and_validation(self) -> None:
        self.state.org_overrides.clear()
        client = self._client(VALID_KEY)
        ro_client = self._client(READ_ONLY_KEY)

        # Upsert a page-cited private org override
        saved = client.upsert_org_override(
            mpn="TPS54331DR",
            target_kind="spec",
            target_key="electrical.switching_frequency",
            override_value={"min": 510, "typ": 570, "max": 630, "unit": "kHz"},
            cited_page=6,
            datasheet_quote="fSW | Switching frequency | 510 | 570 | 630 | kHz",
            reason="Verified directly on datasheet p.6 Table 6-5",
            resolved_by_type="user",
            resolved_by_label="alice@acme.test",
            manufacturer="Texas Instruments",
            base_part_revision_id=311,
        )
        oid = saved["id"]
        self.assertEqual(saved["mpn"], "TPS54331DR")
        self.assertEqual(saved["cited_page"], 6)

        # Update in-place preserves same UUID
        updated = client.upsert_org_override(
            mpn="tps54331dr",
            target_kind="spec",
            target_key="electrical.switching_frequency",
            override_value={"typ": 570, "unit": "kHz"},
            cited_page=7,
            datasheet_quote="fSW typ 570 kHz",
            reason="Updated citation page",
        )
        self.assertEqual(updated["id"], oid)
        self.assertEqual(updated["cited_page"], 7)

        # List all and filtered by MPN (parts:read key works cleanly)
        listed_all = ro_client.list_org_overrides()
        self.assertEqual(listed_all["count"], 1)
        listed_mpn = ro_client.list_org_overrides(mpn="TPS54331DR")
        self.assertEqual(listed_mpn["count"], 1)
        self.assertEqual(listed_mpn["overrides"][0]["id"], oid)

        # Read-only key cannot write or delete
        with self.assertRaises(CopprApiError) as ctx_ro:
            ro_client.delete_org_override(mpn="TPS54331DR", override_id=oid)
        self.assertEqual(ctx_ro.exception.status_code, 403)

        # Client-side validation catches missing cited_page / quote / reason before HTTP call
        for bad_kwargs in (
            dict(cited_page=0),
            dict(datasheet_quote="   "),
            dict(reason=""),
            dict(target_kind="bogus"),
            dict(override_value=None),
        ):
            base = dict(
                mpn="TPS54331DR",
                target_kind="spec",
                target_key="k",
                override_value={"v": 1},
                cited_page=2,
                datasheet_quote="q",
                reason="r",
            )
            base.update(bad_kwargs)
            with self.assertRaises(CopprApiError) as ctx_v:
                client.upsert_org_override(**base)
            self.assertEqual(ctx_v.exception.status_code, 400)

        # Delete override cleanly
        deleted = client.delete_org_override(mpn="TPS54331DR", override_id=oid)
        self.assertTrue(deleted["deleted"])
        self.assertEqual(client.list_org_overrides(mpn="TPS54331DR")["count"], 0)
        with self.assertRaises(CopprApiError) as ctx404:
            client.delete_org_override(mpn="TPS54331DR", override_id=oid)
        self.assertEqual(ctx404.exception.status_code, 404)


if __name__ == "__main__":
    unittest.main()
