# Development & Testing Guide

## Architecture

`coppr-kicad` separates pure-Python stdlib logic from KiCad's `wx` / `pcbnew` runtime so all business logic is unit-testable outside KiCad while still integrating natively inside KiCad 8, 9, and 10.

```
coppr-kicad/
├── metadata.json                # KiCad PCM v1 manifest (com.copprlab.kicad)
├── resources/icon.png           # 64x64 PCM catalog icon
├── plugins/
│   ├── __init__.py              # KiCad PCM entry point (registers ActionPlugin)
│   ├── icon.png                 # 64x64 PCB Editor toolbar icon
│   └── coppr_kicad/
│       ├── version.py           # Version and constants
│       ├── config.py            # User config storage (0600 POSIX / %APPDATA% Windows)
│       ├── api.py               # Pure-stdlib Coppr API client (api.copprlab.com)
│       ├── auth.py              # Sign in with Coppr: loopback sign-in, token renewal, organization
│       ├── signin_page.py       # The Coppr sign-in page (verbatim from the engine) served on 127.0.0.1
│       ├── kicad_sym.py         # KiCad 8/9/10 .kicad_sym generator, merger, lib-tables
│       ├── importer.py          # Cloud part & export zip importer (with zip-slip guards)
│       ├── pcb_bridge.py        # Safe pcbnew wrapper (board dir, placement, refdes focus)
│       ├── triage.py            # Local copper CLI discovery, runner & 4-tier JSON parser
│       ├── dialog.py            # Native wxPython 3-tab UI + Settings dialog
│       └── plugin.py            # pcbnew.ActionPlugin implementation
├── scripts/
│   ├── generate_icon.py         # Pure-stdlib PNG icon generator
│   └── build_pcm.py             # Builds & validates dist/coppr-kicad-<ver>-pcm.zip
└── tests/                       # Unit + local mock HTTP server + KiCad E2E tests
```

All imports inside `plugins/` use **relative imports** so the plugin loads identically from the repository tree, from a manual plugin folder, or from KiCad PCM's installed package name (`com_copprlab_kicad`).

## Running Python Unit & Mock-API Tests

No third-party pip packages are required; tests run with Python's built-in `unittest` (or `pytest` if installed):

```bash
python -m unittest discover -s tests -v
```

## Building a KiCad PCM Package

```bash
python scripts/build_pcm.py
```

This writes `dist/coppr-kicad-<version>-pcm.zip`, validates its PCM layout and metadata, and prints `download_sha256`, `download_size`, and `install_size` for repository index publishing.

## Testing Against Real KiCad (Docker)

You can run the full real-KiCad validation script (`tests/kicad_e2e_verify.py`) inside official KiCad Docker containers (`kicad/kicad:9.0` and `kicad/kicad:10.0`):

```bash
python scripts/build_pcm.py
docker run --rm -v "$PWD:/work" -w /work kicad/kicad:9.0 \
  python3 tests/kicad_e2e_verify.py --pcm-zip dist/coppr-kicad-1.0.0-pcm.zip
docker run --rm -v "$PWD:/work" -w /work kicad/kicad:10.0 \
  python3 tests/kicad_e2e_verify.py --pcm-zip dist/coppr-kicad-1.0.0-pcm.zip
```

This validates:
1. Generated `.kicad_sym` libraries for multi-pin real parts (`ESP32-S3-WROOM-1`, `ICM-42688-P`, `USB4105-GF-A`) via `kicad-cli sym export svg` and `kicad-cli sym upgrade` with zero parse errors.
2. Full `/v1/jobs/{id}/export` `.zip` import, real `pcbnew.FootprintLoad`, placement onto a real `.kicad_pcb` board, save, `kicad-cli pcb export svg`, and `kicad-cli pcb drc`.
3. Installing the built PCM zip into a KiCad plugin directory, importing it under KiCad's `com_copprlab_kicad` module name, verifying `ActionPlugin` registration, and verifying `focus_reference` selection on a real `pcbnew.BOARD`.
