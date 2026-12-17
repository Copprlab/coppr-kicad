# KiCad 11 IPC Plugin (`v2.0.0`) & PCM v2 Release Runbook

> **FREEZE NOTICE (GitLab Official PCM MR `!789`):**
> Do **not** merge `feat/kicad-11-ipc-v2` to `main`, do **not** overwrite `pcm-registry/com.copprlab.kicad/metadata.json` on `main`, and do **not** modify tag/release `v1.3.0` or `copprlab.com/kicad/repository.json` until KiCad official PCM MR `!789` has been merged.

## Architecture Overview (`v2.0.0`)

- **Shared Core (`95%+` shared with `v1.3.x`):** `dialog.py`, `inspector_dialog.py`, `inspector_model.py`, `api.py`, `auth.py`, `importer.py`, `kicad_sym.py`, `cad_preview.py`, `triage.py`, `theme.py`, `config.py`.
- **Backend Abstraction (`plugins/coppr_kicad/backend.py`):**
  - `SwigBackend`: Wraps `pcb_bridge.py` (`pcbnew.ActionPlugin`) with zero regressions for KiCad 8/9/10.
  - `IpcBackend` (`plugins/coppr_kicad/ipc_bridge.py`): Connects to KiCad 11+ out-of-process over `kicad-python` (`kipy`) with multi-scope support across **PCB Editor**, **Schematic Editor**, and **Project Manager**:
    - Active PCB & Schematic document/project path (`GetOpenDocuments`)
    - Save & dirty-state check (`SaveDocument`, `GetDocumentModifiedState`)
    - Reference lookup, selection, and focus/highlight (`GetItems`, `ClearSelection`, `AddToSelection`, `FocusOnItems`) in **both** PCB Editor and Schematic Editor
    - Footprint placement (`PlaceFootprintFromLibrary` with `ParseAndCreateItemsFromString` fallback)
    - Schematic symbol placement (`PlaceSymbolFromLibrary` with live `AddLibraryTableEntry` / `ReloadLibrary`)
- **KiCad 11 IPC Manifests:**
  - `plugins/plugin.json`: Conforms to `https://go.kicad.org/api/schemas/v1` with thin scope-specific entrypoints (`ipc_pcb.py`, `ipc_schematic.py`, `ipc_project.py`, `ipc_review.py` — intentionally passing zero `args` because KiCad 11's `API_PLUGIN_MANAGER` places `action.args` before the script path on the Python command line).
  - `plugins/requirements.txt`: Pins `kicad-python>=0.9.3,<2.0` and `wxPython>=4.2.5,<5.0`.
- **Staged Dual-Version PCM v2 Registry Manifest:**
  - `pcm-v2-staging/com.copprlab.kicad/metadata.json` (`$schema: "https://go.kicad.org/pcm/schemas/v2"`):
    - `2.0.0`: `"runtime": "ipc"`, `"kicad_version": "11.0"` -> served to KiCad 11+ users.
    - `1.3.0` (and historical `1.2.1`–`1.0.0`): `"runtime": "swig"`, `"kicad_version": "8.0"`, `"kicad_version_max": "10.99"` -> served automatically to KiCad 8, 9, and 10 users with every shipped SHA-256 preserved byte-for-byte.

## Empirical Windows Bundled Python & Wheel Findings (`11.0.0-rc1`)

Verified directly against `kicad-11.0.0-rc1-x86_64.exe` installed on Windows Server 2022 (`C:\Program Files\KiCad\11.0`):

- **Bundled Windows Python:** `Python 3.14.9` (`python314.dll`).
- **KiCad 11 `API_PLUGIN_MANAGER` pip command:**
  `python -m pip install --no-input --isolated --only-binary :all: --require-virtualenv --exists-action i -r requirements.txt`
- **Windows Result:** **Zero wheel blockers.** Both `kicad-python 0.9.3` (plus `pynng 0.9.0`, `protobuf 5.29.6`, `zstandard 0.25.0`, `cffi 2.1.1`, `rpds-py 2026.9.1`) and `wxPython 4.4.0` (`wxpython-4.4.0-cp314-cp314-win_amd64.whl` + `numpy 2.5.5`) resolve and install cleanly as binary wheels.
- **macOS:** `wxPython 4.4.0` provides binary wheels for `cp311`–`cp315` on both `x86_64` and `arm64`.
- **Linux Caveat:** `wxPython 4.4.0` on PyPI publishes `manylinux_2_39_x86_64` wheels (`cp311`–`cp315`), which install cleanly on Ubuntu 24.04+, Debian 13+, Fedora 40+, and Arch (glibc >= 2.39). Older Linux distros with glibc < 2.39 (e.g. Ubuntu 22.04) cannot satisfy `wxPython` under `--only-binary :all:` from PyPI alone and need a distro `python3-wxgtk4.0` / extras wheel index.
- **`kicad-python` Version Timing:** `kicad-python 0.9.3` is the latest PyPI release during `11.0.0-rc1` (targeting KiCad 10.0.8 APIs). Full KiCad 11 wrappers (`PlaceSymbolFromLibrary`, `PlaceFootprintFromLibrary`, `GetDocumentModifiedState`, `FocusOnItems`, `AddLibraryTableEntry`) live on `kicad-python main` (`0.10.0.dev0`) and will ship on PyPI with KiCad 11.0 GA. Once `kicad-python 0.10.0` is published on PyPI, bump `plugins/requirements.txt` lower bound to `kicad-python>=0.10.0,<2.0` before cutting the final `v2.0.0` release.

## Exact Post-MR-`!789` Release & Promotion Steps

1. Confirm GitLab MR `!789` (`v1.3.0`) is merged in `kicad/addons/metadata` and `kicad-python >= 0.10.0` is live on PyPI for KiCad 11.0 GA.
2. On `feat/kicad-11-ipc-v2`, bump `plugins/requirements.txt` to `kicad-python>=0.10.0,<2.0` if `0.10.0` has been published, then re-run `pytest -v` and `python scripts/build_pcm.py` to capture final deterministic `download_sha256`, `download_size`, and `install_size` for `dist/coppr-kicad-2.0.0-pcm.zip`.
3. Merge `feat/kicad-11-ipc-v2` into `main` via PR (never force-push `main` or alter `v1.3.0`).
4. Tag `v2.0.0` on `main`, push tag `v2.0.0`, and publish GitHub Release `v2.0.0` attaching `dist/coppr-kicad-2.0.0-pcm.zip` (verify HTTP 200 on `https://github.com/Copprlab/coppr-kicad/releases/download/v2.0.0/coppr-kicad-2.0.0-pcm.zip`).
5. Promote `pcm-v2-staging/com.copprlab.kicad/metadata.json` -> `pcm-registry/com.copprlab.kicad/metadata.json` (verifying `2.0.0` hashes match the published GitHub Release asset and all `1.x` SWIG hashes remain untouched with `"runtime": "swig"` and `"kicad_version_max": "10.99"`).
6. Rebuild and deploy `copprlab.com/kicad/` using `python scripts/build_pcm_repo.py` (which now supports PCM v2 natively).
7. Open a follow-up Merge Request on `gitlab.com/kicad/addons/metadata` updating `packages/com.copprlab.kicad/metadata.json` to the promoted PCM v2 dual-version manifest.
