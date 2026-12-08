"""Pure-stdlib HTTP client for the Coppr Parser, Cloud Catalogue & PCB Review API.

Matches the live routes and schemas of https://api.copprlab.com:
  - GET  /health
  - GET  /v1/parts?mpn=<mpn>
  - GET  /v1/overrides (optional ?mpn=<mpn>)
  - GET  /v1/parts/{mpn}/overrides
  - PUT  /v1/parts/{mpn}/overrides
  - DELETE /v1/parts/{mpn}/overrides/{override_id}
  - POST /v1/search
  - POST /v1/requirements/validate
  - POST /v1/jobs (multipart PDF upload or JSON datasheet_url; supports cached: true)
  - GET  /v1/jobs
  - GET  /v1/jobs/{job_id}
  - GET  /v1/jobs/{job_id}/live  (with ETag / 304 support)
  - GET  /v1/jobs/{job_id}/assets/{asset_path} (validated image assets)
  - POST /v1/jobs/{job_id}/reverify (selective re-verification of open checks)
  - GET  /v1/jobs/{job_id}/cost
  - GET  /v1/jobs/{job_id}/result
  - GET  /v1/jobs/{job_id}/export (zip archive)
  - POST /v1/reviews (multipart KiCad project .zip upload)
  - GET  /v1/reviews
  - GET  /v1/reviews/{review_id}
  - GET  /v1/reviews/{review_id}/result

Every authenticated call presents either a Coppr API key (``Authorization: Bearer cpr_...``) or, signed in
with Coppr, the session's access token plus the billed organization (``X-Coppr-Organization``); a session
token is renewed before it expires and once more after a 401.
"""
from __future__ import annotations

import json
import os
import re
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path, PurePosixPath
from typing import Any, Dict, List, Optional, Tuple

from .config import AUTH_MODE_SESSION, CopprConfig, validate_api_url
from .version import CONSOLE_URL, DEFAULT_API_URL, MAX_PDF_BYTES, MAX_REVIEW_ZIP_BYTES, __version__

_RETRYABLE_STATUSES = frozenset({502, 503, 504})
_SAFE_FILENAME_RE = re.compile(r'[\r\n"\\]')

ALLOWED_ASSET_DIRS = frozenset({
    "pages",
    "rendered_pages",
    "assets",
    "verification",
    "package_geometry",
    "extraction",
})
ALLOWED_ASSET_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".svg"})
MAX_ASSET_BYTES = 20 * 1024 * 1024


def validate_job_asset_path(job_id: str, asset_path: str) -> str:
    """Validate and normalize a workspace-relative job asset path.

    Accepts either a relative path (e.g. ``pages/page_001.png``) or an exact
    same-job API asset path (``/v1/jobs/<job_id>/assets/pages/page_001.png``).
    Rejects absolute URLs, cross-job paths, traversal (``..``), backslashes,
    null bytes, disallowed top directories, and disallowed extensions.
    """
    jid = (job_id or "").strip()
    if not jid or "/" in jid or "\\" in jid or ".." in jid:
        raise CopprApiError("Invalid job_id for asset request.", status_code=400, reason="invalid_asset_path")
    if not isinstance(asset_path, str):
        raise CopprApiError("Asset path must be a string.", status_code=400, reason="invalid_asset_path")
    raw = asset_path.strip()
    if not raw or "\x00" in raw or "\\" in raw:
        raise CopprApiError("Invalid asset path.", status_code=400, reason="invalid_asset_path")

    lower = raw.lower()
    if lower.startswith(("http://", "https://", "file:", "data:", "//")):
        raise CopprApiError("Absolute or external asset URLs are not allowed.", status_code=400, reason="invalid_asset_path")

    # Strip exact same-job /v1/jobs/<job_id>/assets/ prefix if provided by /live payload
    prefix_raw = f"/v1/jobs/{jid}/assets/"
    prefix_quoted = f"/v1/jobs/{urllib.parse.quote(jid, safe='')}/assets/"
    if raw.startswith(prefix_raw):
        rel = raw[len(prefix_raw):]
    elif raw.startswith(prefix_quoted):
        rel = raw[len(prefix_quoted):]
    elif raw.startswith("/"):
        raise CopprApiError("Absolute or cross-job asset paths are not allowed.", status_code=400, reason="invalid_asset_path")
    else:
        rel = raw

    if not rel or rel.startswith("/") or ":" in rel.split("/", 1)[0]:
        raise CopprApiError("Invalid asset path.", status_code=400, reason="invalid_asset_path")
    if "?" in rel or "#" in rel:
        raise CopprApiError("Query strings and fragments are not allowed in asset paths.", status_code=400, reason="invalid_asset_path")

    posix = PurePosixPath(rel)
    parts = posix.parts
    if len(parts) < 2 or any(p in ("", ".", "..") for p in parts):
        raise CopprApiError("Path traversal is not allowed in asset paths.", status_code=400, reason="invalid_asset_path")
    if parts[0] not in ALLOWED_ASSET_DIRS:
        raise CopprApiError(
            f"Asset directory {parts[0]!r} is not allowlisted.",
            status_code=400,
            reason="invalid_asset_path",
        )
    if posix.suffix.lower() not in ALLOWED_ASSET_EXTS:
        raise CopprApiError(
            f"Asset extension {posix.suffix.lower()!r} is not allowlisted.",
            status_code=400,
            reason="invalid_asset_path",
        )
    return "/".join(parts)


