#!/usr/bin/env python3
"""Advanced 4-stage video finder & matcher across local sitemap .json files.

Pipeline (fast-to-slow):
  Stage 1: Raw-line pre-filter (skips json.loads on 99.9% of non-matching lines)
  Stage 2: High-accuracy metadata scoring:
           - Models (primary performer weighted)
           - Upload / publish date (rewards match, penalizes >30d mismatch)
           - Video duration (±60s match bonus, >60s mismatch penalty, neutral if missing)
           - Exact scene ID, sub-site/series name, DB title + URL slug title
           - Canonical deduplication of multilingual mirrors (e.g. /de/, /fr/, /es/)
  Stage 3: Concurrent thumbnail/poster visual matching (dHash + RGB histogram)
  Stage 4: Video frame analysis (keyframe sampling via OpenCV if --video provided)
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import datetime
from difflib import SequenceMatcher
import io
import json
import math
import os
from pathlib import Path
import re
import sys
import time
from urllib.parse import unquote, urlparse
import urllib.request
import webbrowser


STOPWORDS = {
    "a", "an", "the", "and", "or", "to", "of", "in", "on", "at", "for", "with",
    "by", "from", "up", "out", "her", "his", "she", "he", "you", "your", "my",
    "just", "how", "after", "long", "day", "new", "hd", "1080p", "720p", "4k",
    "mp4", "xxx", "porn", "video", "scene", "full", "that", "this", "into",
}
LANG_SEGMENTS = {"de", "fr", "es", "nl", "it", "pt", "ru", "pl", "ja", "zh", "tr", "sv"}
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
DEFAULT_STUDIO_URL_FILE = "mainstudioinputfile/input_studio_urls_queue.txt"
DEFAULT_DONE_URL_FILE = "completed_voe_uploaded_urls.txt"
DEFAULT_ERROR_URL_FILE = "failed_download_and_upload_errors.txt"
DEFAULT_LOW_MATCH_FILE = "unmatched_and_low_score_urls.txt"
NA_DB_URL = os.getenv("NA_DB_URL", "https://raw.githubusercontent.com/dokkarrr/adultinfo/main/naughtyamerica.json")
NA_DB_TOKEN = os.getenv("NA_DB_TOKEN", "")

_NA_DB_CACHE: list[dict[str, str]] | None = None
_ADULTINFO_STUDIOS: set[str] = {
    "naughtyamerica", "brazzers", "vixen", "bellesa", "bellesahouse",
    "nubilefilms", "nubilesporn", "blacked", "blackedraw", "tushy",
    "tushyraw", "deeper", "slayed", "milfy", "wifey", "realitykings",
    "mofos", "twistys", "babes", "digitalplayground", "fakehub",
    "sexyhub", "teamskeet", "momsteachsex", "nfbusty",
    "girlsonlyporn", "hotcrazymess", "thatsitcomshow",
}
_STUDIO_DB_INDEX_CACHE: dict[str, tuple[dict[str, dict[str, str]], dict[str, dict[str, str]]]] = {}


@dataclass
class QueryInput:
    url: str = ""
    studio: str = ""
    subsite: str = ""
    title: str = ""
    slug_title: str = ""
    models: list[str] = field(default_factory=list)
    upload_date: str = ""
    duration_sec: int | None = None
    image_path: str = ""
    video_path: str = ""
    scene_id: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


def normalize_text(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def compact_text(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (text or "").lower())


def tokenize(text: str) -> set[str]:
    return {
        t for t in normalize_text(text).split()
        if len(t) >= 2 and t not in STOPWORDS
    }


def parse_date(s: str) -> datetime | None:
    raw = (s or "").strip()
    if not raw:
        return None
    for fmt in (
        "%d %b %Y %I %p",
        "%d %b %Y",
        "%Y-%m-%d",
        "%d.%m.%Y",
        "%d/%m/%Y",
        "%b %d, %Y",
        "%B %d, %Y",
    ):
        try:
            return datetime.strptime(raw, fmt)
        except ValueError:
            pass
    return None


def parse_duration_seconds(s: str) -> int | None:
    raw = (s or "").strip()
    if not raw:
        return None
    m_min = re.match(r"^(\d+(?:\.\d+)?)\s*(?:min|mins|minutes?)$", raw, re.I)
    if m_min:
        return int(float(m_min.group(1)) * 60)
    m_ms = re.match(r"^(?:(\d+)\s*h:?\s*)?(\d+)\s*(?:m|min):?\s*(\d+)\s*(?:s|sec)$", raw, re.I)
    if m_ms:
        return int(m_ms.group(1) or 0) * 3600 + int(m_ms.group(2)) * 60 + int(m_ms.group(3))
    if raw.isdigit():
        return int(raw)
    parts = raw.split(":")
    try:
        nums = [int(p) for p in parts]
    except ValueError:
        return None
    if len(nums) == 2:
        return nums[0] * 60 + nums[1]
    if len(nums) == 3:
        return nums[0] * 3600 + nums[1] * 60 + nums[2]
    return None


def parse_iso_duration(iso_str: str) -> int | None:
    m = re.match(r"^P?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?$", (iso_str or "").strip(), re.I)
    if not m or not any(m.groups()):
        return None
    h, mins, s = (int(x or 0) for x in m.groups())
    return h * 3600 + mins * 60 + s


def _parse_na_db_entries(raw: str) -> list[dict[str, str]]:
    """Parse adultinfo duplicate-key page JSON preserving all video entries."""
    entries: list[dict[str, str]] = []

    def hook(pairs: list[tuple[str, object]]) -> dict:
        cur: dict[str, str] = {}
        for k, v in pairs:
            kl = str(k).strip().lower()
            val = str(v).strip() if v is not None else ""
            if kl.startswith("video no of this page"):
                if cur.get("video url"):
                    entries.append(cur)
                cur = {}
            elif kl in ("video url", "url") and val.startswith(("http://", "https://")):
                if cur.get("video url"):
                    entries.append(cur)
                cur = {"video url": val}
            elif kl.startswith("video title"):
                cur["video title, model name, date runtitme"] = val
            elif "thumnail" in kl or "thumbnail" in kl:
                cur["main video thumnail url"] = val
        if cur.get("video url"):
            entries.append(cur)
        return {}

    json.loads(raw, object_pairs_hook=hook)
    return entries


def _extract_scene_id_from_url(url: str) -> str:
    parsed = urlparse(url.strip())
    parts = [p for p in parsed.path.split("/") if p]
    slug = unquote(parts[-1]) if parts else ""
    m_id = re.search(r"-(\d{4,})$", slug)
    if m_id:
        return m_id.group(1)
    m_path = re.search(r"/(?:video|videos|scene|release)/(\d{4,})", parsed.path)
    return m_path.group(1) if m_path else ""


def _get_cached_adultinfo_index(studio: str) -> tuple[dict[str, dict[str, str]], dict[str, dict[str, str]]]:
    """O(1) cached URL + scene_id index for all 28 dokkarrr/adultinfo studio JSONs."""
    key = re.sub(r"[^a-z0-9]+", "", (studio or "").lower())
    if not key:
        return {}, {}
    cached = _STUDIO_DB_INDEX_CACHE.get(key)
    if cached is not None:
        return cached

    base_dir = Path(__file__).resolve().parent
    raw_text = ""
    src_label = ""
    for local_p in (
        base_dir / "_adultinfo" / f"{key}.json",
        base_dir / "mainstudioinputfile" / f"{key}.json",
    ):
        if local_p.is_file():
            try:
                raw_text = local_p.read_text(encoding="utf-8", errors="replace")
                src_label = str(local_p.relative_to(base_dir))
                break
            except Exception:
                pass

    if not raw_text and key in _ADULTINFO_STUDIOS:
        pub_url = f"https://raw.githubusercontent.com/dokkarrr/adultinfo/main/{key}.json"
        for attempt in range(2):
            try:
                req = urllib.request.Request(pub_url, headers={"User-Agent": USER_AGENT})
                raw_text = urllib.request.urlopen(req, timeout=25).read().decode("utf-8", errors="replace")
                src_label = f"dokkarrr/adultinfo/{key}.json"
                break
            except Exception:
                time.sleep(1.0 * (attempt + 1))

    url_map: dict[str, dict[str, str]] = {}
    id_map: dict[str, dict[str, str]] = {}
    if raw_text:
        try:
            entries = _parse_na_db_entries(raw_text)
            for it in entries:
                u = str(it.get("video url") or "").strip().rstrip("/").lower()
                if u:
                    url_map[u] = it
                    sid = _extract_scene_id_from_url(u)
                    if sid and sid not in id_map:
                        id_map[sid] = it
            if url_map:
                print(f"[+] Indexed {len(url_map):,} scenes from {src_label} (O(1) cache)", flush=True)
        except Exception as exc:
            print(f"[!] Could not index {src_label}: {exc}", flush=True)

    _STUDIO_DB_INDEX_CACHE[key] = (url_map, id_map)
    return url_map, id_map


def get_na_db_entries() -> list[dict[str, str]]:
    global _NA_DB_CACHE
    if _NA_DB_CACHE is not None:
        return _NA_DB_CACHE
    base_dir = Path(__file__).resolve().parent
    for local_na in (base_dir / "_adultinfo" / "naughtyamerica.json", base_dir / "mainstudioinputfile" / "naughtyamerica.json"):
        if local_na.is_file():
            raw = local_na.read_text(encoding="utf-8", errors="replace")
            _NA_DB_CACHE = _parse_na_db_entries(raw)
            return _NA_DB_CACHE
    # Try public unauthenticated URL first (sending an expired/scoped NA_DB_TOKEN causes HTTP 404 on public repos!)
    candidates = [
        (NA_DB_URL, {"User-Agent": USER_AGENT}),
        ("https://raw.githubusercontent.com/dokkarrr/adultinfo/main/naughtyamerica.json", {"User-Agent": USER_AGENT}),
    ]
    if NA_DB_TOKEN:
        candidates.append((NA_DB_URL, {"User-Agent": USER_AGENT, "Authorization": f"Bearer {NA_DB_TOKEN}"}))
    last_exc: Exception | None = None
    for url_try, hdrs in candidates:
        for attempt in range(2):
            try:
                req = urllib.request.Request(url_try, headers=hdrs)
                raw = urllib.request.urlopen(req, timeout=30).read().decode("utf-8", errors="replace")
                _NA_DB_CACHE = _parse_na_db_entries(raw)
                return _NA_DB_CACHE
            except Exception as exc:
                last_exc = exc
                time.sleep(1.5 * (attempt + 1))
    raise last_exc or RuntimeError("Could not load naughtyamerica.json")


def lookup_naughtyamerica_db(url: str, scene_id: str) -> dict | None:
    """Look up a NaughtyAmerica scene in the private GitHub naughtyamerica.json DB."""
    try:
        items = get_na_db_entries()
    except Exception as exc:
        print(f"[!] Could not load GitHub naughtyamerica.json ({exc})", flush=True)
        return None

    target_url = url.strip().rstrip("/").lower()
    matched = None
    for item in items:
        item_url = str(item.get("video url", "")).strip().rstrip("/").lower()
        if item_url == target_url or (scene_id and item_url.endswith(f"-{scene_id}")):
            matched = item
            break

    if not matched:
        print(f"[!] Scene not found in GitHub naughtyamerica.json ({len(items):,} videos).", flush=True)
        return None

    meta: dict = {
        "title": "",
        "subsite": "",
        "models": [],
        "upload_date": "",
        "duration_sec": None,
        "image": str(matched.get("main video thumnail url", "")).strip(),
    }
    combined = str(matched.get("video title, model name, date runtitme", "")).strip()
    parts = [p.strip() for p in combined.split("|")]
    if len(parts) >= 1 and parts[0]:
        meta["title"] = parts[0]
        m_sub = re.search(r"\bin\s+(.+)$", parts[0], re.I)
        if m_sub:
            meta["subsite"] = m_sub.group(1).strip()
    if len(parts) >= 2 and parts[1]:
        meta["models"] = [m.strip() for m in parts[1].split(",") if m.strip()]
    for part in parts[2:]:
        dur = parse_duration_seconds(part)
        if dur is not None and meta["duration_sec"] is None:
            meta["duration_sec"] = dur
        else:
            dt = parse_date(part)
            if dt and not meta["upload_date"]:
                meta["upload_date"] = f"{dt.day} {dt.strftime('%b').lower()} {dt.year}"
    print(f"[+] Loaded scene metadata from GitHub naughtyamerica.json ({len(items):,} videos)!", flush=True)
    return meta


def _fetch_project1_metadata(url: str, html: str) -> dict | None:
    """Extract full scene metadata from Project1Service API (Brazzers, RealityKings, Mofos, BangBros, etc.)."""
    if "site-api.project1service.com" not in html:
        return None
    import html as html_lib

    unesc = html_lib.unescape(html)
    jwt_m = re.search(r"eyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}", unesc)
    id_m = re.search(r"/(?:video|videos|scene|release)/(\d{4,})", url) or re.search(r'"releaseId"\s*:\s*"(\d{4,})"', unesc)
    if not jwt_m or not id_m:
        return None

    jwt = jwt_m.group(0)
    release_id = id_m.group(1)
    parsed = urlparse(url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    api_url = f"https://site-api.project1service.com/v2/releases/{release_id}"
    try:
        req = urllib.request.Request(
            api_url,
            headers={
                "User-Agent": USER_AGENT,
                "instance": jwt,
                "Origin": origin,
                "Referer": url,
            },
        )
        raw = urllib.request.urlopen(req, timeout=15).read().decode("utf-8", errors="replace")
        data = json.loads(raw).get("result") or {}
    except Exception:
        return None

    if not isinstance(data, dict) or not data:
        return None

    meta: dict = {"title": "", "subsite": "", "models": [], "upload_date": "", "duration_sec": None, "image": ""}
    if data.get("title"):
        meta["title"] = str(data["title"]).strip()
    cols = data.get("collections") or []
    if isinstance(cols, list) and cols and isinstance(cols[0], dict) and cols[0].get("name"):
        meta["subsite"] = str(cols[0]["name"]).strip()
    for actor in data.get("actors") or []:
        if isinstance(actor, dict) and actor.get("name"):
            name = str(actor["name"]).strip()
            if name and name not in meta["models"]:
                meta["models"].append(name)
    if data.get("dateReleased"):
        dt = parse_date(str(data["dateReleased"])[:10])
        if dt:
            meta["upload_date"] = f"{dt.day} {dt.strftime('%b').lower()} {dt.year}"
    full_vid = (data.get("videos") or {}).get("full") or {}
    if isinstance(full_vid, dict):
        dur = full_vid.get("length")
        if isinstance(dur, (int, float)) and dur > 60:
            meta["duration_sec"] = int(dur)
    poster = (data.get("images") or {}).get("poster") or {}
    if isinstance(poster, dict):
        for v in poster.values():
            if isinstance(v, dict):
                for sz in ("lg", "md", "xx", "xs"):
                    if sz in v and isinstance(v[sz], dict) and v[sz].get("url"):
                        meta["image"] = str(v[sz]["url"]).strip()
                        break
            if meta["image"]:
                break
    if meta["title"] or meta["models"]:
        print(f"[+] Loaded scene metadata directly from {parsed.netloc} API (release {release_id})!", flush=True)
        return meta
    return None


def fetch_page_metadata(url: str, quiet: bool = False) -> dict:
    """Try to fetch title, models, upload_date, duration_sec, and image from a scene URL."""
    import html as html_lib

    meta: dict = {"title": "", "subsite": "", "models": [], "upload_date": "", "duration_sec": None, "image": ""}
    fetch_url = url.replace("https://pornhoarder.tv/", "https://pornhoarder.gd/")
    html = ""
    try:
        req = urllib.request.Request(fetch_url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=12) as resp:
            html = resp.read().decode("utf-8", errors="replace")
    except Exception as exc:
        try:
            from curl_cffi import requests as cf_requests  # type: ignore
            r = cf_requests.get(fetch_url, impersonate="chrome", timeout=12)
            if r.status_code == 200 and r.text:
                html = r.text
            else:
                if not quiet:
                    print(f"[!] Could not fetch page HTML ({exc}; curl_cffi HTTP {r.status_code}) — falling back to URL slug.", flush=True)
                return meta
        except Exception:
            if not quiet:
                print(f"[!] Could not fetch page HTML ({exc}) — falling back to URL slug.", flush=True)
            return meta

    p1 = _fetch_project1_metadata(url, html)
    if p1:
        for k, v in p1.items():
            if v:
                meta[k] = v

    for block in re.findall(
        r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
        html,
        re.S | re.I,
    ):
        try:
            obj = json.loads(block.strip())
        except Exception:
            continue
        items = obj if isinstance(obj, list) else [obj]
        for item in items:
            if not isinstance(item, dict):
                continue
            if item.get("name") and not meta["title"]:
                meta["title"] = str(item["name"]).split("|")[0].strip()
            if item.get("uploadDate") and not meta["upload_date"]:
                dt = parse_date(str(item["uploadDate"])[:10])
                if dt:
                    meta["upload_date"] = f"{dt.day} {dt.strftime('%b').lower()} {dt.year}"
            if item.get("duration") and meta["duration_sec"] is None:
                meta["duration_sec"] = parse_iso_duration(str(item["duration"])) or parse_duration_seconds(str(item["duration"]))
            thumb = item.get("thumbnailUrl")
            if thumb and not meta["image"]:
                meta["image"] = thumb[0] if isinstance(thumb, list) else str(thumb)
            actors = item.get("actor") or item.get("performer") or []
            if isinstance(actors, dict):
                actors = [actors]
            for a in actors:
                name = a.get("name", "").strip() if isinstance(a, dict) else str(a).strip()
                if name and name not in meta["models"]:
                    meta["models"].append(name)

    if not meta["title"]:
        m = re.search(r'<meta[^>]+property=["\']og:title["\'][^>]+content="([^"]+)"', html, re.I) or re.search(r"<meta[^>]+property=[\"']og:title[\"'][^>]+content='([^']+)'", html, re.I)
        if m:
            meta["title"] = m.group(1).strip()
    if meta["title"]:
        meta["title"] = html_lib.unescape(meta["title"]).strip()
    if not meta["image"]:
        m = re.search(r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)', html, re.I)
        if m:
            meta["image"] = html_lib.unescape(m.group(1).strip())
    if not meta["upload_date"]:
        for pat in (
            r'["\'](?:uploadDate|datePublished|dateCreated)["\']\s*:\s*["\'](\d{4}-\d{2}-\d{2})',
            r'<meta[^>]+property=["\']article:published_time["\'][^>]+content=["\'](\d{4}-\d{2}-\d{2})',
        ):
            m = re.search(pat, html, re.I)
            if m:
                dt = parse_date(m.group(1))
                if dt:
                    meta["upload_date"] = f"{dt.day} {dt.strftime('%b').lower()} {dt.year}"
                    break
        if not meta["upload_date"] and meta["title"]:
            m_dmy = re.search(r"(?<!\d)(\d{1,2})\.(\d{1,2})\.(20\d{2})(?!\d)", meta["title"])
            if m_dmy:
                dt = parse_date(f"{m_dmy.group(3)}-{int(m_dmy.group(2)):02d}-{int(m_dmy.group(1)):02d}")
                if dt:
                    meta["upload_date"] = f"{dt.day} {dt.strftime('%b').lower()} {dt.year}"
    if meta["duration_sec"] is None:
        for pat in (
            r'title="video duration is ([^"]+)"',
            r'<meta[^>]+(?:property|name)=["\'](?:og:video:duration|video:duration|duration)["\'][^>]+content=["\']([^"\']+)',
            r'Duration:\s*(?:<[^>]+>\s*)*(\d+\s*min\s*\d+\s*sec|\d+m:\d+s|\d+:\d+(?::\d+)?)',
        ):
            m = re.search(pat, html, re.I)
            if m:
                meta["duration_sec"] = parse_iso_duration(m.group(1)) or parse_duration_seconds(m.group(1))
                if meta["duration_sec"] is not None:
                    break
    if not meta["models"]:
        m_star = re.search(r'Starring:\s*([^.<"]{2,120})', html, re.I)
        if m_star:
            for nm in m_star.group(1).split(","):
                nm = html_lib.unescape(nm).strip()
                if nm and len(nm.split()) <= 4 and not re.search(r"\d", nm) and nm not in meta["models"]:
                    meta["models"].append(nm)
    if not meta["models"]:
        m_act = re.search(r'["\']actors?["\']\s*:\s*\[([^\]]+)\]', html, re.S | re.I)
        if m_act:
            for nm in re.findall(r'["\']name["\']\s*:\s*["\']([^"\']{2,45})["\']', m_act.group(1), re.I):
                nm = html_lib.unescape(nm).strip()
                if nm and nm not in meta["models"]:
                    meta["models"].append(nm)
    if not meta["models"]:
        m_blk = re.search(r'(?:Porn-?stars?|Models?)\s*:\s*((?:<a\b[^>]*>[^<]{2,45}</a>\s*,?\s*)+)', html, re.S | re.I)
        if m_blk:
            for nm in re.findall(r'>([^<]{2,45})</a>', m_blk.group(1)):
                nm = html_lib.unescape(nm).strip()
                if nm and len(nm.split()) <= 4 and not re.search(r"\d", nm) and nm not in meta["models"]:
                    meta["models"].append(nm)
    if not meta["models"]:
        for m in re.finditer(r'<a[^>]+href=["\'][^"\']*/(?:models?|pornstars?|actors?)/[^"\']+["\'][^>]*>([^<]{2,45})</a>', html, re.I):
            name = html_lib.unescape(m.group(1)).strip()
            if name and len(name.split()) <= 4 and not re.search(r"\d", name) and name not in meta["models"]:
                meta["models"].append(name)
                if len(meta["models"]) >= 6:
                    break
    if not meta["models"]:
        for m in re.finditer(r'<a[^>]+href=["\'][^"\']*/tag/[^"\']+["\'][^>]*>#([^<]{2,40})</a>', html, re.I):
            name = html_lib.unescape(m.group(1)).strip()
            if name and 1 <= len(name.split()) <= 3 and not re.search(r"\d", name) and name not in meta["models"]:
                meta["models"].append(name)
                if len(meta["models"]) >= 6:
                    break
    if meta["duration_sec"] is None and re.search(r"(?:pornhd3x|brazzers3x)\.", fetch_url, re.I):
        try:
            import hashlib, random, string
            from urllib.parse import urljoin
            import requests as _req
            m_ep = re.search(r'episode-id=["\']([^"\']+)["\']', html) or re.search(r'id=["\']uuid["\'][^>]+value=["\']([^"\']+)["\']', html)
            if m_ep:
                ep_id = m_ep.group(1)
                seed = (
                    "n1sqcua67bcq9826avrbi6m49vd7shxkn985mhodk06twz87wwxtp3dqiicks2df"
                    "yud213k6ygiomq01s94e4tr9v0k887bkyud213k6ygiomq01s94e4tr9v0k887bk"
                    "qocxzw39esdyfhvtkpzq9n4e7at4kc6k8sxom08bl4dukp16h09oplu7zov4m5f8"
                )
                p_u = urlparse(fetch_url)
                tok = "".join(random.choices(string.ascii_lowercase + string.digits, k=6))
                dig = hashlib.md5((ep_id + tok + "98126avrbi6m49vd7shxkn985").encode()).hexdigest()
                sess = _req.Session()
                sess.cookies.set(seed[13:37] + ep_id + seed[40:64], tok, domain=p_u.netloc)
                pdata = sess.get(f"{p_u.scheme}://{p_u.netloc}/ajax/get_sources/{ep_id}/{dig}?count=1&mobile=0", headers={"User-Agent": USER_AGENT, "Referer": fetch_url, "X-Requested-With": "XMLHttpRequest"}, timeout=12).json()
                for item in (pdata.get("playlist") or []) if isinstance(pdata, dict) else []:
                    if item.get("image") and not meta["image"]:
                        meta["image"] = str(item["image"]).strip()
                    for src in item.get("sources") or []:
                        furl = str(src.get("file") or "")
                        if ".m3u8" not in furl.lower():
                            continue
                        m3u8 = sess.get(furl, headers={"User-Agent": USER_AGENT}, timeout=12).text
                        if "#EXT-X-STREAM-INF" in m3u8:
                            subs = [l.strip() for l in m3u8.splitlines() if l.strip() and not l.startswith("#")]
                            if subs:
                                m3u8 = sess.get(subs[0] if subs[0].startswith("http") else urljoin(furl, subs[0]), headers={"User-Agent": USER_AGENT}, timeout=12).text
                        secs = sum(float(x) for x in re.findall(r"#EXTINF:([\d.]+)", m3u8))
                        if secs > 5:
                            meta["duration_sec"] = int(round(secs))
                            break
                    if meta["duration_sec"] is not None:
                        break
        except Exception:
            pass
    return meta


def _parse_adultinfo_record(matched: dict[str, str]) -> dict:
    """Convert an adultinfo-format entry ('video url', 'video title, model name, date runtitme', 'main video thumnail url') into standard metadata."""
    meta: dict = {
        "title": "",
        "subsite": "",
        "models": [],
        "upload_date": "",
        "duration_sec": None,
        "image": str(matched.get("main video thumnail url", "")).strip(),
    }
    combined = str(matched.get("video title, model name, date runtitme", "")).strip()
    parts = [p.strip() for p in combined.split("|")]
    if len(parts) >= 1 and parts[0]:
        meta["title"] = parts[0]
        m_sub = re.search(r"\bin\s+(.+)$", parts[0], re.I)
        if m_sub:
            meta["subsite"] = m_sub.group(1).strip()
    if len(parts) >= 2 and parts[1]:
        meta["models"] = [m.strip() for m in parts[1].split(",") if m.strip()]
    for part in parts[2:]:
        dur = parse_duration_seconds(part)
        if dur is not None and meta["duration_sec"] is None:
            meta["duration_sec"] = dur
        else:
            dt = parse_date(part)
            if dt and not meta["upload_date"]:
                meta["upload_date"] = f"{dt.day} {dt.strftime('%b').lower()} {dt.year}"
    return meta


def lookup_local_studio_db(studio: str, url: str, scene_id: str) -> dict | None:
    """Look up scene metadata in O(1) cached _adultinfo/<studio>.json first, then local DB JSONs before hitting the web."""
    if not studio:
        return None
    target_url = url.strip().rstrip("/").lower()
    url_map, id_map = _get_cached_adultinfo_index(studio)
    if url_map or id_map:
        matched = url_map.get(target_url) or (id_map.get(scene_id) if scene_id else None)
        if matched:
            print(f"[+] Loaded scene metadata from O(1) {studio} DB cache ({len(url_map):,} videos)!", flush=True)
            return _parse_adultinfo_record(matched)
    base_dir = Path(__file__).resolve().parent
    db_paths: list[Path] = []
    main_studio_dir = base_dir / "mainstudioinputfile"
    if main_studio_dir.is_dir():
        # Prioritize studio-matching files (e.g. blacked.json, brazzers*.json) + adultupdater_output.json
        studio_low = studio.lower()
        for p in sorted(main_studio_dir.glob("*.json")):
            stem_low = p.stem.lower()
            if stem_low == "naughtyamerica":
                continue  # handled with in-memory cache by lookup_naughtyamerica_db()
            if studio_low in stem_low or "adultupdater" in stem_low:
                db_paths.append(p)
    db_paths.extend(sorted(base_dir.glob(f"{studio}*.json")))
    daily_dir = base_dir / "dailysitemap"
    if daily_dir.is_dir():
        db_paths.extend(sorted(daily_dir.glob(f"{studio}*.json")))
    au_dir = base_dir / "adultupdates"
    if au_dir.is_dir():
        db_paths.extend(sorted(au_dir.glob("*.json")))

    for db_path in db_paths:
        try:
            raw_text = db_path.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue

        # Handle adultinfo duplicate-key JSON format (blacked.json, vixen.json, tushy.json, etc.)
        if '"video title, model name, date runtitme"' in raw_text:
            try:
                ai_items = _parse_na_db_entries(raw_text)
            except Exception:
                continue
            for it in ai_items:
                it_url = str(it.get("video url") or "").strip().rstrip("/").lower()
                if (target_url and it_url == target_url) or (scene_id and it_url.endswith(f"-{scene_id}")):
                    print(f"[+] Loaded scene metadata from local {db_path.relative_to(base_dir)} ({len(ai_items):,} videos)!", flush=True)
                    return _parse_adultinfo_record(it)
            continue

        try:
            raw_data = json.loads(raw_text)
        except Exception:
            continue
        items = raw_data.get("items") if isinstance(raw_data, dict) else raw_data
        if not isinstance(items, list):
            continue
        for it in items:
            if not isinstance(it, dict):
                continue
            it_url = str(it.get("url") or "").strip().rstrip("/").lower()
            it_id = str(it.get("scene_id") or "").strip()
            if (target_url and it_url == target_url) or (scene_id and it_id and it_id == scene_id):
                title = str(it.get("title") or "").strip()
                subsite = str(it.get("subsite") or "").strip()
                if not subsite and title:
                    m_sub = re.search(r"\bin\s+(.+)$", title, re.I)
                    if m_sub:
                        subsite = m_sub.group(1).strip()
                dur_raw = it.get("duration_seconds")
                if isinstance(dur_raw, (int, float)) and dur_raw > 0:
                    dur_sec = int(dur_raw)
                else:
                    dur_sec = parse_duration_seconds(str(it.get("duration") or it.get("video_length") or ""))
                up_date = str(it.get("upload_date") or it.get("release_date") or "").strip()
                dt = parse_date(up_date)
                if dt:
                    up_date = f"{dt.day} {dt.strftime('%b').lower()} {dt.year}"
                img = str(it.get("thumbnail") or it.get("poster_image") or it.get("image") or "").strip()
                print(f"[+] Loaded scene metadata from local {db_path.relative_to(base_dir)}!", flush=True)
                return {
                    "title": title,
                    "subsite": subsite,
                    "models": list(it.get("models") or []),
                    "upload_date": up_date,
                    "duration_sec": dur_sec,
                    "image": img,
                }
    return None


def extract_query_from_url(url: str, fetch_page: bool = True) -> QueryInput:
    parsed = urlparse(url.strip())
    host = parsed.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    studio = host.split(".")[0] if host else ""

    parts = [p for p in parsed.path.split("/") if p]
    slug = unquote(parts[-1]) if parts else ""
    scene_id = ""
    m_id = re.search(r"-(\d{4,})$", slug)
    if m_id:
        scene_id = m_id.group(1)
        slug = slug[: m_id.start()]
    else:
        m_path_id = re.search(r"/(?:video|videos|scene|release)/(\d{4,})", parsed.path)
        if m_path_id:
            scene_id = m_path_id.group(1)

    slug_title = " ".join(slug.replace("-", " ").split()).title()
    q = QueryInput(
        url=url,
        studio=studio,
        title=slug_title,
        slug_title=slug_title,
        scene_id=scene_id,
    )
    if fetch_page and url.startswith(("http://", "https://")):
        page_meta = lookup_local_studio_db(studio, url, scene_id)
        if page_meta is None and studio == "naughtyamerica":
            page_meta = lookup_naughtyamerica_db(url, scene_id)
        if page_meta is None:
            page_meta = fetch_page_metadata(url)
        else:
            # Fill any missing fields (e.g. duration or upload_date) directly from the live page/API
            if not page_meta.get("models") or not page_meta.get("upload_date") or page_meta.get("duration_sec") is None or not page_meta.get("image"):
                live_meta = fetch_page_metadata(url, quiet=True)
                for k, v in live_meta.items():
                    if v and not page_meta.get(k):
                        page_meta[k] = v
        if page_meta.get("title"):
            q.title = page_meta["title"]
        if page_meta.get("subsite"):
            q.subsite = page_meta["subsite"]
        if page_meta.get("models"):
            q.models = page_meta["models"]
        if page_meta.get("upload_date"):
            q.upload_date = page_meta["upload_date"]
        if page_meta.get("duration_sec") is not None:
            q.duration_sec = page_meta["duration_sec"]
        if page_meta.get("image"):
            q.image_path = page_meta["image"]
    return q


# -------------------- Stage 3: Image / Poster Matching --------------------

def _load_pil_image(source: str):
    from PIL import Image

    if source.startswith(("http://", "https://")):
        req = urllib.request.Request(source, headers={"User-Agent": USER_AGENT})
        raw = urllib.request.urlopen(req, timeout=10).read()
        return Image.open(io.BytesIO(raw))
    return Image.open(source)


def compute_image_signature(source: str) -> tuple[int, list[float]] | None:
    if not source:
        return None
    try:
        img = _load_pil_image(source).convert("RGB")
        gray = img.convert("L").resize((9, 8))
        pixels = list(gray.get_flattened_data()) if hasattr(gray, "get_flattened_data") else list(gray.getdata())
        bits = 0
        for row in range(8):
            for col in range(8):
                bits = (bits << 1) | (1 if pixels[row * 9 + col] > pixels[row * 9 + col + 1] else 0)
        hist = img.resize((64, 64)).histogram()
        norm = math.sqrt(sum(v * v for v in hist)) or 1.0
        return bits, [v / norm for v in hist]
    except Exception:
        return None


def compare_image_signatures(
    sig_a: tuple[int, list[float]] | None,
    sig_b: tuple[int, list[float]] | None,
) -> float:
    if not sig_a or not sig_b:
        return 0.0
    dhash_sim = max(0.0, 1.0 - (sig_a[0] ^ sig_b[0]).bit_count() / 64.0)
    hist_sim = sum(a * b for a, b in zip(sig_a[1], sig_b[1]))
    return 0.7 * dhash_sim + 0.3 * hist_sim


def fetch_og_image(page_url: str) -> str:
    try:
        fetch_url = page_url.replace("https://pornhoarder.tv/", "https://pornhoarder.gd/")
        req = urllib.request.Request(fetch_url, headers={"User-Agent": USER_AGENT})
        html = urllib.request.urlopen(req, timeout=8).read(35000).decode("utf-8", errors="replace")
        for pat in (
            r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)',
            r'"thumbnailUrl"\s*:\s*\[\s*"([^"]+)"',
            r'"thumbnailUrl"\s*:\s*"([^"]+)"',
        ):
            m = re.search(pat, html, re.I)
            if m:
                return m.group(1).strip()
    except Exception:
        pass
    return ""


# -------------------- Stage 4: Video Frame Analysis --------------------

def _frame_dhash(gray_frame) -> int:
    import cv2

    resized = cv2.resize(gray_frame, (9, 8))
    bits = 0
    for r in range(8):
        for c in range(8):
            bits = (bits << 1) | (1 if resized[r, c] > resized[r, c + 1] else 0)
    return bits


def sample_video_hashes(video_source: str, num_frames: int = 8) -> list[int]:
    if not video_source:
        return []
    try:
        import cv2
    except ImportError:
        return []

    cap = cv2.VideoCapture(video_source)
    if not cap.isOpened():
        return []
    total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) or 0
    hashes: list[int] = []
    if total_frames > 0:
        for i in range(1, num_frames + 1):
            frame_idx = int(total_frames * i / (num_frames + 1))
            cap.set(cv2.CAP_PROP_POS_FRAMES, frame_idx)
            ok, frame = cap.read()
            if ok and frame is not None:
                gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                hashes.append(_frame_dhash(gray))
    cap.release()
    return hashes


def analyze_video_frames(query_hashes: list[int], candidate_video: str) -> float:
    if not query_hashes or not candidate_video:
        return 0.0
    cand_hashes = sample_video_hashes(candidate_video, num_frames=len(query_hashes))
    if not cand_hashes:
        return 0.0
    best_per_q = [
        max(1.0 - (qh ^ ch).bit_count() / 64.0 for ch in cand_hashes)
        for qh in query_hashes
    ]
    return sum(best_per_q) / len(best_per_q)


# -------------------- Canonical Deduplication --------------------

def canonical_video_key(url: str) -> tuple[str, bool]:
    """Return (dedup_key, is_non_english_mirror) so /de/video/177277/ merges with /video/177277/."""
    parsed = urlparse(url)
    host = parsed.netloc.lower().replace("pornhoarder.tv", "pornhoarder.gd")
    if host.startswith("www."):
        host = host[4:]
    parts = [p for p in parsed.path.split("/") if p]
    is_lang = False
    if parts and parts[0].lower() in LANG_SEGMENTS:
        is_lang = True
        parts = parts[1:]
    # If there is a numeric video ID segment (e.g. /video/177277/...), key on (host, id)
    if len(parts) >= 2 and parts[0] in ("video", "videos") and parts[1].isdigit():
        return f"{host}:{parts[1]}", is_lang
    return f"{host}/{'/'.join(parts).lower()}", is_lang


# -------------------- Stage 1 & 2: Fast Scan + High-Accuracy Score --------------------

def confidence_label(score: float) -> str:
    if score >= 120:
        return "EXACT"
    if score >= 85:
        return "HIGH"
    if score >= 55:
        return "MEDIUM"
    return "LOW"


def score_metadata(
    rec: dict,
    query: QueryInput,
    title_tokens: set[str],
    slug_tokens: set[str],
    q_date: datetime | None,
) -> tuple[float, dict[str, float]]:
    title = rec.get("title", "")
    url = rec.get("url", "")
    rec_models = rec.get("models") or []
    models_text = " ".join(str(m) for m in rec_models) if isinstance(rec_models, list) else str(rec_models)
    haystack = normalize_text(f"{title} {models_text} {url}")
    haystack_compact = compact_text(f"{title} {models_text} {url}")
    cand_tokens = tokenize(f"{title} {models_text} {url}")

    # 1. Models (up to 35 pts; primary performer carries high weight since tube sites often omit male stars)
    matched_models = [
        m for m in query.models if normalize_text(m) and normalize_text(m) in haystack
    ]
    primary_matched = bool(query.models and normalize_text(query.models[0]) in haystack)
    # Strip tube site's own numeric path ID (e.g. /videos/34187/ or /video/34187/) before checking studio scene_id
    url_no_tube_id = re.sub(r"/(?:[a-z]{2}/)?videos?/\d+/", "/", url, flags=re.I)
    has_scene_id = bool(query.scene_id and re.search(rf"(?<!\d){re.escape(query.scene_id)}(?!\d)", f"{title} {url_no_tube_id}"))

    shared_slug = slug_tokens & cand_tokens
    shared_title = title_tokens & cand_tokens
    if not has_scene_id and not matched_models and len(shared_slug | shared_title) < 2:
        return 0.0, {}

    bd: dict[str, float] = {}
    if query.models:
        if len(matched_models) == len(query.models):
            bd["models"] = 35.0
        elif primary_matched:
            extra = (len(matched_models) - 1) / max(1, len(query.models) - 1)
            bd["models"] = round(28.0 + 7.0 * extra, 2)
        else:
            # Primary performer missing -> keep partial/male-only match low so it cannot trigger a false download
            bd["models"] = round(10.0 * (len(matched_models) / len(query.models)), 2)
    else:
        bd["models"] = 0.0

    # 2. Upload / published date (up to +30 pts; penalize >30d mismatches!)
    c_date = parse_date(rec.get("upload_date", ""))
    if q_date and c_date:
        days = abs((c_date.date() - q_date.date()).days)
        if days == 0:
            bd["date"] = 30.0
        elif days <= 1:
            bd["date"] = 26.0
        elif days <= 3:
            bd["date"] = 18.0
        elif days <= 7:
            bd["date"] = 8.0
        elif days <= 30:
            bd["date"] = 0.0
        else:
            bd["date"] = -25.0
    else:
        bd["date"] = 0.0

    # 3. Video duration (±60s allowed = +30 pts; present & >60s off = -20 pts; missing = 0 neutral)
    c_dur = parse_duration_seconds(rec.get("duration", ""))
    if query.duration_sec and c_dur:
        diff = abs(c_dur - query.duration_sec)
        bd["duration"] = 30.0 if diff <= 60 else -20.0
    else:
        bd["duration"] = 0.0

    # 4. Scene ID exact match (+35 pts)
    bd["scene_id"] = 35.0 if has_scene_id else 0.0

    # 5. Sub-site / series & Studio bonus (+12 pts)
    sub_pts = 0.0
    if query.subsite:
        sub_norm = normalize_text(query.subsite)
        sub_comp = compact_text(query.subsite)
        if (sub_norm and sub_norm in haystack) or (len(sub_comp) >= 5 and sub_comp in haystack_compact):
            sub_pts += 12.0
    if query.studio and query.studio in haystack_compact:
        sub_pts += 5.0
    bd["subsite"] = sub_pts

    # 6. Scene description (URL slug title) + DB title similarity
    # When models are unavailable (e.g., studio page geo-blocked/404), weight title/slug higher
    # so exact title matches still clear min_score and min_download_score.
    slug_ratio = (len(shared_slug) / len(slug_tokens)) if slug_tokens else 0.0
    title_ratio = (len(shared_title) / len(title_tokens)) if title_tokens else 0.0
    best_tok_ratio = max(slug_ratio, title_ratio)
    seq_slug = SequenceMatcher(None, normalize_text(query.slug_title), normalize_text(title)).ratio() if query.slug_title else 0.0
    seq_title = SequenceMatcher(None, normalize_text(query.title), normalize_text(title)).ratio() if query.title else 0.0
    if query.models:
        bd["title"] = round(22.0 * best_tok_ratio + 8.0 * max(seq_slug, seq_title), 2)
    else:
        exact_phrase = (
            (normalize_text(query.slug_title) and normalize_text(query.slug_title) in haystack)
            or (normalize_text(query.title) and normalize_text(query.title) in haystack)
        )
        phrase_bonus = 20.0 if exact_phrase else 0.0
        bd["title"] = round(42.0 * best_tok_ratio + 13.0 * max(seq_slug, seq_title) + phrase_bonus, 2)

    total = round(sum(bd.values()), 2)
    return total, bd


def _json_matches_selected_sites(filename: str, match_sites: list[str]) -> bool:
    low = filename.lower()
    stem = low[:-5] if low.endswith(".json") else low
    for raw in match_sites:
        s = raw.strip().lower().removesuffix(".json")
        if not s or s == "all":
            return True
        base = s.split(".")[0]
        if stem == s or low == f"{s}.json":
            return True
        if base and (stem == base or re.fullmatch(rf"{re.escape(base)}\d+", stem) or stem.startswith(f"{base}_")):
            return True
    return False


def search_pipeline(
    query: QueryInput,
    json_dir: Path,
    top_k: int = 20,
    min_score: float = 35.0,
    fetch_thumbs: bool = False,
    match_sites: list[str] | None = None,
) -> tuple[list[dict], dict]:
    t0 = time.time()
    title_tokens = tokenize(query.title)
    slug_tokens = tokenize(query.slug_title)
    all_q_tokens = title_tokens | slug_tokens
    for m in query.models:
        all_q_tokens |= tokenize(m)
    q_date = parse_date(query.upload_date)

    # Fast Stage-1 substrings
    prefilter_terms: list[str] = []
    for m in query.models:
        prefilter_terms.extend([w for w in normalize_text(m).split() if len(w) >= 3])
    if query.scene_id:
        prefilter_terms.append(query.scene_id)
    if not query.models:
        for tok in sorted(all_q_tokens, key=len, reverse=True)[:5]:
            if tok not in prefilter_terms:
                prefilter_terms.append(tok)

    raw_candidates: list[dict] = []
    file_stats: list[dict] = []
    total_scanned = 0

    json_files = list(sorted(json_dir.glob("*.json")))
    daily_dir = json_dir / "dailysitemap"
    if daily_dir.is_dir():
        json_files.extend(sorted(daily_dir.glob("*.json")))

    _skip_non_sitemaps = {"voe_uploads.json", "model.json", "current_run_report.json", "voe_report_data.json", "voedatabase.json"}
    selected_sites = [s.strip().lower() for s in (match_sites or []) if s.strip() and s.strip().lower() != "all"]

    target_files: list[Path] = []
    for jf in json_files:
        jlow = jf.name.lower()
        if jlow.startswith("brazzers") or jlow in _skip_non_sitemaps:
            continue
        if selected_sites and not _json_matches_selected_sites(jf.name, selected_sites):
            continue
        target_files.append(jf)

    bterms = tuple(t.encode("utf-8") for t in dict.fromkeys(prefilter_terms) if t)

    def _score_line(raw_s: str, jf_name: str, local_cands: list[dict]) -> int:
        s = raw_s.strip().rstrip(",")
        try:
            rec = json.loads(s)
        except json.JSONDecodeError:
            return 0
        score, bd = score_metadata(rec, query, title_tokens, slug_tokens, q_date)
        if score >= min_score:
            rec_clean = dict(rec)
            if rec_clean.get("url", "").startswith("https://pornhoarder.tv/"):
                rec_clean["url"] = rec_clean["url"].replace("https://pornhoarder.tv/", "https://pornhoarder.gd/")
            local_cands.append(
                {"score": score, "source_file": jf_name, "breakdown": bd, "record": rec_clean}
            )
            return 1
        return 0

    def _scan_one_file(jf: Path) -> tuple[str, int, int, list[dict]]:
        file_scanned = 0
        file_hits = 0
        local_cands: list[dict] = []
        if not bterms:
            with jf.open("r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    if "{" not in line:
                        continue
                    file_scanned += 1
                    file_hits += _score_line(line, jf.name, local_cands)
            return jf.name, file_scanned, file_hits, local_cands

        # 4 MB chunked C-speed binary bytes.find() skips UTF-8 decode & Python loop overhead on 99.9% of lines
        with jf.open("rb") as f:
            tail = b""
            while True:
                chunk = f.read(4 * 1024 * 1024)
                if not chunk:
                    break
                buf = tail + chunk
                nl = buf.rfind(b"\n")
                if nl >= 0:
                    part, tail = buf[: nl + 1], buf[nl + 1 :]
                else:
                    tail = buf
                    continue
                file_scanned += part.count(b'{"')
                low = part.lower()
                spans: set[tuple[int, int]] = set()
                for bt in bterms:
                    idx = low.find(bt)
                    while idx != -1:
                        ls = low.rfind(b"\n", 0, idx) + 1
                        le = low.find(b"\n", idx)
                        if le == -1:
                            le = len(low)
                        spans.add((ls, le))
                        idx = low.find(bt, le + 1)
                for ls, le in sorted(spans):
                    raw_line = part[ls:le]
                    if b"{" in raw_line:
                        file_hits += _score_line(raw_line.decode("utf-8", errors="replace"), jf.name, local_cands)
            if tail and b"{" in tail:
                file_scanned += tail.count(b'{"') or 1
                low_t = tail.lower()
                if any(bt in low_t for bt in bterms):
                    file_hits += _score_line(tail.decode("utf-8", errors="replace"), jf.name, local_cands)
        return jf.name, file_scanned, file_hits, local_cands

    if len(target_files) > 1:
        scan_workers = min(4, len(target_files), max(2, os.cpu_count() or 2))
        with ThreadPoolExecutor(max_workers=scan_workers) as pool:
            scan_results = list(pool.map(_scan_one_file, target_files))
    else:
        scan_results = [_scan_one_file(jf) for jf in target_files]

    for fname, file_scanned, file_hits, local_cands in scan_results:
        total_scanned += file_scanned
        file_stats.append({"file": fname, "scanned": file_scanned, "hits": file_hits})
        raw_candidates.extend(local_cands)
        print(f"Scanned {fname}: {file_scanned:,} records -> {file_hits} hit(s)", flush=True)

    # Deduplicate canonical mirrors (prefer higher score, then English/non-lang URL)
    dedup_map: dict[str, dict] = {}
    for item in sorted(raw_candidates, key=lambda x: (x["score"], not canonical_video_key(x["record"].get("url", ""))[1]), reverse=True):
        key, _ = canonical_video_key(item["record"].get("url", ""))
        if key not in dedup_map:
            item["mirrors"] = []
            dedup_map[key] = item
        else:
            mirror_url = item["record"].get("url", "")
            if mirror_url and mirror_url != dedup_map[key]["record"].get("url") and mirror_url not in dedup_map[key]["mirrors"]:
                dedup_map[key]["mirrors"].append(mirror_url)

    shortlist = sorted(dedup_map.values(), key=lambda x: x["score"], reverse=True)[: max(top_k, 20)]

    # Stage 3: Concurrent direct-page metadata enrichment (title, models, upload_date, duration, thumbnail) + visual matching
    if shortlist and fetch_thumbs:
        q_sig = compute_image_signature(query.image_path) if query.image_path else None

        def enrich_candidate(item: dict) -> None:
            rec = item["record"]
            thumb = rec.get("thumbnail", "") or rec.get("thumbnail_url", "") or rec.get("image", "")
            need_page = bool(rec.get("url")) and (not thumb or not rec.get("duration") or not rec.get("models"))
            if need_page:
                live = fetch_page_metadata(rec["url"], quiet=True)
                if live.get("image") and not thumb:
                    thumb = live["image"]
                    rec["thumbnail"] = thumb
                if live.get("duration_sec") and not rec.get("duration"):
                    rec["duration"] = str(live["duration_sec"])
                if live.get("models") and not rec.get("models"):
                    rec["models"] = live["models"]
                if live.get("upload_date") and not rec.get("upload_date"):
                    rec["upload_date"] = live["upload_date"]
                if live.get("title") and len(live["title"]) > len(rec.get("title", "")):
                    rec["title"] = live["title"]
                # Re-score with enriched direct-page duration/models/date/title
                new_score, new_bd = score_metadata(rec, query, title_tokens, slug_tokens, q_date)
                if new_score > 0:
                    item["score"] = new_score
                    item["breakdown"] = new_bd

            item["thumbnail"] = thumb
            if q_sig is not None and thumb:
                sim = compare_image_signatures(q_sig, compute_image_signature(thumb))
                img_pts = round(25.0 * sim, 2)
                item["image_similarity_pct"] = round(sim * 100.0, 1)
                item["breakdown"]["image"] = img_pts
                item["score"] = round(item["score"] + img_pts, 2)

        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(enrich_candidate, shortlist))

    # Stage 4: Video frame analysis on top candidates
    if query.video_path and shortlist:
        q_vhashes = sample_video_hashes(query.video_path)
        if q_vhashes:
            for item in shortlist[:8]:
                c_vid = item["record"].get("content_url", "")
                if c_vid:
                    sim = analyze_video_frames(q_vhashes, c_vid)
                    v_pts = round(25.0 * sim, 2)
                    item["breakdown"]["video_frames"] = v_pts
                    item["score"] = round(item["score"] + v_pts, 2)

    def _rank_key(item: dict) -> tuple[float, float, float]:
        bd = item.get("breakdown") or {}
        core3 = float(bd.get("models") or 0.0) + float(bd.get("date") or 0.0) + float(bd.get("duration") or 0.0)
        sec2 = float(bd.get("title") or 0.0) + float(bd.get("image") or 0.0)
        return (float(item.get("score") or 0.0), core3, sec2)

    shortlist.sort(key=_rank_key, reverse=True)
    final_results = shortlist[:top_k]
    for item in final_results:
        item["confidence"] = confidence_label(item["score"])

    elapsed = round(time.time() - t0, 2)
    stats = {
        "total_scanned": total_scanned,
        "elapsed_sec": elapsed,
        "unique_candidates": len(dedup_map),
        "files": file_stats,
    }
    print(f"Total scanned: {total_scanned:,} records in {elapsed}s ({len(dedup_map)} unique candidates)", flush=True)
    return final_results, stats


def load_query_from_args(args: argparse.Namespace) -> QueryInput:
    if args.query_json:
        raw = json.loads(Path(args.query_json).read_text(encoding="utf-8"))
        q = extract_query_from_url(raw.get("url", ""), fetch_page=True) if raw.get("url") else QueryInput()
        q.title = raw.get("title", q.title)
        q.studio = raw.get("studio", q.studio).lower()
        q.models = raw.get("models", q.models)
        q.upload_date = raw.get("upload_date", raw.get("date", q.upload_date))
        if raw.get("duration"):
            q.duration_sec = parse_duration_seconds(str(raw.get("duration")))
        q.image_path = raw.get("image", raw.get("thumbnail", q.image_path))
        q.video_path = raw.get("video", q.video_path)
        return q

    if not any([args.url, args.title, args.models]):
        print("=== Interactive Video Finder Input ===")
        args.url = input("Scene URL (optional): ").strip()
        q = extract_query_from_url(args.url, fetch_page=True) if args.url else QueryInput()
        if args.url:
            print(
                f"Auto-extracted -> title={q.title!r}, slug={q.slug_title!r}, subsite={q.subsite!r}, "
                f"models={q.models}, date={q.upload_date!r}, duration_sec={q.duration_sec}, image={bool(q.image_path)}"
            )
        m_in = input(f"Model(s) comma-separated [{', '.join(q.models)}]: ").strip()
        t_in = input(f"Title [{q.title}]: ").strip()
        d_in = input(f"Upload/Publish date [{q.upload_date}]: ").strip()
        dur_in = input(f"Duration (MM:SS or sec) [{q.duration_sec or ''}]: ").strip()
        img_in = input(f"Thumbnail/Poster path or URL [{'set' if q.image_path else ''}]: ").strip()
        vid_in = input("Reference video path for frame analysis (optional): ").strip()
        if m_in:
            q.models = [m.strip() for m in m_in.split(",") if m.strip()]
        if t_in:
            q.title = t_in
        if d_in:
            q.upload_date = d_in
        if dur_in:
            q.duration_sec = parse_duration_seconds(dur_in)
        if img_in:
            q.image_path = img_in
        if vid_in:
            q.video_path = vid_in
        return q

    has_full_cli_meta = all([
        (args.title or "").strip(),
        (args.models or "").strip(),
        (args.date or "").strip(),
        (args.duration or "").strip(),
        (args.image or "").strip(),
    ])
    q = extract_query_from_url(args.url, fetch_page=not has_full_cli_meta) if args.url else QueryInput()
    if args.title:
        q.title = args.title
        if not q.subsite:
            m_sub = re.search(r"\bin\s+(.+)$", q.title, re.I)
            if m_sub:
                q.subsite = m_sub.group(1).strip()
    if args.studio:
        q.studio = args.studio.lower()
    if args.models:
        q.models = [m.strip() for m in args.models.split(",") if m.strip()]
    if args.date:
        q.upload_date = args.date
    if args.duration:
        q.duration_sec = parse_duration_seconds(args.duration)
    if args.image:
        q.image_path = args.image
    if args.video:
        q.video_path = args.video
    return q


def render_html_report(
    query: QueryInput,
    matches: list[dict],
    stats: dict,
    out_html: Path,
    download_info: dict | None = None,
) -> Path:
    """Generate a standalone interactive HTML/CSS/JS results viewer."""
    payload_json = json.dumps(
        {
            "query": query.to_dict(),
            "stats": stats,
            "matches": matches,
            "download": download_info,
        },
        ensure_ascii=False,
    ).replace("</", "<\\/")

    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>Video Finder Results</title>
<style>
  :root {{
    --bg: #0b0e14; --panel: #131823; --panel2: #19202e; --border: #263044;
    --text: #e6ecf5; --muted: #8b9bb4; --accent: #6366f1; --accent2: #818cf8;
  }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background: var(--bg); color: var(--text); line-height: 1.5; }}
  .container {{ max-width: 1180px; margin: 0 auto; padding: 24px 20px 60px; }}
  h1 {{ margin: 0 0 6px; font-size: 22px; }}
  .sub {{ color: var(--muted); font-size: 13px; margin-bottom: 18px; }}
  .card {{ background: var(--panel); border: 1px solid var(--border); border-radius: 12px; padding: 16px; margin-bottom: 16px; }}
  .source {{ display: flex; gap: 16px; flex-wrap: wrap; align-items: flex-start; }}
  .source img {{ width: 230px; height: 145px; object-fit: cover; border-radius: 8px; background: #000; }}
  .pills {{ display: flex; gap: 6px; flex-wrap: wrap; margin-top: 8px; }}
  .pill {{ font-size: 12px; padding: 3px 9px; border-radius: 999px; background: #1f293d; border: 1px solid var(--border); color: var(--text); }}
  .pill.accent {{ background: rgba(99,102,241,.18); border-color: rgba(99,102,241,.45); color: #c7d2fe; }}
  .pill.green {{ background: rgba(16,185,129,.16); border-color: rgba(16,185,129,.45); color: #6ee7b7; }}
  .pill.amber {{ background: rgba(245,158,11,.16); border-color: rgba(245,158,11,.45); color: #fcd34d; }}
  .pill.red {{ background: rgba(239,68,68,.16); border-color: rgba(239,68,68,.45); color: #fca5a5; }}
  .toolbar {{ display: flex; gap: 8px; flex-wrap: wrap; align-items: center; margin-bottom: 14px; }}
  .toolbar input {{
    background: var(--panel2); border: 1px solid var(--border); color: var(--text);
    padding: 7px 12px; border-radius: 8px; font-size: 13px; min-width: 220px; outline: none;
  }}
  .toolbar input:focus {{ border-color: var(--accent); }}
  .fbtn {{
    border: 1px solid var(--border); background: var(--panel2); color: var(--muted);
    padding: 5px 12px; border-radius: 999px; font-size: 12px; cursor: pointer; font-weight: 600;
  }}
  .fbtn.active {{ background: var(--accent); color: #fff; border-color: var(--accent); }}
  .match {{
    background: var(--panel); border: 1px solid var(--border); border-radius: 12px;
    padding: 14px 16px; margin-bottom: 12px; display: flex; gap: 16px; align-items: flex-start;
  }}
  .match:hover {{ border-color: #3a4a6b; }}
  .mthumb {{ width: 180px; height: 112px; object-fit: cover; border-radius: 8px; background: #000; flex-shrink: 0; }}
  .mbody {{ flex: 1; min-width: 0; }}
  .mtop {{ display: flex; gap: 8px; flex-wrap: wrap; align-items: center; margin-bottom: 6px; }}
  .badge {{ font-size: 11px; font-weight: 700; padding: 3px 8px; border-radius: 6px; }}
  .badge-EXACT {{ background: #065f46; color: #6ee7b7; }}
  .badge-HIGH {{ background: #1e3a8a; color: #93c5fd; }}
  .badge-MEDIUM {{ background: #78350f; color: #fcd34d; }}
  .badge-LOW {{ background: #374151; color: #d1d5db; }}
  .mtitle {{ font-size: 15px; font-weight: 600; color: var(--text); text-decoration: none; display: inline-block; margin-bottom: 4px; }}
  .mtitle:hover {{ color: var(--accent2); text-decoration: underline; }}
  .murl {{ font-size: 12px; color: var(--muted); word-break: break-all; margin-bottom: 6px; }}
  .extra {{ margin-top: 6px; font-size: 12px; color: var(--muted); }}
  .extra a {{ color: var(--accent2); text-decoration: none; margin-right: 10px; }}
</style>
</head>
<body>
<div class="container">
  <h1>Video Finder Results</h1>
  <div class="sub" id="summaryLine"></div>
  <div class="card" id="sourceBox"></div>
  <div id="downloadBox"></div>
  <div class="toolbar" id="toolbar"></div>
  <div id="list"></div>
</div>
<script>
const DATA = {payload_json};
let activeSite = "ALL";
let searchText = "";

function esc(s) {{
  return String(s || "").replace(/[&<>"']/g, c => ({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c]));
}}

function init() {{
  const q = DATA.query || {{}};
  const st = DATA.stats || {{}};
  const matches = DATA.matches || [];
  document.getElementById("summaryLine").textContent =
    `Scanned ${{(st.total_scanned || 0).toLocaleString()}} records in ${{st.elapsed_sec || 0}}s · Showing ${{matches.length}} unique matches (out of ${{st.unique_candidates || matches.length}} candidates)`;

  const dur = q.duration_sec ? `${{Math.floor(q.duration_sec/60)}}:${{String(q.duration_sec%60).padStart(2,'0')}} (±60s)` : "N/A";
  document.getElementById("sourceBox").innerHTML = `
    <div class="source">
      ${{q.image_path ? `<img src="${{esc(q.image_path)}}" alt="Source Poster" />` : ""}}
      <div style="flex:1; min-width:240px;">
        <div style="font-size:12px; color:var(--accent2); font-weight:700; text-transform:uppercase;">Source Scene</div>
        <div style="font-size:17px; font-weight:700; margin:4px 0;">${{esc(q.title || q.slug_title)}}</div>
        ${{q.slug_title && q.slug_title !== q.title ? `<div style="font-size:13px; color:var(--muted);">${{esc(q.slug_title)}}</div>` : ""}}
        ${{q.url ? `<div class="murl" style="margin-top:4px;"><a href="${{esc(q.url)}}" target="_blank" style="color:var(--accent2);">${{esc(q.url)}}</a></div>` : ""}}
        <div class="pills">
          ${{(q.models || []).map(m => `<span class="pill accent">Model: ${{esc(m)}}</span>`).join("")}}
          ${{q.upload_date ? `<span class="pill green">Date: ${{esc(q.upload_date)}}</span>` : ""}}
          <span class="pill amber">Duration: ${{esc(dur)}}</span>
          ${{q.subsite ? `<span class="pill">Series: ${{esc(q.subsite)}}</span>` : ""}}
          ${{q.scene_id ? `<span class="pill">ID: ${{esc(q.scene_id)}}</span>` : ""}}
        </div>
      </div>
    </div>`;

  const dl = DATA.download;
  const dlBox = document.getElementById("downloadBox");
  if (dl && dl.status) {{
    const pillCls = dl.status === "DOWNLOADED" ? "green" : (dl.status === "FAILED" ? "red" : "amber");
    dlBox.innerHTML = `
      <div class="card" style="border-color: ${{dl.status === 'DOWNLOADED' ? 'rgba(16,185,129,.5)' : (dl.status === 'FAILED' ? 'rgba(239,68,68,.5)' : 'rgba(245,158,11,.5)')}};">
        <div class="mtop">
          <span class="pill ${{pillCls}}" style="font-weight:700;">AUTO-DOWNLOAD: ${{esc(dl.status)}}</span>
          ${{dl.match_rank ? `<span class="pill accent">Match #${{dl.match_rank}} · ${{esc(dl.confidence || '')}} · ${{dl.score || 0}} pts</span>` : ""}}
          ${{dl.used_warp ? `<span class="pill amber">Cloudflare WARP</span>` : ""}}
        </div>
        ${{dl.url ? `<div class="murl">URL: <a href="${{esc(dl.url)}}" target="_blank" style="color:var(--accent2);">${{esc(dl.url)}}</a></div>` : ""}}
        ${{dl.filename ? `<div style="font-size:13px; color:#6ee7b7; word-break:break-all;">Saved to: <strong>${{esc(dl.filename)}}</strong></div>` : ""}}
        ${{dl.voe_url ? `<div style="font-size:13px; color:#93c5fd; margin-top:4px; word-break:break-all;">VOE.sx Embed: <a href="${{esc(dl.voe_url)}}" target="_blank" style="color:#93c5fd;"><strong>${{esc(dl.voe_url)}}</strong></a> ${{dl.voe_speed_mib_s ? `(${{dl.voe_speed_mib_s}} MiB/s)` : ""}}</div>` : ""}}
        ${{dl.voe_error ? `<div style="font-size:12px; color:#fca5a5; margin-top:4px;">VOE upload error: ${{esc(dl.voe_error)}}</div>` : ""}}
        ${{dl.message ? `<div style="font-size:12px; color:var(--muted); margin-top:4px;">${{esc(dl.message)}}</div>` : ""}}
      </div>`;
  }}

  renderToolbar();
  renderList();
}}

function renderToolbar() {{
  const matches = DATA.matches || [];
  const counts = {{}};
  matches.forEach(m => {{ counts[m.source_file] = (counts[m.source_file] || 0) + 1; }});
  let html = `<input type="text" id="filterInput" placeholder="Filter titles / URLs..." value="${{esc(searchText)}}" oninput="onSearch(this.value)" />`;
  html += `<button class="fbtn ${{activeSite==='ALL'?'active':''}}" onclick="setSite('ALL')">All (${{matches.length}})</button>`;
  Object.entries(counts).sort((a,b) => b[1]-a[1]).forEach(([site, cnt]) => {{
    html += `<button class="fbtn ${{activeSite===site?'active':''}}" onclick="setSite('${{esc(site)}}')">${{esc(site)}} (${{cnt}})</button>`;
  }});
  document.getElementById("toolbar").innerHTML = html;
}}

function setSite(s) {{ activeSite = s; renderToolbar(); renderList(); }}
function onSearch(v) {{ searchText = v.toLowerCase(); renderList(); }}

function renderList() {{
  let items = DATA.matches || [];
  if (activeSite !== "ALL") items = items.filter(m => m.source_file === activeSite);
  if (searchText) {{
    items = items.filter(m => ((m.record?.title || "") + " " + (m.record?.url || "")).toLowerCase().includes(searchText));
  }}
  const box = document.getElementById("list");
  if (!items.length) {{
    box.innerHTML = `<div class="card" style="color:var(--muted);">No matches for the current filter.</div>`;
    return;
  }}
  box.innerHTML = items.map((m, i) => {{
    const r = m.record || {{}};
    const bd = m.breakdown || {{}};
    const pills = [
      `<span class="pill accent">${{esc(m.source_file)}}</span>`,
      bd.models ? `<span class="pill green">Models +${{bd.models}}</span>` : "",
      bd.date > 0 ? `<span class="pill green">Date +${{bd.date}}</span>` : (bd.date < 0 ? `<span class="pill red">Date ${{bd.date}}</span>` : ""),
      bd.duration > 0 ? `<span class="pill green">Dur +${{bd.duration}}</span>` : (bd.duration < 0 ? `<span class="pill red">Dur ${{bd.duration}}</span>` : ""),
      bd.scene_id ? `<span class="pill green">Scene ID +${{bd.scene_id}}</span>` : "",
      bd.subsite ? `<span class="pill">Series +${{bd.subsite}}</span>` : "",
      bd.title ? `<span class="pill">Title +${{bd.title}}</span>` : "",
      m.image_similarity_pct !== undefined ? `<span class="pill amber">Poster ${{m.image_similarity_pct}}% (+${{bd.image || 0}})</span>` : ""
    ].filter(Boolean).join("");
    const mirrors = (m.mirrors && m.mirrors.length)
      ? `<div class="extra">Mirrors (${{m.mirrors.length}}): ${{m.mirrors.map((u, idx) => `<a href="${{esc(u)}}" target="_blank">[${{idx+1}}]</a>`).join("")}}</div>`
      : "";
    const dlMatch = DATA.download && DATA.download.status === "DOWNLOADED" && DATA.download.match_url === r.url;
    return `
      <div class="match" style="${{dlMatch ? 'border-color: rgba(16,185,129,.65);' : ''}}">
        ${{m.thumbnail ? `<img class="mthumb" src="${{esc(m.thumbnail)}}" alt="thumb" loading="lazy" />` : ""}}
        <div class="mbody">
          <div class="mtop">
            <span class="badge badge-${{esc(m.confidence)}}">#${{i+1}} · ${{esc(m.confidence)}} · ${{m.score}} pts</span>
            ${{dlMatch ? `<span class="pill green" style="font-weight:700;">DOWNLOADED</span>` : ""}}
            ${{r.upload_date ? `<span class="pill">Date: ${{esc(r.upload_date)}}</span>` : ""}}
            ${{r.duration ? `<span class="pill">Dur: ${{esc(r.duration)}}</span>` : ""}}
            ${{r.host ? `<span class="pill">Host: ${{esc(r.host)}}</span>` : ""}}
          </div>
          <a class="mtitle" href="${{esc(r.url)}}" target="_blank">${{esc(r.title || r.url)}}</a>
          <div class="murl">${{esc(r.url)}}</div>
          <div class="pills">${{pills}}</div>
          ${{r.content_url ? `<div class="extra">MP4: <a href="${{esc(r.content_url)}}" target="_blank">${{esc(r.content_url)}}</a></div>` : ""}}
          ${{r.embed_url ? `<div class="extra">Embed: <a href="${{esc(r.embed_url)}}" target="_blank">${{esc(r.embed_url)}}</a></div>` : ""}}
          ${{mirrors}}
        </div>
      </div>`;
  }}).join("");
}}
init();
</script>
</body>
</html>
"""
    out_html.write_text(html, encoding="utf-8")
    return out_html


