"""Pure-Python data model and coordinate projection helpers for the Datasheet &
Verification Inspector (zero wxPython dependency — 100% headlessly testable).

Normalizes live snapshots from ``GET /v1/jobs/{id}/live`` (with graceful fallback
and enrichment from ``GET /v1/jobs/{id}/result`` and job metadata) into clean
dataclasses consumed by ``DatasheetInspectorDialog``.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .api import format_cache_source, is_cached_job
from .cad_preview import (
    FootprintPadInput,
    FootprintPreviewScene,
    RectMM,
    SymbolPreviewScene,
    build_footprint_preview_scene,
    build_symbol_preview_scene,
    parse_raw_body_rect,
    parse_raw_pads,
)

BBoxNorm = Tuple[float, float, float, float]

SECTION_LABELS: Dict[str, str] = {
    "absolute_maximum_ratings": "Absolute Max Ratings",
    "recommended_operating_conditions": "Recommended Operating",
    "electrical_characteristics": "Electrical Characteristics",
    "thermal_information": "Thermal Information",
    "switching_characteristics": "Switching Characteristics",
    "timing_requirements": "Timing Requirements",
}


def format_section_label(section: Optional[str]) -> str:
    raw = str(section or "").strip()
    if not raw:
        return "General"
    key = raw.lower().replace("-", "_").replace(" ", "_")
    if key in SECTION_LABELS:
        return SECTION_LABELS[key]
    return raw.replace("_", " ").strip().title()


def normalize_bbox(
    raw_bbox: Any,
    page_w: Optional[float] = None,
    page_h: Optional[float] = None,
) -> Optional[BBoxNorm]:
    """Normalize [x0, y0, x1, y1] or {x0, y0, x1, y1} into clamped [0..1] coords."""
    vals: Optional[List[float]] = None
    if isinstance(raw_bbox, dict):
        if all(k in raw_bbox and raw_bbox[k] is not None for k in ("x0", "y0", "x1", "y1")):
            try:
                vals = [
                    float(raw_bbox["x0"]),
                    float(raw_bbox["y0"]),
                    float(raw_bbox["x1"]),
                    float(raw_bbox["y1"]),
                ]
            except (TypeError, ValueError):
                return None
    elif isinstance(raw_bbox, (list, tuple)) and len(raw_bbox) == 4:
        try:
            vals = [float(v) for v in raw_bbox]
        except (TypeError, ValueError):
            return None
    if vals is None:
        return None

    x0, y0, x1, y1 = vals
    if all(0.0 <= v <= 1.05 for v in vals) and x1 <= 1.05 and y1 <= 1.05:
        nx0 = max(0.0, min(1.0, min(x0, x1)))
        ny0 = max(0.0, min(1.0, min(y0, y1)))
        nx1 = max(0.0, min(1.0, max(x0, x1)))
        ny1 = max(0.0, min(1.0, max(y0, y1)))
        if nx1 <= nx0 or ny1 <= ny0:
            return None
        return (round(nx0, 4), round(ny0, 4), round(nx1, 4), round(ny1, 4))

    if page_w and page_h and page_w > 0 and page_h > 0:
        nx0 = max(0.0, min(1.0, min(x0, x1) / float(page_w)))
        ny0 = max(0.0, min(1.0, min(y0, y1) / float(page_h)))
        nx1 = max(0.0, min(1.0, max(x0, x1) / float(page_w)))
        ny1 = max(0.0, min(1.0, max(y0, y1) / float(page_h)))
        if nx1 <= nx0 or ny1 <= ny0:
            return None
        return (round(nx0, 4), round(ny0, 4), round(nx1, 4), round(ny1, 4))
    return None


def compute_fit_scale(
    img_w: int,
    img_h: int,
    view_w: int,
    view_h: int,
    *,
    padding: int = 24,
    min_scale: float = 0.15,
    max_scale: float = 4.0,
) -> float:
    """Compute a crisp fit-to-viewport scale factor for a datasheet page image."""
    if img_w <= 0 or img_h <= 0:
        return 1.0
    avail_w = max(80, int(view_w) - padding * 2)
    avail_h = max(80, int(view_h) - padding * 2)
    scale = min(avail_w / float(img_w), avail_h / float(img_h))
    return max(min_scale, min(max_scale, scale))


def project_bbox_to_canvas(
    bbox_norm: BBoxNorm,
    img_x: int,
    img_y: int,
    img_w: int,
    img_h: int,
    *,
    min_px: int = 8,
) -> Tuple[int, int, int, int]:
    """Project a normalized [0..1] bbox onto rendered image pixel coordinates.

    Returns ``(x, y, width, height)`` strictly clamped to the image rectangle.
    """
    if img_w <= 0 or img_h <= 0:
        return (img_x, img_y, 0, 0)
    nx0, ny0, nx1, ny1 = bbox_norm
    nx0 = max(0.0, min(1.0, float(nx0)))
    ny0 = max(0.0, min(1.0, float(ny0)))
    nx1 = max(nx0, min(1.0, float(nx1)))
    ny1 = max(ny0, min(1.0, float(ny1)))

    px0 = img_x + int(round(nx0 * img_w))
    py0 = img_y + int(round(ny0 * img_h))
    px1 = img_x + int(round(nx1 * img_w))
    py1 = img_y + int(round(ny1 * img_h))

    w = max(min_px, px1 - px0)
    h = max(min_px, py1 - py0)
    # Clamp back inside rendered page bounds
    max_x = img_x + img_w
    max_y = img_y + img_h
    if px0 + w > max_x:
        px0 = max(img_x, max_x - w)
        w = min(w, max_x - px0)
    if py0 + h > max_y:
        py0 = max(img_y, max_y - h)
        h = min(h, max_y - py0)
    return (px0, py0, w, h)


def _int_or_none(val: Any) -> Optional[int]:
    if val is None or isinstance(val, bool):
        return None
    try:
        out = int(float(val))
        return out if out > 0 else None
    except (TypeError, ValueError):
        return None


def _clean_num(val: Any) -> str:
    if isinstance(val, bool) or val is None:
        return ""
    if isinstance(val, (int, float)):
        return f"{val:g}"
    return str(val).strip()


def format_spec_value(spec: Dict[str, Any]) -> str:
    """Format a live/result spec row's min/typ/max/rating + unit compactly."""
    if not isinstance(spec, dict):
        return ""
    parts: List[str] = []
    for key, label in (("min", "min"), ("typ", "typ"), ("max", "max")):
        v = spec.get(key)
        if v is not None and str(v).strip() != "":
            parts.append(f"{label} {_clean_num(v)}")
    if not parts:
        rating = spec.get("rating")
        if rating is None:
            rating = spec.get("value")
        if rating is not None and str(rating).strip() != "":
            parts.append(_clean_num(rating))
    unit = str(spec.get("unit") or "").strip()
    joined = " / ".join(parts) if parts else str(spec.get("printed") or "").strip()
    if unit and joined and not joined.endswith(unit):
        return f"{joined} {unit}"
    return joined or "-"


