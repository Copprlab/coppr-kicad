"""Project importer for Coppr Cloud parts and Coppr Parser export zips.

Handles two workflows cleanly:
  1. import_cloud_part(): converts GET /v1/parts JSON into a logically grouped
     .kicad_sym, merges idempotently into <project>/<lib>.kicad_sym, registers
     sym-lib-table, and saves provenance under <project>/coppr_parts/<mpn>/.
     Never fabricates footprints when land-pattern geometry is absent.
  2. import_export_zip(): validates and extracts GET /v1/jobs/{id}/export zip
     with zip-slip and zip-bomb protection, installs .kicad_sym into
     <project>/<lib>.kicad_sym and .kicad_mod into <project>/<lib>.pretty/,
     registers sym-lib-table & fp-lib-table, and preserves provenance files.
"""
from __future__ import annotations

import dataclasses
import io
import json
import re
import zipfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Dict, List, Optional, Tuple

from .config import validate_lib_name
from .kicad_sym import (
    build_symbol_block,
    extract_symbols_from_library,
    register_lib_table,
    sanitize_symbol_name,
    upsert_symbol_in_file,
)

MAX_ZIP_ENTRIES = 500
MAX_ZIP_UNCOMPRESSED_BYTES = 100 * 1024 * 1024  # 100 MB safety ceiling
_SAFE_DIR_RE = re.compile(r"[^A-Za-z0-9._+-]+")


class ImportSecurityError(ValueError):
    """Raised when an archive violates zip-slip, symlink, or size safety guards."""


@dataclasses.dataclass
class ImportResult:
    mpn: str
    manufacturer: str
    lib_name: str
    symbol_ids: List[str] = dataclasses.field(default_factory=list)
    footprint_ids: List[str] = dataclasses.field(default_factory=list)
    footprint_files: List[Path] = dataclasses.field(default_factory=list)
    footprint_status: str = "none"  # "verified" | "draft" | "none"
    sym_lib_path: Optional[Path] = None
    fp_lib_dir: Optional[Path] = None
    sym_table_updated: bool = False
    fp_table_updated: bool = False
    part_dir: Optional[Path] = None
    provenance_files: List[Path] = dataclasses.field(default_factory=list)
    notices: List[str] = dataclasses.field(default_factory=list)

    def summary_text(self) -> str:
        lines = [f"Imported {self.manufacturer} {self.mpn}".strip()]
        if self.symbol_ids:
            lines.append("Symbols: " + ", ".join(self.symbol_ids))
        if self.footprint_ids:
            tag = " (NEEDS REVIEW draft)" if self.footprint_status == "draft" else " (verified)"
            lines.append("Footprints: " + ", ".join(self.footprint_ids) + tag)
        else:
            lines.append("Footprints: none installed")
        if self.sym_lib_path:
            lines.append(f"Symbol library: {self.sym_lib_path}")
        if self.fp_lib_dir and self.footprint_files:
            lines.append(f"Footprint library: {self.fp_lib_dir}")
        for note in self.notices:
            lines.append(f"Note: {note}")
        return "\n".join(lines)


def _safe_folder_name(mpn: str) -> str:
    stem = _SAFE_DIR_RE.sub("_", (mpn or "").strip()).strip("._")
    return stem[:120] or "part"


def _validate_zip_members(zf: zipfile.ZipFile) -> List[zipfile.ZipInfo]:
    infos = zf.infolist()
    if len(infos) > MAX_ZIP_ENTRIES:
        raise ImportSecurityError(
            f"Export archive contains {len(infos)} entries (limit {MAX_ZIP_ENTRIES})."
        )
    total_size = 0
    safe_infos: List[zipfile.ZipInfo] = []
    for info in infos:
        raw_name = info.filename
        if not raw_name or raw_name.endswith("/"):
            continue
        if "\\" in raw_name or raw_name.startswith("/"):
            raise ImportSecurityError(f"Refusing unsafe archive member path: {raw_name!r}")
        if re.match(r"^[A-Za-z]:", raw_name):
            raise ImportSecurityError(f"Refusing drive-prefixed archive member path: {raw_name!r}")
        # Check POSIX symlink bit in external_attr
        mode = (info.external_attr >> 16) & 0xFFFF
        if (mode & 0o170000) == 0o120000:
            raise ImportSecurityError(f"Refusing symlink entry in archive: {raw_name!r}")
        posix = PurePosixPath(raw_name)
        if posix.is_absolute() or any(part in ("", ".", "..") for part in posix.parts):
            raise ImportSecurityError(f"Refusing path-traversal archive member: {raw_name!r}")
        total_size += int(info.file_size or 0)
        if total_size > MAX_ZIP_UNCOMPRESSED_BYTES:
            raise ImportSecurityError(
                f"Export archive uncompressed size exceeds {MAX_ZIP_UNCOMPRESSED_BYTES // (1024 * 1024)} MB."
            )
        safe_infos.append(info)
    return safe_infos