def playground_run_url(job_id: str, *, console_url: str = CONSOLE_URL) -> str:
    """Build the Coppr Developer Console Playground URL for a parse job."""
    jid = (job_id or "").strip()
    if not jid:
        raise ValueError("job_id is required to build a Playground URL.")
    base = (console_url or CONSOLE_URL).strip().rstrip("/")
    if not base.startswith(("https://", "http://")):
        base = CONSOLE_URL.rstrip("/")
    return f"{base}/playground/runs/{urllib.parse.quote(jid, safe='')}"


def is_cached_job(job: Optional[Dict[str, Any]]) -> bool:
    """Return True if a job status, submit response, or live payload indicates a $0.00 cache hit."""
    if not isinstance(job, dict):
        return False
    if bool(job.get("cached")):
        return True
    inner = job.get("job")
    if isinstance(inner, dict) and bool(inner.get("cached")):
        return True
    return False


def format_cache_source(cache_source: Optional[str]) -> str:
    """Return a clean human label for cache_source ('coppr_cloud' | 'parse_cache')."""
    src = str(cache_source or "").strip().lower()
    if src == "coppr_cloud":
        return "Coppr Cloud"
    if src == "parse_cache":
        return "Parse Cache"
    return src.replace("_", " ").title() if src else "Cache"