def format_job_cost_or_cache(
    job: Optional[Dict[str, Any]],
    cost: Optional[Dict[str, Any]] = None,
    *,
    verbose: bool = True,
) -> str:
    """Format a parse job cost string, surfacing $0.00 cached hits prominently."""
    if is_cached_job(job):
        src = ""
        if isinstance(job, dict):
            raw_src = job.get("cache_source")
            if not raw_src and isinstance(job.get("job"), dict):
                raw_src = job["job"].get("cache_source")
            if raw_src:
                src = format_cache_source(str(raw_src))
        if verbose and src:
            return f"CACHED ($0.00 · {src})"
        return "CACHED ($0.00)"

    eff_cost = cost if isinstance(cost, dict) else (job.get("cost") if isinstance(job, dict) else None)
    if not isinstance(eff_cost, dict):
        return "-"
    total = eff_cost.get("total_usd")
    if total is None:
        total = eff_cost.get("cost_usd_raw")
    if total is None:
        return "-"
    tag = " (est.)" if eff_cost.get("estimated") else ""
    if not verbose:
        return f"${float(total):.4f}{tag}"
    breakdown = eff_cost.get("breakdown") if isinstance(eff_cost.get("breakdown"), dict) else {}
    analysis = breakdown.get("analysis_usd")
    ocr = breakdown.get("document_ocr_usd")
    detail = ""
    if analysis is not None and ocr is not None:
        detail = f" [analysis ${float(analysis):.4f}, OCR ${float(ocr):.4f}]"
    return f"${float(total):.4f}{tag}{detail}"


@dataclass(frozen=True)
class SourceLocation:
    page: Optional[int] = None
    bbox_norm: Optional[BBoxNorm] = None
    citation: str = ""
    label: str = ""


@dataclass(frozen=True)
class InspectorOrgOverride:
    override_id: str
    mpn: str
    target_kind: str
    target_key: str
    override_value: Any
    cited_page: int
    datasheet_quote: str
    reason: str
    resolved_by_type: str = "user"
    resolved_by_label: str = ""
    manufacturer: str = ""
    base_part_revision_id: Optional[int] = None
    stale_against_cloud_revision: bool = False
    updated_at: str = ""

    def formatted_value(self) -> str:
        val = self.override_value
        if isinstance(val, dict):
            # Pretty-format standard spec min/typ/max/unit dicts when applicable
            if any(k in val for k in ("min", "typ", "max", "rating", "value")):
                spec_str = format_spec_value(val)
                if spec_str != "-":
                    return spec_str
            return json.dumps(val, ensure_ascii=False, sort_keys=True)
        if isinstance(val, (list, tuple)):
            return json.dumps(val, ensure_ascii=False)
        return str(val)

    def resolved_by_display(self) -> str:
        actor = self.resolved_by_type or "user"
        if self.resolved_by_label:
            return f"{actor} ({self.resolved_by_label})"
        return actor


@dataclass(frozen=True)
class InspectorSpec:
    item_id: str
    section: str
    section_label: str
    parameter: str
    symbol: str
    value_text: str
    condition: str
    status: str
    page: Optional[int]
    bbox_norm: Optional[BBoxNorm]
    citation: str
    note: str = ""
    package: str = ""
    org_override: Optional[InspectorOrgOverride] = None

    @property
    def effective_status(self) -> str:
        return "org_override" if self.org_override is not None else self.status

    @property
    def display_status(self) -> str:
        return "ORG OVERRIDE" if self.org_override is not None else self.status.replace("_", " ")


@dataclass(frozen=True)
class InspectorPin:
    number: str
    name: str
    electrical_type: str
    signal_role: str
    description: str
    package: str
    status: str
    page: Optional[int]
    bbox_norm: Optional[BBoxNorm]
    citation: str
    org_override: Optional[InspectorOrgOverride] = None

    @property
    def effective_status(self) -> str:
        return "org_override" if self.org_override is not None else self.status

    @property
    def display_status(self) -> str:
        return "ORG OVERRIDE" if self.org_override is not None else self.status.replace("_", " ")


@dataclass(frozen=True)
class InspectorCheck:
    check: str
    status: str
    detail: str
    formula: str


@dataclass(frozen=True)
class InspectorVerificationItem:
    item_id: str
    kind: str
    section: str
    label: str
    verdict: str
    verified_by_label: str
    page: Optional[int]
    bbox_norm: Optional[BBoxNorm]
    table_id: str
    table_title: str
    printed_line: str
    value_summary: str
    detail: str
    checks: Tuple[InspectorCheck, ...] = ()
    history: Tuple[str, ...] = ()
    target_kind: str = ""
    target_key: str = ""
    org_override: Optional[InspectorOrgOverride] = None

    @property
    def effective_status(self) -> str:
        return "org_override" if self.org_override is not None else self.verdict

    @property
    def display_status(self) -> str:
        if self.org_override is not None:
            return "ORG OVERRIDE"
        return self.verdict.upper().replace("_", " ")


