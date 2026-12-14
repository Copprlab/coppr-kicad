# Changelog

All notable changes to **Coppr for KiCad** (`com.copprlab.kicad`) are documented in this file.

## [1.3.0] - 2026-12-14

### Added
- **Sign in with Coppr (beside the API key):** Settings offers a Coppr account sign-in as an equal option to a pasted `cpr_...` key. The browser loopback sign-in mirrors `copper login` (the Coppr sign-in page served on `127.0.0.1`, a single-use 128-bit state, same-origin `/callback`, a five-minute timeout); access tokens renew two minutes before expiry and once after a 401, with the rotated refresh token written back under a lock. A signed-in badge shows the email and billed organization (default, else only), sent as `X-Coppr-Organization` on every session call; **Sign out** ends the session on this computer. An existing Coppr CLI / Desktop sign-in (`~/.copper/credentials.json`) can be reused and is kept in the engine's exact format. New `auth_mode` config field (`api_key` | `session`); existing config files keep using their API key. Stdlib only.

### Fixed
- **Outside-BOM Packaging for Cloud Review:** A BOM CSV selected outside the active board's folder (for example, a factory-files folder beside the board folder) is now packaged directly beside the target board in the review upload archive under the same size and type limits, keeping the pre-review file preview and uploaded archive identical while still excluding unselected same-named variants inside the board folder.

## [1.2.1] - 2026-12-06

### Added
- **Pre-Review Save Guard, Active-Board Scoping, BOM Variant Disambiguation & Upload Transparency (`PreReviewConfirmDialog`):**
  - Detects unsaved PCB edits via `pcb_bridge.is_board_modified()` and prompts with a **Save PCB & Run Review** action (`pcb_bridge.save_active_board()`), plus an always-visible calm schematic save reminder (`eeschema` `Ctrl+S`).
  - Automatically discovers multi-board KiCad workspaces (`discover_project_boards()`) and competing adjacent BOM files (`discover_adjacent_boms()`, matching `copper-kicad-importer` classification 1:1 while excluding PnP/CPL CSVs).
  - Scopes packaged reviews (`plan_review_package()` + `zip_kicad_project()`) strictly to the selected target `.kicad_pcb` (excluding sibling boards & sub-board folders while preserving hierarchical `.kicad_sch` sub-sheets) and selected BOM variant (or schematic/PCB `(dnp yes)` flags only).
  - Shows exact target board, review mode, file count, total size, privacy notice, and a collapsible file list before uploading or running Local CLI (passing exact `target_pcb` to `copper review-kicad --input`).
- **Live Side-by-Side KiCad Symbol & PCB Footprint Visual Previews in `DatasheetInspectorDialog`:**
  - Added headless 2D CAD projection engine (`cad_preview.py`) and crisp `wx.AutoBufferedPaintDC` preview canvases in **Package & Footprint** (Symbol + PCB Footprint side-by-side right beside the highlighted datasheet drawing) and **Pinout**.
  - Renders IEEE/KiCad 2.54 mm symbols matching `kicad_sym.py` and footprint land patterns with copper pads, thermal pads + segmented paste apertures, through-hole drills, `F.Fab` / silkscreen outlines, Pin-1 dot, dashed courtyard, calibrated `mm` scale bar, and strict no-fabrication guard.
- **Org-Scoped Part Overrides & AI Agent Handoff in `DatasheetInspectorDialog`:**
  - Resolve or revert `needs_review` verification items with cited datasheet page, verbatim quote, and engineering rationale stored strictly in your private organization overlay (`org.part_overrides`), with stale cloud-revision badges.
  - Added one-click **Copy for AI Agent** structured verification handoff prompt.

## [1.2.0] - 2026-12-05

### Added
- **Coppr Editorial UI Polish & Optional Split-Pane Datasheet & Verification Inspector:**
  - Added `DatasheetInspectorDialog` with dark-slate PDF page viewer, copper bounding-box citation highlights, Specs/Pinout/Verification/Package/Orderables tabs, **Re-verify Unverified**, **Open in Playground** deep link, and `$0.00` cached hit display.
