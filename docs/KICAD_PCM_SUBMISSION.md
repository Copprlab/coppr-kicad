# KiCad Official PCM Registry Submission Checklist

This guide covers submitting **Coppr for KiCad** (`com.copprlab.kicad`) to KiCad's official Plugin and Content Manager (PCM) repository at <https://gitlab.com/kicad/addons/metadata>.

## Pre-Submission Checklist (`v1.3.0` + Historical Releases)

- [x] `v1.3.0` PCM archive built and verified (`coppr-kicad-1.3.0-pcm.zip`):
  - `download_url`: `https://github.com/Copprlab/coppr-kicad/releases/download/v1.3.0/coppr-kicad-1.3.0-pcm.zip`
  - `download_sha256`: `3fc53a269b4b8ffd57cfda2e7bbd5e6b422ac06e3fade40f3fa10dce90db5974`
  - `download_size`: `155874`
  - `install_size`: `575212`
- [x] `v1.2.1` Public GitHub release verified: <https://github.com/Copprlab/coppr-kicad/releases/tag/v1.2.1> (`coppr-kicad-1.2.1-pcm.zip`):
  - `download_url`: `https://github.com/Copprlab/coppr-kicad/releases/download/v1.2.1/coppr-kicad-1.2.1-pcm.zip`
  - `download_sha256`: `d3b32bb3985da2f4bb9dd894889b617e71529b14327e35fd9f07e628b14a1213`
  - `download_size`: `119096`
  - `install_size`: `464024`
- [x] `v1.2.0` Public GitHub release verified: <https://github.com/Copprlab/coppr-kicad/releases/tag/v1.2.0> (`coppr-kicad-1.2.0-pcm.zip`):
  - `download_url`: `https://github.com/Copprlab/coppr-kicad/releases/download/v1.2.0/coppr-kicad-1.2.0-pcm.zip`
  - `download_sha256`: `3687f54e3661f1b5ba7f9522a4100bd8f7fc0cc91520b5793ddb09ab680f94d9`
  - `download_size`: `87570`
  - `install_size`: `323686`
- [x] `v1.1.0` Public GitHub release verified: <https://github.com/Copprlab/coppr-kicad/releases/tag/v1.1.0> (`coppr-kicad-1.1.0-pcm.zip`):
  - `download_url`: `https://github.com/Copprlab/coppr-kicad/releases/download/v1.1.0/coppr-kicad-1.1.0-pcm.zip`
  - `download_sha256`: `bb1c6812ce3eeb98d47797ea43cffcf197b6e327a88a07a9662281b67ba6e0b0`
  - `download_size`: `58492`
  - `install_size`: `202668`
- [x] `v1.0.0` Public GitHub release verified: <https://github.com/Copprlab/coppr-kicad/releases/tag/v1.0.0> (`coppr-kicad-1.0.0-pcm.zip`):
  - `download_url`: `https://github.com/Copprlab/coppr-kicad/releases/download/v1.0.0/coppr-kicad-1.0.0-pcm.zip`
  - `download_sha256`: `3146eb60e9b750b8ed82f9f575dfc8c8d3c44800823df1e015f17bcbc00860bb`
  - `download_size`: `50914`
  - `install_size`: `171459`
- [x] Zero third-party `pip` dependencies (Python stdlib + KiCad's bundled `wx` and `pcbnew` only)
- [x] Archive `metadata.json` omits `download_*`/`install_size`; registry `metadata.json` includes them
- [x] 64×64 PNG official black Coppr mark present at `pcm-registry/com.copprlab.kicad/icon.png` (3,743 bytes, matching `resources/icon.png`)
- [x] Validated locally with KiCad's official `ci/validate-package.py` (`schema-v1.json` + `schema-v2.json`) and `ci/validate-image.py` from `kicad/addons/metadata`
- [x] Verified inside KiCad 9.0.9 and KiCad 10.0.8

## Opening the Merge Request on GitLab

1. **Publish the GitHub Release asset first:** upload `dist/coppr-kicad-1.3.0-pcm.zip` to <https://github.com/Copprlab/coppr-kicad/releases/tag/v1.3.0> so the `download_url` returns HTTP 200 before KiCad GitLab CI runs.
2. **Fork** <https://gitlab.com/kicad/addons/metadata> into your GitLab account and clone your fork:
   ```bash
   git clone https://gitlab.com/<your-user>/metadata.git kicad-addons-metadata
   cd kicad-addons-metadata
   git checkout -b add-com-copprlab-kicad
   ```
3. **Copy the submission directory** into `packages/com.copprlab.kicad/`:
   ```bash
   mkdir -p packages/com.copprlab.kicad
   cp /path/to/coppr-kicad/pcm-registry/com.copprlab.kicad/metadata.json packages/com.copprlab.kicad/
   cp /path/to/coppr-kicad/pcm-registry/com.copprlab.kicad/icon.png packages/com.copprlab.kicad/
   ```
4. **Commit and push** your branch:
   ```bash
   git add packages/com.copprlab.kicad
   git commit -m "Add Coppr for KiCad (com.copprlab.kicad) v1.3.0"
   git push -u origin add-com-copprlab-kicad
   ```
5. **Open a Merge Request** against `kicad/addons/metadata` (`main` branch):
   - Title: `Add Coppr for KiCad (com.copprlab.kicad) v1.3.0`
   - Wait for GitLab CI to run KiCad's automated metadata & archive integrity validator (it downloads every `download_url`, verifies `download_sha256`, `download_size`, `install_size`, icon dimensions/size, and v1 + v2 schema compliance).

## Adding Future Releases

Once a new tag `vX.Y.Z` is cut and `dist/coppr-kicad-X.Y.Z-pcm.zip` is uploaded to GitHub Releases:

1. Run `python scripts/build_pcm.py` to print the exact `download_sha256`, `download_size`, and `install_size`.
2. Prepend a new version entry to `versions` in `pcm-registry/com.copprlab.kicad/metadata.json` (**never** overwrite an already-published version entry) and update `description` / `description_full` to match `metadata.json`.
3. Refresh `copprlab.com/kicad/` via `scripts/build_pcm_repo.py` **after** the GitHub Release asset is live (HTTP 200).
4. Open a follow-up Merge Request on `gitlab.com/kicad/addons/metadata` updating `packages/com.copprlab.kicad/metadata.json`.