class CopprApiError(RuntimeError):
    """Structured error returned by the Coppr API or network transport."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int = 0,
        reason: str = "",
        detail: str = "",
        retry_after: Optional[int] = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.reason = reason
        self.detail = detail
        self.retry_after = retry_after
        self.friendly_message = message


def _format_detail(raw_detail: Any) -> str:
    if raw_detail is None:
        return ""
    if isinstance(raw_detail, str):
        return raw_detail.strip()
    if isinstance(raw_detail, list):
        parts: List[str] = []
        for entry in raw_detail[:5]:
            if isinstance(entry, dict):
                loc = ".".join(str(x) for x in entry.get("loc") or [])
                msg = str(entry.get("msg") or entry)
                parts.append(f"{loc}: {msg}" if loc else msg)
            else:
                parts.append(str(entry))
        return "; ".join(parts)
    if isinstance(raw_detail, dict):
        return json.dumps(raw_detail, sort_keys=True)
    return str(raw_detail)


def _friendly_error(
    status_code: int,
    reason: str,
    detail: str,
    retry_after: Optional[int],
) -> str:
    wait_hint = f" Try again in {retry_after}s." if retry_after else ""
    if status_code == 401:
        if reason == "revoked":
            return (
                "Your Coppr API key has been revoked. Create a new key at "
                f"{CONSOLE_URL} and update Settings."
            )
        return (
            "Invalid or missing Coppr API key. Generate a key (cpr_...) at "
            f"{CONSOLE_URL} and paste it in Settings."
        )
    if status_code == 402 or reason == "insufficient_credits":
        suffix = f" ({detail})" if detail else ""
        return (
            f"Insufficient Coppr credits for this parse job{suffix}. "
            f"Add credits at {CONSOLE_URL}."
        )
    if status_code == 403 or reason in ("insufficient_scope", "organization_required"):
        if reason == "not_a_member":
            return (
                "Your Coppr account is not a member of the organization this request named. "
                f"Check your organizations at {CONSOLE_URL} and sign in again in Settings."
            )
        if reason == "user_disabled":
            return f"This Coppr account is disabled. Contact support via {CONSOLE_URL}."
        if reason == "organization_required":
            return (
                "Private organization overrides require an organization-scoped Coppr API key. "
                f"Create one at {CONSOLE_URL}."
            )
        return (
            f"API key lacks the required scope ({detail or 'parts:read or jobs:write'}). "
            f"Update key scopes at {CONSOLE_URL}."
        )
    if status_code == 404:
        return detail or "Requested part or parse job was not found."
    if status_code == 409:
        if reason == "job_not_finished":
            return f"Parse job is still running ({detail or 'not finished yet'})."
        if reason == "job_failed":
            return f"Parse job failed: {detail or 'unknown parser error'}."
        if reason == "review_not_finished":
            return f"PCB review is still running ({detail or 'not finished yet'})."
        if reason == "review_failed":
            return f"PCB review failed: {detail or 'unknown review error'}."
        return detail or "Conflict with current job state."
    if status_code == 413 or reason == "body_too_large":
        return detail or "Uploaded file exceeds Coppr's archive/file size limit."
    if status_code == 400:
        if reason == "bad_zip":
            return detail or "Uploaded KiCad project archive is invalid or missing a .kicad_pcb file."
        return detail or "Invalid request parameters."
    if status_code == 422:
        return f"Invalid parameters: {detail}" if detail else "Invalid request parameters."
    if status_code == 429:
        if reason == "quota_jobs":
            return f"Daily parse job quota reached.{wait_hint}"
        if reason == "quota_requests":
            return f"Daily API request quota reached.{wait_hint}"
        if reason == "service_cap":
            return f"Coppr daily service parse cap reached.{wait_hint}"
        if reason == "too_many_bad_keys":
            return f"Temporarily blocked due to repeated invalid API keys.{wait_hint}"
        return f"Rate limited by Coppr API.{wait_hint}"
    if status_code >= 500:
        extra = f" ({detail})" if detail else ""
        return f"Coppr service is temporarily unavailable (HTTP {status_code}){extra}.{wait_hint}"
    return detail or f"Coppr API request failed (HTTP {status_code})."


def _encode_multipart(
    fields: Dict[str, str],
    file_field: str,
    filename: str,
    file_bytes: bytes,
    content_type: str = "application/pdf",
) -> Tuple[bytes, str]:
    boundary = f"----CopprKiCadBoundary{uuid.uuid4().hex}"
    safe_filename = _SAFE_FILENAME_RE.sub("_", Path(filename).name) or "datasheet.pdf"
    chunks: List[bytes] = []
    for name, value in fields.items():
        if value is None:
            continue
        chunks.append(
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
            f"{value}\r\n".encode("utf-8")
        )
    chunks.append(
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="{file_field}"; filename="{safe_filename}"\r\n'
        f"Content-Type: {content_type}\r\n\r\n".encode("utf-8")
    )
    chunks.append(file_bytes)
    chunks.append(f"\r\n--{boundary}--\r\n".encode("utf-8"))
    body = b"".join(chunks)
    return body, f"multipart/form-data; boundary={boundary}"


class CopprApiClient:
    """Zero-dependency client for the Coppr Parser & Cloud Catalogue API."""

    def __init__(
        self,
        base_url: str = DEFAULT_API_URL,
        api_key: str = "",
        *,
        timeout_s: float = 30.0,
        max_retries: int = 2,
        retry_backoff_s: float = 0.4,
        ssl_context: Optional[ssl.SSLContext] = None,
        session: Optional[Any] = None,
    ) -> None:
        self.base_url = validate_api_url(base_url)
        self.api_key = (api_key or "").strip()
        # a signed-in Coppr session (auth.CopprSession or the same shape): used instead of the API key
        self.session = session
        self.timeout_s = float(timeout_s)
        self.max_retries = max(0, int(max_retries))
        self.retry_backoff_s = max(0.0, float(retry_backoff_s))
        self._ssl_context = ssl_context

    @classmethod
    def from_config(
        cls,
        cfg: CopprConfig,
        *,
        config_path: Optional[Path] = None,
        session: Optional[Any] = None,
        **kwargs: Any,
    ) -> "CopprApiClient":
        """A client for the configured credential: the API key, or (``auth_mode == "session"``) the Coppr
        sign-in stored beside the config file at ``config_path``."""
        if cfg.auth_mode == AUTH_MODE_SESSION:
            if session is None:
                from .auth import CopprSession  # noqa: PLC0415 - only session mode needs it

                session = CopprSession(config_path)
            return cls(base_url=cfg.api_url, api_key="", timeout_s=cfg.request_timeout_s, session=session, **kwargs)
        return cls(
            base_url=cfg.api_url,
            api_key=cfg.api_key,
            timeout_s=cfg.request_timeout_s,
            **kwargs,
        )

    @property
    def has_credentials(self) -> bool:
        """A key is configured, or the session is signed in."""
        if self.session is not None:
            return bool(self.session.signed_in)
        return bool(self.api_key)

    def _session_token(self) -> str:
        from .auth import AuthError, SessionExpired  # noqa: PLC0415

        try:
            return self.session.access_token()
        except SessionExpired as exc:
            raise CopprApiError(str(exc), status_code=401, reason="session_expired", detail=str(exc)) from None
        except AuthError as exc:
            raise CopprApiError(str(exc), status_code=0, reason="network_error", detail=str(exc)) from None

    def _auth_headers(self, token: Optional[str]) -> Dict[str, str]:
        if self.session is not None:
            headers = {"Authorization": f"Bearer {token}"}
            org = self.session.organization_id
            if org:
                headers["X-Coppr-Organization"] = str(org)
            return headers
        return {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}

    def _require_key(self) -> None:
        if self.session is not None:
            if not self.session.signed_in:
                raise CopprApiError(
                    "Not signed in to Coppr. Sign in (or paste an API key) in Settings.",
                    status_code=401,
                    reason="session_expired",
                    detail="not signed in",
                )
            return
        if not self.api_key:
            raise CopprApiError(
                f"No Coppr API key configured. Get a key at {CONSOLE_URL} and add it in Settings.",
                status_code=401,
                reason="invalid",
                detail="API key is empty",
            )

    def _request_raw(
        self,
        method: str,
        path: str,
        *,
        query: Optional[Dict[str, Any]] = None,
        body: Optional[bytes] = None,
        content_type: Optional[str] = None,
        accept: str = "application/json",
        auth: bool = True,
        extra_headers: Optional[Dict[str, str]] = None,
        allow_retry: bool = True,
        allow_304: bool = False,
        timeout_s: Optional[float] = None,
    ) -> Tuple[int, Dict[str, str], bytes]:
        if auth:
            self._require_key()

        url = f"{self.base_url}{path}"
        if query:
            pairs = []
            for key, value in query.items():
                if value is None:
                    continue
                if isinstance(value, bool):
                    pairs.append((key, "true" if value else "false"))
                else:
                    pairs.append((key, str(value)))
            if pairs:
                url = f"{url}?{urllib.parse.urlencode(pairs)}"

        headers: Dict[str, str] = {
            "User-Agent": f"coppr-kicad/{__version__}",
            "Accept": accept,
        }
        token: Optional[str] = self._session_token() if (auth and self.session is not None) else None
        if auth:
            headers.update(self._auth_headers(token))
        if content_type:
            headers["Content-Type"] = content_type
        if body is not None:
            headers["Content-Length"] = str(len(body))
        elif method in ("POST", "PUT", "PATCH"):
            body = b""
            headers["Content-Length"] = "0"
        if extra_headers:
            headers.update(extra_headers)

        attempts = (self.max_retries + 1) if allow_retry else 1
        effective_timeout = self.timeout_s if timeout_s is None else float(timeout_s)
        last_error: Optional[CopprApiError] = None
        renewed_after_401 = False

        attempt = -1
        while attempt + 1 < attempts:
            attempt += 1
            req = urllib.request.Request(url, data=body, headers=headers, method=method)
            try:
                with urllib.request.urlopen(
                    req,
                    timeout=effective_timeout,
                    context=self._ssl_context,
                ) as resp:
                    resp_headers = {k.lower(): v for k, v in resp.headers.items()}
                    return int(resp.status), resp_headers, resp.read()
            except urllib.error.HTTPError as exc:
                status = int(exc.code)
                resp_headers = {k.lower(): v for k, v in (exc.headers.items() if exc.headers else [])}
                if allow_304 and status == 304:
                    return 304, resp_headers, b""
                if status == 401 and auth and self.session is not None and not renewed_after_401:
                    # one renewal after a refusal (the token may have been revoked or rotated elsewhere)
                    renewed_after_401 = True
                    fresh = self.session.refresh_after_401(token) if token else None
                    if fresh and fresh != token:
                        token = fresh
                        headers.update(self._auth_headers(token))
                        attempt -= 1    # the renewed call does not use up a retry
                        continue
                raw = b""
                try:
                    raw = exc.read() or b""
                except OSError:
                    pass
                reason = ""
                detail = ""
                if raw:
                    try:
                        parsed = json.loads(raw.decode("utf-8", errors="replace"))
                        if isinstance(parsed, dict):
                            reason = str(parsed.get("reason") or "")
                            detail = _format_detail(parsed.get("detail"))
                        else:
                            detail = str(parsed)
                    except ValueError:
                        detail = raw.decode("utf-8", errors="replace").strip()[:300]
                retry_after: Optional[int] = None
                ra_header = resp_headers.get("retry-after", "").strip()
                if ra_header.isdigit():
                    retry_after = int(ra_header)

                friendly = _friendly_error(status, reason, detail, retry_after)
                if status == 401 and auth and self.session is not None:
                    friendly = "Your Coppr sign-in has expired or was revoked. Sign in again in Settings."
                last_error = CopprApiError(
                    friendly,
                    status_code=status,
                    reason=reason,
                    detail=detail,
                    retry_after=retry_after,
                )
                if allow_retry and status in _RETRYABLE_STATUSES and attempt + 1 < attempts:
                    time.sleep(self.retry_backoff_s * (2**attempt))
                    continue
                raise last_error from exc
            except (urllib.error.URLError, TimeoutError, socket.timeout, ConnectionError, OSError) as exc:
                reason_text = str(getattr(exc, "reason", exc))
                last_error = CopprApiError(
                    f"Could not reach Coppr API at {self.base_url}: {reason_text}",
                    status_code=0,
                    reason="network_error",
                    detail=reason_text,
                )
                if allow_retry and attempt + 1 < attempts:
                    time.sleep(self.retry_backoff_s * (2**attempt))
                    continue
                raise last_error from exc

        assert last_error is not None
        raise last_error

    def _request_json(self, method: str, path: str, **kwargs: Any) -> Any:
        _, _, raw = self._request_raw(method, path, **kwargs)
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise CopprApiError(
                f"Coppr API returned invalid JSON from {path}.",
                status_code=502,
                reason="invalid_json",
                detail=str(exc),
            ) from exc

    # -- Service & Connection Checks ------------------------------------------

    def health(self) -> Dict[str, Any]:
        """GET /health (unauthenticated)."""
        return self._request_json("GET", "/health", auth=False)

    def test_connection(self) -> Dict[str, Any]:
        """Verify server reachability and API key validity without spending credits."""
        health = self.health()
        result: Dict[str, Any] = {
            "ok": True,
            "api_url": self.base_url,
            "service_version": health.get("version"),
            "workers": health.get("workers"),
            "authenticated": False,
            "scopes": [],
            "message": "",
        }
        if not self.has_credentials:
            missing = "not signed in" if self.session is not None else "no API key configured"
            result["message"] = f"Connected to Coppr API v{health.get('version', '?')} ({missing})."
            return result

        scopes: List[str] = []
        # Check jobs:write read access (does not create a job or charge credits)
        try:
            self.list_jobs(limit=1, include_cost=False)
            scopes.append("jobs:write")
        except CopprApiError as exc:
            if exc.status_code == 401:
                raise
            if exc.status_code != 403:
                # Propagate unexpected server errors
                if exc.status_code >= 500 or exc.status_code == 0:
                    raise

        # Check parts:read access via lightweight requirements validation
        try:
            self.validate_requirements([])
            scopes.append("parts:read")
        except CopprApiError as exc:
            if exc.status_code == 401:
                raise
            if exc.status_code not in (400, 403, 422, 502, 503):
                raise

        result["authenticated"] = True
        result["scopes"] = scopes
        scope_label = ", ".join(scopes) if scopes else "authenticated"
        result["message"] = (
            f"Connected to Coppr API v{health.get('version', '?')} ({scope_label})."
        )
        return result

    # -- Coppr Cloud Catalogue (/v1/parts, /v1/search, /v1/requirements/validate)

    def get_part(self, mpn: str) -> Dict[str, Any]:
        """GET /v1/parts?mpn=<mpn>."""
        needle = (mpn or "").strip()
        if not needle:
            raise CopprApiError("Enter an MPN to look up.", status_code=400, reason="bad_request")
        return self._request_json("GET", "/v1/parts", query={"mpn": needle})

    def search_parts(
        self,
        *,
        category: Optional[str] = None,
        requirements: Optional[List[Dict[str, Any]]] = None,
        include_review: bool = False,
        limit: int = 50,
    ) -> Dict[str, Any]:
        """POST /v1/search."""
        payload = {
            "category": (category or "").strip() or None,
            "requirements": list(requirements or []),
            "include_review": bool(include_review),
            "limit": max(1, min(int(limit), 200)),
        }
        raw = json.dumps(payload).encode("utf-8")
        return self._request_json(
            "POST",
            "/v1/search",
            body=raw,
            content_type="application/json",
            allow_retry=True,
        )

    def validate_requirements(
        self,
        requirements: List[Dict[str, Any]],
        *,
        category: Optional[str] = None,
    ) -> Dict[str, Any]:
        """POST /v1/requirements/validate."""
        payload = {
            "requirements": list(requirements),
            "category": (category or "").strip() or None,
        }
        raw = json.dumps(payload).encode("utf-8")
        return self._request_json(
            "POST",
            "/v1/requirements/validate",
            body=raw,
            content_type="application/json",
            allow_retry=True,
        )

    # -- Parse Jobs (/v1/jobs...) ---------------------------------------------

    def submit_job_url(
        self,
        *,
        datasheet_url: str,
        manufacturer: str,
        mpn: str,
        category: Optional[str] = None,
    ) -> Dict[str, Any]:
        """POST /v1/jobs with JSON datasheet_url (never auto-retried)."""
        url = (datasheet_url or "").strip()
        mfr = (manufacturer or "").strip()
        part_mpn = (mpn or "").strip()
        if not mfr or not part_mpn:
            raise CopprApiError(
                "Manufacturer and MPN are required.", status_code=400, reason="bad_request"
            )
        if not url.startswith(("https://", "http://")):
            raise CopprApiError(
                "Datasheet URL must start with https:// (or http://).",
                status_code=400,
                reason="bad_request",
            )
        payload: Dict[str, Any] = {
            "datasheet_url": url,
            "manufacturer": mfr,
            "mpn": part_mpn,
        }
        if category and category.strip():
            payload["category"] = category.strip()
        raw = json.dumps(payload).encode("utf-8")
        return self._request_json(
            "POST",
            "/v1/jobs",
            body=raw,
            content_type="application/json",
            allow_retry=False,
            timeout_s=max(self.timeout_s, 60.0),
        )

    def submit_job_pdf(
        self,
        *,
        pdf_path: Path,
        manufacturer: str,
        mpn: str,
        category: Optional[str] = None,
    ) -> Dict[str, Any]:
        """POST /v1/jobs with multipart PDF upload (never auto-retried)."""
        mfr = (manufacturer or "").strip()
        part_mpn = (mpn or "").strip()
        if not mfr or not part_mpn:
            raise CopprApiError(
                "Manufacturer and MPN are required.", status_code=400, reason="bad_request"
            )
        path = Path(pdf_path)
        if not path.is_file():
            raise CopprApiError(
                f"PDF file not found: {path}", status_code=400, reason="bad_pdf"
            )
        size = path.stat().st_size
        if size <= 0:
            raise CopprApiError("PDF file is empty.", status_code=400, reason="bad_pdf")
        if size > MAX_PDF_BYTES:
            raise CopprApiError(
                f"PDF is {size / (1024 * 1024):.1f} MB, exceeding Coppr's 40 MB upload limit.",
                status_code=413,
                reason="body_too_large",
            )
        pdf_bytes = path.read_bytes()
        if not pdf_bytes.startswith(b"%PDF"):
            raise CopprApiError(
                f"{path.name} does not appear to be a valid PDF file (missing %PDF header).",
                status_code=400,
                reason="bad_pdf",
            )
        fields: Dict[str, str] = {"manufacturer": mfr, "mpn": part_mpn}
        if category and category.strip():
            fields["category"] = category.strip()
        body, content_type = _encode_multipart(
            fields=fields,
            file_field="file",
            filename=path.name,
            file_bytes=pdf_bytes,
            content_type="application/pdf",
        )
        return self._request_json(
            "POST",
            "/v1/jobs",
            body=body,
            content_type=content_type,
            allow_retry=False,
            timeout_s=max(self.timeout_s, 120.0),
        )

    def list_jobs(self, *, limit: int = 50, include_cost: bool = True) -> Dict[str, Any]:
        """GET /v1/jobs."""
        return self._request_json(
            "GET",
            "/v1/jobs",
            query={"limit": max(1, min(int(limit), 200)), "include_cost": include_cost},
        )

    def get_job(self, job_id: str, *, include_cost: bool = True) -> Dict[str, Any]:
        """GET /v1/jobs/{job_id}."""
        jid = urllib.parse.quote((job_id or "").strip(), safe="")
        return self._request_json(
            "GET",
            f"/v1/jobs/{jid}",
            query={"include_cost": include_cost},
        )

    def get_job_live(
        self,
        job_id: str,
        *,
        etag: Optional[str] = None,
    ) -> Tuple[Optional[str], Optional[Dict[str, Any]]]:
        """GET /v1/jobs/{job_id}/live with optional If-None-Match ETag.

        Returns (new_etag, payload) or (etag, None) on HTTP 304 Not Modified.
        """
        jid = urllib.parse.quote((job_id or "").strip(), safe="")
        headers = {"If-None-Match": etag} if etag else None
        status, resp_headers, raw = self._request_raw(
            "GET",
            f"/v1/jobs/{jid}/live",
            extra_headers=headers,
            allow_304=True,
        )
        new_etag = resp_headers.get("etag") or etag
        if status == 304:
            return new_etag, None
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise CopprApiError(
                "Invalid JSON received from /live endpoint.",
                status_code=502,
                reason="invalid_json",
                detail=str(exc),
            ) from exc
        return new_etag, payload

    def get_job_asset_bytes(self, job_id: str, asset_path: str) -> bytes:
        """GET /v1/jobs/{job_id}/assets/{asset_path} -> raw image bytes.

        Validates asset_path strictly against traversal, cross-job paths,
        external URLs, and allowlisted directories/extensions before sending.
        """
        jid = urllib.parse.quote((job_id or "").strip(), safe="")
        rel = validate_job_asset_path(job_id, asset_path)
        encoded_rel = "/".join(urllib.parse.quote(seg, safe="") for seg in rel.split("/"))
        _, _, raw = self._request_raw(
            "GET",
            f"/v1/jobs/{jid}/assets/{encoded_rel}",
            accept="image/png, image/jpeg, image/webp, image/svg+xml, */*",
            timeout_s=max(self.timeout_s, 45.0),
        )
        if not raw:
            raise CopprApiError(
                f"Asset {rel} returned an empty response.",
                status_code=502,
                reason="empty_asset",
            )
        if len(raw) > MAX_ASSET_BYTES:
            raise CopprApiError(
                f"Asset {rel} exceeds maximum supported size ({MAX_ASSET_BYTES // (1024 * 1024)} MB).",
                status_code=413,
                reason="asset_too_large",
            )
        return raw

    def reverify_job(self, job_id: str) -> Dict[str, Any]:
        """POST /v1/jobs/{job_id}/reverify (never auto-retried)."""
        jid = urllib.parse.quote((job_id or "").strip(), safe="")
        return self._request_json(
            "POST",
            f"/v1/jobs/{jid}/reverify",
            allow_retry=False,
            timeout_s=max(self.timeout_s, 45.0),
        )

    def get_job_cost(self, job_id: str) -> Dict[str, Any]:
        """GET /v1/jobs/{job_id}/cost (model-free parse cost summary)."""
        jid = urllib.parse.quote((job_id or "").strip(), safe="")
        return self._request_json("GET", f"/v1/jobs/{jid}/cost")

    def get_job_result(self, job_id: str, *, include_cost: bool = False) -> Dict[str, Any]:
        """GET /v1/jobs/{job_id}/result."""
        jid = urllib.parse.quote((job_id or "").strip(), safe="")
        return self._request_json(
            "GET",
            f"/v1/jobs/{jid}/result",
            query={"include_cost": include_cost},
        )

    def download_job_export(self, job_id: str) -> bytes:
        """GET /v1/jobs/{job_id}/export -> raw .zip bytes."""
        jid = urllib.parse.quote((job_id or "").strip(), safe="")
        _, _, raw = self._request_raw(
            "GET",
            f"/v1/jobs/{jid}/export",
            accept="application/zip, application/octet-stream, */*",
            timeout_s=max(self.timeout_s, 120.0),
        )
        if len(raw) < 4 or raw[:2] != b"PK":
            raise CopprApiError(
                "Export response was not a valid ZIP archive.",
                status_code=502,
                reason="invalid_export",
            )
        return raw

    # -- Cloud PCB Design Reviews (/v1/reviews...) ----------------------------

    def submit_review(
        self,
        zip_path: Path,
        *,
        mode: str = "full",
        title: Optional[str] = None,
        include_hosted_page: bool = True,
        share_mode: str = "private_token",
    ) -> Dict[str, Any]:
        """POST /v1/reviews with multipart KiCad project .zip (never auto-retried)."""
        norm_mode = (mode or "full").strip().lower()
        if norm_mode not in ("full", "deterministic"):
            raise CopprApiError(
                "Review mode must be 'full' or 'deterministic'.",
                status_code=400,
                reason="bad_request",
            )
        norm_share = (share_mode or "private_token").strip().lower()
        if norm_share not in ("private_token", "email_gated"):
            raise CopprApiError(
                "share_mode must be 'private_token' or 'email_gated'.",
                status_code=400,
                reason="bad_request",
            )
        path = Path(zip_path)
        if not path.is_file():
            raise CopprApiError(
                f"KiCad project zip not found: {path}",
                status_code=400,
                reason="bad_zip",
            )
        size = path.stat().st_size
        if size <= 0:
            raise CopprApiError(
                "KiCad project zip is empty.",
                status_code=400,
                reason="bad_zip",
            )
        if size > MAX_REVIEW_ZIP_BYTES:
            raise CopprApiError(
                f"KiCad project archive is {size / (1024 * 1024):.1f} MB, exceeding the "
                f"{MAX_REVIEW_ZIP_BYTES // (1024 * 1024)} MB upload limit.",
                status_code=413,
                reason="body_too_large",
            )
        zip_bytes = path.read_bytes()
        if len(zip_bytes) < 4 or not zip_bytes.startswith(b"PK"):
            raise CopprApiError(
                f"{path.name} is not a valid .zip archive.",
                status_code=400,
                reason="bad_zip",
            )

        fields: Dict[str, str] = {
            "mode": norm_mode,
            "include_hosted_page": "true" if include_hosted_page else "false",
            "share_mode": norm_share,
        }
        if title and title.strip():
            fields["title"] = title.strip()[:180]

        body, content_type = _encode_multipart(
            fields=fields,
            file_field="file",
            filename=path.name if path.name.lower().endswith(".zip") else "project.zip",
            file_bytes=zip_bytes,
            content_type="application/zip",
        )
        return self._request_json(
            "POST",
            "/v1/reviews",
            body=body,
            content_type=content_type,
            allow_retry=False,
            timeout_s=max(self.timeout_s, 120.0),
        )

    def list_reviews(self, *, limit: int = 50) -> Dict[str, Any]:
        """GET /v1/reviews."""
        return self._request_json(
            "GET",
            "/v1/reviews",
            query={"limit": max(1, min(int(limit), 200))},
        )

    def get_review(self, review_id: str) -> Dict[str, Any]:
        """GET /v1/reviews/{review_id}."""
        rid = urllib.parse.quote((review_id or "").strip(), safe="")
        return self._request_json("GET", f"/v1/reviews/{rid}")

    def get_review_result(self, review_id: str) -> Dict[str, Any]:
        """GET /v1/reviews/{review_id}/result (coppr.pcb_review_api_result/1)."""
        rid = urllib.parse.quote((review_id or "").strip(), safe="")
        return self._request_json("GET", f"/v1/reviews/{rid}/result")

    # -- Private Org-Scoped Part Overrides (/v1/overrides, /v1/parts/{mpn}/overrides)

    def list_org_overrides(self, *, mpn: Optional[str] = None) -> Dict[str, Any]:
        """GET /v1/overrides or GET /v1/parts/{mpn}/overrides."""
        needle = (mpn or "").strip()
        if needle:
            encoded = urllib.parse.quote(needle, safe="")
            return self._request_json("GET", f"/v1/parts/{encoded}/overrides")
        return self._request_json("GET", "/v1/overrides")

    def upsert_org_override(
        self,
        *,
        mpn: str,
        target_kind: str,
        target_key: str,
        override_value: Any,
        cited_page: int,
        datasheet_quote: str,
        reason: str,
        resolved_by_type: str = "user",
        resolved_by_label: str = "",
        manufacturer: Optional[str] = None,
        base_part_revision_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        """PUT /v1/parts/{mpn}/overrides (never auto-retried; never mutates global Coppr Cloud)."""
        clean_mpn = (mpn or "").strip()
        if not clean_mpn:
            raise CopprApiError("MPN is required to save an org override.", status_code=400, reason="bad_request")
        clean_kind = (target_kind or "").strip().lower()
        if clean_kind not in ("spec", "pin", "package", "orderable"):
            raise CopprApiError(
                "target_kind must be one of 'spec', 'pin', 'package', or 'orderable'.",
                status_code=400,
                reason="bad_request",
            )
        clean_key = (target_key or "").strip()
        if not clean_key:
            raise CopprApiError("target_key is required.", status_code=400, reason="bad_request")
        if override_value is None:
            raise CopprApiError("override_value is required.", status_code=400, reason="bad_request")
        if isinstance(cited_page, bool) or not isinstance(cited_page, int) or cited_page < 1:
            raise CopprApiError("cited_page must be an integer >= 1.", status_code=400, reason="bad_request")
        clean_quote = (datasheet_quote or "").strip()
        if not clean_quote:
            raise CopprApiError("datasheet_quote is required.", status_code=400, reason="bad_request")
        clean_reason = (reason or "").strip()
        if not clean_reason:
            raise CopprApiError("reason is required.", status_code=400, reason="bad_request")
        clean_actor = (resolved_by_type or "user").strip().lower()
        if clean_actor not in ("user", "agent"):
            raise CopprApiError("resolved_by_type must be 'user' or 'agent'.", status_code=400, reason="bad_request")

        payload: Dict[str, Any] = {
            "target_kind": clean_kind,
            "target_key": clean_key,
            "override_value": override_value,
            "cited_page": cited_page,
            "datasheet_quote": clean_quote,
            "reason": clean_reason,
            "resolved_by_type": clean_actor,
            "resolved_by_label": (resolved_by_label or "").strip()[:200],
        }
        if manufacturer and manufacturer.strip():
            payload["manufacturer"] = manufacturer.strip()
        if base_part_revision_id is not None:
            if isinstance(base_part_revision_id, bool) or not isinstance(base_part_revision_id, int) or base_part_revision_id < 1:
                raise CopprApiError(
                    "base_part_revision_id must be an integer >= 1.",
                    status_code=400,
                    reason="bad_request",
                )
            payload["base_part_revision_id"] = base_part_revision_id

        encoded = urllib.parse.quote(clean_mpn, safe="")
        raw = json.dumps(payload).encode("utf-8")
        return self._request_json(
            "PUT",
            f"/v1/parts/{encoded}/overrides",
            body=raw,
            content_type="application/json",
            allow_retry=False,
        )

    def delete_org_override(self, *, mpn: str, override_id: str) -> Dict[str, Any]:
        """DELETE /v1/parts/{mpn}/overrides/{override_id}."""
        clean_mpn = (mpn or "").strip()
        clean_id = (override_id or "").strip()
        if not clean_mpn or not clean_id:
            raise CopprApiError(
                "mpn and override_id are required to revert an org override.",
                status_code=400,
                reason="bad_request",
            )
        encoded_mpn = urllib.parse.quote(clean_mpn, safe="")
        encoded_id = urllib.parse.quote(clean_id, safe="")
        return self._request_json(
            "DELETE",
            f"/v1/parts/{encoded_mpn}/overrides/{encoded_id}",
            allow_retry=False,
        )