- **Hosted KiCad PCM v1 Custom Repository Generator (`scripts/build_pcm_repo.py`):**
  - Deterministic generator producing `repository.json`, `packages.json`, and `resources.zip` for `https://copprlab.com/kicad/repository.json`.

## [1.1.0] - 2026-12-04

### Added
- **Cloud PCB Review in Tab 3 (Zero Local CLI Required):**
  - Added `CopprApiClient` methods for the live Coppr PCB Review API: `submit_review` (`POST /v1/reviews`), `get_review` (`GET /v1/reviews/{id}`), `get_review_result` (`GET /v1/reviews/{id}/result`), and `list_reviews` (`GET /v1/reviews`), with explicit `Content-Length`, no automatic retry on `POST /v1/reviews`, and friendly 400/401/402/403/409/413/422/429 error mapping.
  - Added pure-stdlib `zip_kicad_project()` in `triage.py` that safely packages KiCad design files while strictly excluding `.git`, `*-backups`, `fp-info-cache`, symlinks, `.env`/credentials/keys, and files >25 MB (capped safely below 45 MB total).
  - Added parser for `coppr.pcb_review_api_result/1` alongside existing `copper.prefab_triage/1` and `coppr.board_review_bundle/1`, preserving `verdict`, `hosted_report.url`, `components[]`, `nets[]`, `location_mm`, `evidence`, and `recommended_fix`.
  - Updated Tab 3 (**Pre-Fab Triage**) UI with a **Review Mode** selector (**Coppr Cloud (Full)** — default when an API key is set, **Coppr Cloud (Fast Deterministic)**, and **Local CLI (Offline)**), live progress polling bar, verdict + Tier 1–4 findings with evidence & click-to-focus in `pcbnew`, and a one-click **"Open Hosted Coppr Page"** button.
- **Official KiCad PCM Registry Submission Package (`v1.0.0`):**
  - Added `pcm-registry/com.copprlab.kicad/metadata.json`, `pcm-registry/com.copprlab.kicad/icon.png`, and `docs/KICAD_PCM_SUBMISSION.md` validated against the official KiCad PCM v1 JSON Schema.

## [1.0.0] - 2026-12-04

### Added
- **Coppr Cloud Parts (Tab 1):** Look up published parts by exact MPN (`GET /v1/parts`) or search by category (`POST /v1/search`), inspect verified specs, pinouts, and orderables, and generate IEEE/KiCad-idiomatic `.kicad_sym` schematic symbols with logical pin grouping (power rails top, grounds bottom, inputs/clocks left, outputs/bidirectional right).
- **Datasheet Parser (Tab 2):** Submit local PDF datasheets (multipart upload) or datasheet URLs (`POST /v1/jobs`), browse recent organization jobs (`GET /v1/jobs`), monitor live step progress and model-free parse cost (`GET /v1/jobs/{id}`, `/live`, `/cost`), and safely import exported `.kicad_sym`, `.kicad_mod`, and provenance files (`GET /v1/jobs/{id}/export`) into `<project>/coppr.kicad_sym` and `<project>/coppr.pretty/`.
- **Pre-Fab Triage (Tab 3):** Discover and run the local `copper` CLI (`copper review-kicad` / `copper prefab-triage`) against the active KiCad project, display 4-tier source-cited findings, and click any finding with a component designator to select and focus it directly in `pcbnew`.
- **Idempotent Library Management:** Safely merges symbols into `<project>/coppr.kicad_sym` and registers `${KIPRJMOD}/coppr.kicad_sym` and `${KIPRJMOD}/coppr.pretty` in `sym-lib-table` and `fp-lib-table` without disturbing existing user library entries.
- **Zero-Dependency KiCad PCM Packaging:** Pure Python standard library + KiCad's built-in `wxPython` and `pcbnew`, compatible with KiCad 8, 9, and 10, packaged via `scripts/build_pcm.py`.
