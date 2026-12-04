# Changelog

All notable changes to **Coppr for KiCad** (`com.copprlab.kicad`) are documented in this file.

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
