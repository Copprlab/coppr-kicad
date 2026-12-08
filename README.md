# Coppr for KiCad

**Coppr for KiCad** (`com.copprlab.kicad`) is a zero-third-party-dependency KiCad 8/9/10 Plugin and Content Manager (PCM) plugin that brings **Coppr Cloud verified parts**, **481-check datasheet parsing**, and **Cloud & Local Pre-Fab PCB Reviews** directly into the KiCad PCB Editor.

## Features

1. **Cloud Parts**
   - Look up published components in Coppr Cloud by exact MPN (`GET /v1/parts`) or browse by category (`POST /v1/search`).
   - Inspect verified electrical specifications, pin tables with electrical types and signal roles, orderable part numbers, and revision provenance.
   - Add clean, logically grouped `.kicad_sym` schematic symbols directly to your KiCad project (`<project>/coppr.kicad_sym`) with automatic idempotent `sym-lib-table` registration.
   - Honest engineering guard: never fabricates or guesses footprints when a Cloud part lacks land-pattern geometry.

2. **Parse Datasheet & Optional Split-Pane Inspector**
   - Upload a local PDF datasheet (up to 40 MB) or submit a manufacturer datasheet URL to `https://api.copprlab.com` (`POST /v1/jobs`).
   - Track live 5-stage pipeline progress (`ingest` -> `extract || figures` -> `verify` -> `package_geometry`), `$0.00` cached hits (`Coppr Cloud` / `Parse Cache`), and model-free parse cost (`GET /v1/jobs/{id}`, `/live`, `/cost`).
   - Click **Inspect Datasheet & Verification...** to open an optional Playground-style split-pane inspector: view real rendered datasheet pages on the left with live copper bounding-box citation highlights, browse Specs, Pinout (with live interactive symbol preview), 481-Check Verification evidence/formulas (with **Org-Scoped Part Overrides** and **Copy for AI Agent** handoff), **Side-by-Side Generated KiCad Symbol & PCB Footprint visual previews** in **Package & Footprint**, and Orderables on the right, trigger **Re-verify Unverified** (`POST /v1/jobs/{id}/reverify`), or jump straight to **Open in Playground** in your browser.
   - Import finished exports (`GET /v1/jobs/{id}/export`) directly into `<project>/coppr.kicad_sym`, `<project>/coppr.pretty/`, and `<project>/coppr_parts/<mpn>/`, and place imported footprints onto the open board in `pcbnew`.

3. **Pre-Fab Triage & Cloud PCB Review**
   - **Pre-Review Confirmation Dialog:** Detects unsaved PCB changes (`Save PCB & Run Review`), reminds you to save `eeschema`, disambiguates multi-board repositories and competing BOM CSV variants (or schematic/PCB DNP flags only), and previews the exact file list and total size before uploading or running locally.
   - Choose between three review modes directly inside Tab 3:
     - **Coppr Cloud (Full)** *(default when you are signed in or an API key is configured — zero local CLI required!)*: safely packages your KiCad project (strictly excluding `.git`, backups, caches, and `.env`/credentials), runs full Coppr PCB Review on `https://api.copprlab.com` (`POST /v1/reviews`), streams live progress, and generates a private hosted Coppr Page report.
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

## Screenshots

Captured directly from **KiCad 10.0.8** and `wxPython 4.2.3`:

### Install, Toolbar & Settings
![Coppr for KiCad in KiCad 10 Plugin and Content Manager, PCB Editor toolbar, and Settings dialog](docs/screenshots/01-install-settings.png)

### Tab 1 — Cloud Parts
![Coppr for KiCad Cloud Parts tab showing verified specs and symbol import](docs/screenshots/02-cloud-parts.png)

### Tab 2 — Parse Datasheet
![Coppr for KiCad Parse Datasheet tab showing 5-stage verification progress and model-free USD cost](docs/screenshots/03-parse-datasheet.png)

### Tab 3 — Pre-Fab Triage & Live PCB Focus
![Coppr for KiCad Pre-Fab Triage tab beside KiCad 10 PCB Editor highlighting U3](docs/screenshots/04-prefab-triage.png)

### Optional Split-Pane Datasheet & Verification Inspector
![Coppr for KiCad split-pane Datasheet and Verification Inspector with live copper bounding-box highlight](docs/screenshots/05-datasheet-inspector.png)

### Live Symbol & PCB Footprint Preview vs. Datasheet Drawing
![Coppr for KiCad side-by-side generated KiCad Symbol and PCB Footprint preview next to highlighted TI LMR16030 DDA0008B land pattern datasheet page](docs/screenshots/06-symbol-footprint-vs-datasheet.png)

## Installation

### Option 1 — Official Coppr KiCad PCM Repository (Recommended · Auto-Updates)
1. Open KiCad's **Plugin and Content Manager** -> **Manage Repositories** -> **+**.
2. Paste `https://copprlab.com/kicad/repository.json` and click **Save**.
3. Select **Coppr Official KiCad Repository** in the top dropdown, click **Install** on **Coppr for KiCad**, and click **Apply Pending Changes**.
4. Open **PCB Editor** and click the **Coppr for KiCad** icon on the top toolbar (or **Tools -> External Plugins -> Coppr for KiCad**).

### Option 2 — Install from `.zip` in KiCad PCM
1. Download `coppr-kicad-<version>-pcm.zip` from [GitHub Releases](https://github.com/Copprlab/coppr-kicad/releases) (or build locally via `python scripts/build_pcm.py`).
2. In KiCad, open **Plugin and Content Manager** -> **Install from File...** -> select the `.zip` archive -> **Apply Pending Changes**.

See [docs/KICAD_PCM_SUBMISSION.md](docs/KICAD_PCM_SUBMISSION.md) for the official KiCad PCM registry submission package (`pcm-registry/com.copprlab.kicad/`).

### Option 3 — Manual Development Install
Copy or symlink `plugins/` into your KiCad 3rd-party/scripting plugins directory (see [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md)).

## Configuration: Sign in with Coppr, or an API Key

Open **Settings...** and choose how the plugin connects. Both options reach every feature (parts, parse jobs, Cloud PCB Reviews).

- **Sign in with Coppr** — click **Sign in with Coppr**; your browser opens the Coppr sign-in page (email and password, or Google), served by the plugin on `127.0.0.1` for this one sign-in. The session is renewed automatically; the badge shows the signed-in email and the organization that is billed (your default organization, or your only one). **Sign out** ends the session on this computer.
  - Already signed in with the Coppr CLI or Desktop (`copper login`)? Click **Use my Coppr Desktop / CLI sign-in** to reuse it. The plugin keeps that sign-in's renewed tokens in the same file, so the CLI stays signed in; signing the plugin out never signs the CLI out.
- **API key** — create a key (`cpr_...`) in the Coppr Developer Console at <https://copprlab.com/console> (`parts:read` for **Cloud Parts**, `jobs:write` for **Parse Datasheet** and **Cloud PCB Reviews**), paste it, and click **Test Connection**.

Configuration and the plugin's session are stored strictly in your user profile directory with owner-only permissions (`0600` on POSIX) and are **never** written into KiCad project folders:
- **Windows:** `%APPDATA%\coppr-kicad\config.json` (and `session.json` beside it)
- **Linux / macOS:** `~/.config/coppr-kicad/config.json` (and `session.json` beside it)

## License

MIT — see [LICENSE](LICENSE).