def open_in_browser(file_path: Path) -> None:
    try:
        if sys.platform == "win32":
            os.startfile(str(file_path))
        else:
            webbrowser.open(file_path.as_uri())
    except Exception:
        webbrowser.open(file_path.as_uri())


SKIP_DOWNLOAD_HOSTS = {
    "pornx.to",
    "analdin.com",
    "tube.perverzija.com",
    "tubeorigin.com",
    "playmogo.com",
}
GITHUB_IP_BLOCKED_HOSTS = {
    "pornhoarder.gd",
    "pornhoarder.tv",
    "pornhoarder.st",
    "pornhoarder.net",
    "allpornstream.com",
}



DEFAULT_SPEED_FILE = "server_download_speed_ranking.txt"


def _normalize_server_host(url: str) -> str:
    host = (urlparse(url or "").hostname or "").lower()
    host = re.sub(r"^www\d*\.", "", host)
    return host or "unknown"


def _record_server_download_speed(
    cand_url: str,
    file_path: str | Path | None,
    elapsed_sec: float,
    speed_file: Path | None = None,
) -> float | None:
    """Measure end-to-end download speed (MiB/s) for a server and update server_download_speed_ranking.txt sorted high -> low."""
    if not file_path or elapsed_sec <= 0:
        return None
    fp = Path(file_path)
    if not fp.is_file():
        return None
    size_bytes = fp.stat().st_size
    if size_bytes < 512 * 1024:
        return None
    speed_mib_s = round((size_bytes / (1024 * 1024)) / max(0.1, elapsed_sec), 2)
    server = _normalize_server_host(cand_url)
    out_path = speed_file or Path(__file__).with_name(DEFAULT_SPEED_FILE)

    stats: dict[str, dict] = {}
    if out_path.is_file():
        for line in out_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            # Format: rank | server | avg MiB/s | best: X MiB/s | last: Y MiB/s | downloads: N
            m = re.match(
                r"^\d+\s*\|\s*([^|\s]+)\s*\|\s*([\d.]+)\s*MiB/s\s*\|\s*best:\s*([\d.]+)\s*MiB/s\s*\|\s*last:\s*([\d.]+)\s*MiB/s\s*\|\s*downloads:\s*(\d+)",
                s,
                re.I,
            )
            if m:
                srv = m.group(1).strip().lower()
                stats[srv] = {
                    "avg": float(m.group(2)),
                    "best": float(m.group(3)),
                    "last": float(m.group(4)),
                    "count": int(m.group(5)),
                }

    prev = stats.get(server)
    if prev:
        cnt = prev["count"] + 1
        avg = round(((prev["avg"] * prev["count"]) + speed_mib_s) / cnt, 2)
        best = round(max(prev["best"], speed_mib_s), 2)
        stats[server] = {"avg": avg, "best": best, "last": speed_mib_s, "count": cnt}
    else:
        stats[server] = {"avg": speed_mib_s, "best": speed_mib_s, "last": speed_mib_s, "count": 1}

    ranked = sorted(stats.items(), key=lambda kv: (kv[1]["avg"], kv[1]["best"]), reverse=True)
    lines = [
        "# Download Speed by Server (sorted high to low by average MiB/s)",
        "# Format: rank | server | avg_speed | best_speed | last_speed | downloads",
    ]
    for rank_i, (srv, st) in enumerate(ranked, start=1):
        lines.append(
            f"{rank_i} | {srv} | {st['avg']:.2f} MiB/s | best: {st['best']:.2f} MiB/s | last: {st['last']:.2f} MiB/s | downloads: {st['count']}"
        )
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    # Also write/update daily_stream_download_speed_log.txt with ranked summary + everyday per-stream log
    stream_path = out_path.with_name("daily_stream_download_speed_log.txt")
    prev_daily: list[str] = []
    if stream_path.is_file():
        in_log = False
        for ln in stream_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            if ln.startswith("# === Everyday Stream Log ==="):
                in_log = True
                continue
            if in_log and ln.strip():
                prev_daily.append(ln)
    from datetime import timezone as _tz
    now_utc = datetime.now(_tz.utc).strftime("%Y-%m-%d %H:%M UTC")
    size_mib = size_bytes / (1024 * 1024)
    entry_line = f"{now_utc} | {server} | {speed_mib_s:.2f} MiB/s | {size_mib:.1f} MiB in {elapsed_sec:.1f}s | {fp.name} | {cand_url}"
    prev_daily.append(entry_line)
    # Keep last 1000 stream entries so the file stays compact
    prev_daily = prev_daily[-1000:]
    stream_lines = lines + ["", "# === Everyday Stream Log ==="] + prev_daily
    stream_path.write_text("\n".join(stream_lines) + "\n", encoding="utf-8")

    print(f"[+] Download speed [{server}]: {speed_mib_s:.2f} MiB/s -> updated {out_path.name} & {stream_path.name}", flush=True)
    return speed_mib_s



