# Coppr for KiCad

**Coppr for KiCad** (`com.copprlab.kicad`) is a zero-third-party-dependency KiCad 8/9/10 Plugin and Content Manager (PCM) plugin that brings **Coppr Cloud verified parts**, **481-check datasheet parsing**, and **Cloud & Local Pre-Fab PCB Reviews** directly into the KiCad PCB Editor.

## Features

1. **Cloud Parts**
   - Look up published components in Coppr Cloud by exact MPN (`GET /v1/parts`) or browse by category (`POST /v1/search`).
   - Inspect verified electrical specifications, pin tables with electrical types and signal roles, orderable part numbers, and revision provenance.
   - Add clean, logically grouped `.kicad_sym` schematic symbols directly to your KiCad project (`<project>/coppr.kicad_sym`) with automatic idempotent `sym-lib-table` registration.
   - Honest engineering guard: never fabricates or guesses footprints when a Cloud part lacks land-pattern geometry.

2. **Parse Datasheet**
   - Upload a local PDF datasheet (up to 40 MB) or submit a manufacturer datasheet URL to `https://api.copprlab.com` (`POST /v1/jobs`).
   - Track live 5-stage pipeline progress (`ingest` -> `extract || figures` -> `verify` -> `package_geometry`) and model-free parse cost (`GET /v1/jobs/{id}`, `/live`, `/cost`).
   - Browse recent organization parse jobs (`GET /v1/jobs`) and import finished exports (`GET /v1/jobs/{id}/export`) directly into `<project>/coppr.kicad_sym`, `<project>/coppr.pretty/`, and `<project>/coppr_parts/<mpn>/`.
   - Place imported footprints directly onto the open board in `pcbnew`.

3. **Pre-Fab Triage & Cloud PCB Review**
   - Choose between three review modes directly inside Tab 3:
     - **Coppr Cloud (Full)** *(default when an API key is configured — zero local CLI required!)*: safely packages your KiCad project (strictly excluding `.git`, backups, caches, and `.env`/credentials), runs full Coppr PCB Review on `https://api.copprlab.com` (`POST /v1/reviews`), streams live progress, and generates a private hosted Coppr Page report.
     - **Coppr Cloud (Fast Deterministic)**: fast deterministic cloud review without LLM synthesis (`mode="deterministic"`).
     - **Local CLI (Offline)**: invokes local `copper review-kicad` or `copper prefab-triage` without modifying board files.
   - Inspect verdict (`SHIP`, `FIX BEFORE FAB`, `DO NOT FAB`) and 4-tier source-cited findings with measured vs. limit evidence, board coordinates (`x, y, layer`), and recommended fixes:
     - **Tier 1:** Board-killers / datasheet violations
     - **Tier 2:** High-risk layout, thermal, and bring-up
     - **Tier 3:** Assembly, DFM, and drawing advisories
     - **Tier 4:** Info / not verified
   - Click any finding with a component designator (`U3`, `C4`, `J1`, ...) to select and focus that footprint right in KiCad's PCB Editor, or click **Open Hosted Coppr Page** to view the interactive annotated report in your browser.

## Compatibility

- **KiCad:** 8.0, 9.x, and 10.x (tested end-to-end against KiCad 9.0.9 and KiCad 10.0.8)
- **Dependencies:** None beyond Python 3 standard library and KiCad's bundled `wxPython` and `pcbnew`.

## Installation

### Option 1 — Install via KiCad Plugin and Content Manager (PCM)
1. Download `coppr-kicad-<version>-pcm.zip` from [GitHub Releases](https://github.com/Copprlab/coppr-kicad/releases) (or build locally via `python scripts/build_pcm.py`).
2. In KiCad, open **Plugin and Content Manager** -> **Install from File...** and select the `.zip` archive.
3. Open **PCB Editor** and click the **Coppr for KiCad** button on the top toolbar (or **Tools -> External Plugins -> Coppr for KiCad**).

See [docs/KICAD_PCM_SUBMISSION.md](docs/KICAD_PCM_SUBMISSION.md) for the official KiCad PCM registry submission package (`pcm-registry/com.copprlab.kicad/`).

### Option 2 — Manual Development Install
Copy or symlink `plugins/` into your KiCad 3rd-party/scripting plugins directory (see [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md)).

## Configuration & API Keys

1. Create an API key (`cpr_...`) in the Coppr Developer Console at <https://copprlab.com/console>.
   - `parts:read` scope enables **Cloud Parts** lookups and category searches.
   - `jobs:write` scope enables **Parse Datasheet** jobs and **Cloud PCB Reviews**.
2. In **Coppr for KiCad**, click **Settings...**, paste your API key, and click **Test Connection**.
3. Configuration is stored strictly in your user profile directory with owner-only permissions (`0600` on POSIX) and is **never** written into KiCad project folders:
   - **Windows:** `%APPDATA%\coppr-kicad\config.json`
   - **Linux / macOS:** `~/.config/coppr-kicad/config.json`

## License

MIT — see [LICENSE](LICENSE).
