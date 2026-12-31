#!/usr/bin/env python3
"""Shared studio catalog, model-variant matcher, skip-list loader, and crash-safe Git checkpointer
for dokkarrr/githubautoadult workflows and videofinder.py.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re
import subprocess
import time
from urllib.parse import urlparse
import urllib.request

ALL_STUDIOS: list[str] = [
    "naughtyamerica", "brazzers", "vixen", "bellesa", "bellesahouse",
    "nubilefilms", "nubilesporn", "blacked", "blackedraw", "tushy",
    "tushyraw", "deeper", "slayed", "milfy", "wifey", "realitykings",
    "mofos", "twistys", "babes", "digitalplayground", "fakehub",
    "sexyhub", "teamskeet", "momsteachsex", "nfbusty",
    "girlsonlyporn", "hotcrazymess", "thatsitcomshow",
]

ALIAS_MAP: dict[str, str] = {
    "naughty america": "naughtyamerica",
    "na": "naughtyamerica",
    "brazzer": "brazzers",
    "vixxen": "vixen",
    "nubile": "nubilefilms",
    "nubiles": "nubilesporn",
    "bellesha": "bellesa",
    "rk": "realitykings",
    "dp": "digitalplayground",
}

# Work-wise tracking & queue filenames (single source of truth)
INPUT_QUEUE_FILE = "mainstudioinputfile/input_studio_urls_queue.txt"
COMPLETED_URLS_FILE = "completed_voe_uploaded_urls.txt"
UNMATCHED_LOW_SCORE_FILE = "unmatched_and_low_score_urls.txt"
FAILED_ERRORS_FILE = "failed_download_and_upload_errors.txt"
SERVER_SPEED_RANKING_FILE = "server_download_speed_ranking.txt"
DAILY_STREAM_SPEED_LOG_FILE = "daily_stream_download_speed_log.txt"
EXTRACTED_MODEL_URLS_FILE = "extracted_model_video_urls.txt"

DEFAULT_CHECKPOINT_FILES: list[str] = [
    COMPLETED_URLS_FILE,
    FAILED_ERRORS_FILE,
    UNMATCHED_LOW_SCORE_FILE,
    SERVER_SPEED_RANKING_FILE,
    DAILY_STREAM_SPEED_LOG_FILE,
    "current_run_report.json",
    "voe_report_data.json",
    "voedatabase.json",
    "video_finder_results.html",
    "report.html",
    "docs/index.html",
    "docs/report.html",
]

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def norm_studio(name: str) -> str:
    k = (name or "").strip().lower().removesuffix(".json")
    return ALIAS_MAP.get(k, k)


def resolve_selected_studios(single: str = "naughtyamerica", multi: str = "") -> list[str]:
    if (multi or "").strip():
        raw_list = [norm_studio(x) for x in multi.split(",") if x.strip()]
        return list(ALL_STUDIOS) if "all" in raw_list else raw_list
    s = norm_studio(single or "naughtyamerica")
    return list(ALL_STUDIOS) if s == "all" else [s]


def compile_model_matchers(raw: str) -> list[tuple[str, str]]:
    """Compile comma-separated model queries into (token_phrase, compact_alnum) pairs.
    Matches 'tru kait', 'trukait', 'tru-kait', 'tru_kait', etc. interchangeably.
    """
    out: list[tuple[str, str]] = []
    for part in (raw or "").split(","):
        s = part.strip()
        if not s:
            continue
        tok = re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()
        comp = re.sub(r"[^a-z0-9]+", "", s.lower())
        if tok or comp:
            out.append((tok, comp))
    return out


def item_matches_models(item: dict, matchers: list[tuple[str, str]]) -> bool:
    if not matchers:
        return True
    u = str(item.get("url") or "")
    t = str(item.get("title") or "")
    rm = item.get("models") or ""
    if isinstance(rm, list):
        mlist = [str(x).strip() for x in rm if str(x).strip()]
    else:
        mlist = [x.strip() for x in str(rm).split(",") if x.strip()]
    mcomps = {re.sub(r"[^a-z0-9]+", "", x.lower()) for x in mlist}
    path = urlparse(u).path or ""
    hay_w = " " + re.sub(r"[^a-z0-9]+", " ", f"{t} {path} {' '.join(mlist)}".lower()).strip() + " "
    hay_c = re.sub(r"[^a-z0-9]+", "", f"{t} {path}".lower())
    for tok, comp in matchers:
        if comp and comp in mcomps:
            return True
        if tok and f" {tok} " in hay_w:
            return True
        if len(comp) >= 6 and comp in hay_c:
            return True
    return False


def parse_adultinfo_json(raw_text: str) -> list[dict]:
    """Parse dokkarrr/adultinfo duplicate-key page JSON into normalized scene dicts."""
    items: list[dict] = []
    cur: dict = {}

    def _flush() -> None:
        nonlocal cur
        if cur.get("url"):
            items.append(cur)
        cur = {}

    def _hook(pairs: list[tuple[str, object]]) -> dict:
        for k, v in pairs:
            kl = str(k).strip().lower()
            val = str(v).strip() if v is not None else ""
            if kl.startswith("video no of this page"):
                _flush()
            elif kl in ("video url", "url") and val.startswith(("http://", "https://")):
                if cur.get("url"):
                    _flush()
                cur["url"] = val
            elif kl.startswith("video title"):
                parts = [p.strip() for p in val.split("|")]
                if len(parts) >= 1 and parts[0]:
                    cur["title"] = parts[0]
                if len(parts) >= 2 and parts[1]:
                    cur["models"] = parts[1]
                for extra in parts[2:]:
                    if not extra:
                        continue
                    if re.match(r"^(?:\d{1,2}:\d{2}(?::\d{2})?|\d+(?:\.\d+)?\s*(?:min|mins|minutes?|m|s|sec))$", extra, re.I) and not cur.get("duration"):
                        cur["duration"] = extra
                    elif not cur.get("date"):
                        cur["date"] = extra
                    elif not cur.get("duration"):
                        cur["duration"] = extra
            elif "thumnail" in kl or "thumbnail" in kl:
                cur["image"] = val
        _flush()
        return {}

    try:
        json.loads(raw_text, object_pairs_hook=_hook)
    except Exception:
        pass
    if items:
        return items
    try:
        data = json.loads(raw_text)
        raw = data.get("items") if isinstance(data, dict) else (data if isinstance(data, list) else [])
        return [it for it in (raw or []) if isinstance(it, dict) and it.get("url")]
    except Exception:
        return []


def fetch_studio_items(studio: str, root: Path | None = None) -> list[dict]:
    """Load studio items from local _adultinfo/<studio>.json first, then mainstudioinputfile/, then GitHub with retries."""
    base = root or Path.cwd()
    for local_p in (base / "_adultinfo" / f"{studio}.json", base / "mainstudioinputfile" / f"{studio}.json"):
        if local_p.is_file():
            return parse_adultinfo_json(local_p.read_text(encoding="utf-8", errors="replace"))
    raw_url = f"https://raw.githubusercontent.com/dokkarrr/adultinfo/main/{studio}.json"
    last_exc: Exception | None = None
    for attempt in range(4):
        try:
            req = urllib.request.Request(raw_url, headers={"User-Agent": UA})
            txt = urllib.request.urlopen(req, timeout=45).read().decode("utf-8", errors="replace")
            return parse_adultinfo_json(txt)
        except Exception as exc:
            last_exc = exc
            time.sleep(2 * (attempt + 1))
    print(f"[warn] Could not fetch {raw_url}: {last_exc}", flush=True)
    return []


def fetch_studios_parallel(studios: list[str], root: Path | None = None, workers: int = 8) -> list[tuple[str, list[dict]]]:
    if not studios:
        return []
    with ThreadPoolExecutor(max_workers=min(workers, len(studios))) as pool:
        return list(zip(studios, pool.map(lambda s: fetch_studio_items(s, root=root), studios)))


def read_url_lines(path: Path) -> set[str]:
    if not path.is_file():
        return set()
    out: set[str] = set()
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        u = s.split("|", 1)[0].strip().split()[0].strip()
        if u.startswith(("http://", "https://")):
            out.add(u)
            out.add(u.rstrip("/").lower())
    return out


def read_skip_urls(root: Path | None = None) -> tuple[set[str], set[str], set[str]]:
    """Return (done_urls, low_match_urls, combined_skip_urls) supporting both exact & normalized lowercase matching."""
    base = root or Path.cwd()
    done = read_url_lines(base / "completed_voe_uploaded_urls.txt")
    low = read_url_lines(base / "unmatched_and_low_score_urls.txt")
    return done, low, done | low


def url_in_set(url: str, url_set: set[str]) -> bool:
    u = (url or "").strip()
    return u in url_set or u.rstrip("/").lower() in url_set


def git_checkpoint(
    message: str,
    files: list[str] | None = None,
    regenerate_report: bool = True,
    run_label: str = "",
) -> bool:
    """Crash-safe incremental commit & push of tracking files and report.html during long runs."""
    if regenerate_report:
        try:
            import generate_report as gr
            gr.generate_report(run_label=run_label)
        except Exception as exc:
            print(f"[warn] Checkpoint report generation failed: {exc}", flush=True)
    target_files = files if files is not None else DEFAULT_CHECKPOINT_FILES
    existing = [f for f in target_files if Path(f).is_file()]
    if not existing:
        return False
    try:
        subprocess.run(["git", "config", "user.name", "github-actions[bot]"], check=False)
        subprocess.run(["git", "config", "user.email", "41898282+github-actions[bot]@users.noreply.github.com"], check=False)
        subprocess.run(["git", "add", "-f", *existing], check=False)
        diff = subprocess.run(["git", "diff", "--cached", "--quiet"], check=False)
        if diff.returncode == 0:
            return False
        cm = subprocess.run(["git", "commit", "-m", message], check=False)
        if cm.returncode != 0:
            return False
        # Prefer our fresh local commit during rebase (-X theirs) so API-synced files never cause rebase conflicts
        rb = subprocess.run(["git", "pull", "--rebase", "--autostash", "-X", "theirs", "origin", "main"], check=False)
        if rb.returncode != 0:
            subprocess.run(["git", "rebase", "--abort"], check=False)
            subprocess.run(["git", "fetch", "origin", "main"], check=False)
            subprocess.run(["git", "merge", "-X", "ours", "origin/main", "--no-edit"], check=False)
        ps = subprocess.run(["git", "push", "origin", "HEAD:main"], check=False)
        if ps.returncode == 0:
            print(f"[checkpoint] Pushed incremental progress: {message}", flush=True)
            return True
        print(f"[warn] Git checkpoint push exited {ps.returncode} (non-fatal)", flush=True)
        return False
    except Exception as exc:
        print(f"[warn] Git checkpoint failed (non-fatal): {exc}", flush=True)
        return False