# Real GitHub Actions benchmark speeds with aiohttp + uvloop + os.pwrite() engine (MiB/s)
_DEFAULT_SERVER_SPEED_HINTS = {
    "freepornvideos.xxx": 257.0,
    "4kporno.xxx": 257.0,
    "eporner.com": 173.0,
    "pornhd3x.tv": 153.0,
    "xozilla.com": 89.0,
    "fpo.xxx": 83.0,
    "youjizz.com": 45.0,
    "xmegadrive.com": 43.0,
    "fullvideosporn.com": 21.4,
    "xxvideoss.org": 19.7,
    "porntrex.com": 18.9,
    "watchporn.to": 2.2,
}


def _load_server_speed_map(speed_file: Path | None = None) -> dict[str, float]:
    speeds = dict(_DEFAULT_SERVER_SPEED_HINTS)
    p = speed_file or Path(__file__).with_name(DEFAULT_SPEED_FILE)
    if p.is_file():
        for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            m = re.match(r"^\d+\s*\|\s*([^|\s]+)\s*\|\s*([\d.]+)\s*MiB/s", s, re.I)
            if m:
                speeds[m.group(1).strip().lower()] = float(m.group(2))
    return speeds


def _match_core3_and_sec(match: dict) -> tuple[float, float]:
    bd = match.get("breakdown") or {}
    core3 = float(bd.get("models") or 0.0) + float(bd.get("date") or 0.0) + float(bd.get("duration") or 0.0)
    sec2 = float(bd.get("title") or 0.0) + float(bd.get("image") or 0.0)
    return core3, sec2


