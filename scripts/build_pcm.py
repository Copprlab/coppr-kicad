"""Build and validate an installable KiCad PCM .zip package for Coppr for KiCad.

Outputs: dist/coppr-kicad-<version>-pcm.zip
Prints exact PCM repository index fields: download_sha256, download_size, install_size.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import zipfile
from pathlib import Path
from typing import List, Tuple

ROOT = Path(__file__).resolve().parent.parent
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
REQUIRED_METADATA_KEYS = (
    "$schema",
    "name",
    "description",
    "identifier",
    "type",
    "author",
    "license",
    "versions",
)


def _read_plugin_version() -> str:
    ns: dict = {}
    version_file = ROOT / "plugins" / "coppr_kicad" / "version.py"
    exec(version_file.read_text(encoding="utf-8"), ns)  # noqa: S102
    return str(ns["__version__"])


def _validate_metadata(meta_path: Path, expected_version: str) -> dict:
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    for key in REQUIRED_METADATA_KEYS:
        if key not in meta or not meta[key]:
            raise ValueError(f"metadata.json missing required field {key!r}")
    if meta["identifier"] != "com.copprlab.kicad":
        raise ValueError(f"Unexpected identifier {meta['identifier']!r}")
    if meta["type"] != "plugin":
        raise ValueError(f"Unexpected PCM package type {meta['type']!r}")
    versions = meta["versions"]
    if not isinstance(versions, list) or not versions:
        raise ValueError("metadata.json versions must be a non-empty list")
    latest = versions[0]
    if latest.get("version") != expected_version:
        raise ValueError(
            f"Version mismatch: metadata.json has {latest.get('version')!r}, "
            f"plugins/coppr_kicad/version.py has {expected_version!r}"
        )
    return meta


def _collect_files() -> List[Tuple[Path, str]]:
    files: List[Tuple[Path, str]] = [
        (ROOT / "metadata.json", "metadata.json"),
        (ROOT / "resources" / "icon.png", "resources/icon.png"),
        (ROOT / "plugins" / "__init__.py", "plugins/__init__.py"),
        (ROOT / "plugins" / "icon.png", "plugins/icon.png"),
    ]
    pkg_dir = ROOT / "plugins" / "coppr_kicad"
    for py_file in sorted(pkg_dir.glob("*.py")):
        files.append((py_file, f"plugins/coppr_kicad/{py_file.name}"))

    for src, arc in files:
        if not src.is_file():
            raise FileNotFoundError(f"Missing required PCM package file: {src} ({arc})")
        if arc.endswith(".png") and not src.read_bytes().startswith(PNG_MAGIC):
            raise ValueError(f"{src} is not a valid PNG image")
    return files


def build_pcm(out_dir: Path | None = None) -> dict:
    version = _read_plugin_version()
    _validate_metadata(ROOT / "metadata.json", version)
    entries = _collect_files()

    dist_dir = Path(out_dir) if out_dir else (ROOT / "dist")
    dist_dir.mkdir(parents=True, exist_ok=True)
    zip_path = dist_dir / f"coppr-kicad-{version}-pcm.zip"

    install_size = 0
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for src, arc_name in entries:
            data = src.read_bytes()
            install_size += len(data)
            info = zipfile.ZipInfo(arc_name, date_time=(2026, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, data)

    # Verify archive structure
    with zipfile.ZipFile(zip_path, "r") as zf:
        names = zf.namelist()
        bad = [n for n in names if "__pycache__" in n or n.endswith(".pyc") or ".env" in n]
        if bad:
            raise ValueError(f"Forbidden files found in PCM zip: {bad}")
        for required in ("metadata.json", "resources/icon.png", "plugins/__init__.py", "plugins/icon.png"):
            if required not in names:
                raise ValueError(f"Built PCM zip is missing {required}")

    raw_zip = zip_path.read_bytes()
    sha256 = hashlib.sha256(raw_zip).hexdigest()
    stats = {
        "version": version,
        "zip_path": str(zip_path),
        "file_count": len(entries),
        "download_sha256": sha256,
        "download_size": len(raw_zip),
        "install_size": install_size,
    }
    return stats


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build Coppr for KiCad PCM package")
    parser.add_argument("--out-dir", type=Path, default=None, help="Output directory (default: dist/)")
    args = parser.parse_args(argv)
    stats = build_pcm(args.out_dir)
    print(json.dumps(stats, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
