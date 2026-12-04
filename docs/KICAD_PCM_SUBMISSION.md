# KiCad Official PCM Registry Submission Checklist

This guide covers submitting **Coppr for KiCad** (`com.copprlab.kicad`) to KiCad's official Plugin and Content Manager (PCM) repository at <https://gitlab.com/kicad/addons/metadata>.

## Pre-Submission Checklist (`v1.1.0` & `v1.0.0`)

- [x] `v1.1.0` PCM archive verified against KiCad 9.0.9 & 10.0.8 (`coppr-kicad-1.1.0-pcm.zip`):
  - `download_url`: `https://github.com/Copprlab/coppr-kicad/releases/download/v1.1.0/coppr-kicad-1.1.0-pcm.zip`
  - `download_sha256`: `bb1c6812ce3eeb98d47797ea43cffcf197b6e327a88a07a9662281b67ba6e0b0`
  - `download_size`: `58492`
  - `install_size`: `202668`
- [x] `v1.0.0` Public GitHub release published: <https://github.com/Copprlab/coppr-kicad/releases/tag/v1.0.0> (`coppr-kicad-1.0.0-pcm.zip`):
  - `download_url`: `https://github.com/Copprlab/coppr-kicad/releases/download/v1.0.0/coppr-kicad-1.0.0-pcm.zip`
  - `download_sha256`: `3146eb60e9b750b8ed82f9f575dfc8c8d3c44800823df1e015f17bcbc00860bb`
  - `download_size`: `50914`
  - `install_size`: `171459`
- [x] Zero third-party `pip` dependencies (Python stdlib + KiCad's bundled `wx` and `pcbnew` only)
- [x] Archive `metadata.json` omits `download_*`/`install_size`; registry `metadata.json` includes them
- [x] 64×64 PNG official black Coppr mark present at `pcm-registry/com.copprlab.kicad/icon.png` (matching `resources/icon.png`)
- [x] Validated against official KiCad PCM v1 JSON Schema (`https://go.kicad.org/pcm/schemas/v1`)
- [x] Verified inside KiCad 9.0.9 and KiCad 10.0.8

## Opening the Merge Request on GitLab

1. **Fork** <https://gitlab.com/kicad/addons/metadata> into your GitLab account and clone your fork:
   ```bash
   git clone https://gitlab.com/<your-user>/metadata.git kicad-addons-metadata
   cd kicad-addons-metadata
   git checkout -b add-com-copprlab-kicad
   ```
2. **Copy the submission directory** into `packages/com.copprlab.kicad/`:
   ```bash
   mkdir -p packages/com.copprlab.kicad
   cp /path/to/coppr-kicad/pcm-registry/com.copprlab.kicad/metadata.json packages/com.copprlab.kicad/
   cp /path/to/coppr-kicad/pcm-registry/com.copprlab.kicad/icon.png packages/com.copprlab.kicad/
   ```
3. **Commit and push** your branch:
   ```bash
   git add packages/com.copprlab.kicad
   git commit -m "Add Coppr for KiCad (com.copprlab.kicad) v1.0.0"
   git push -u origin add-com-copprlab-kicad
   ```
4. **Open a Merge Request** against `kicad/addons/metadata` (`main` branch):
   - Title: `Add Coppr for KiCad (com.copprlab.kicad) v1.0.0`
   - Wait for GitLab CI to run KiCad's automated metadata & archive integrity validator (it downloads `download_url`, verifies `download_sha256`, `download_size`, `install_size`, icon dimensions, and schema compliance).

## Adding `v1.1.0` (and Future Releases)

Once `v1.1.0` is tagged and `dist/coppr-kicad-1.1.0-pcm.zip` is uploaded to <https://github.com/Copprlab/coppr-kicad/releases/tag/v1.1.0>:

1. Run `python scripts/build_pcm.py` to print the exact `download_sha256`, `download_size`, and `install_size`.
2. Prepend a new version entry to `versions` in `pcm-registry/com.copprlab.kicad/metadata.json` (keeping `1.0.0` intact below it) and update `description` / `description_full` to match `metadata.json`:
   ```json
   {
     "version": "1.1.0",
     "status": "stable",
     "kicad_version": "8.0",
     "download_sha256": "<sha256-from-build_pcm.py>",
     "download_size": 0,
     "download_url": "https://github.com/Copprlab/coppr-kicad/releases/download/v1.1.0/coppr-kicad-1.1.0-pcm.zip",
     "install_size": 0
   }
   ```
3. Open a follow-up Merge Request on `gitlab.com/kicad/addons/metadata` updating `packages/com.copprlab.kicad/metadata.json`.