def import_cloud_part(
    part: Dict[str, Any],
    project_dir: Path,
    *,
    lib_name: str = "coppr",
) -> ImportResult:
    """Import a published Coppr Cloud part (`GET /v1/parts`) into a KiCad project.

    Generates and idempotently merges a schematic symbol into
    `<project>/<lib_name>.kicad_sym`, registers `sym-lib-table`, and writes
    provenance into `<project>/coppr_parts/<mpn>/part.json`. Never fabricates
    a footprint when land-pattern geometry is absent.
    """
    if not isinstance(part, dict) or not str(part.get("mpn") or "").strip():
        raise ValueError("Cloud part payload is missing required 'mpn'.")

    lib = validate_lib_name(lib_name)
    proj = Path(project_dir).resolve()
    proj.mkdir(parents=True, exist_ok=True)

    mpn = str(part["mpn"]).strip()
    manufacturer = str(part.get("manufacturer") or "").strip()
    result = ImportResult(
        mpn=mpn,
        manufacturer=manufacturer,
        lib_name=lib,
        footprint_status="none",
    )

    # Save provenance summary in <project>/coppr_parts/<mpn>/part.json
    part_dir = proj / "coppr_parts" / _safe_folder_name(mpn)
    part_dir.mkdir(parents=True, exist_ok=True)
    provenance_doc = {
        "imported_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": "Coppr Cloud API (/v1/parts)",
        "mpn": mpn,
        "manufacturer": manufacturer,
        "family": part.get("family"),
        "description": part.get("description"),
        "lifecycle_status": part.get("lifecycle_status"),
        "revision": part.get("revision"),
        "categories": part.get("categories") or [],
        "fact_count": len(part.get("facts") or []),
        "pin_count": len(part.get("pins") or []),
        "orderables": part.get("orderables") or [],
        "facts": part.get("facts") or [],
        "pins": part.get("pins") or [],
    }
    part_json_path = part_dir / "part.json"
    part_json_path.write_text(json.dumps(provenance_doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    result.part_dir = part_dir
    result.provenance_files.append(part_json_path)

    pins = part.get("pins") or []
    if not pins:
        result.notices.append(
            "This Coppr Cloud part has no published pin table yet; generated a placeholder symbol body without pins."
        )

    sym_name, sym_block = build_symbol_block(part, footprint="", source_label="Coppr Cloud")
    sym_lib_path = proj / f"{lib}.kicad_sym"
    upsert_symbol_in_file(sym_lib_path, sym_block, sym_name)
    result.sym_lib_path = sym_lib_path
    result.symbol_ids.append(f"{lib}:{sym_name}")

    result.sym_table_updated = register_lib_table(
        proj / "sym-lib-table",
        "sym_lib_table",
        lib,
        f"${{KIPRJMOD}}/{lib}.kicad_sym",
        "Coppr verified schematic symbols",
    )

    # Honest engineering guard: never fabricate footprints from package codes
    pkg_codes = sorted({
        str(o.get("package_code")).strip()
        for o in (part.get("orderables") or [])
        if isinstance(o, dict) and o.get("package_code")
    })
    pkg_hint = f" Reported manufacturer package code(s): {', '.join(pkg_codes)}." if pkg_codes else ""
    result.notices.append(
        "No footprint was installed: Coppr Cloud /v1/parts provides verified specs and pinouts "
        "without land-pattern geometry (footprints are never fabricated)."
        + pkg_hint
        + " Assign an existing KiCad footprint or parse the datasheet in Tab 2 to export a land pattern."
    )
    return result


def _link_footprint_property(symbol_block: str, footprint_id: str) -> str:
    """Fill an empty Footprint property in a symbol block without clobbering existing values."""
    if not footprint_id:
        return symbol_block
    return re.sub(
        r'(\(property\s+"Footprint"\s+)""',
        rf'\1"{footprint_id}"',
        symbol_block,
        count=1,
    )


def _part_from_export_draft_or_json(
    part_doc: Optional[Dict[str, Any]],
    draft_doc: Optional[Dict[str, Any]],
    mpn: str,
    manufacturer: str,
) -> Optional[Dict[str, Any]]:
    """Build a symbol-generator part dict from a symbol-only parser export."""
    if isinstance(draft_doc, dict) and isinstance(draft_doc.get("symbol"), dict):
        draft_pins = draft_doc["symbol"].get("pins") or []
        if draft_pins:
            return {
                "mpn": draft_doc.get("mpn") or mpn,
                "manufacturer": draft_doc.get("manufacturer") or manufacturer,
                "description": draft_doc.get("description") or "",
                "category": draft_doc.get("category") or "",
                "datasheet_url": draft_doc.get("datasheet_url") or "",
                "pins": [
                    {
                        "pin_number": str(p.get("number") or ""),
                        "pin_name": str(p.get("name") or p.get("number") or ""),
                        "electrical_type": p.get("electrical") or "unspecified",
                        "signal_roles": [p["group"]] if p.get("group") else [],
                    }
                    for p in draft_pins
                    if isinstance(p, dict)
                ],
                "revision": {"label": "parser-export", "verification_status": "needs_review"},
            }
    if isinstance(part_doc, dict) and (part_doc.get("pins") or []):
        src = part_doc.get("source") or {}
        return {
            "mpn": src.get("mpn") or mpn,
            "manufacturer": src.get("manufacturer") or manufacturer,
            "description": f"{src.get('manufacturer', '')} {src.get('mpn', '')}".strip(),
            "category": src.get("category") or "",
            "datasheet_url": src.get("datasheet_url") or src.get("datasheet_copy_url") or "",
            "pins": [
                {
                    "pin_number": str(p.get("number") or ""),
                    "pin_name": str(p.get("name") or p.get("number") or ""),
                    "electrical_type": p.get("electrical_type") or p.get("electrical") or "unspecified",
                    "signal_roles": p.get("signal_roles") or [],
                }
                for p in (part_doc.get("pins") or [])
                if isinstance(p, dict)
            ],
            "revision": {
                "label": f"job-{str(src.get('job_id') or '')[:8]}" if src.get("job_id") else "parser-export",
                "verification_status": "verified",
            },
        }
    return None


def import_export_zip(
    zip_bytes: bytes,
    project_dir: Path,
    *,
    lib_name: str = "coppr",
    fallback_mpn: str = "",
    fallback_manufacturer: str = "",
) -> ImportResult:
    """Safely extract and import a Coppr Parser export zip (`GET /v1/jobs/{id}/export`)."""
    lib = validate_lib_name(lib_name)
    proj = Path(project_dir).resolve()
    proj.mkdir(parents=True, exist_ok=True)

    try:
        zf = zipfile.ZipFile(io.BytesIO(zip_bytes), "r")
    except zipfile.BadZipFile as exc:
        raise ValueError(f"Invalid Coppr export zip archive: {exc}") from exc

    with zf:
        safe_infos = _validate_zip_members(zf)
        members: Dict[str, bytes] = {info.filename: zf.read(info) for info in safe_infos}

    part_doc: Optional[Dict[str, Any]] = None
    if "part.json" in members:
        try:
            parsed = json.loads(members["part.json"].decode("utf-8"))
            if isinstance(parsed, dict):
                part_doc = parsed
        except (UnicodeDecodeError, ValueError):
            part_doc = None

    draft_doc: Optional[Dict[str, Any]] = None
    for name, data in members.items():
        if name.endswith(".component-draft.json"):
            try:
                parsed = json.loads(data.decode("utf-8"))
                if isinstance(parsed, dict):
                    draft_doc = parsed
                    break
            except (UnicodeDecodeError, ValueError):
                pass

    source_meta = (part_doc or {}).get("source") or {}
    mpn = str(source_meta.get("mpn") or (draft_doc or {}).get("mpn") or fallback_mpn or "coppr_part").strip()
    manufacturer = str(
        source_meta.get("manufacturer") or (draft_doc or {}).get("manufacturer") or fallback_manufacturer or ""
    ).strip()

    result = ImportResult(mpn=mpn, manufacturer=manufacturer, lib_name=lib)
    part_dir = proj / "coppr_parts" / _safe_folder_name(mpn)
    part_dir.mkdir(parents=True, exist_ok=True)
    result.part_dir = part_dir

    # Write provenance files (part.json, facts.csv, README.md, coppr/*) safely under part_dir
    kicad_syms: List[Tuple[str, str]] = []
    kicad_mods: List[Tuple[str, bytes]] = []
    for rel_name, data in sorted(members.items()):
        posix = PurePosixPath(rel_name)
        suffix = posix.suffix.lower()
        if suffix == ".kicad_sym":
            kicad_syms.append((rel_name, data.decode("utf-8")))
            continue
        if suffix == ".kicad_mod":
            kicad_mods.append((posix.name, data))
            continue
        # Store provenance files under part_dir (preserving safe relative subdirs like coppr/)
        dest = (part_dir / Path(*posix.parts)).resolve()
        if not str(dest).startswith(str(part_dir.resolve())):
            raise ImportSecurityError(f"Archive path escaped target directory: {rel_name!r}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        result.provenance_files.append(dest)

    # Install .kicad_mod footprints into <project>/<lib>.pretty/
    if kicad_mods:
        pretty_dir = proj / f"{lib}.pretty"
        pretty_dir.mkdir(parents=True, exist_ok=True)
        result.fp_lib_dir = pretty_dir
        any_draft = False
        for mod_filename, data in kicad_mods:
            stem = sanitize_symbol_name(Path(mod_filename).stem)
            out_mod = pretty_dir / f"{stem}.kicad_mod"
            out_mod.write_bytes(data)
            result.footprint_files.append(out_mod)
            result.footprint_ids.append(f"{lib}:{stem}")
            text = data.decode("utf-8", errors="replace")
            if "NEEDS REVIEW" in text:
                any_draft = True
        result.footprint_status = "draft" if any_draft else "verified"
        if any_draft:
            result.notices.append(
                "Imported footprint is marked NEEDS REVIEW — confirm dimensions against the datasheet before fabrication."
            )
        result.fp_table_updated = register_lib_table(
            proj / "fp-lib-table",
            "fp_lib_table",
            lib,
            f"${{KIPRJMOD}}/{lib}.pretty",
            "Coppr verified PCB footprints",
        )
    else:
        result.footprint_status = "none"
        result.notices.append(
            "This parse export did not include a .kicad_mod land pattern (symbol/provenance only)."
        )

    # Install .kicad_sym symbols into <project>/<lib>.kicad_sym
    sym_lib_path = proj / f"{lib}.kicad_sym"
    primary_fp = result.footprint_ids[0] if result.footprint_ids else ""
    installed_any_sym = False

    if kicad_syms:
        for _, sym_text in kicad_syms:
            for sym_name, sym_block in extract_symbols_from_library(sym_text):
                if primary_fp:
                    sym_block = _link_footprint_property(sym_block, primary_fp)
                upsert_symbol_in_file(sym_lib_path, sym_block, sym_name)
                sym_id = f"{lib}:{sym_name}"
                if sym_id not in result.symbol_ids:
                    result.symbol_ids.append(sym_id)
                installed_any_sym = True
    else:
        # Fallback for symbol-only parser exports (component-draft.json or part.json pins)
        fallback_part = _part_from_export_draft_or_json(part_doc, draft_doc, mpn, manufacturer)
        if fallback_part is not None:
            job_id = str(source_meta.get("job_id") or "")
            src_label = f"Coppr Parser Job {job_id[:8]}" if job_id else "Coppr Parser"
            sym_name, sym_block = build_symbol_block(
                fallback_part,
                footprint=primary_fp,
                source_label=src_label,
            )
            upsert_symbol_in_file(sym_lib_path, sym_block, sym_name)
            result.symbol_ids.append(f"{lib}:{sym_name}")
            installed_any_sym = True

    if installed_any_sym:
        result.sym_lib_path = sym_lib_path
        result.sym_table_updated = register_lib_table(
            proj / "sym-lib-table",
            "sym_lib_table",
            lib,
            f"${{KIPRJMOD}}/{lib}.kicad_sym",
            "Coppr verified schematic symbols",
        )

    return result