@dataclass(frozen=True)
class InspectorPackage:
    name: str
    drawing_id: str
    kind: str
    status: str
    page: Optional[int]
    crop_asset_url: str
    terminal_count: Optional[int]
    pad_count: int
    body_summary: str
    dimensions: Tuple[Tuple[str, str], ...] = ()
    open_checks: Tuple[str, ...] = ()
    note: str = ""
    org_override: Optional[InspectorOrgOverride] = None
    pads: Tuple[FootprintPadInput, ...] = ()
    body_rect: Optional[RectMM] = None
    bbox_norm: Optional[BBoxNorm] = None

    @property
    def effective_status(self) -> str:
        return "org_override" if self.org_override is not None else self.status

    @property
    def has_pad_geometry(self) -> bool:
        return len(self.pads) > 0


@dataclass(frozen=True)
class InspectorOrderable:
    code: str
    package_code: str
    packaging: str
    status: str


@dataclass(frozen=True)
class InspectorPage:
    page: int
    width: Optional[int]
    height: Optional[int]
    image_asset_url: str
    regions: Tuple[Dict[str, Any], ...] = ()


@dataclass(frozen=True)
class InspectorSnapshot:
    job_id: str
    mpn: str
    manufacturer: str
    category_label: str
    status: str
    step: str
    pages_count: int
    cached: bool
    cache_source: str
    cost_label: str
    cost_short: str
    verified_count: int
    needs_review_count: int
    withheld_count: int
    rejected_count: int
    pending_count: int
    specs: Tuple[InspectorSpec, ...] = ()
    pins: Tuple[InspectorPin, ...] = ()
    verification_items: Tuple[InspectorVerificationItem, ...] = ()
    packages: Tuple[InspectorPackage, ...] = ()
    orderables: Tuple[InspectorOrderable, ...] = ()
    pdf_pages: Tuple[InspectorPage, ...] = ()
    org_overrides: Tuple[InspectorOrgOverride, ...] = ()
    org_override_count: int = 0
    cloud_revision_id: Optional[int] = None

    def page_numbers(self) -> List[int]:
        nums = sorted({p.page for p in self.pdf_pages if p.page > 0})
        if nums:
            return nums
        if self.pages_count > 0:
            return list(range(1, self.pages_count + 1))
        cited = sorted({
            p for p in (
                [s.page for s in self.specs]
                + [p.page for p in self.pins]
                + [v.page for v in self.verification_items]
            )
            if p is not None and p > 0
        })
        return cited or [1]

    def get_page(self, page_num: int) -> Optional[InspectorPage]:
        for pg in self.pdf_pages:
            if pg.page == page_num:
                return pg
        return None

    def build_symbol_preview(self) -> SymbolPreviewScene:
        return build_symbol_preview_scene(
            mpn=self.mpn,
            pins=self.pins,
            category=self.category_label,
            manufacturer=self.manufacturer,
        )

    def build_footprint_preview(self, pkg_index: int = 0) -> FootprintPreviewScene:
        if not self.packages or pkg_index < 0 or pkg_index >= len(self.packages):
            return build_footprint_preview_scene(
                package_name=self.mpn,
                pads=(),
                body=None,
                status="needs_review",
            )
        pkg = self.packages[pkg_index]
        return build_footprint_preview_scene(
            package_name=pkg.name,
            pads=pkg.pads,
            body=pkg.body_rect,
            drawing_id=pkg.drawing_id,
            status=pkg.effective_status,
            open_checks=pkg.open_checks,
        )


def _normalize_verdict(raw: Any) -> str:
    s = str(raw or "").strip().lower()
    if s in ("verified", "corrected", "pass", "passed"):
        return "verified"
    if s in ("withheld",):
        return "withheld"
    if s in ("rejected", "contradicted", "fail", "failed"):
        return "rejected"
    if s in ("needs_review", "unresolved", "model_confirmed", "review"):
        return "needs_review"
    if s in ("extracted",):
        return "extracted"
    return "pending"


def _format_body_dims(body: Any) -> Tuple[str, List[Tuple[str, str]]]:
    if not isinstance(body, dict) or not body:
        return "-", []
    dims: List[Tuple[str, str]] = []
    parts: List[str] = []
    handled_keys = set()
    for key, label in (
        ("length_mm", "Body Length"),
        ("width_mm", "Body Width"),
        ("height_mm", "Max Height"),
        ("pitch_mm", "Lead Pitch"),
        ("span_mm", "Lead Span"),
        ("nominal_length_mm", "Body Length"),
        ("nominal_width_mm", "Body Width"),
    ):
        handled_keys.add(key)
        val = body.get(key)
        if val is not None and str(val).strip() != "":
            sval = f"{_clean_num(val)} mm"
            if not any(d[0] == label for d in dims):
                dims.append((label, sval))
    for k, v in body.items():
        if k in handled_keys or v is None or isinstance(v, (dict, list)):
            continue
        lbl = str(k).replace("_", " ").strip().title()
        clean_lbl = lbl.replace(" Mm", "").strip()
        if any(d[0].lower() == clean_lbl.lower() for d in dims):
            continue
        val_txt = _clean_num(v)
        unit = " mm" if k.endswith("_mm") and not val_txt.lower().endswith("mm") else ""
        dims.append((clean_lbl, f"{val_txt}{unit}"))

    l_v = body.get("length_mm") or body.get("nominal_length_mm")
    w_v = body.get("width_mm") or body.get("nominal_width_mm")
    h_v = body.get("height_mm")
    if l_v is not None and w_v is not None:
        base = f"{_clean_num(l_v)} x {_clean_num(w_v)} mm"
        if h_v is not None:
            base += f" (H {_clean_num(h_v)} mm)"
        parts.append(base)
    elif dims:
        parts.append(", ".join(f"{k}: {v}" for k, v in dims[:3]))
    return (" · ".join(parts) if parts else "-"), dims