def _passes_strict_match_gate(
    match: dict, query: QueryInput | None = None, min_score: float = 85.0
) -> tuple[bool, str]:
    """Strict accuracy gate: only download highest-accuracy matches.
    Core-3 priority: (1) Models, (2) Upload Date, (3) Duration — then confirmed by (4) Best Title & (5) Image.
    Blocks false-positive MEDIUM/partial hits (e.g. wrong scene sharing only 1 performer or similar duration).
    """
    score = float(match.get("score") or 0.0)
    if score < min_score:
        return False, f"score {score:.2f} below strict threshold {min_score:.1f}"

    bd = match.get("breakdown") or {}
    models_pts = float(bd.get("models") or 0.0)
    date_pts = float(bd.get("date") or 0.0)
    dur_pts = float(bd.get("duration") or 0.0)
    scene_id_pts = float(bd.get("scene_id") or 0.0)
    subsite_pts = float(bd.get("subsite") or 0.0)
    title_pts = float(bd.get("title") or 0.0)
    image_pts = float(bd.get("image") or 0.0)

    # Exact studio scene_id match is authoritative unless known date/duration explicitly conflicts
    if scene_id_pts >= 35.0 and date_pts >= 0.0 and dur_pts >= 0.0:
        return True, "exact scene_id match"

    # Never download when upload date (>30d off) or duration (>60s off) explicitly conflicts
    if date_pts < 0.0:
        return False, f"upload date conflict (date={date_pts})"
    if dur_pts < 0.0:
        return False, f"duration conflict (duration={dur_pts})"

    has_models_query = bool(query and query.models)
    if has_models_query:
        # Must match primary performer or all performers (>=25 pts; blocks male-only accidental hits)
        if models_pts < 25.0:
            return False, f"primary model missing (models={models_pts})"

        core_date_ok = date_pts >= 8.0      # within +/-7 days (30=exact, 26=+/-1d, 18=+/-3d)
        core_dur_ok = dur_pts >= 30.0       # within +/-60s
        title_strong = title_pts >= 18.0
        image_strong = image_pts >= 18.0
        subsite_title_ok = (subsite_pts >= 12.0 and title_pts >= 14.0)

        # Tier 1: All 3 core signals match (Models + Upload Date + Duration)
        if core_date_ok and core_dur_ok:
            if title_pts >= 12.0 or image_pts >= 15.0 or subsite_pts >= 12.0:
                return True, "all 3 core signals (models+date+duration) matched"
            return False, f"core-3 matched but weak title/image (title={title_pts}, image={image_pts})"

        # Tier 2: 2 of 3 core signals match (e.g. Models+Date on site missing duration, or Models+Duration missing date)
        # -> Require confirmation by best title OR strong image OR subsite+title
        if core_date_ok or core_dur_ok:
            if title_strong or image_strong or subsite_title_ok:
                return True, "2/3 core signals + title/image confirmation"
            return False, (
                f"2/3 core signals without strong title/image confirmation "
                f"(date={date_pts}, dur={dur_pts}, title={title_pts}, image={image_pts})"
            )

        # Tier 3: Only Models matched (neither date nor duration matched) -> require BOTH strong title AND strong image
        if title_pts >= 22.0 and image_pts >= 18.0:
            return True, "models + strong title + strong image"
        return False, (
            f"missing both date ({date_pts}) & duration ({dur_pts}) without both strong title ({title_pts}) & image ({image_pts})"
        )

    # Title-only query (no models supplied): require strong title + at least one corroborating signal
    if title_pts >= 35.0 and (date_pts >= 8.0 or dur_pts >= 30.0 or image_pts >= 18.0 or score >= 95.0):
        return True, "strong title-only match"
    return False, f"insufficient title/metadata confidence (score={score:.2f}, title={title_pts})"


