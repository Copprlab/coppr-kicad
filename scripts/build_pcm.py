"""Build and validate an installable KiCad PCM .zip package for Coppr for KiCad.

Supports both KiCad 8/9/10 SWIG packages (PCM v1) and KiCad 11+ IPC packages
(PCM v2 with ``plugins/plugin.json``, ``plugins/requirements.txt``, and multi-scope
entrypoints).

Outputs: dist/coppr-kicad-<version>-pcm.zip
Prints exact PCM repository index fields: download_sha256, download_size, install_size.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import zipfile
from pathlib import Path
from typing import Dict, List, Tuple

ROOT = Path(__file__).resolve().parent.parent
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
REQUIRED_METADATA_KEYS = (
    "$schema",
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
VALID_PCM_SCHEMAS = frozenset({
    "https://go.kicad.org/pcm/schemas/v1",
    "https://go.kicad.org/pcm/schemas/v2",
})
VALID_API_SCOPES = frozenset({
    "pcb",
    "schematic",
    "footprint",
    "symbol",
    "project_manager",
    "footprint_wizard",
})
_PLUGIN_ID_RE = re.compile(r"^[a-zA-Z][-_a-zA-Z0-9.]{0,98}[a-zA-Z0-9]$")
_ACTION_ID_RE = re.compile(r"^[a-zA-Z][-_a-zA-Z0-9.]{0,48}[a-zA-Z0-9]$")
_REQ_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*")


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
    if meta["$schema"] not in VALID_PCM_SCHEMAS:
        raise ValueError(f"Unsupported PCM $schema {meta['$schema']!r}")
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
    for forbidden in ("download_url", "download_sha256", "download_size", "install_size"):
        if forbidden in latest:
            raise ValueError(f"Archive metadata.json must not contain {forbidden!r}")
    runtime = latest.get("runtime")
    if runtime is not None and runtime not in ("swig", "ipc"):
        raise ValueError(f"Unsupported PCM version runtime {runtime!r}")
    if runtime == "ipc" and meta["$schema"] != "https://go.kicad.org/pcm/schemas/v2":
        raise ValueError("IPC runtime packages must use PCM v2 schema (https://go.kicad.org/pcm/schemas/v2)")
    return meta


def validate_plugin_json(plugins_dir: Path) -> Dict[str, object]:
    """Validate ``plugins/plugin.json`` and ``plugins/requirements.txt`` against KiCad 11 api.v1 rules."""
    manifest_path = plugins_dir / "plugin.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Missing KiCad 11 IPC plugin manifest: {manifest_path}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict):
        raise ValueError("plugin.json root must be a JSON object")
    if manifest.get("$schema") != "https://go.kicad.org/api/schemas/v1":
        raise ValueError(f"plugin.json must declare $schema https://go.kicad.org/api/schemas/v1, got {manifest.get('$schema')!r}")
    for key in ("identifier", "name", "description", "runtime", "actions"):
        if key not in manifest or not manifest[key]:
            raise ValueError(f"plugin.json missing required field {key!r}")
    if not _PLUGIN_ID_RE.fullmatch(str(manifest["identifier"])):
        raise ValueError(f"Invalid plugin.json identifier: {manifest['identifier']!r}")
    runtime = manifest["runtime"]
    if not isinstance(runtime, dict) or runtime.get("type") not in ("python", "exec"):
        raise ValueError(f"Invalid plugin.json runtime: {runtime!r}")
    actions = manifest["actions"]
    if not isinstance(actions, list) or not actions:
        raise ValueError("plugin.json actions must be a non-empty list")

    seen_action_ids = set()
    referenced_files: List[str] = []
    for idx, action in enumerate(actions):
        if not isinstance(action, dict):
            raise ValueError(f"plugin.json actions[{idx}] must be an object")
        for req_k in ("identifier", "name", "description", "entrypoint"):
            if not action.get(req_k):
                raise ValueError(f"plugin.json actions[{idx}] missing required field {req_k!r}")
        aid = str(action["identifier"])
        if not _ACTION_ID_RE.fullmatch(aid):
            raise ValueError(f"plugin.json actions[{idx}] invalid identifier {aid!r}")
        if aid in seen_action_ids:
            raise ValueError(f"plugin.json duplicate action identifier {aid!r}")
        seen_action_ids.add(aid)

        scopes = action.get("scopes") or []
        for scope in scopes:
            if scope not in VALID_API_SCOPES:
                raise ValueError(f"plugin.json actions[{idx}] unsupported scope {scope!r}")

        ep = str(action["entrypoint"])
        ep_path = (plugins_dir / ep).resolve()
        if Path(ep).is_absolute() or not ep_path.is_file():
            raise FileNotFoundError(f"plugin.json actions[{idx}] entrypoint not found: {ep}")
        ep_path.relative_to(plugins_dir.resolve())
        referenced_files.append(ep)

        for icon_key in ("icons-light", "icons-dark"):
            for icon_rel in action.get(icon_key) or []:
                if not str(icon_rel).endswith(".png"):
                    raise ValueError(f"plugin.json actions[{idx}] {icon_key} entry must end with .png: {icon_rel!r}")
                icon_path = (plugins_dir / icon_rel).resolve()
                if Path(icon_rel).is_absolute() or not icon_path.is_file():
                    raise FileNotFoundError(f"plugin.json actions[{idx}] icon not found: {icon_rel}")
                icon_path.relative_to(plugins_dir.resolve())
                referenced_files.append(str(icon_rel))

    # Validate requirements.txt for Python IPC plugins
    if runtime["type"] == "python":
        req_path = plugins_dir / "requirements.txt"
        if not req_path.is_file():
            raise FileNotFoundError(f"Missing required IPC dependency manifest: {req_path}")
        pkg_names = set()
        for raw_line in req_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            m = _REQ_NAME_RE.match(line)
            if m:
                pkg_names.add(m.group(0).lower().replace("_", "-"))
        if "kicad-python" not in pkg_names:
            raise ValueError("plugins/requirements.txt must include kicad-python")

    return {"manifest": manifest, "referenced_files": sorted(set(referenced_files))}


def _collect_files(is_ipc: bool) -> List[Tuple[Path, str]]:
    files: List[Tuple[Path, str]] = [
        (ROOT / "metadata.json", "metadata.json"),
        (ROOT / "resources" / "icon.png", "resources/icon.png"),
        (ROOT / "plugins" / "__init__.py", "plugins/__init__.py"),
        (ROOT / "plugins" / "icon.png", "plugins/icon.png"),
    ]
    if is_ipc:
        plugins_dir = ROOT / "plugins"
        files.append((plugins_dir / "plugin.json", "plugins/plugin.json"))
        files.append((plugins_dir / "requirements.txt", "plugins/requirements.txt"))
        for ipc_entry in sorted(plugins_dir.glob("ipc_*.py")):
            files.append((ipc_entry, f"plugins/{ipc_entry.name}"))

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
    meta = _validate_metadata(ROOT / "metadata.json", version)
    runtime = meta["versions"][0].get("runtime") or "swig"
    is_ipc = runtime == "ipc"
    ipc_info: Dict[str, object] = {}
    if is_ipc:
        ipc_info = validate_plugin_json(ROOT / "plugins")

    entries = _collect_files(is_ipc=is_ipc)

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
        required_members = ["metadata.json", "resources/icon.png", "plugins/__init__.py", "plugins/icon.png"]
        if is_ipc:
            required_members.extend(["plugins/plugin.json", "plugins/requirements.txt"])
            for rel in ipc_info.get("referenced_files", []):  # type: ignore[union-attr]
                required_members.append(f"plugins/{rel}")
        for required in required_members:
            if required not in names:
                raise ValueError(f"Built PCM zip is missing {required}")

    raw_zip = zip_path.read_bytes()
    sha256 = hashlib.sha256(raw_zip).hexdigest()
    stats = {
        "version": version,
        "runtime": runtime,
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
