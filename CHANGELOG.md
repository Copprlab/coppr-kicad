# Changelog

All notable changes to **Coppr for KiCad** (`com.copprlab.kicad`) are documented in this file.

## [1.0.0] - 2026-12-04

### Added
- **Coppr Cloud Parts (Tab 1):** Look up published parts by exact MPN (`GET /v1/parts`) or search by category (`POST /v1/search`), inspect verified specs, pinouts, and orderables, and generate IEEE/KiCad-idiomatic `.kicad_sym` schematic symbols with logical pin grouping (power rails top, grounds bottom, inputs/clocks left, outputs/bidirectional right).
- **Datasheet Parser (Tab 2):** Submit local PDF datasheets (multipart upload) or datasheet URLs (`POST /v1/jobs`), browse recent organization jobs (`GET /v1/jobs`), monitor live step progress and model-free parse cost (`GET /v1/jobs/{id}`, `/live`, `/cost`), and safely import exported `.kicad_sym`, `.kicad_mod`, and provenance files (`GET /v1/jobs/{id}/export`) into `<project>/coppr.kicad_sym` and `<project>/coppr.pretty/`.
- **Pre-Fab Triage (Tab 3):** Discover and run the local `copper` CLI (`copper review-kicad` / `copper prefab-triage`) against the active KiCad project, display 4-tier source-cited findings, and click any finding with a component designator to select and focus it directly in `pcbnew`.
- **Idempotent Library Management:** Safely merges symbols into `<project>/coppr.kicad_sym` and registers `${KIPRJMOD}/coppr.kicad_sym` and `${KIPRJMOD}/coppr.pretty` in `sym-lib-table` and `fp-lib-table` without disturbing existing user library entries.
- **Zero-Dependency KiCad PCM Packaging:** Pure Python standard library + KiCad's built-in `wxPython` and `pcbnew`, compatible with KiCad 8, 9, and 10, packaged via `scripts/build_pcm.py`.