def canonical_override_target(item: InspectorVerificationItem) -> Tuple[str, str]:
    """Derive canonical `(target_kind, target_key)` for an InspectorVerificationItem."""
    if item.target_kind in ("spec", "pin", "package", "orderable") and item.target_key.strip():
        return (item.target_kind, item.target_key.strip())
    k = (item.kind or "").strip().lower()
    if k == "pin":
        raw_id = (item.item_id or "").strip()
        if raw_id.lower().startswith("pin:"):
            tail = raw_id.rsplit(":", 1)[-1].strip()
            if tail:
                return ("pin", tail)
        return ("pin", (item.label or raw_id or "1").strip())
    if k in ("package", "package_geometry", "two_terminal_package", "package_topology"):
        return ("package", (item.label or item.item_id or "package").strip())
    if k == "orderable":
        return ("orderable", (item.label or item.item_id or "orderable").strip())
    return ("spec", (item.item_id or item.label or "spec").strip())


def _parse_org_overrides(
    raw_overrides: Any,
    *,
    cloud_revision_id: Optional[int] = None,
) -> List[InspectorOrgOverride]:
    if raw_overrides is None:
        return []
    if isinstance(raw_overrides, dict):
        items = raw_overrides.get("overrides") or raw_overrides.get("org_overrides") or []
    elif isinstance(raw_overrides, (list, tuple)):
        items = raw_overrides
    else:
        return []

    out: List[InspectorOrgOverride] = []
    for raw in items:
        if isinstance(raw, InspectorOrgOverride):
            out.append(raw)
            continue
        if not isinstance(raw, dict):
            continue
        oid = str(raw.get("id") or raw.get("override_id") or "").strip()
        tkind = str(raw.get("target_kind") or "").strip().lower()
        tkey = str(raw.get("target_key") or "").strip()
        page = _int_or_none(raw.get("cited_page")) or 1
        if not tkind or not tkey:
            continue
        base_rev = _int_or_none(raw.get("base_part_revision_id"))
        stale = bool(raw.get("stale_against_cloud_revision"))
        if not stale and base_rev is not None and cloud_revision_id is not None:
            stale = base_rev != cloud_revision_id
        out.append(
            InspectorOrgOverride(
                override_id=oid,
                mpn=str(raw.get("mpn") or "").strip(),
                target_kind=tkind,
                target_key=tkey,
                override_value=raw.get("override_value"),
                cited_page=page,
                datasheet_quote=str(raw.get("datasheet_quote") or "").strip(),
                reason=str(raw.get("reason") or "").strip(),
                resolved_by_type=str(raw.get("resolved_by_type") or "user").strip().lower(),
                resolved_by_label=str(raw.get("resolved_by_label") or "").strip(),
                manufacturer=str(raw.get("manufacturer") or "").strip(),
                base_part_revision_id=base_rev,
                stale_against_cloud_revision=stale,
                updated_at=str(raw.get("updated_at") or "").strip(),
            )
        )
    return out


def _match_override(
    ov_index: Dict[Tuple[str, str], InspectorOrgOverride],
    target_kind: str,
    candidates: Sequence[str],
) -> Optional[InspectorOrgOverride]:
    tk = (target_kind or "").strip().lower()
    for cand in candidates:
        key = str(cand or "").strip().lower()
        if key and (tk, key) in ov_index:
            return ov_index[(tk, key)]
    return None


