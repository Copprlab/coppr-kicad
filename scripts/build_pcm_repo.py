"""Build a deterministic KiCad PCM v1 custom repository from pcm-registry/.

Generates the three files required by KiCad 8, 9, and 10's Plugin and Content
Manager (PCM):
  - packages.json   ({"packages": [<metadata.json>, ...]})
  - resources.zip   (<identifier>/icon.png for each package)
  - repository.json (KiCad PCM v1 Repository manifest with exact SHA-256 hashes)

Zero third-party dependencies — uses only the Python standard library.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import struct
import subprocess
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_REGISTRY_DIR = ROOT / "pcm-registry"
DEFAULT_OUT_DIR = ROOT / "dist" / "pcm-repo"
DEFAULT_BASE_URL = "https://copprlab.com/kicad"
DEFAULT_REPO_NAME = "Coppr Official KiCad Repository"
DEFAULT_MAINTAINER_NAME = "Coppr"
DEFAULT_MAINTAINER_WEB = "https://copprlab.com"
DEFAULT_MAINTAINER_EMAIL = "support@copprlab.com"

REPOSITORY_SCHEMA_URL = "https://go.kicad.org/pcm/schemas/v1#/definitions/Repository"
PACKAGE_SCHEMA_URL = "https://go.kicad.org/pcm/schemas/v1"

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
ICON_DIMENSIONS = (64, 64)
ZIP_FIXED_DATE_TIME = (2026, 1, 1, 0, 0, 0)
MIN_SCHEMA_TIMESTAMP = 946684800  # 2000-01-01 00:00:00 UTC (schema requires ^2\d\d\d-...)

_IDENTIFIER_RE = re.compile(r"^[a-zA-Z][-a-zA-Z0-9.]{0,98}[a-zA-Z0-9]$")
_VERSION_RE = re.compile(r"^\d{1,4}(\.\d{1,4}(\.\d{1,6})?)?$")
_KICAD_VERSION_RE = re.compile(r"^\d{1,2}(\.\d{1,2}(\.\d{1,2})?)?$")
_SHA256_RE = re.compile(r"^[a-f0-9]{64}$")
_PACKAGE_TYPES = frozenset({"plugin", "library", "colortheme"})
_VERSION_STATUSES = frozenset({"stable", "testing", "development", "deprecated"})
_VERSION_RUNTIMES = frozenset({"swig", "ipc"})
_SUPPORTED_PACKAGE_SCHEMAS = frozenset({
    "https://go.kicad.org/pcm/schemas/v1",
    "https://go.kicad.org/pcm/schemas/v2",
})
_REQUIRED_PACKAGE_FIELDS = (
    "name",
    "description",
    "description_full",
    "identifier",
    "type",
    "author",
    "license",
    "resources",
    "versions",
)


def _format_utc(timestamp: int) -> str:
    if timestamp < MIN_SCHEMA_TIMESTAMP:
        raise ValueError(
            f"Timestamp {timestamp} is before 2000-01-01 UTC and violates KiCad PCM v1 schema"
        )
    return datetime.fromtimestamp(timestamp, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _normalize_base_url(base_url: str) -> str:
    cleaned = base_url.strip().rstrip("/")
    if not cleaned.startswith(("https://", "http://")):
        raise ValueError(f"base_url must start with https:// or http://, got {base_url!r}")
    return cleaned


def _git_clean_commit_timestamp(path: Path) -> Optional[int]:
    """Return latest git commit unix timestamp for a clean tracked file, or None."""
    try:
        resolved = path.resolve()
        parent = resolved.parent
        status = subprocess.run(
            ["git", "status", "--porcelain", "--", str(resolved)],
            cwd=parent,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if status.returncode != 0 or status.stdout.strip():
            return None
        log = subprocess.run(
            ["git", "log", "-1", "--format=%ct", "--", str(resolved)],
            cwd=parent,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if log.returncode != 0:
            return None
        raw = log.stdout.strip()
        return int(raw) if raw else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _resolve_timestamp(paths: Sequence[Path], explicit_timestamp: Optional[int]) -> int:
    if explicit_timestamp is not None:
        return int(explicit_timestamp)

    env_epoch = os.environ.get("SOURCE_DATE_EPOCH", "").strip()
    if env_epoch:
        return int(env_epoch)

    stamps: List[int] = []
    for path in paths:
        git_ts = _git_clean_commit_timestamp(path)
        if git_ts is not None:
            stamps.append(git_ts)
        else:
            stamps.append(int(path.stat().st_mtime))
    if not stamps:
        raise ValueError("Cannot derive timestamp without input files")
    return max(stamps)


def _validate_package_metadata(meta_path: Path, expected_identifier: str) -> dict:
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON in {meta_path}: {exc}") from exc

    if not isinstance(meta, dict):
        raise ValueError(f"{meta_path} must contain a JSON object")

    for field in _REQUIRED_PACKAGE_FIELDS:
        if field not in meta or not meta[field]:
            raise ValueError(f"{meta_path} missing required field {field!r}")

    identifier = meta["identifier"]
    if not isinstance(identifier, str) or not _IDENTIFIER_RE.fullmatch(identifier):
        raise ValueError(f"{meta_path} has invalid identifier {identifier!r}")
    if identifier != expected_identifier:
        raise ValueError(
            f"{meta_path} identifier {identifier!r} does not match directory {expected_identifier!r}"
        )

    pkg_type = meta["type"]
    if pkg_type not in _PACKAGE_TYPES:
        raise ValueError(f"{meta_path} has unsupported type {pkg_type!r}")

    versions = meta["versions"]
    if not isinstance(versions, list) or not versions:
        raise ValueError(f"{meta_path} versions must be a non-empty list")

    seen_versions = set()
    for idx, ver in enumerate(versions):
        if not isinstance(ver, dict):
            raise ValueError(f"{meta_path} versions[{idx}] must be an object")
        version_str = ver.get("version")
        if not isinstance(version_str, str) or not _VERSION_RE.fullmatch(version_str):
            raise ValueError(f"{meta_path} versions[{idx}] invalid version {version_str!r}")
        if version_str in seen_versions:
            raise ValueError(f"{meta_path} duplicate version {version_str!r}")
        seen_versions.add(version_str)

        status = ver.get("status")
        if status not in _VERSION_STATUSES:
            raise ValueError(f"{meta_path} versions[{idx}] invalid status {status!r}")

        kicad_ver = ver.get("kicad_version")
        if not isinstance(kicad_ver, str) or not _KICAD_VERSION_RE.fullmatch(kicad_ver):
            raise ValueError(
                f"{meta_path} versions[{idx}] invalid kicad_version {kicad_ver!r}"
            )

        kicad_ver_max = ver.get("kicad_version_max")
        if kicad_ver_max is not None:
            if not isinstance(kicad_ver_max, str) or not _KICAD_VERSION_RE.fullmatch(kicad_ver_max):
                raise ValueError(
                    f"{meta_path} versions[{idx}] invalid kicad_version_max {kicad_ver_max!r}"
                )

        runtime = ver.get("runtime")
        if runtime is not None and runtime not in _VERSION_RUNTIMES:
            raise ValueError(
                f"{meta_path} versions[{idx}] invalid runtime {runtime!r}"
            )

        download_url = ver.get("download_url")
        if not isinstance(download_url, str) or not download_url.startswith("https://"):
            raise ValueError(
                f"{meta_path} versions[{idx}] download_url must be an https:// URL, got {download_url!r}"
            )

        download_sha256 = ver.get("download_sha256")
        if not isinstance(download_sha256, str) or not _SHA256_RE.fullmatch(download_sha256):
            raise ValueError(
                f"{meta_path} versions[{idx}] invalid download_sha256 {download_sha256!r}"
            )

        for size_field in ("download_size", "install_size"):
            size_val = ver.get(size_field)
            if isinstance(size_val, bool) or not isinstance(size_val, int) or size_val <= 0:
                raise ValueError(
                    f"{meta_path} versions[{idx}] {size_field} must be a positive int, got {size_val!r}"
                )

    return meta


def _validate_icon_png(icon_path: Path) -> bytes:
    if not icon_path.is_file():
        raise FileNotFoundError(f"Missing required package icon: {icon_path}")
    data = icon_path.read_bytes()
    if len(data) < 24 or not data.startswith(PNG_MAGIC) or data[12:16] != b"IHDR":
        raise ValueError(f"{icon_path} is not a valid PNG image")
    width, height = struct.unpack(">II", data[16:24])
    if (width, height) != ICON_DIMENSIONS:
        raise ValueError(
            f"{icon_path} must be {ICON_DIMENSIONS[0]}x{ICON_DIMENSIONS[1]} PNG, "
            f"got {width}x{height}"
        )
    return data


def _discover_registry_packages(registry_dir: Path) -> List[Tuple[str, Path, dict, Path, bytes]]:
    if not registry_dir.is_dir():
        raise FileNotFoundError(f"PCM registry directory not found: {registry_dir}")

    discovered: List[Tuple[str, Path, dict, Path, bytes]] = []
    for entry in sorted(registry_dir.iterdir(), key=lambda p: p.name):
        if not entry.is_dir() or entry.name.startswith("."):
            continue
        meta_path = entry / "metadata.json"
        if not meta_path.is_file():
            raise FileNotFoundError(f"Registry package directory missing metadata.json: {entry}")
        icon_path = entry / "icon.png"
        meta = _validate_package_metadata(meta_path, expected_identifier=entry.name)
        icon_bytes = _validate_icon_png(icon_path)
        discovered.append((meta["identifier"], meta_path, meta, icon_path, icon_bytes))

    if not discovered:
        raise ValueError(f"No packages found in PCM registry directory: {registry_dir}")
    return discovered


def _serialize_json_lf(obj: dict) -> bytes:
    return (json.dumps(obj, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def _build_resources_zip_bytes(entries: Sequence[Tuple[str, bytes]]) -> bytes:
    """Build deterministic resources.zip bytes in memory and verify structure."""
    import io

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for identifier, icon_bytes in sorted(entries, key=lambda item: item[0]):
            arc_name = f"{identifier}/icon.png"
            info = zipfile.ZipInfo(arc_name, date_time=ZIP_FIXED_DATE_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, icon_bytes)

    raw_zip = buf.getvalue()

    # Verify archive integrity and exact contents before writing to disk
    with zipfile.ZipFile(io.BytesIO(raw_zip), "r") as zf:
        if zf.testzip() is not None:
            raise ValueError("Generated resources.zip failed CRC integrity check")
        names = zf.namelist()
        expected_names = [f"{identifier}/icon.png" for identifier, _ in sorted(entries)]
        if names != expected_names:
            raise ValueError(f"Unexpected resources.zip entries: {names!r} != {expected_names!r}")
        for identifier, icon_bytes in entries:
            if zf.read(f"{identifier}/icon.png") != icon_bytes:
                raise ValueError(f"Icon bytes mismatch in resources.zip for {identifier}")

    return raw_zip


def _atomic_write_bytes(dest: Path, data: bytes) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.name}.{os.getpid()}.tmp")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, dest)
    except Exception:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
        raise


def build_pcm_repo(
    out_dir: Path | None = None,
    *,
    registry_dir: Path | None = None,
    base_url: str = DEFAULT_BASE_URL,
    repo_name: str = DEFAULT_REPO_NAME,
    maintainer_name: str = DEFAULT_MAINTAINER_NAME,
    maintainer_web: str = DEFAULT_MAINTAINER_WEB,
    maintainer_email: str = DEFAULT_MAINTAINER_EMAIL,
    timestamp: Optional[int] = None,
) -> Dict[str, object]:
    """Generate packages.json, resources.zip, and repository.json in out_dir."""
    reg_dir = Path(registry_dir) if registry_dir is not None else DEFAULT_REGISTRY_DIR
    target_dir = Path(out_dir) if out_dir is not None else DEFAULT_OUT_DIR
    clean_base_url = _normalize_base_url(base_url)

    discovered = _discover_registry_packages(reg_dir)
    meta_paths = [item[1] for item in discovered]
    icon_paths = [item[3] for item in discovered]

    packages_ts = _resolve_timestamp(meta_paths, timestamp)
    resources_ts = _resolve_timestamp(icon_paths, timestamp)
    packages_time_utc = _format_utc(packages_ts)
    resources_time_utc = _format_utc(resources_ts)

    # 1. packages.json — matches KiCad's official PackageArray schema (pcm.v1 / pcm.v2)
    packages_list = []
    for _, _, meta, _, _ in discovered:
        pkg = dict(meta)
        pkg_schema = pkg.get("$schema")
        if pkg_schema is not None and pkg_schema not in _SUPPORTED_PACKAGE_SCHEMAS:
            raise ValueError(f"Unsupported package $schema {pkg_schema!r}")
        pkg.setdefault("$schema", PACKAGE_SCHEMA_URL)
        packages_list.append(pkg)
    packages_doc = {"packages": packages_list}
    packages_bytes = _serialize_json_lf(packages_doc)
    packages_sha256 = _sha256_hex(packages_bytes)

    # 2. resources.zip — deterministic archive with <identifier>/icon.png
    resources_bytes = _build_resources_zip_bytes(
        [(identifier, icon_bytes) for identifier, _, _, _, icon_bytes in discovered]
    )
    resources_sha256 = _sha256_hex(resources_bytes)

    # 3. repository.json — matches KiCad's official Repository schema (pcm.v1.schema.json)
    repository_doc = {
        "$schema": REPOSITORY_SCHEMA_URL,
        "maintainer": {
            "name": maintainer_name,
            "contact": {
                "web": maintainer_web,
                "email": maintainer_email,
            },
        },
        "name": repo_name,
        "packages": {
            "sha256": packages_sha256,
            "update_time_utc": packages_time_utc,
            "update_timestamp": packages_ts,
            "url": f"{clean_base_url}/packages.json",
        },
        "resources": {
            "sha256": resources_sha256,
            "update_time_utc": resources_time_utc,
            "update_timestamp": resources_ts,
            "url": f"{clean_base_url}/resources.zip",
        },
    }
    repository_bytes = _serialize_json_lf(repository_doc)
    repository_sha256 = _sha256_hex(repository_bytes)

    packages_path = target_dir / "packages.json"
    resources_path = target_dir / "resources.zip"
    repository_path = target_dir / "repository.json"

    _atomic_write_bytes(packages_path, packages_bytes)
    _atomic_write_bytes(resources_path, resources_bytes)
    _atomic_write_bytes(repository_path, repository_bytes)

    return {
        "out_dir": str(target_dir),
        "base_url": clean_base_url,
        "package_count": len(packages_list),
        "package_identifiers": [pkg["identifier"] for pkg in packages_list],
        "repository_json": {
            "path": str(repository_path),
            "sha256": repository_sha256,
            "size": len(repository_bytes),
        },
        "packages_json": {
            "path": str(packages_path),
            "sha256": packages_sha256,
            "size": len(packages_bytes),
            "update_timestamp": packages_ts,
            "update_time_utc": packages_time_utc,
        },
        "resources_zip": {
            "path": str(resources_path),
            "sha256": resources_sha256,
            "size": len(resources_bytes),
            "update_timestamp": resources_ts,
            "update_time_utc": resources_time_utc,
        },
    }


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build deterministic KiCad PCM v1 repository files (repository.json, packages.json, resources.zip)"
    )
    parser.add_argument(
        "--registry-dir",
        type=Path,
        default=DEFAULT_REGISTRY_DIR,
        help="Input PCM registry directory containing <identifier>/metadata.json and icon.png",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=DEFAULT_OUT_DIR,
        help="Output directory for repository.json, packages.json, and resources.zip",
    )
    parser.add_argument(
        "--base-url",
        default=DEFAULT_BASE_URL,
        help="Public HTTPS base URL where the PCM repository files are served",
    )
    parser.add_argument(
        "--name",
        default=DEFAULT_REPO_NAME,
        help="Repository display name in KiCad PCM",
    )
    parser.add_argument(
        "--timestamp",
        type=int,
        default=None,
        help="Optional explicit Unix timestamp (UTC) for update_timestamp/update_time_utc",
    )
    args = parser.parse_args(argv)
    summary = build_pcm_repo(
        args.out_dir,
        registry_dir=args.registry_dir,
        base_url=args.base_url,
        repo_name=args.name,
        timestamp=args.timestamp,
    )
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