def _reorder_eligible_by_speed(
    eligible: list[dict], skip_hosts: set[str] | None = None, min_score: float = 85.0
) -> list[dict]:
    """Keep ONLY the highest-match band (within 15 pts of top allowed verified match),
    then prefer the fastest download server among those equivalent highest-accuracy mirrors."""
    if not eligible:
        return []
    blocked = {h.lower().removeprefix("www.") for h in (skip_hosts or set()) if h}

    def _first_allowed_url(m: dict) -> str:
        rec = m.get("record") or {}
        for u in [rec.get("url"), rec.get("embed_url"), rec.get("content_url"), *(m.get("mirrors") or [])]:
            if isinstance(u, str) and u.startswith("http") and not _is_skipped_host(u, blocked):
                return u
        return ""

    # Exclude matches whose URLs are all on skipped hosts BEFORE computing top_score
    allowed = [m for m in eligible if _first_allowed_url(m)] if blocked else list(eligible)
    if len(allowed) <= 1:
        return allowed

    speeds = _load_server_speed_map()
    top_score = float(allowed[0].get("score") or 0.0)
    # Only download mirrors in the highest-match band (within 15 pts of top verified score, >= min_score)
    highest_floor = max(min_score, top_score - 15.0)

    def _speed_of(m: dict) -> float:
        u = _first_allowed_url(m) or str((m.get("record") or {}).get("url") or "")
        srv = _normalize_server_host(u)
        return speeds.get(srv, 5.0)

    highest_band = [m for m in allowed if float(m.get("score") or 0.0) >= highest_floor]
    highest_band.sort(
        key=lambda m: (_speed_of(m), _match_core3_and_sec(m)[0], _match_core3_and_sec(m)[1], float(m.get("score") or 0.0)),
        reverse=True,
    )
    return highest_band