def normalize_inspector_snapshot(
    live_payload: Optional[Dict[str, Any]],
    *,
    result_payload: Optional[Dict[str, Any]] = None,
    job_meta: Optional[Dict[str, Any]] = None,
    org_overrides: Any = None,
) -> InspectorSnapshot:
    """Normalize `/live` (+ optional `/result`, job metadata, and org overrides) cleanly."""
    live = live_payload if isinstance(live_payload, dict) else {}
    res = result_payload if isinstance(result_payload, dict) else {}
    meta = job_meta if isinstance(job_meta, dict) else {}
    job_obj = live.get("job") if isinstance(live.get("job"), dict) else {}
    ident = live.get("identity") if isinstance(live.get("identity"), dict) else {}

    cloud_rev_id = (
        _int_or_none(job_obj.get("cached_revision_id"))
        or _int_or_none(meta.get("cached_revision_id"))
        or _int_or_none(res.get("cached_revision_id"))
        or _int_or_none((res.get("revision") or {}).get("id") if isinstance(res.get("revision"), dict) else None)
    )
    raw_ov_source = (
        org_overrides
        if org_overrides is not None
        else (live.get("org_overrides") or res.get("org_overrides"))
    )
    parsed_overrides = _parse_org_overrides(raw_ov_source, cloud_revision_id=cloud_rev_id)
    ov_index: Dict[Tuple[str, str], InspectorOrgOverride] = {}
    for ov in parsed_overrides:
        pair = (ov.target_kind.lower(), ov.target_key.lower())
        if pair not in ov_index:
            ov_index[pair] = ov

    job_id = str(job_obj.get("id") or meta.get("id") or res.get("job_id") or "")
    mpn = str(
        ident.get("mpn")
        or meta.get("mpn")
        or res.get("mpn")
        or (res.get("part") or {}).get("mpn")
        or "Unknown Part"
    )
    manufacturer = str(
        ident.get("manufacturer")
        or meta.get("manufacturer")
        or res.get("manufacturer")
        or (res.get("part") or {}).get("manufacturer")
        or ""
    )
    category_label = str(
        ident.get("category_label")
        or ident.get("part_family")
        or ident.get("category")
        or meta.get("category")
        or ""
    )
    status = str(job_obj.get("status") or meta.get("status") or ("succeeded" if res else "unknown"))
    step = str(job_obj.get("step") or meta.get("step") or "-")
    cached = is_cached_job(live) or is_cached_job(meta) or is_cached_job(res)
    cache_source = str(
        job_obj.get("cache_source")
        or meta.get("cache_source")
        or res.get("cache_source")
        or ""
    )

    cost_obj = live.get("cost") if isinstance(live.get("cost"), dict) else (
        meta.get("cost") if isinstance(meta.get("cost"), dict) else res.get("cost")
    )
    cache_ctx = {"cached": cached, "cache_source": cache_source, "cost": cost_obj}
    cost_label = format_job_cost_or_cache(cache_ctx, cost_obj, verbose=True)
    cost_short = format_job_cost_or_cache(cache_ctx, cost_obj, verbose=False)

    # 1. PDF Pages
    pages_out: List[InspectorPage] = []
    for pg in live.get("pdf_pages") or []:
        if not isinstance(pg, dict):
            continue
        pno = _int_or_none(pg.get("page"))
        if pno is None:
            continue
        pages_out.append(
            InspectorPage(
                page=pno,
                width=_int_or_none(pg.get("width")),
                height=_int_or_none(pg.get("height")),
                image_asset_url=str(pg.get("image_asset_url") or ""),
                regions=tuple(r for r in (pg.get("regions") or []) if isinstance(r, dict)),
            )
        )
    pages_out.sort(key=lambda p: p.page)
    pages_count = (
        _int_or_none(job_obj.get("pages"))
        or _int_or_none(meta.get("pages"))
        or (pages_out[-1].page if pages_out else 0)
    )

    # 2. Verification items (normalize first so pin/spec rows can inherit richer bboxes/table titles)
    ver_obj = live.get("verification") if isinstance(live.get("verification"), dict) else {}
    raw_counts = ver_obj.get("counts") or ver_obj.get("summary") or {}
    if not isinstance(raw_counts, dict):
        raw_counts = {}

    ver_items_out: List[InspectorVerificationItem] = []
    pin_source_by_num: Dict[str, Tuple[Optional[int], Optional[BBoxNorm], str]] = {}
    spec_source_by_id: Dict[str, Tuple[Optional[int], Optional[BBoxNorm], str]] = {}

    for idx, item in enumerate(ver_obj.get("items") or []):
        if not isinstance(item, dict):
            continue
        iid = str(item.get("id") or f"item_{idx + 1}")
        kind = str(item.get("kind") or "other")
        section = str(item.get("section") or "")
        label = str(item.get("label") or iid)
        verdict = _normalize_verdict(item.get("verdict") or item.get("db_status"))
        vb_label = str(item.get("verified_by_label") or item.get("verified_by") or "")
        src = item.get("source") if isinstance(item.get("source"), dict) else {}
        pno = _int_or_none(src.get("page") or item.get("page"))
        bbox = normalize_bbox(src.get("bbox_norm") or src.get("bbox") or item.get("bbox_norm") or item.get("bbox"))
        table_id = str(src.get("table") or "")
        table_title = str(src.get("table_title") or "")
        printed_line = str(src.get("printed_line") or "")
        value_summary = str(src.get("value_summary") or "")
        detail = str(item.get("detail") or "")

        checks_list: List[InspectorCheck] = []
        for c in item.get("checks") or []:
            if not isinstance(c, dict):
                continue
            checks_list.append(
                InspectorCheck(
                    check=str(c.get("check") or ""),
                    status=str(c.get("status") or ""),
                    detail=str(c.get("detail") or ""),
                    formula=str(c.get("formula") or ""),
                )
            )
        hist_list: List[str] = []
        for h in item.get("history") or []:
            if isinstance(h, dict):
                rd = h.get("round")
                out = str(h.get("outcome") or "").strip()
                if out:
                    hist_list.append(f"Round {rd}: {out}" if rd is not None else out)
            elif h:
                hist_list.append(str(h))

        v_target_kind = "spec"
        v_target_key = str(item.get("fact_key") or item.get("target_key") or iid).strip()
        if kind == "pin":
            v_target_kind = "pin"
            v_target_key = str(src.get("pin_number") or (iid.rsplit(":", 1)[-1] if iid.lower().startswith("pin:") else label)).strip()
        elif kind in ("package", "package_geometry", "two_terminal_package", "package_topology"):
            v_target_kind = "package"
            v_target_key = str(src.get("drawing_id") or src.get("package") or label or iid).strip()
        elif kind == "orderable":
            v_target_kind = "orderable"
            v_target_key = str(label or iid).strip()

        matched_ov = _match_override(
            ov_index,
            v_target_kind,
            (
                v_target_key,
                iid,
                label,
                str(src.get("pin_number") or ""),
                str(src.get("drawing_id") or ""),
                str(src.get("package") or ""),
            ),
        )

        v_rec = InspectorVerificationItem(
            item_id=iid,
            kind=kind,
            section=section,
            label=label,
            verdict=verdict,
            verified_by_label=vb_label,
            page=pno,
            bbox_norm=bbox,
            table_id=table_id,
            table_title=table_title,
            printed_line=printed_line,
            value_summary=value_summary,
            detail=detail,
            checks=tuple(checks_list),
            history=tuple(hist_list),
            target_kind=v_target_kind,
            target_key=v_target_key,
            org_override=matched_ov,
        )
        ver_items_out.append(v_rec)

        cite_bits = [b for b in (f"p. {pno}" if pno else "", table_title or table_id) if b]
        cite = " · ".join(cite_bits)
        if kind == "pin":
            pnum = str(src.get("pin_number") or "").strip()
            if pnum:
                pin_source_by_num[pnum] = (pno, bbox, cite)
        elif kind == "spec_value":
            spec_source_by_id[iid] = (pno, bbox, cite)

    verified_count = int(raw_counts.get("verified") or 0)
    needs_review_count = int(raw_counts.get("needs_review") or 0)
    withheld_count = int(raw_counts.get("withheld") or 0)
    rejected_count = int(raw_counts.get("rejected") or 0)
    pending_count = int(raw_counts.get("pending") or 0)
    if (verified_count + needs_review_count + withheld_count + rejected_count + pending_count) == 0 and ver_items_out:
        for v_rec in ver_items_out:
            if v_rec.verdict == "verified":
                verified_count += 1
            elif v_rec.verdict == "needs_review":
                needs_review_count += 1
            elif v_rec.verdict == "withheld":
                withheld_count += 1
            elif v_rec.verdict == "rejected":
                rejected_count += 1
            else:
                pending_count += 1

    # 3. Specs (from /live specs[] or fallback to /result facts[])
    specs_out: List[InspectorSpec] = []
    raw_specs = live.get("specs") if isinstance(live.get("specs"), list) and live.get("specs") else (
        res.get("specs") if isinstance(res.get("specs"), list) and res.get("specs") else res.get("facts") or []
    )
    for idx, s in enumerate(raw_specs):
        if not isinstance(s, dict):
            continue
        sid = str(s.get("id") or f"spec_{idx + 1}")
        sec = str(s.get("section") or (s.get("conditions") or {}).get("spec_type") or "electrical_characteristics")
        param = str(s.get("parameter") or s.get("key") or s.get("name") or sid)
        sym = str(s.get("symbol") or "")
        cond = s.get("condition")
        if not cond and isinstance(s.get("conditions"), dict):
            cond = ", ".join(f"{k}={v}" for k, v in list(s["conditions"].items())[:3] if k != "spec_type")
        cond_str = str(cond or "").strip()
        st = _normalize_verdict(s.get("state") or s.get("status") or "extracted")
        pno = _int_or_none(s.get("page"))
        bbox = normalize_bbox(s.get("bbox_norm") or s.get("bbox"))
        cite = ""
        if sid in spec_source_by_id:
            v_pno, v_bbox, v_cite = spec_source_by_id[sid]
            pno = pno or v_pno
            bbox = bbox or v_bbox
            cite = v_cite
        if not cite:
            cite_bits = [
                f"p. {pno}" if pno else "",
                format_section_label(sec),
                str(s.get("printed") or "").strip(),
            ]
            cite = " · ".join(b for b in cite_bits if b)
        spec_ov = _match_override(
            ov_index,
            "spec",
            (str(s.get("key") or s.get("fact_key") or ""), sid, param, sym),
        )
        specs_out.append(
            InspectorSpec(
                item_id=sid,
                section=sec,
                section_label=format_section_label(sec),
                parameter=f"{param} ({sym})" if sym and sym.lower() not in param.lower() else param,
                symbol=sym,
                value_text=format_spec_value(s),
                condition=cond_str,
                status=st,
                page=pno,
                bbox_norm=bbox,
                citation=cite,
                note=str(s.get("note") or ""),
                package=str(s.get("package") or ""),
                org_override=spec_ov,
            )
        )

    # 4. Pins
    pins_out: List[InspectorPin] = []
    raw_pins = live.get("pins") if isinstance(live.get("pins"), list) and live.get("pins") else (res.get("pins") or [])
    for p in raw_pins:
        if not isinstance(p, dict):
            continue
        pnum = str(p.get("number") or p.get("pin_number") or "").strip()
        if not pnum:
            continue
        pname = str(p.get("name") or p.get("pin_name") or "")
        etype = str(p.get("electrical_type") or "unspecified")
        roles = p.get("signal_roles") or p.get("role") or ""
        role_str = ", ".join(str(r) for r in roles) if isinstance(roles, list) else str(roles or "")
        desc = str(p.get("description") or "")
        pkg = str(p.get("package") or "")
        st = _normalize_verdict(p.get("state") or p.get("status") or "verified")
        pno = _int_or_none(p.get("page"))
        bbox = normalize_bbox(p.get("bbox_norm") or p.get("bbox"))
        cite = ""
        if pnum in pin_source_by_num:
            vp, vb, vc = pin_source_by_num[pnum]
            pno = pno or vp
            bbox = bbox or vb
            cite = vc
        if not cite and pno:
            cite = f"p. {pno} · Pin {pnum} ({pname})"
        pin_ov = _match_override(ov_index, "pin", (pnum, f"pin:{pnum}", pname))
        pins_out.append(
            InspectorPin(
                number=pnum,
                name=pname,
                electrical_type=etype,
                signal_role=role_str,
                description=desc,
                package=pkg,
                status=st,
                page=pno,
                bbox_norm=bbox,
                citation=cite,
                org_override=pin_ov,
            )
        )

    # 5. Package Geometry
    pkgs_out: List[InspectorPackage] = []
    pkg_geom = live.get("package_geometry") if isinstance(live.get("package_geometry"), dict) else {}
    raw_pkgs = list(pkg_geom.get("packages") or [])
    if not raw_pkgs and isinstance(res.get("packages"), list):
        raw_pkgs = list(res.get("packages") or [])
    elif not raw_pkgs and isinstance(res.get("package_geometry"), dict):
        if isinstance(res["package_geometry"].get("packages"), list):
            raw_pkgs = list(res["package_geometry"]["packages"])
        elif res["package_geometry"].get("package"):
            raw_pkgs = [res["package_geometry"]]

    # Index any package-related verification bboxes or mechanical regions on pages
    pkg_ver_bboxes: List[Tuple[Optional[int], Optional[BBoxNorm]]] = [
        (v.page, v.bbox_norm)
        for v in ver_items_out
        if v.kind in ("package", "package_geometry", "two_terminal_package", "package_topology")
        and v.bbox_norm is not None
    ]
    page_mech_bboxes: Dict[int, BBoxNorm] = {}
    for pg in pages_out:
        for reg in pg.regions:
            rk = str(reg.get("kind") or "").strip().lower()
            rtab = str(reg.get("tab") or "").strip().lower()
            if rtab == "package" or rk in ("mechanical", "package", "land_pattern", "footprint"):
                rb = normalize_bbox(reg.get("bbox_norm") or reg.get("bbox"))
                if rb is not None and pg.page not in page_mech_bboxes:
                    page_mech_bboxes[pg.page] = rb

    for pkg in raw_pkgs:
        if not isinstance(pkg, dict):
            continue
        body_summary, dims = _format_body_dims(pkg.get("body"))
        pads_raw = pkg.get("pads") if isinstance(pkg.get("pads"), list) else []
        pkg_unit = str(pkg.get("unit") or "mm")
        geom_pads = parse_raw_pads(pads_raw, unit=pkg_unit)
        body_rect = parse_raw_body_rect(pkg.get("body"), geom_pads, unit=pkg_unit)
        open_checks = tuple(str(c) for c in (pkg.get("open_checks") or []) if c)
        pkg_name = str(pkg.get("name") or pkg.get("package") or "Package")
        pkg_drawing = str(pkg.get("drawing_id") or pkg.get("drawing_identifier") or "")
        pkg_page = _int_or_none(pkg.get("page") or pkg.get("source_page"))
        pkg_bbox = normalize_bbox(pkg.get("bbox_norm") or pkg.get("bbox"))
        if pkg_bbox is None and pkg_page is not None:
            for vp, vb in pkg_ver_bboxes:
                if vp == pkg_page and vb is not None:
                    pkg_bbox = vb
                    break
        if pkg_bbox is None and pkg_page is not None and pkg_page in page_mech_bboxes:
            pkg_bbox = page_mech_bboxes[pkg_page]
        pkg_ov = _match_override(ov_index, "package", (pkg_drawing, pkg_name))
        pkgs_out.append(
            InspectorPackage(
                name=pkg_name,
                drawing_id=pkg_drawing,
                kind=str(pkg.get("kind") or "package_geometry"),
                status=_normalize_verdict(pkg.get("status") or ("needs_review" if open_checks else "verified")),
                page=pkg_page,
                crop_asset_url=str(pkg.get("crop_asset_url") or ""),
                terminal_count=_int_or_none(pkg.get("terminal_count")) or (len(pads_raw) if pads_raw else None),
                pad_count=len(pads_raw),
                body_summary=body_summary,
                dimensions=tuple(dims),
                open_checks=open_checks,
                note=str(pkg.get("note") or ""),
                org_override=pkg_ov,
                pads=geom_pads,
                body_rect=body_rect,
                bbox_norm=pkg_bbox,
            )
        )

    # 6. Orderables
    ords_out: List[InspectorOrderable] = []
    raw_ords = (
        live.get("orderables")
        or res.get("orderables")
        or (res.get("part") or {}).get("orderables")
        or []
    )
    if isinstance(raw_ords, list) and raw_ords:
        for o in raw_ords:
            if not isinstance(o, dict):
                continue
            code = str(o.get("code") or o.get("mpn") or o.get("orderable") or "").strip()
            if not code:
                continue
            ords_out.append(
                InspectorOrderable(
                    code=code,
                    package_code=str(o.get("package_code") or o.get("package") or "-"),
                    packaging=str(o.get("packaging") or o.get("reel") or o.get("temperature_grade") or "-"),
                    status=str(o.get("status") or o.get("lifecycle") or "active"),
                )
            )
    else:
        # Synthesize clean orderable rows from identity.models / detected_mpns if /result wasn't needed
        seen_codes: set = set()
        pkgs_hint = ", ".join(str(x) for x in (ident.get("detected_packages") or [])[:2]) or (
            pkgs_out[0].name if pkgs_out else "-"
        )
        for cand in list(ident.get("models") or []) + list(ident.get("detected_mpns") or []):
            code = str(cand or "").strip()
            if not code or code in seen_codes:
                continue
            seen_codes.add(code)
            ords_out.append(
                InspectorOrderable(
                    code=code,
                    package_code=pkgs_hint,
                    packaging="-",
                    status="detected",
                )
            )

    return InspectorSnapshot(
        job_id=job_id,
        mpn=mpn,
        manufacturer=manufacturer,
        category_label=category_label,
        status=status,
        step=step,
        pages_count=pages_count,
        cached=cached,
        cache_source=cache_source,
        cost_label=cost_label,
        cost_short=cost_short,
        verified_count=verified_count,
        needs_review_count=needs_review_count,
        withheld_count=withheld_count,
        rejected_count=rejected_count,
        pending_count=pending_count,
        specs=tuple(specs_out),
        pins=tuple(pins_out),
        verification_items=tuple(ver_items_out),
        packages=tuple(pkgs_out),
        orderables=tuple(ords_out),
        pdf_pages=tuple(pages_out),
        org_overrides=tuple(parsed_overrides),
        org_override_count=len(parsed_overrides),
        cloud_revision_id=cloud_rev_id,
    )


