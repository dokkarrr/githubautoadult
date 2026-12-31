# githubautoadult
https://dokkarrr.github.io/githubautoadult/match-report.html
GitHub Actions–ready adult video finder & multi-site downloader (`adult.py` + `videofinder.py` + `resolve_embed.py`).

## Features
- **`adult.py`**: 18 custom site & embed extractors (`PornHoarder`, `PornHD3x`, `Txxx/FullVideosPorn`, `HQPorner`, `SxyPrn`, `AllPornStream`, `XXVideoss`, `TrendyFap`, `Streamtape`, `VOE`, `Dood`, `MixDrop`, `LuluStream`, `StreamWish`, `StreamRuby`, `Vidmoly`, `FileMoon`, `SaveFiles/Vidara/Byse`) + Universal KVS/embed fallback + 1,800+ `yt-dlp` sites + 8-connection fast downloader (and `aria2c` auto-acceleration on GitHub Actions).
- **`videofinder.py`**: 4-stage scene matcher (including direct Brazzers/Project1Service web metadata extraction) that automatically downloads the highest-accuracy match via `adult.py` (skipping `pornx.to`) and generates `video_finder_results.html`.
- **GitHub Actions (`.github/workflows/download.yml`)**: Run directly from the **Actions** tab with `workflow_dispatch` in `direct` or `videofinder` mode, with `test_mode` and artifact upload.

## Optional GitHub Repository Secrets
Set these under **Settings → Secrets and variables → Actions** if needed:
- `NA_DB_TOKEN` — GitHub token for private NaughtyAmerica JSON lookup (optional)
- `PROXY_URL` — HTTP/SOCKS proxy URL for `adult.py --proxy` (optional)
- `PROXIES` — Comma-separated proxy list for `resolve_embed.py` (optional)

## Local Usage
```bash
pip install -r requirements.txt

# Direct download (or add --test for a quick 10 KB check)
python adult.py "https://www.fpo.xxx/video/1386289/zarina-noir-my-sister-s-hot-friend-wants-to-return-the-favor-23-12-26/"

# Video Finder + auto-download
python videofinder.py --url "https://www.brazzers.com/video/11531130/sold-the-best-of-slutty-realtors"
```