def _is_skipped_host(url: str, skip_hosts: set[str]) -> bool:
    host = (urlparse(url).netloc or "").lower()
    if host.startswith("www."):
        host = host[4:]
    return any(host == h or host.endswith("." + h) for h in skip_hosts)


def _load_adult_module():
    script_dir = str(Path(__file__).resolve().parent)
    if script_dir not in sys.path:
        sys.path.insert(0, script_dir)
    import adult  # type: ignore
    return adult


def auto_download_best_match(
    matches: list[dict],
    output_dir: Path,
    fmt: str = "bestvideo+bestaudio/best",
    min_score: float = 85.0,
    max_tries: int = 5,
    test: bool = False,
    proxy: str | None = None,
    use_warp: bool = False,
    warp_fallback: bool = True,
    keep_warp: bool = False,
    connections: int = 32,
    skip_hosts: set[str] | None = None,
    query: QueryInput | None = None,
    upload_voe: bool = True,
) -> dict:
    """Download ONLY the highest-accuracy verified match via adult.py (models+date+duration first, then title+image)."""
    blocked = {h.lower().removeprefix("www.") for h in (skip_hosts if skip_hosts is not None else SKIP_DOWNLOAD_HOSTS) if h}
    eligible: list[dict] = []
    first_reject = ""
    for m in matches:
        ok, reason = _passes_strict_match_gate(m, query=query, min_score=min_score)
        if ok:
            eligible.append(m)
        elif not first_reject:
            first_reject = reason
    if not eligible:
        msg = f"No match passed strict highest-match gate (min={min_score:.1f}; top rejected: {first_reject or 'no matches'})."
        print(f"[~] {msg}", flush=True)
        return {
            "status": "SKIPPED",
            "message": msg,
            "attempts": [],
        }

    eligible = _reorder_eligible_by_speed(eligible, skip_hosts=blocked, min_score=min_score)
    if not eligible:
        msg = f"Verified high match(es) only exist on excluded hosts ({', '.join(sorted(blocked))})."
        print(f"[~] {msg}", flush=True)
        return {
            "status": "SKIPPED",
            "message": msg,
            "attempts": [],
        }

    try:
        adult = _load_adult_module()
    except Exception as exc:
        return {
            "status": "FAILED",
            "message": f"Could not import adult.py: {exc}",
            "attempts": [],
        }

    attempts: list[dict] = []
    tried_matches = 0
    for rank, match in enumerate(eligible, start=1):
        if tried_matches >= max_tries:
            break
        rec = match.get("record") or {}
        candidate_urls: list[str] = []
        for u in [rec.get("url"), rec.get("embed_url"), rec.get("content_url"), *(match.get("mirrors") or [])]:
            if isinstance(u, str) and u.startswith("http") and u not in candidate_urls:
                if _is_skipped_host(u, blocked):
                    print(f"[~] Skipping excluded host for Match #{rank}: {u}", flush=True)
                    continue
                candidate_urls.append(u)

        if not candidate_urls:
            continue
        tried_matches += 1

        for cand_url in candidate_urls:
            print(
                f"\n[+] Auto-downloading Match #{rank} ({match.get('confidence')} | {match.get('score')} pts) via adult.py:\n"
                f"    {cand_url}",
                flush=True,
            )
            _dl_t0 = time.time()
            res = adult.download_video_result(
                url=cand_url,
                output_dir=output_dir,
                fmt=fmt,
                test=test,
                proxy=proxy,
                use_warp=use_warp,
                warp_fallback=warp_fallback,
                keep_warp=keep_warp,
                connections=connections,
            )
            _dl_elapsed = time.time() - _dl_t0
            attempts.append({"rank": rank, "url": cand_url, "ok": res["ok"], "error": res.get("error")})
            if res["ok"]:
                final_file = res.get("filename")
                if not test and final_file:
                    try:
                        _record_server_download_speed(cand_url, final_file, _dl_elapsed)
                    except Exception as _spd_exc:
                        print(f"[!] Could not record server download speed: {_spd_exc}", flush=True)
                # Rename downloaded file to '[Studio] <Original Title> - <Models> (<upload_date>).mp4'
                orig_title = (query.title if query and query.title else "") or str(rec.get("title") or "")
                orig_date = (query.upload_date if query and query.upload_date else "") or str(rec.get("upload_date") or "")
                orig_studio = (query.studio if query and query.studio else "") or ""
                orig_models = (query.models if query and query.models else None) or rec.get("models") or []
                if final_file and orig_title:
                    try:
                        final_file = str(
                            adult.rename_downloaded_file(
                                final_file,
                                orig_title,
                                orig_date,
                                studio=orig_studio,
                                models=orig_models,
                            )
                        )
                    except Exception as ren_exc:
                        print(f"[!] Could not rename file: {ren_exc}", flush=True)

                voe_info = {}
                if upload_voe and not test and final_file:
                    voe_no = adult.get_next_voe_number()
                    num_path = Path(final_file).with_name(f"{voe_no}{Path(final_file).suffix or '.mp4'}")
                    if Path(final_file).is_file() and num_path != Path(final_file):
                        try:
                            os.replace(final_file, num_path)
                            final_file = str(num_path)
                            print(f"[voe-db] Renamed for VOE title #{voe_no}: {num_path.name}", flush=True)
                        except OSError:
                            pass
                    voe_res = adult.upload_to_voe(final_file)
                    if voe_res.get("ok"):
                        v_link = voe_res.get("embed_url") or voe_res.get("watch_url") or ""
                        fp_obj = Path(final_file)
                        fsize_str = f"{fp_obj.stat().st_size / 1048576:.2f} MiB" if fp_obj.is_file() else ""
                        res_str = adult.probe_video_resolution(fp_obj)
                        dur_s = (query.duration_sec if query else 0) or parse_duration_seconds(str(rec.get("duration") or "")) or 0
                        if dur_s:
                            mm, ss = divmod(int(dur_s), 60)
                            hh, mm = divmod(mm, 60)
                            rt_str = f"{hh}:{mm:02d}:{ss:02d}" if hh else f"{mm}:{ss:02d}"
                        else:
                            rt_str = str(rec.get("duration") or "")
                        adult.append_voe_database_entry(
                            voe_link=v_link,
                            studio_url=(query.url if query else ""),
                            download_url=cand_url,
                            studio_title=orig_title,
                            studio_upload_date=orig_date,
                            studio_thumbnail=(query.image_path if query else "") or str(rec.get("thumbnail") or ""),
                            models=orig_models,
                            studio_subsite=(query.subsite if query and query.subsite else "") or orig_studio,
                            runtime=rt_str,
                            file_size=fsize_str,
                            max_resolution=res_str,
                            match_rates={
                                "models": f"{float((match.get('breakdown') or {}).get('models') or 0.0):.1f}/35.0",
                                "upload_date": f"{float((match.get('breakdown') or {}).get('date') or 0.0):.1f}/30.0",
                                "duration": f"{float((match.get('breakdown') or {}).get('duration') or 0.0):.1f}/30.0",
                                "title": f"{float((match.get('breakdown') or {}).get('title') or 0.0):.1f}/30.0",
                                "thumbnail": f"{float((match.get('breakdown') or {}).get('image') or 0.0):.1f}/25.0",
                                "total_score": round(float(match.get("score") or 0.0), 2),
                                "confidence": str(match.get("confidence") or ""),
                            },
                            voe_no=voe_no,
                        )
                        voe_info = {
                            "voe_no": voe_no,
                            "voe_url": voe_res.get("embed_url"),
                            "voe_watch_url": voe_res.get("watch_url"),
                            "voe_code": voe_res.get("file_code"),
                            "voe_speed_mib_s": voe_res.get("speed_mib_s"),
                        }
                    else:
                        print(f"[!] VOE upload failed: {voe_res.get('error')}", flush=True)
                        voe_info = {"voe_error": voe_res.get("error")}

                return {
                    "status": "DOWNLOADED",
                    "match_rank": rank,
                    "score": match.get("score"),
                    "confidence": match.get("confidence"),
                    "match_url": rec.get("url"),
                    "url": cand_url,
                    "filename": final_file,
                    "used_warp": res.get("used_warp", False),
                    "attempts": attempts,
                    **voe_info,
                }
            if res.get("code") == 130:
                return {
                    "status": "CANCELLED",
                    "message": "Download cancelled by user.",
                    "attempts": attempts,
                }

    return {
        "status": "FAILED",
        "message": f"All {len(attempts)} candidate URL(s) across top {tried_matches} eligible match(es) failed.",
        "attempts": attempts,
    }