def filter_verification_items(
    items: Sequence[InspectorVerificationItem],
    mode: str = "all",
) -> List[InspectorVerificationItem]:
    """Filter verification items by UI pill: 'all' | 'verified' | 'needs_review' | 'failed' | 'org_override'."""
    m = (mode or "all").strip().lower()
    if m == "all":
        return list(items)
    if m == "org_override":
        return [it for it in items if it.org_override is not None]
    if m == "verified":
        return [it for it in items if it.verdict == "verified" and it.org_override is None]
    if m == "needs_review":
        return [it for it in items if it.verdict == "needs_review" and it.org_override is None]
    if m in ("failed", "withheld", "rejected"):
        return [it for it in items if it.verdict in ("withheld", "rejected") and it.org_override is None]
    return list(items)


def format_verification_detail(item: InspectorVerificationItem) -> str:
    """Format a rich verification drawer explanation with quote, org override provenance, checks, and history."""
    lines: List[str] = [
        f"[{item.display_status}]  {item.label}  ({item.kind})",
    ]
    if item.org_override is not None:
        ov = item.org_override
        lines.append("")
        lines.append("Private Org Override (org-scoped — global Coppr Cloud unchanged):")
        lines.append(f"  Coppr Cloud Base Status: {item.verdict.upper().replace('_', ' ')}")
        lines.append(f"  Override Value: {ov.formatted_value()}")
        lines.append(f"  Resolved By: {ov.resolved_by_display()}")
        lines.append(f"  Cited Datasheet Page: Page {ov.cited_page}")
        lines.append(f'  Verbatim Datasheet Quote: "{ov.datasheet_quote}"')
        lines.append(f"  Reason: {ov.reason}")
        if ov.stale_against_cloud_revision:
            rev_txt = f"rev #{ov.base_part_revision_id}" if ov.base_part_revision_id else "an older revision"
            lines.append(
                f"  STALE REVISION WARNING: Override was saved against Coppr Cloud {rev_txt}; "
                "a newer Coppr Cloud revision is now published — re-verify or revert."
            )
        lines.append("")

    if item.verified_by_label:
        lines.append(f"Method: {item.verified_by_label}")
    cite_bits: List[str] = []
    if item.page:
        cite_bits.append(f"Page {item.page}")
    if item.table_title:
        cite_bits.append(item.table_title)
    elif item.table_id:
        cite_bits.append(item.table_id)
    if cite_bits:
        lines.append("Source: " + " · ".join(cite_bits))
    if item.value_summary:
        lines.append(f"Extracted Value: {item.value_summary}")
    if item.printed_line:
        lines.append(f'Datasheet Quote: "{item.printed_line}"')
    if item.detail:
        lines.append(f"Note: {item.detail}")
    if item.checks:
        lines.append("")
        lines.append(f"Deterministic Checks ({len(item.checks)}):")
        for c in item.checks:
            tag = (c.status or "info").upper()
            line = f"  [{tag}] {c.check}"
            if c.detail:
                line += f" — {c.detail}"
            lines.append(line)
            if c.formula:
                lines.append(f"         Formula: {c.formula}")
    if item.history:
        lines.append("")
        lines.append("Verification History:")
        for h in item.history:
            lines.append(f"  - {h}")
    return "\n".join(lines)