def read_studio_url_file(path: Path) -> list[str]:
    """Read one studio scene URL per line from input_studio_urls_queue.txt (ignoring blanks/# comments)."""
    urls: list[str] = []
    seen: set[str] = set()
    if not path.is_file():
        return urls
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        u = line.strip()
        if not u or u.startswith("#") or u in seen:
            continue
        seen.add(u)
        urls.append(u)
    return urls



def read_low_match_url_set(path: Path) -> set[str]:
    """Return normalized lowercase URLs already recorded in unmatched_and_low_score_urls.txt."""
    if not path.is_file():
        return set()
    urls: set[str] = set()
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        u = s.split("|", 1)[0].strip().split()[0].strip()
        if u.startswith(("http://", "https://")):
            urls.add(u.rstrip("/").lower())
    return urls


def append_low_match_url(
    path: Path,
    url: str,
    best_score: float = 0.0,
    confidence: str = "NO_MATCH",
    reason: str = "",
) -> None:
    """Append a non-matched or low-match URL to unmatched_and_low_score_urls.txt (deduplicated)."""
    u = (url or "").strip()
    if not u:
        return
    existing = read_low_match_url_set(path)
    if u.rstrip("/").lower() in existing:
        return
    if not path.is_file():
        path.write_text(
            "# URLs with NO match or LOW match score (automatically skipped on future runs)\n"
            "# Format: url | score=<best_score> | <NO_MATCH/LOW_MATCH> | <reason>\n",
            encoding="utf-8",
        )
    tag = "NO_MATCH" if best_score <= 0 else "LOW_MATCH"
    clean_reason = " ".join((reason or "").split())[:200]
    with path.open("a", encoding="utf-8") as fh:
        fh.write(f"{u} | score={best_score:.2f} | {tag} ({confidence}) | {clean_reason}\n")
    print(f"[~] Recorded {tag} URL in {path.name}: {u} (best_score={best_score:.2f})", flush=True)


def read_done_url_set(path: Path) -> set[str]:
    """Load already downloaded & VOE-uploaded studio URLs (normalized) to auto-skip."""
    done: set[str] = set()
    if not path.is_file():
        return done
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        u = line.strip()
        if not u or u.startswith("#"):
            continue
        done.add(u.rstrip("/").lower())
    return done


def append_done_urls(path: Path, urls: list[str], push_to_github: bool = True) -> list[str]:
    """Append one or more completed URLs (studio URL + downloaded match URL) to completed_voe_uploaded_urls.txt immediately."""
    existing = read_done_url_set(path)
    added: list[str] = []
    for raw in urls:
        clean = (raw or "").strip()
        if not clean or not clean.startswith("http"):
            continue
        norm_u = clean.rstrip("/").lower()
        if norm_u in existing:
            continue
        existing.add(norm_u)
        added.append(clean)

    if not added:
        return []

    if not path.exists():
        path.write_text("# Already downloaded & uploaded to VOE.sx (auto-skipped on next run)\n", encoding="utf-8")
    with path.open("a", encoding="utf-8") as fh:
        for u in added:
            fh.write(u + "\n")
    print(f"[+] Recorded {len(added)} completed URL(s) in {path.name}: {', '.join(added)}", flush=True)

    # Immediately sync completed_voe_uploaded_urls.txt to GitHub per finished download+upload
    if push_to_github and os.getenv("GITHUB_ACTIONS", "").lower() == "true":
        _sync_done_file_to_github(path)
    return added