def build_agent_handoff_prompt(
    snapshot: InspectorSnapshot,
    item: InspectorVerificationItem,
    pdf_path: str = "",
) -> str:
    """Build a copy-ready structured handoff prompt for any external LLM controlling KiCad.

    Instructs the agent to inspect the actual datasheet PDF page directly,
    update local KiCad files (.kicad_sym/.kicad_mod) as needed, and persist a
    page-cited private org override via `coppr_set_org_override` without ever
    mutating global Coppr Cloud.
    """
    target_kind, target_key = canonical_override_target(item)
    open_checks = [
        c for c in item.checks
        if (c.status or "").strip().lower() not in ("pass", "passed")
    ]
    cited_page = item.page or (item.org_override.cited_page if item.org_override else None)

    lines: List[str] = [
        "# Coppr Verification Handoff (Private Org Override)",
        "",
        "## Component & Target",
        f"- MPN: {snapshot.mpn}",
    ]
    if snapshot.manufacturer:
        lines.append(f"- Manufacturer: {snapshot.manufacturer}")
    if snapshot.job_id:
        lines.append(f"- Coppr Parse Job ID: {snapshot.job_id}")
    if snapshot.cloud_revision_id is not None:
        lines.append(f"- Coppr Cloud Base Revision ID: {snapshot.cloud_revision_id}")
    lines.append(f"- Target Kind: {target_kind}")
    lines.append(f"- Target Key: {target_key}")
    lines.append(f"- Item Label: {item.label}")
    lines.append(f"- Current Coppr Status: {item.verdict}")
    lines.append(f"- Cited Datasheet Page: {f'Page {cited_page}' if cited_page else 'Unspecified — locate in PDF'}")
    lines.append(f"- Datasheet PDF Path: {pdf_path.strip() if pdf_path and pdf_path.strip() else '(open the local datasheet PDF or fetch /v1/jobs/' + (snapshot.job_id or '<job_id>') + '/source)'}")
    if item.value_summary:
        lines.append(f"- Extracted Value: {item.value_summary}")
    if item.printed_line:
        lines.append(f'- Printed Datasheet Line: "{item.printed_line}"')
    if item.detail:
        lines.append(f"- Coppr Note: {item.detail}")

    lines.append("")
    lines.append("## Open / Unsettled Checks")
    if open_checks:
        for chk in open_checks:
            bits = [f"[{chk.status.upper() or 'OPEN'}] {chk.check}"]
            if chk.detail:
                bits.append(chk.detail)
            if chk.formula:
                bits.append(f"(rule: {chk.formula})")
            lines.append("- " + " — ".join(bits))
    else:
        lines.append("- None listed (verify the printed value directly on the cited datasheet page).")

    lines.extend([
        "",
        "## Required Agent Workflow (Two-Layer Trust Policy)",
        f"1. Open the actual datasheet PDF at {f'Page {cited_page}' if cited_page else 'the relevant table/drawing page'} and inspect the printed datasheet directly. Do NOT guess or rely on memory.",
        "2. Verify the exact printed value, pin definition, or package land-pattern geometry on that page.",
        "3. If local KiCad library/project files (`.kicad_sym` / `.kicad_mod`) need updating for this item, patch them cleanly in the user's KiCad project.",
        "4. Persist your verified resolution to the user's private organization overlay by calling the Coppr MCP tool `coppr_set_org_override` with:",
        f'   - `mpn`: "{snapshot.mpn}"',
        f'   - `target_kind`: "{target_kind}"',
        f'   - `target_key`: "{target_key}"',
        "   - `override_value`: <verified JSON object/value>",
        f"   - `cited_page`: {cited_page if cited_page else '<integer >= 1>'}",
        '   - `datasheet_quote`: "<verbatim text copied from the cited PDF page>"',
        '   - `reason`: "<concise explanation of how you verified the open check>"',
        '   - `resolved_by_type`: "agent"',
    ])
    if snapshot.manufacturer:
        lines.append(f'   - `manufacturer`: "{snapshot.manufacturer}"')
    if snapshot.cloud_revision_id is not None:
        lines.append(f"   - `base_part_revision_id`: {snapshot.cloud_revision_id}")
    lines.append(
        "5. Do NOT attempt to mutate global Coppr Cloud (`catalog.*`). `coppr_set_org_override` stores this strictly in your team's private org overlay (`org.part_overrides`), syncing automatically across devices, teammates, KiCad Plugin, and MCP."
    )
    return "\n".join(lines)