def _sync_done_file_to_github(path: Path) -> None:
    """Push updated completed_voe_uploaded_urls.txt to GitHub via Contents API right after each video finishes."""
    gh_tok = os.getenv("GITHUB_TOKEN") or os.getenv("GH_TOKEN") or ""
    gh_repo = os.getenv("GITHUB_REPOSITORY") or ""
    if not gh_tok or not gh_repo or not path.is_file():
        return
    try:
        import base64
        import requests

        rel_path = path.name
        api_url = f"https://api.github.com/repos/{gh_repo}/contents/{rel_path}"
        hdrs = {
            "Authorization": f"Bearer {gh_tok}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        cur_sha = None
        gr = requests.get(api_url, headers=hdrs, timeout=15)
        if gr.status_code == 200:
            cur_sha = gr.json().get("sha")
        payload = {
            "message": f"Update {rel_path} [skip ci]",
            "content": base64.b64encode(path.read_bytes()).decode("ascii"),
            "branch": os.getenv("GITHUB_REF_NAME", "main"),
        }
        if cur_sha:
            payload["sha"] = cur_sha
        pr = requests.put(api_url, headers=hdrs, json=payload, timeout=20)
        if pr.status_code in (200, 201):
            print(f"[+] Synced {rel_path} to GitHub ({gh_repo}) immediately.", flush=True)
        else:
            print(f"[!] Could not sync {rel_path} to GitHub (HTTP {pr.status_code}).", flush=True)
    except Exception as exc:
        print(f"[!] GitHub sync for {path.name} skipped: {exc}", flush=True)


def _classify_download_error(attempts: list[dict], fallback_msg: str = "") -> tuple[str, str]:
    """Classify failed attempts into VIDEO_STREAM_EXTRACTION_FAILED or DOWNLOAD_FAILED."""
    errors = [str(a.get("error") or "") for a in (attempts or []) if a.get("error")]
    joined = " | ".join(errors) if errors else fallback_msg
    low = joined.lower()
    extract_hints = (
        "unsupported url",
        "could not extract",
        "no playable",
        "no video formats",
        "could not find",
        "could not locate",
        "player.php",
        "embed iframe not found",
        "extractorerror",
    )
    if any(h in low for h in extract_hints):
        return "VIDEO_STREAM_EXTRACTION_FAILED", joined[:220]
    return "DOWNLOAD_FAILED", joined[:220]


def append_error_url(
    path: Path,
    error_type: str,
    studio_url: str,
    match_url: str = "",
    detail: str = "",
) -> None:
    """Record a failed URL into failed_download_and_upload_errors.txt in '<main_url> + <matched_url> = <reason>' format."""
    if not path.exists():
        path.write_text("# Format: main inputed url + matched downloaded url = reason of failure or error\n", encoding="utf-8")
    main_u = (studio_url or "none").strip()
    matched_u = (match_url or "none").strip()
    clean_detail = re.sub(r"\s+", " ", str(detail or "")).strip()[:220]
    reason = f"{error_type}: {clean_detail}" if clean_detail else error_type
    line = f"{main_u} + {matched_u} = {reason}"
    with path.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")
    print(f"[!] Logged error in {path.name}: {line}", flush=True)
    if os.getenv("GITHUB_ACTIONS", "").lower() == "true":
        _sync_done_file_to_github(path)


def main() -> int:
    parser = argparse.ArgumentParser(description="4-stage universal video finder across sitemap .json files + adult.py auto-downloader.")
    parser.add_argument("--query-json", default="", help="Path to JSON file with query metadata")
    parser.add_argument("--url", default="", help="Source scene URL")
    parser.add_argument(
        "--url-file",
        type=Path,
        default=None,
        help=f"Text file with one studio scene URL per line (default auto-detected: {DEFAULT_STUDIO_URL_FILE})",
    )
    parser.add_argument("--models", default="", help="Comma-separated model names")
    parser.add_argument("--title", default="", help="Scene title")
    parser.add_argument("--studio", default="", help="Studio name")
    parser.add_argument("--date", default="", help="Upload/publish date")
    parser.add_argument("--duration", default="", help="Video length (MM:SS, HH:MM:SS, or seconds)")
    parser.add_argument("--image", default="", help="Thumbnail/poster local path or URL")
    parser.add_argument("--video", default="", help="Reference video path/URL for Stage 4 frame analysis")
    parser.add_argument("--no-thumbs", action="store_true", help="Skip Stage 3 thumbnail fetching & visual comparison")
    parser.add_argument("--no-open", action="store_true", help="Do not automatically open HTML results in browser")
    parser.add_argument("--html-out", type=Path, default=Path(__file__).with_name("video_finder_results.html"))
    parser.add_argument("--dir", type=Path, default=Path(__file__).parent)
    parser.add_argument("--top", type=int, default=20)
    parser.add_argument("--min-score", type=float, default=35.0)
    parser.add_argument("--match-sites", default="", help="Comma-separated target sites to match against (e.g. pornhd3x.tv,watchporn.to,fpo.xxx; empty/all = all sites)")
    parser.add_argument("--save-results", type=Path, default=None)
    # adult.py auto-download integration options
    parser.add_argument("--no-download", action="store_true", help="Only search & show HTML results; skip auto-downloading via adult.py")
    parser.add_argument("--download-dir", type=Path, default=Path(__file__).with_name("downloads"), help="Output folder for auto-downloaded video")
    parser.add_argument("-f", "--format", default="bestvideo+bestaudio/best", help="yt-dlp format selector for adult.py")
    parser.add_argument("--min-download-score", type=float, default=85.0, help="Minimum match score required to auto-download highest-accuracy matches (default: 85.0)")
    parser.add_argument("--max-download-tries", type=int, default=5, help="Max top matches to try downloading if #1 fails (default: 5)")
    parser.add_argument("--download-test", action="store_true", help="Pass --test (10 KB check) to adult.py")
    parser.add_argument("--proxy", default=None, help="Optional proxy URL forwarded to adult.py")
    parser.add_argument("--warp", action="store_true", help="Force Cloudflare WARP in adult.py")
    parser.add_argument("--no-warp", action="store_true", help="Disable automatic Cloudflare WARP fallback in adult.py")
    parser.add_argument("--keep-warp", action="store_true", help="Keep Cloudflare WARP connected after downloading")
    parser.add_argument("-c", "--connections", type=int, default=32, help="Max parallel download connections in adult.py aiohttp+uvloop engine (default: 32)")
    parser.add_argument("--skip-host", action="append", default=[], help="Additional host(s) to skip during auto-download (pornx.to is skipped by default)")
    parser.add_argument("--no-voe", action="store_true", help="Skip automatic VOE.sx upload after downloading")
    parser.add_argument("--done-file", type=Path, default=Path(__file__).with_name(DEFAULT_DONE_URL_FILE), help=f"File tracking already downloaded+VOE uploaded URLs (default: {DEFAULT_DONE_URL_FILE})")
    parser.add_argument("--error-file", type=Path, default=Path(__file__).with_name(DEFAULT_ERROR_URL_FILE), help=f"File tracking URLs that faced extraction/download/upload errors (default: {DEFAULT_ERROR_URL_FILE})")
    parser.add_argument("--low-match-file", type=Path, default=Path(__file__).with_name(DEFAULT_LOW_MATCH_FILE), help=f"File tracking unmatched or low-match URLs to auto-skip (default: {DEFAULT_LOW_MATCH_FILE})")
    parser.add_argument("--cleanup-every", type=int, default=10, help="After N completed downloads+VOE uploads, delete local videos & clean completed GitHub runs/artifacts/logs (default: 10; 0 to disable)")
    args = parser.parse_args()

    skip_hosts = set(SKIP_DOWNLOAD_HOSTS) | {h.strip().lower() for h in args.skip_host if h.strip()}
    is_ci = os.getenv("GITHUB_ACTIONS", "").lower() == "true"
    if is_ci and not args.proxy:
        skip_hosts |= GITHUB_IP_BLOCKED_HOSTS
    no_open = args.no_open or is_ci

    # Batch studio URL file mode (--url-file or default mainstudioinputfile/input_studio_urls_queue.txt when no single query given)
    url_file = args.url_file
    if url_file is None and not any([args.query_json, args.url, args.title, args.models]):
        default_file = Path(__file__).resolve().parent / DEFAULT_STUDIO_URL_FILE
        if default_file.is_file() and read_studio_url_file(default_file):
            url_file = default_file

    if url_file is not None:
        studio_urls = read_studio_url_file(url_file)
        if not studio_urls:
            print(f"[!] No studio URLs found in {url_file}")
            return 1
        done_file = args.done_file
        already_done = read_done_url_set(done_file)
        already_low = read_low_match_url_set(args.low_match_file)
        skip_set = already_done | already_low
        pending_urls = [u for u in studio_urls if u.rstrip("/").lower() not in skip_set]
        skipped_done = len(studio_urls) - len(pending_urls)
        print(
            f"[+] Loaded {len(studio_urls)} studio URL(s) from {url_file} "
            f"(auto-skipping {skipped_done} already in {done_file.name}, {len(pending_urls)} remaining; "
            f"cleanup every {args.cleanup_every} completed VOE uploads)...\n",
            flush=True,
        )
        if not pending_urls:
            print("[+] All URLs in input_studio_urls_queue.txt are already downloaded & uploaded!")
            return 0

        completed_batch_files: list[Path] = []
        voe_log_path = Path(__file__).with_name("voe_uploads.json")
        voe_log: list[dict] = []
        if voe_log_path.is_file():
            try:
                existing = json.loads(voe_log_path.read_text(encoding="utf-8"))
                if isinstance(existing, list):
                    voe_log = existing
            except Exception:
                pass

        def _flush_cleanup(batch_files: list[Path]) -> None:
            deleted_local = 0
            for fp in batch_files:
                try:
                    if fp.is_file():
                        fp.unlink()
                        deleted_local += 1
                except Exception as exc:
                    print(f"[!] Could not delete local file {fp}: {exc}", flush=True)
            print(f"[cleanup] Removed {deleted_local} local video file(s) after VOE upload batch.", flush=True)
            gh_tok = os.getenv("GITHUB_TOKEN") or os.getenv("GH_TOKEN") or ""
            gh_repo = os.getenv("GITHUB_REPOSITORY") or ""
            if gh_tok and gh_repo:
                try:
                    script_dir = str(Path(__file__).resolve().parent)
                    if script_dir not in sys.path:
                        sys.path.insert(0, script_dir)
                    import cleanup_runs  # type: ignore
                    cleanup_runs.cleanup_github_storage(repo=gh_repo, token=gh_tok)
                except Exception as exc:
                    print(f"[!] GitHub storage cleanup failed: {exc}", flush=True)
            batch_files.clear()

        for idx, s_url in enumerate(pending_urls, start=1):
            print(f"\n==================== [{idx}/{len(pending_urls)}] {s_url} ====================", flush=True)
            try:
                args_copy = argparse.Namespace(**vars(args))
                args_copy.url = s_url
                args_copy.url_file = None
                if len(pending_urls) > 1:
                    stem = args.html_out.stem
                    args_copy.html_out = args.html_out.with_name(f"{stem}_{idx}{args.html_out.suffix}")
                _rc, dl_info = _run_single_query(args_copy, skip_hosts=skip_hosts, no_open=no_open)
                if dl_info and dl_info.get("status") == "DOWNLOADED":
                    fn = dl_info.get("filename")
                    if dl_info.get("voe_url"):
                        append_done_urls(done_file, [s_url])
                        voe_log.append({
                            "studio_url": s_url,
                            "match_url": dl_info.get("url"),
                            "filename": Path(fn).name if fn else "",
                            "voe_url": dl_info.get("voe_url"),
                            "voe_code": dl_info.get("voe_code"),
                        })
                        voe_log_path.write_text(json.dumps(voe_log, indent=2, ensure_ascii=False), encoding="utf-8")
                        if fn:
                            # Delete local video immediately after successful VOE.sx upload so it is never uploaded as a GitHub artifact
                            try:
                                Path(fn).unlink(missing_ok=True)
                                print(f"[cleanup] Deleted local video after VOE upload: {Path(fn).name}", flush=True)
                            except Exception:
                                pass
                            completed_batch_files.append(Path(fn))
                    elif dl_info.get("voe_error"):
                        append_error_url(
                            args.error_file,
                            "DOWNLOAD_COMPLETE_UPLOAD_FAILED",
                            s_url,
                            match_url=dl_info.get("url") or "",
                            detail=str(dl_info.get("voe_error") or ""),
                        )
                    elif args.no_voe and fn:
                        append_done_urls(done_file, [s_url])
                        completed_batch_files.append(Path(fn))

                    if args.cleanup_every > 0 and len(completed_batch_files) >= args.cleanup_every:
                        print(f"\n[+] Reached {len(completed_batch_files)} completed downloads+uploads -> running batch cleanup...", flush=True)
                        _flush_cleanup(completed_batch_files)
                elif not args.no_download:
                    st = (dl_info or {}).get("status", "")
                    if st == "FAILED":
                        err_type, detail = _classify_download_error(
                            (dl_info or {}).get("attempts") or [],
                            str((dl_info or {}).get("message") or ""),
                        )
                        last_att = ((dl_info or {}).get("attempts") or [{}])[-1]
                        append_error_url(
                            args.error_file,
                            err_type,
                            s_url,
                            match_url=str(last_att.get("url") or ""),
                            detail=detail,
                        )
                    elif st in ("SKIPPED", ""):
                        append_error_url(
                            args.error_file,
                            "NO_MATCH_FOUND",
                            s_url,
                            detail=str((dl_info or {}).get("message") or "No eligible match found in sitemaps"),
                        )
            except KeyboardInterrupt:
                raise
            except Exception as exc:
                append_error_url(args.error_file, "UNEXPECTED_ERROR", s_url, detail=str(exc))
                print(f"[!] Unexpected error on {s_url}: {exc} — skipping and continuing batch...", flush=True)
                continue
        return 0

    rc, dl_info = _run_single_query(args, skip_hosts=skip_hosts, no_open=no_open)
    if dl_info and dl_info.get("status") == "DOWNLOADED":
        if dl_info.get("voe_url") or args.no_voe:
            if args.url:
                append_done_urls(args.done_file, [args.url])
        elif dl_info.get("voe_error"):
            append_error_url(
                args.error_file,
                "DOWNLOAD_COMPLETE_UPLOAD_FAILED",
                args.url or "",
                match_url=dl_info.get("url") or "",
                detail=str(dl_info.get("voe_error") or ""),
            )
    elif not args.no_download and (dl_info or {}).get("status") == "FAILED":
        err_type, detail = _classify_download_error(
            (dl_info or {}).get("attempts") or [],
            str((dl_info or {}).get("message") or ""),
        )
        last_att = ((dl_info or {}).get("attempts") or [{}])[-1]
        append_error_url(
            args.error_file,
            err_type,
            args.url or "",
            match_url=str(last_att.get("url") or ""),
            detail=detail,
        )
    return rc


def _run_single_query(args: argparse.Namespace, skip_hosts: set[str], no_open: bool) -> tuple[int, dict | None]:
    # Skip immediately if this single URL is already in completed_voe_uploaded_urls.txt
    if args.url and hasattr(args, "done_file") and args.done_file:
        already_done = read_done_url_set(args.done_file)
        if args.url.strip().rstrip("/").lower() in already_done:
            print(f"[~] Skipping URL already in {args.done_file.name}: {args.url}", flush=True)
            return 0, {"status": "SKIPPED_DONE", "url": args.url}
    if args.url and hasattr(args, "low_match_file") and args.low_match_file:
        already_low = read_low_match_url_set(args.low_match_file)
        if args.url.strip().rstrip("/").lower() in already_low:
            print(f"[~] Skipping URL already in {args.low_match_file.name}: {args.url}", flush=True)
            return 0, {"status": "SKIPPED_LOW_MATCH", "url": args.url}
    query = load_query_from_args(args)
    print("Query:", query)
    match_sites_list = [s.strip() for s in (args.match_sites or "").split(",") if s.strip()]
    matches, stats = search_pipeline(
        query,
        json_dir=args.dir,
        top_k=args.top,
        min_score=args.min_score,
        fetch_thumbs=not args.no_thumbs,
        match_sites=match_sites_list or None,
    )

    print(f"\n=== TOP {len(matches)} MATCHES ===")
    for i, m in enumerate(matches, start=1):
        rec = m["record"]
        mirrors_note = f" (+{len(m['mirrors'])} mirror(s))" if m.get("mirrors") else ""
        print(
            f"{i}. [{m['confidence']} | score={m['score']} | {m['breakdown']}] ({m['source_file']}){mirrors_note}\n"
            f"   {rec.get('title', '')} | date={rec.get('upload_date', '')} | dur={rec.get('duration', '')}\n"
            f"   {rec.get('url', '')}"
        )

    # Record NO_MATCH or strict-gate-rejected URLs in unmatched_and_low_score_urls.txt so future runs auto-skip them
    if args.url and hasattr(args, "low_match_file") and args.low_match_file:
        top_score = float(matches[0].get("score") or 0.0) if matches else 0.0
        top_conf = str(matches[0].get("confidence") or "NO_MATCH") if matches else "NO_MATCH"
        if not matches:
            append_low_match_url(args.low_match_file, args.url, 0.0, "NO_MATCH", "No matches found across sitemap databases")
        else:
            any_strict_ok = any(_passes_strict_match_gate(m, query=query, min_score=args.min_download_score)[0] for m in matches)
            if not any_strict_ok:
                _, top_reason = _passes_strict_match_gate(matches[0], query=query, min_score=args.min_download_score)
                append_low_match_url(
                    args.low_match_file,
                    args.url,
                    top_score,
                    top_conf,
                    f"Strict match gate rejected: {top_reason}",
                )

    download_info: dict | None = None
    if not args.no_download and matches:
        first_allowed = next(
            (
                (idx, m)
                for idx, m in enumerate(matches, start=1)
                if m.get("score", 0) >= args.min_download_score
                and not _is_skipped_host((m.get("record") or {}).get("url", ""), skip_hosts)
            ),
            (1, matches[0]),
        )
        best_rank, best = first_allowed
        initial_dl = {
            "status": "DOWNLOADING",
            "match_rank": best_rank,
            "score": best.get("score"),
            "confidence": best.get("confidence"),
            "url": (best.get("record") or {}).get("url"),
            "message": "Downloading best eligible match via adult.py... refresh this page once finished.",
        }
        out_html = render_html_report(query, matches, stats, args.html_out, download_info=initial_dl)
        print(f"\n[+] HTML Web UI results saved to: {out_html}")
        if not no_open:
            print("[+] Opening results in your browser...")
            open_in_browser(out_html)

        download_info = auto_download_best_match(
            matches=matches,
            output_dir=args.download_dir.resolve(),
            fmt=args.format,
            min_score=args.min_download_score,
            max_tries=args.max_download_tries,
            test=args.download_test,
            proxy=args.proxy,
            use_warp=args.warp,
            warp_fallback=not args.no_warp,
            keep_warp=args.keep_warp,
            connections=args.connections,
            skip_hosts=skip_hosts,
            query=query,
            upload_voe=not args.no_voe,
        )
        out_html = render_html_report(query, matches, stats, args.html_out, download_info=download_info)
        print(f"\n[+] Updated HTML Web UI with download status ({download_info.get('status')}): {out_html}")
    else:
        out_html = render_html_report(query, matches, stats, args.html_out, download_info=None)
        print(f"\n[+] HTML Web UI results saved to: {out_html}")
        if not no_open:
            print("[+] Opening results in your browser...")
            open_in_browser(out_html)

    # Write GitHub Actions outputs & step summary when running on CI
    gh_out = os.getenv("GITHUB_OUTPUT")
    if gh_out and download_info:
        with open(gh_out, "a", encoding="utf-8") as fh:
            fh.write(f"status={download_info.get('status', '')}\n")
            fh.write(f"match_url={download_info.get('url', '')}\n")
            fh.write(f"downloaded_file={download_info.get('filename') or ''}\n")
            if download_info.get("voe_url"):
                fh.write(f"voe_url={download_info['voe_url']}\n")
                fh.write(f"voe_code={download_info.get('voe_code', '')}\n")

    gh_sum = os.getenv("GITHUB_STEP_SUMMARY")
    if gh_sum:
        lines = [
            "### Video Finder + Auto-Download Summary",
            "",
            f"- **Query:** `{query.title or query.url}`",
            f"- **Matches found:** {len(matches)}",
        ]
        if download_info:
            lines.append(f"- **Download status:** `{download_info.get('status')}`")
            if download_info.get("url"):
                lines.append(f"- **URL:** {download_info['url']}")
            if download_info.get("filename"):
                lines.append(f"- **Saved file:** `{download_info['filename']}`")
            if download_info.get("voe_url"):
                lines.append(f"- **VOE.sx Embed:** {download_info['voe_url']} ({download_info.get('voe_speed_mib_s', '')} MiB/s)")
            if download_info.get("voe_error"):
                lines.append(f"- **VOE.sx Error:** `{download_info['voe_error']}`")
        with open(gh_sum, "a", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")

    if args.save_results:
        args.save_results.write_text(
            json.dumps({"matches": matches, "download": download_info}, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        print(f"Saved JSON results to {args.save_results}")
    return 0, download_info


if __name__ == "__main__":
    sys.exit(main())
