#!/usr/bin/env python3
"""Daily sitemap XML collector (>= 2026-12-01 continuously).

Fetches daily-updated sitemaps into dailysitemap/<site>.json in videofinder.py-compatible format.
Only keeps URLs with <lastmod> >= 2026-12-01 (1 December 2026 onward).
"""
from __future__ import annotations

import argparse
from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import gzip
import hashlib
import html as html_lib
import json
import random
import re
import string
import sys
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, unquote, urljoin, urlparse
import requests

MIN_DATE = ""  # Empty = no date limit (grab all video URLs)
MAX_FILE_BYTES = 95 * 1024 * 1024  # 95 MiB safe ceiling under GitHub's 100 MB limit
OUT_DIR = Path(__file__).resolve().parent

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
HDRS = {
    "User-Agent": UA,
    "Accept": "application/xml,text/xml,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

# Verified GitHub-IP-friendly sites with sitemap.xml
DAILY_SITEMAP_SOURCES: list[tuple[str, str]] = [
    ("freepornvideos.xxx", "https://www.freepornvideos.xxx/sitemap.xml"),
    ("4kporno.xxx", "https://www.4kporno.xxx/sitemap.xml"),
    ("fpo.xxx", "https://www.fpo.xxx/sitemap.xml"),
    ("xxvideoss.org", "https://xxvideoss.org/sitemap.xml"),
    ("fullvideosporn.com", "https://fullvideosporn.com/sitemap.xml"),
    ("xmegadrive.com", "https://www.xmegadrive.com/sitemap.xml"),
    ("xozilla.com", "https://www.xozilla.com/sitemap.xml"),
    ("porntrex.com", "https://www.porntrex.com/sitemap.xml"),
    ("eporner.com", "https://www.eporner.com/sitemap.xml"),
    ("pornhd3x.tv", "https://www9.pornhd3x.tv/sitemap.xml"),
    ("watchporn.to", "https://watchporn.to/sitemap.xml"),
    ("youjizz.com", "https://www.youjizz.com/newest-clips/1.html"),
]

SITEMAP_BLOCK_RE = re.compile(r"<sitemap\b[^>]*>(.*?)</sitemap>", re.S | re.I)
URL_BLOCK_RE = re.compile(r"<url\b[^>]*>(.*?)</url>", re.S | re.I)
LOC_RE = re.compile(r"<loc>\s*([^<\s]+)\s*</loc>", re.I)
LASTMOD_RE = re.compile(r"<lastmod>\s*(\d{4}-\d{2}-\d{2})", re.I)
PUB_DATE_RE = re.compile(r"<video:publication_date>\s*(\d{4}-\d{2}-\d{2})", re.I)
VIDEO_TITLE_RE = re.compile(r"<video:title>\s*(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?\s*</video:title>", re.S | re.I)
VIDEO_DUR_RE = re.compile(r"<video:duration>\s*(\d+)\s*</video:duration>", re.I)
VIDEO_CONTENT_RE = re.compile(r"<video:content_loc>\s*(?:<!\[CDATA\[)?\s*([^<\s\]]+)\s*(?:\]\]>)?\s*</video:content_loc>", re.S | re.I)
VIDEO_TAG_RE = re.compile(r"<video:tag>\s*(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?\s*</video:tag>", re.S | re.I)
VIDEO_CAT_RE = re.compile(r"<video:category>\s*(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?\s*</video:category>", re.S | re.I)
IMAGE_TAG_RE = re.compile(r"<(?:video:thumbnail_loc|image:loc|thumbnail_loc|image)>\s*(?:<!\[CDATA\[)?\s*([^<\s\]]+)\s*(?:\]\]>)?\s*</(?:video:thumbnail_loc|image:loc|thumbnail_loc|image)>", re.S | re.I)
IMAGE_ATTR_RE = re.compile(r'https?://[^\s"\'<>]+?\.(?:jpe?g|png|webp|gif|avif)(?:\?[^\s"\'<>]*)?', re.I)

def _extract_images(block: str) -> list[str]:
    imgs = []
    for m in IMAGE_TAG_RE.finditer(block):
        u = html_lib.unescape(m.group(1).strip())
        if u.startswith(("http://", "https://")) and u not in imgs:
            imgs.append(u)
    for m in IMAGE_ATTR_RE.finditer(block):
        u = html_lib.unescape(m.group(0).strip())
        if u not in imgs:
            imgs.append(u)
    return imgs


def _fetch_xml(session: requests.Session, url: str) -> str:
    last_exc: Exception | None = None
    for attempt in range(6):
        try:
            r = session.get(url, headers=HDRS, timeout=30, allow_redirects=True)
            if r.status_code == 429:
                wait = 15 * (attempt + 1)
                print(f"[!] 429 rate-limited on {url}, waiting {wait}s (attempt {attempt + 1}/6)...", flush=True)
                time.sleep(wait)
                last_exc = requests.HTTPError(f"429 Too Many Requests for {url}")
                continue
            r.raise_for_status()
            raw = r.content
            if url.lower().endswith(".gz") or raw[:2] == b"\x1f\x8b":
                try:
                    raw = gzip.decompress(raw)
                except Exception:
                    pass
            return raw.decode("utf-8", errors="replace")
        except Exception as exc:
            last_exc = exc
            if attempt < 5:
                time.sleep(2.0 * (attempt + 1))
    raise last_exc or RuntimeError(f"Failed to fetch {url}")


def _title_from_url(url: str) -> str:
    parts = [p for p in urlparse(url).path.split("/") if p]
    if not parts:
        return ""
    slug = unquote(parts[-1])
    slug = re.sub(r"\.(?:html?|php)$", "", slug, flags=re.I)
    return " ".join(re.sub(r"[-_]+", " ", slug).split()).title()


def _format_upload_date(iso_date: str) -> str:
    try:
        dt = datetime.strptime(iso_date[:10], "%Y-%m-%d")
        return f"{dt.day} {dt.strftime('%b').lower()} {dt.year}"
    except ValueError:
        return iso_date


NON_VIDEO_SITEMAP_HINTS = (
    "categor", "tag", "model", "actor", "pornstar", "star", "channel",
    "studio", "album", "photo", "gallery", "author", "misc", "static",
    "search", "playlist", "network", "page-sitemap", "pages", "blog", "feed",
)

NON_VIDEO_URL_SEGMENTS = {
    "tag", "tags", "category", "categories", "cat", "model", "models",
    "pornstar", "pornstars", "actor", "actors", "star", "stars", "channel",
    "channels", "studio", "studios", "site", "sites", "page", "pages",
    "album", "albums", "photo", "photos", "gallery", "galleries", "playlist",
    "playlists", "search", "login", "logout", "register", "signup", "account",
    "profile", "user", "users", "member", "members", "contact", "dmca",
    "terms", "privacy", "about", "2257", "faq", "support", "help", "blog",
    "news", "author", "feed", "rss", "sitemap", "latest-updates", "top-rated",
    "most-popular", "most-viewed", "trending", "best", "new", "popular",
    "random", "live", "cams", "dating", "games", "wp-content", "wp-admin",
}

SITE_VIDEO_PATTERNS: dict[str, re.Pattern] = {
    "freepornvideos.xxx": re.compile(r"/(?:[a-z]{2}/)?videos?/\d+/", re.I),
    "4kporno.xxx": re.compile(r"/(?:[a-z]{2}/)?videos?/\d+/", re.I),
    "fpo.xxx": re.compile(r"/(?:[a-z]{2}/)?videos?/\d+/", re.I),
    "fullvideosporn.com": re.compile(r"/(?:[a-z]{2}/)?videos?/\d+/", re.I),
    "xozilla.com": re.compile(r"/(?:[a-z]{2}/)?videos?/\d+/", re.I),
    "porntrex.com": re.compile(r"/(?:[a-z]{2}/)?videos?/\d+/", re.I),
    "watchporn.to": re.compile(r"/(?:[a-z]{2}/)?videos?/\d+/", re.I),
    "xmegadrive.com": re.compile(r"/videos/[a-z0-9][a-z0-9-]{5,}/?", re.I),
    "eporner.com": re.compile(r"/(?:video-[A-Za-z0-9]+|hd-porn/[A-Za-z0-9]+)/", re.I),
    "pornhd3x.tv": re.compile(r"/movies/[a-z0-9][a-z0-9-]{4,}", re.I),
    "xxvideoss.org": re.compile(r"^/[a-z0-9%]+-[a-z0-9%]+-[a-z0-9%-]+/?$", re.I),
    "youjizz.com": re.compile(r"/videos/[^/?#]+-\d+\.html$", re.I),
}


def _is_video_sitemap(sm_url: str, host: str) -> bool:
    low = sm_url.lower()
    if host == "xxvideoss.org" and "post-sitemap" in low:
        return True
    if any(h in low for h in NON_VIDEO_SITEMAP_HINTS):
        return False
    return True


def _is_video_url(url: str, host: str = "") -> bool:
    parsed = urlparse(url)
    path = parsed.path or "/"
    parts = [p.lower() for p in path.split("/") if p]
    if not parts:
        return False
    # Reject query-only pagination or any non-video path segment
    if any(seg in NON_VIDEO_URL_SEGMENTS for seg in parts):
        return False
    if re.search(r"(?:^|&)(?:page|p|sort|order|q|s)=", parsed.query or "", re.I):
        return False
    # Reject bare language homepages like /es/ or /de/
    if len(parts) == 1 and len(parts[0]) <= 3:
        return False
    # Enforce strict positive video URL pattern when known for this site
    pat = SITE_VIDEO_PATTERNS.get(host.lower())
    if pat is not None:
        return bool(pat.search(path))
    return any(k in path.lower() for k in ("/video/", "/videos/", "/watch/", "/movies/", "/hd-porn/"))


def _site_base(name: str) -> str:
    """Short stem for split files, e.g. 'xozilla.com' -> 'xozilla'."""
    return name.split(".")[0]


def _existing_paths_for_site(name: str) -> list[Path]:
    base = _site_base(name)
    paths: list[Path] = []
    single = OUT_DIR / f"{name}.json"
    if single.is_file():
        paths.append(single)
    for p in sorted(OUT_DIR.glob(f"{base}[0-9]*.json")):
        if re.fullmatch(rf"{re.escape(base)}\d+\.json", p.name):
            paths.append(p)
    return paths


def _load_existing(name: str, min_date: str, english_only: bool) -> dict[str, dict]:
    existing: dict[str, dict] = {}
    for path in _existing_paths_for_site(name):
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if "{" not in line:
                    continue
                try:
                    rec = json.loads(line.strip().rstrip(","))
                    u = str(rec.get("url") or "").strip()
                    if not u:
                        continue
                    if not _is_video_url(u, name):
                        continue
                    if english_only and LANG_PREFIX_RE.match(urlparse(u).path or ""):
                        continue
                    existing[u] = rec
                except Exception:
                    continue
    return existing


def _write_split_json(name: str, ordered: list[dict], max_bytes: int = MAX_FILE_BYTES) -> list[Path]:
    """Write records to <name>.json, or split into <base>1.json, <base>2.json, ... if > max_bytes."""
    for old in _existing_paths_for_site(name):
        try:
            old.unlink()
        except Exception:
            pass
    if not ordered:
        return []

    encoded_lines = [json.dumps(r, ensure_ascii=False).encode("utf-8") for r in ordered]
    total_bytes = sum(len(b) + 2 for b in encoded_lines) + 6

    if total_bytes <= max_bytes:
        out_path = OUT_DIR / f"{name}.json"
        with out_path.open("wb") as fh:
            fh.write(b"[\n")
            fh.write(b",\n".join(encoded_lines))
            fh.write(b"\n]\n")
        return [out_path]

    base = _site_base(name)
    written: list[Path] = []
    part_idx = 1
    chunk: list[bytes] = []
    chunk_bytes = 6

    for line_b in encoded_lines:
        need = len(line_b) + 2
        if chunk and (chunk_bytes + need) > max_bytes:
            p = OUT_DIR / f"{base}{part_idx}.json"
            with p.open("wb") as fh:
                fh.write(b"[\n")
                fh.write(b",\n".join(chunk))
                fh.write(b"\n]\n")
            written.append(p)
            part_idx += 1
            chunk = []
            chunk_bytes = 6
        chunk.append(line_b)
        chunk_bytes += need

    if chunk:
        p = OUT_DIR / f"{base}{part_idx}.json"
        with p.open("wb") as fh:
            fh.write(b"[\n")
            fh.write(b",\n".join(chunk))
            fh.write(b"\n]\n")
        written.append(p)
    return written


LANG_PREFIX_RE = re.compile(r"^/(?:de|fr|es|nl|it|pt|ru|pl|ja|zh|tr|sv|ko|ar|cs|hu)/", re.I)


def _passes_filters(
    url: str,
    title: str,
    lastmod: str,
    min_date: str,
    max_date: str,
    include_terms: list[str],
    exclude_terms: list[str],
    english_only: bool,
) -> bool:
    if min_date and lastmod and lastmod < min_date:
        return False
    if min_date and not lastmod:
        return False
    if max_date and lastmod and lastmod > max_date:
        return False
    if english_only and LANG_PREFIX_RE.match(urlparse(url).path or ""):
        return False
    hay = f"{title} {url}".lower()
    if include_terms and not any(t in hay for t in include_terms):
        return False
    if exclude_terms and any(t in hay for t in exclude_terms):
        return False
    return True


def _parse_iso_or_clock_duration(raw: str) -> str:
    s = (raw or "").strip()
    if not s:
        return ""
    if s.isdigit():
        return s
    m_iso = re.match(r"^P?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?$", s, re.I)
    if m_iso and any(m_iso.groups()):
        h, mins, sec = (int(x or 0) for x in m_iso.groups())
        return str(h * 3600 + mins * 60 + sec)
    m_min = re.match(r"^(\d+(?:\.\d+)?)\s*(?:min|mins|minutes?)$", s, re.I)
    if m_min:
        return str(int(float(m_min.group(1)) * 60))
    m_ms = re.match(r"^(?:(\d+)\s*h:?\s*)?(\d+)\s*(?:m|min):?\s*(\d+)\s*(?:s|sec)$", s, re.I)
    if m_ms:
        h, mins, sec = int(m_ms.group(1) or 0), int(m_ms.group(2)), int(m_ms.group(3))
        return str(h * 3600 + mins * 60 + sec)
    parts = s.split(":")
    if len(parts) in (2, 3) and all(p.isdigit() for p in parts):
        nums = [int(p) for p in parts]
        return str(nums[0] * 60 + nums[1] if len(nums) == 2 else nums[0] * 3600 + nums[1] * 60 + nums[2])
    return ""


_PHD3X_SEED = (
    "n1sqcua67bcq9826avrbi6m49vd7shxkn985mhodk06twz87wwxtp3dqiicks2df"
    "yud213k6ygiomq01s94e4tr9v0k887bkyud213k6ygiomq01s94e4tr9v0k887bk"
    "qocxzw39esdyfhvtkpzq9n4e7at4kc6k8sxom08bl4dukp16h09oplu7zov4m5f8"
)
_PHD3X_SALT = "98126avrbi6m49vd7shxkn985"


def _probe_pornhd3x_duration(url: str, page_html: str) -> tuple[str, str]:
    """Query pornhd3x /ajax/get_sources and sum HLS #EXTINF segments to get exact duration (and poster)."""
    m_ep = re.search(r'episode-id=["\']([^"\']+)["\']', page_html) or re.search(r'id=["\']uuid["\'][^>]+value=["\']([^"\']+)["\']', page_html)
    if not m_ep:
        return "", ""
    ep_id = m_ep.group(1)
    parsed = urlparse(url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    token = "".join(random.choices(string.ascii_lowercase + string.digits, k=6))
    cookie_name = _PHD3X_SEED[13:37] + ep_id + _PHD3X_SEED[40:64]
    digest = hashlib.md5((ep_id + token + _PHD3X_SALT).encode()).hexdigest()
    api_url = f"{origin}/ajax/get_sources/{ep_id}/{digest}?count=1&mobile=0"
    try:
        sess = requests.Session()
        sess.cookies.set(cookie_name, token, domain=parsed.netloc)
        data = sess.get(api_url, headers={"User-Agent": UA, "Referer": url, "X-Requested-With": "XMLHttpRequest"}, timeout=12).json()
        if not isinstance(data, dict):
            return "", ""
        poster = ""
        for item in data.get("playlist") or []:
            if item.get("image") and not poster:
                poster = str(item["image"]).strip()
            for src in item.get("sources") or []:
                furl = str(src.get("file") or "")
                if ".m3u8" not in furl.lower():
                    continue
                m3u8 = sess.get(furl, headers={"User-Agent": UA}, timeout=12).text
                if "#EXT-X-STREAM-INF" in m3u8:
                    subs = [l.strip() for l in m3u8.splitlines() if l.strip() and not l.startswith("#")]
                    if subs:
                        sub_url = subs[0] if subs[0].startswith("http") else urljoin(furl, subs[0])
                        m3u8 = sess.get(sub_url, headers={"User-Agent": UA}, timeout=12).text
                secs = sum(float(x) for x in re.findall(r"#EXTINF:([\d.]+)", m3u8))
                if secs > 5:
                    return str(int(round(secs))), poster
        return "", poster
    except Exception:
        return "", ""


def _enrich_record_from_page(rec: dict) -> bool:
    """Directly fetch a video page HTML to fill missing title, models, upload_date, duration, and thumbnail."""
    url = str(rec.get("url") or "").strip()
    if not url:
        return False
    page_html = ""
    try:
        r = requests.get(url, headers={"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"}, timeout=12)
        if r.status_code == 200 and r.text:
            page_html = r.text
    except Exception:
        pass
    if not page_html:
        try:
            from curl_cffi import requests as cf_requests  # type: ignore
            r = cf_requests.get(url, impersonate="chrome", timeout=12)
            if r.status_code == 200 and r.text:
                page_html = r.text
        except Exception:
            return False
    if not page_html:
        return False

    updated = False
    models = list(rec.get("models") or [])
    for block in re.findall(r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', page_html, re.S | re.I):
        try:
            obj = json.loads(block.strip())
        except Exception:
            continue
        items = obj if isinstance(obj, list) else [obj]
        for item in items:
            if not isinstance(item, dict):
                continue
            if item.get("name"):
                t = html_lib.unescape(str(item["name"]).split("|")[0].strip())
                if t and (not rec.get("title") or len(t) > len(str(rec.get("title", "")))):
                    rec["title"] = t
                    updated = True
            if item.get("uploadDate"):
                iso = str(item["uploadDate"])[:10]
                if re.fullmatch(r"\d{4}-\d{2}-\d{2}", iso):
                    rec["upload_date"] = _format_upload_date(iso)
                    rec["lastmod"] = iso
                    updated = True
            if item.get("duration") and not rec.get("duration"):
                dur = _parse_iso_or_clock_duration(str(item["duration"]))
                if dur:
                    rec["duration"] = dur
                    updated = True
            thumb = item.get("thumbnailUrl")
            if thumb and not rec.get("thumbnail"):
                rec["thumbnail"] = html_lib.unescape(str(thumb[0] if isinstance(thumb, list) else thumb).strip())
                updated = True
            actors = item.get("actor") or item.get("performer") or []
            if isinstance(actors, dict):
                actors = [actors]
            for a in actors:
                nm = html_lib.unescape(a.get("name", "").strip() if isinstance(a, dict) else str(a).strip())
                if nm and nm not in models:
                    models.append(nm)
                    updated = True

    if not rec.get("title"):
        m = re.search(r'<meta[^>]+property=["\']og:title["\'][^>]+content="([^"]+)"', page_html, re.I) or re.search(r"<meta[^>]+property=[\"']og:title[\"'][^>]+content='([^']+)'", page_html, re.I)
        if m:
            rec["title"] = html_lib.unescape(m.group(1).strip())
            updated = True
    if not rec.get("thumbnail"):
        m = re.search(r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)', page_html, re.I)
        if m:
            rec["thumbnail"] = html_lib.unescape(m.group(1).strip())
            updated = True
    if not rec.get("upload_date"):
        for pat in (
            r'["\'](?:uploadDate|datePublished|dateCreated)["\']\s*:\s*["\'](\d{4}-\d{2}-\d{2})',
            r'<meta[^>]+property=["\']article:published_time["\'][^>]+content=["\'](\d{4}-\d{2}-\d{2})',
        ):
            m = re.search(pat, page_html, re.I)
            if m:
                iso = m.group(1)
                rec["upload_date"] = _format_upload_date(iso)
                rec["lastmod"] = iso
                updated = True
                break
        if not rec.get("upload_date"):
            m_dmy = re.search(r"(?<!\d)(\d{1,2})[.-](\d{1,2})[.-](20\d{2})(?!\d)", f"{rec.get('title', '')} {url}")
            if m_dmy:
                d, mo, y = int(m_dmy.group(1)), int(m_dmy.group(2)), int(m_dmy.group(3))
                if 1 <= d <= 31 and 1 <= mo <= 12:
                    iso = f"{y:04d}-{mo:02d}-{d:02d}"
                    rec["upload_date"] = _format_upload_date(iso)
                    rec["lastmod"] = iso
                    updated = True
    if not rec.get("duration"):
        for pat in (
            r'title="video duration is ([^"]+)"',
            r'<meta[^>]+(?:property|name)=["\'](?:og:video:duration|video:duration|duration)["\'][^>]+content=["\']([^"\']+)',
            r'Duration:\s*(?:<[^>]+>\s*)*(\d+\s*min\s*\d+\s*sec|\d+m:\d+s|\d+:\d+(?::\d+)?)',
        ):
            m = re.search(pat, page_html, re.I)
            if m:
                dur = _parse_iso_or_clock_duration(m.group(1))
                if dur:
                    rec["duration"] = dur
                    updated = True
                    break
    if not models:
        # 0. Meta description "Starring: Name1, Name2." (e.g. eporner.com)
        m_star = re.search(r'Starring:\s*([^.<"]{2,120})', page_html, re.I)
        if m_star:
            for nm in m_star.group(1).split(","):
                nm = html_lib.unescape(nm).strip()
                if nm and len(nm.split()) <= 4 and not re.search(r"\d", nm) and nm not in models:
                    models.append(nm)
                    updated = True
    if not models:
        # 1. Inline JS schema "actors": [{"@type":"Person","name":"..."}] (e.g. fullvideosporn.com)
        m_act = re.search(r'["\']actors?["\']\s*:\s*\[([^\]]+)\]', page_html, re.S | re.I)
        if m_act:
            for nm in re.findall(r'["\']name["\']\s*:\s*["\']([^"\']{2,45})["\']', m_act.group(1), re.I):
                nm = html_lib.unescape(nm).strip()
                if nm and nm not in models:
                    models.append(nm)
                    updated = True
    if not models:
        # 2. Explicit "Porn-stars:" / "Models:" HTML heading block (e.g. fullvideosporn.com)
        m_blk = re.search(r'(?:Porn-?stars?|Models?)\s*:\s*((?:<a\b[^>]*>[^<]{2,45}</a>\s*,?\s*)+)', page_html, re.S | re.I)
        if m_blk:
            for nm in re.findall(r'>([^<]{2,45})</a>', m_blk.group(1)):
                nm = html_lib.unescape(nm).strip()
                if nm and len(nm.split()) <= 4 and not re.search(r"\d", nm) and nm not in models:
                    models.append(nm)
                    updated = True
    if not models:
        # 3. Direct /models/ or /pornstars/ links (e.g. fpo.xxx, 4kporno.xxx, freepornvideos.xxx)
        for m in re.finditer(r'<a[^>]+href=["\'][^"\']*/(?:models?|pornstars?|actors?)/[^"\']+["\'][^>]*>([^<]{2,45})</a>', page_html, re.I):
            nm = html_lib.unescape(m.group(1)).strip()
            if nm and len(nm.split()) <= 4 and not re.search(r"\d", nm) and nm not in models:
                models.append(nm)
                updated = True
                if len(models) >= 6:
                    break
    if not models:
        # 4. WordPress #Model Name tag links (e.g. xxvideoss.org)
        for m in re.finditer(r'<a[^>]+href=["\'][^"\']*/tag/[^"\']+["\'][^>]*>#([^<]{2,40})</a>', page_html, re.I):
            nm = html_lib.unescape(m.group(1)).strip()
            if nm and 1 <= len(nm.split()) <= 3 and not re.search(r"\d", nm) and nm not in models:
                models.append(nm)
                updated = True
                if len(models) >= 6:
                    break
    if not rec.get("duration") and re.search(r"(?:pornhd3x|brazzers3x)\.", url, re.I):
        dur_s, poster_u = _probe_pornhd3x_duration(url, page_html)
        if dur_s:
            rec["duration"] = dur_s
            updated = True
        if poster_u and not rec.get("thumbnail"):
            rec["thumbnail"] = poster_u
            updated = True
    if models:
        rec["models"] = models
    return updated


NON_MODEL_CATEGORY_TAGS = {
    "amateur", "big tits", "milf", "group sex", "fingering", "mature",
    "rimming", "german", "masturbation", "fisting", "granny",
}

DEFAULT_MODEL_DB_PATHS = [
    OUT_DIR / "model.json",
    Path(r"D:\pornhoarder and sexyporn\model.json"),
]

DEFAULT_NPZ_SEARCH_PATHS = [
    OUT_DIR / "pornstars_db_embeddings.npz",
    Path(r"D:\pornhoarder and sexyporn\pornstars_db_embeddings.npz"),
    Path(r"C:\Users\un\Desktop\imagevidematching\pornstars_db_embeddings.npz"),
]

_COMMON_SINGLE_WORDS = {
    "angela", "alexis", "ashley", "austin", "bailey", "brooke", "camila", "carmen",
    "chloe", "crystal", "danielle", "diamond", "emily", "hannah", "heather", "holly",
    "jasmine", "jessica", "jordan", "kayla", "kelly", "kimberly", "lauren", "lexi",
    "london", "madison", "megan", "melissa", "michelle", "molly", "morgan", "natalie",
    "nicole", "olivia", "paige", "paris", "penelope", "rachel", "rebecca", "riley",
    "savannah", "scarlett", "sophia", "summer", "sydney", "taylor", "tiffany", "vanessa",
    "victoria", "violet", "whitney", "blonde", "brunette", "college", "cousin", "daddy",
    "doctor", "family", "friend", "girlfriend", "hardcore", "homemade", "lesbian",
    "massage", "mature", "milf", "mommy", "mother", "naughty", "office", "onlyfans",
    "orgasm", "petite", "pussy", "reality", "school", "secret", "sister", "stepmom",
    "stepsister", "stranger", "student", "teacher", "threesome", "virgin", "wedding",
    "angel", "bella", "candy", "cherry", "daisy", "ginger", "heaven", "honey", "ivory",
    "jewel", "kitty", "lovely", "lucky", "magic", "mercy", "misty", "peaches", "penny",
    "phoenix", "princess", "raven", "scarlet", "shadow", "sierra", "silver", "stella",
    "stormy", "sugar", "sunny", "sweet", "trinity", "velvet", "venus", "winter",
    "amateur", "anal", "asian", "audition", "beauty", "behind", "bigass", "bigtits",
    "bitch", "black", "blowjob", "british", "casting", "cheating", "chinese", "christmas",
    "closeup", "couple", "creampie", "cumshot", "curvy", "deepthroat", "delivery", "desire",
    "dirty", "doggystyle", "double", "ebony", "english", "european", "facial", "fantasy",
    "female", "fetish", "finger", "fitness", "french", "fucking", "gangbang", "german",
    "glamour", "gorgeous", "hairy", "handjob", "hentai", "horny", "hotwife", "housewife",
    "indian", "innocent", "interracial", "italian", "japanese", "kitchen", "korean", "latina",
    "lingerie", "little", "missionary", "monster", "morning", "natural", "neighbor", "orgy",
    "outdoor", "panties", "passion", "perfect", "piercing", "pleasure", "polish", "pornstar",
    "pregnant", "pretty", "private", "public", "redhead", "riding", "roleplay", "rough",
    "russian", "schoolgirl", "seduction", "sensual", "shower", "skinny", "sloppy", "small",
    "smoking", "spanish", "special", "squirt", "stepbro", "stepdad", "stockings", "stripper",
    "sucking", "swallow", "tattoo", "tattoos", "tight", "titjob", "training", "vintage",
    "webcam", "young",
}

_NPZ_LOCK = threading.Lock()
_NPZ_MATCHER_CACHE: dict[str, object] = {}


def _resolve_model_db_path(explicit: str = "") -> Path | None:
    if explicit:
        p = Path(explicit)
        return p if p.is_file() else None
    for cand in DEFAULT_MODEL_DB_PATHS:
        if cand.is_file():
            return cand
    return None


def load_model_matcher(model_json_path: Path | None) -> dict[tuple[str, ...], str]:
    """Load model.json (100k+ models) into an O(1) n-gram dict (from pornhoarder/sxyprn_tool)."""
    if not model_json_path or not model_json_path.is_file():
        return {}
    try:
        names = json.loads(model_json_path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    ngram_index: dict[tuple[str, ...], str] = {}
    for m in names:
        if not isinstance(m, str):
            continue
        m_clean = m.strip()
        if m_clean.lower() in NON_MODEL_CATEGORY_TAGS:
            continue
        toks = re.findall(r"[a-z0-9]+", m_clean.lower())
        if not toks or len(toks) > 4:
            continue
        if len(toks) == 1:
            if len(toks[0]) >= 7 and toks[0].isalpha() and toks[0] not in _COMMON_SINGLE_WORDS:
                ngram_index[(toks[0],)] = m_clean
        elif any(len(t) >= 2 and t.isalpha() for t in toks):
            ngram_index[tuple(toks)] = m_clean
    return ngram_index


def detect_models_in_title(title: str, ngram_index: dict[tuple[str, ...], str]) -> list[str]:
    if not title or not ngram_index:
        return []
    toks = re.findall(r"[a-z0-9]+", title.lower())
    found: list[str] = []
    seen: set[tuple[str, ...]] = set()
    for n in (4, 3, 2, 1):
        for i in range(len(toks) - n + 1):
            key = tuple(toks[i : i + n])
            if key in ngram_index and key not in seen:
                seen.add(key)
                found.append(ngram_index[key])
    return [
        nm for nm in found
        if not any(nm.lower() != o.lower() and nm.lower() in o.lower() for o in found)
    ]


DEFAULT_NPZ_RELEASE_URL = (
    "https://github.com/dokkarrr/githubautoadult/releases/download/"
    "embeddings-v1/pornstars_db_embeddings.npz"
)


def _download_npz_release(target_npz: Path, url: str = DEFAULT_NPZ_RELEASE_URL) -> Path | None:
    """Download single-file pornstars_db_embeddings.npz from GitHub Releases if not present locally."""
    tmp = target_npz.with_suffix(".npz.tmp")
    print(f"[npz-face] Downloading {target_npz.name} from {url} ...", flush=True)
    try:
        with requests.get(url, headers={"User-Agent": UA}, stream=True, timeout=300, allow_redirects=True) as r:
            r.raise_for_status()
            with tmp.open("wb") as out_fh:
                for chunk in r.iter_content(chunk_size=8 * 1024 * 1024):
                    if chunk:
                        out_fh.write(chunk)
        tmp.replace(target_npz)
        print(f"[npz-face] Downloaded {target_npz} ({target_npz.stat().st_size / (1024 * 1024):.2f} MiB)", flush=True)
        return target_npz
    except Exception as exc:
        print(f"[!] [npz-face] Failed to download {url}: {exc}", flush=True)
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
        return None


def _reassemble_npz_parts(target_npz: Path) -> Path | None:
    """Reassemble pornstars_db_embeddings.npz.part1..N into target_npz if parts exist."""
    parts = sorted(
        target_npz.parent.glob(f"{target_npz.name}.part*"),
        key=lambda p: int(re.search(r"(\d+)$", p.name).group(1)) if re.search(r"(\d+)$", p.name) else 0,
    )
    if not parts:
        return None
    print(f"[npz-face] Reassembling {len(parts)} parts into {target_npz} ...", flush=True)
    tmp = target_npz.with_suffix(".npz.tmp")
    try:
        with tmp.open("wb") as out_fh:
            for p in parts:
                with p.open("rb") as in_fh:
                    while True:
                        chunk = in_fh.read(8 * 1024 * 1024)
                        if not chunk:
                            break
                        out_fh.write(chunk)
        tmp.replace(target_npz)
        print(f"[npz-face] Reassembled {target_npz} ({target_npz.stat().st_size / (1024 * 1024):.2f} MB)", flush=True)
        return target_npz
    except Exception as exc:
        print(f"[!] [npz-face] Failed to reassemble {target_npz}: {exc}", flush=True)
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
        return None


def _resolve_npz_path(explicit: str = "") -> Path | None:
    if explicit:
        p = Path(explicit)
        if p.is_file():
            return p
        return _reassemble_npz_parts(p) or _download_npz_release(p)
    for cand in DEFAULT_NPZ_SEARCH_PATHS:
        if cand.is_file():
            return cand
    target = OUT_DIR / "pornstars_db_embeddings.npz"
    return _reassemble_npz_parts(target) or _download_npz_release(target)


def _get_npz_matcher(npz_path: Path):
    """Thread-safe lazy loader for PornstarMatcher backed by pornstars_db_embeddings.npz."""
    key = str(npz_path.resolve())
    with _NPZ_LOCK:
        if key in _NPZ_MATCHER_CACHE:
            return _NPZ_MATCHER_CACHE[key]
        for search_dir in (OUT_DIR, npz_path.parent, Path(r"C:\Users\un\Desktop\imagevidematching")):
            if (search_dir / "pornstar_db.py").is_file() and str(search_dir) not in sys.path:
                sys.path.insert(0, str(search_dir))
        from pornstar_db import PornstarMatcher  # type: ignore

        # PornstarMatcher loads <stem>_embeddings.npz from db_path
        stem = npz_path.stem
        if stem.endswith("_embeddings"):
            db_path = npz_path.with_name(stem[: -len("_embeddings")] + ".json")
        else:
            db_path = npz_path.with_suffix(".json")
        print(f"[npz-face] Loading PornstarMatcher using {npz_path} ...", flush=True)
        matcher = PornstarMatcher(db_path)
        _NPZ_MATCHER_CACHE[key] = matcher
        return matcher


def _run_model_fallbacks(
    records: list[dict],
    model_index: dict[tuple[str, ...], str],
    npz_path: Path | None,
    npz_face: bool,
    npz_limit: int = 500,
    npz_min_sim: float | None = None,
    npz_top_k: int = 3,
    npz_min_date: str = "",
    label: str = "",
) -> tuple[int, int]:
    """
    2-stage fallback for records still missing models after direct extraction:
      Stage 2: Match title against model.json (O(1) n-gram index)
      Stage 3: If still empty and thumbnail exists, run 512-d ArcFace .npz face matching
    """
    db_matched = 0
    if model_index:
        for rec in records:
            if rec.get("models"):
                continue
            title = str(rec.get("title") or "")
            found = detect_models_in_title(title, model_index)
            if not found and rec.get("url"):
                found = detect_models_in_title(_title_from_url(str(rec["url"])), model_index)
            if found:
                rec["models"] = found
                rec["model_match_source"] = "model_db"
                db_matched += 1
        if db_matched:
            print(f"[model-db] {label}: matched {db_matched:,} records via model.json", flush=True)

    face_matched = 0
    if npz_face and npz_path is not None:
        unmatched = [
            rec for rec in records
            if not rec.get("models")
            and (rec.get("thumbnail") or rec.get("thumbnail_url"))
            and rec.get("model_match_source") != "npz_face_failed"
            and (not npz_min_date or str(rec.get("lastmod") or "") >= npz_min_date)
        ]
        targets = unmatched if npz_limit <= 0 else unmatched[:npz_limit]
        if targets:
            try:
                matcher = _get_npz_matcher(npz_path)
                from pornstar_db import MIN_ACCURACY_BENCHMARK  # type: ignore

                thresh = MIN_ACCURACY_BENCHMARK if npz_min_sim is None else npz_min_sim
                print(
                    f"[npz-face] {label}: {len(unmatched):,} still missing models; "
                    f"running thumbnail face-matching on {len(targets):,} (min_sim={thresh})...",
                    flush=True,
                )
                for n, rec in enumerate(targets, 1):
                    thumb = str(rec.get("thumbnail") or rec.get("thumbnail_url") or "")
                    try:
                        with _NPZ_LOCK:
                            hits = matcher.match_image(thumb, min_sim=thresh, top_k=npz_top_k)
                    except Exception as exc:
                        rec["model_match_source"] = "npz_face_failed"
                        rec["face_match_error"] = str(exc)
                        hits = []
                    names: list[str] = []
                    seen_low: set[str] = set()
                    for h in hits or []:
                        nm = (h.get("name") or "").strip() if isinstance(h, dict) else ""
                        if nm and nm.lower() not in seen_low:
                            seen_low.add(nm.lower())
                            names.append(nm)
                    if names:
                        rec["models"] = names
                        rec["model_match_source"] = "npz_face"
                        best_sim = (
                            hits[0].get("similarity") or hits[0].get("score")
                            if hits and isinstance(hits[0], dict)
                            else None
                        )
                        rec["model_face_similarity"] = best_sim
                        face_matched += 1
                    elif rec.get("model_match_source") != "npz_face_failed":
                        rec["model_match_source"] = "npz_face_failed"
                    if n % 25 == 0 or n == len(targets):
                        print(f"[npz-face] {label}: {n}/{len(targets)} checked (+{face_matched} matched)", flush=True)
            except Exception as exc:
                print(f"[!] [npz-face] {label}: face matching unavailable ({exc})", flush=True)
    return db_matched, face_matched


def _filter_tags_to_models(
    raw_tags: list[str],
    known_models: set[str],
    model_index: dict[tuple[str, ...], str] | None,
) -> list[str]:
    """Keep only verified performer names from sitemap <video:tag>, dropping generic category tags."""
    out: list[str] = []
    seen: set[str] = set()
    for t in raw_tags:
        nm = t.strip()
        if not nm:
            continue
        low = nm.lower()
        if low in NON_MODEL_CATEGORY_TAGS or low in _COMMON_SINGLE_WORDS or low in seen:
            continue
        if known_models and low in known_models:
            seen.add(low)
            out.append(nm)
            continue
        if model_index:
            toks = tuple(re.findall(r"[a-z0-9]+", low))
            if toks and toks in model_index:
                canon = model_index[toks]
                if canon.lower() not in seen:
                    seen.add(canon.lower())
                    out.append(canon)
    return out


def _load_known_models(session: requests.Session, model_sitemaps: list[str]) -> set[str]:
    """Fetch model sitemaps sequentially (avoids 429 rate limits) to get canonical model names."""
    known: set[str] = set()
    for u in model_sitemaps:
        try:
            xml = _fetch_xml(session, u)
        except Exception as exc:
            print(f"[!] Failed model sitemap {u}: {exc}", flush=True)
            continue
        for m in LOC_RE.finditer(xml):
            loc = html_lib.unescape(m.group(1).strip())
            q = parse_qs(urlparse(loc).query).get("q", [""])[0].strip()
            if q and q.lower() not in NON_MODEL_CATEGORY_TAGS:
                known.add(q.lower())
    return known



YJ_CARD_RE = re.compile(r'<div class="video-thumb"[^>]*>.*?<span class="views">', re.S)
YJ_HREF_RE = re.compile(r'href="(/videos/[^"]+\.html)"')
YJ_TITLE_RE = re.compile(r'class="agego-content-title[^"]*">([^<]+)</a>')
YJ_THUMB_RE = re.compile(r'data-original="(//[^"]+)"')
YJ_DUR_RE = re.compile(r'<span class="time">.*?(\d+:\d+(?::\d+)?)</span>', re.S)
YJ_TS_RE = re.compile(r"/[0-9a-f]{32}(\d{10})-")


def _fetch_youjizz_page(page_num: int) -> tuple[int, list[dict]]:
    """Fetch a single youjizz.com/newest-clips/<page>.html and parse all 24 video cards."""
    url = f"https://www.youjizz.com/newest-clips/{page_num}.html"
    html_txt = ""
    for attempt in range(4):
        try:
            r = requests.get(url, headers={"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"}, timeout=20)
            if r.status_code == 200 and "video-thumb" in r.text:
                html_txt = r.text
                break
            if r.status_code == 429:
                time.sleep(5 * (attempt + 1))
                continue
            if r.status_code == 404:
                return page_num, []
        except Exception:
            pass
        try:
            from curl_cffi import requests as cffi_req
            cr = cffi_req.get(url, impersonate="chrome", timeout=20)
            if cr.status_code == 200 and "video-thumb" in cr.text:
                html_txt = cr.text
                break
            if cr.status_code == 404:
                return page_num, []
        except Exception:
            pass
        time.sleep(1.5 * (attempt + 1))

    if not html_txt:
        return page_num, []

    cards: list[dict] = []
    for c_html in YJ_CARD_RE.findall(html_txt):
        um = YJ_HREF_RE.search(c_html)
        if not um:
            continue
        full_url = "https://www.youjizz.com" + html_lib.unescape(um.group(1).strip())
        tm = YJ_TITLE_RE.search(c_html)
        title = html_lib.unescape(tm.group(1).strip()) if tm else _title_from_url(full_url)
        im = YJ_THUMB_RE.search(c_html)
        thumb = ("https:" + html_lib.unescape(im.group(1).strip())) if im else ""
        dm = YJ_DUR_RE.search(c_html)
        dur_str = _parse_iso_or_clock_duration(dm.group(1)) if dm else ""
        tsm = YJ_TS_RE.search(thumb)
        iso = ""
        if tsm:
            try:
                iso = datetime.fromtimestamp(int(tsm.group(1)), timezone.utc).strftime("%Y-%m-%d")
            except Exception:
                iso = ""
        sid_m = re.search(r"-(\d+)\.html$", full_url)
        cards.append({
            "no": 0,
            "title": title,
            "url": full_url,
            "scene_id": sid_m.group(1) if sid_m else "",
            "upload_date": _format_upload_date(iso) if iso else "",
            "lastmod": iso,
            "duration": dur_str,
            "host": "youjizz.com",
            "subsite": "youjizz.com",
            "models": [],
            "thumbnail": thumb,
        })
    return page_num, cards


def _collect_youjizz(
    name: str,
    min_date: str,
    max_date: str,
    max_per_site: int,
    include_terms: list[str],
    exclude_terms: list[str],
    english_only: bool,
    model_index: dict[tuple[str, ...], str] | None = None,
    npz_path: Path | None = None,
    npz_face: bool = False,
    npz_limit: int = 500,
    npz_min_sim: float | None = None,
    npz_all: bool = False,
    max_pages: int = 5000,
) -> tuple[str, int, int]:
    """Fast paginated card collector for youjizz.com/newest-clips/<page>.html.
    Extracts title, thumbnail, duration, AND exact Unix-timestamp upload_date directly from listing cards!
    """
    records_by_url = _load_existing(name, min_date, english_only)
    before = len(records_by_url)
    page_cap = max_pages
    if max_per_site > 0:
        page_cap = min(page_cap, max(5, (max_per_site // 20) + 10))
    batch_size = 16
    empty_batches = 0

    for start_pg in range(1, page_cap + 1, batch_size):
        batch_pages = list(range(start_pg, min(page_cap + 1, start_pg + batch_size)))
        with ThreadPoolExecutor(max_workers=12) as pool:
            batch_res = list(pool.map(_fetch_youjizz_page, batch_pages))

        batch_cards = 0
        batch_newest_iso = ""
        batch_new_added = 0
        for _pg, cards in sorted(batch_res, key=lambda x: x[0]):
            batch_cards += len(cards)
            for rec in cards:
                lm = rec.get("lastmod", "")
                if lm and lm > batch_newest_iso:
                    batch_newest_iso = lm
                u = rec["url"]
                existing_rec = records_by_url.get(u)
                if existing_rec is not None:
                    for fk in ("thumbnail", "duration", "upload_date", "lastmod"):
                        if rec.get(fk) and not existing_rec.get(fk):
                            existing_rec[fk] = rec[fk]
                    continue
                if not _passes_filters(u, rec["title"], lm, min_date, max_date, include_terms, exclude_terms, english_only):
                    continue
                records_by_url[u] = rec
                batch_new_added += 1
                if max_per_site and (len(records_by_url) - before) >= max_per_site:
                    break
            if max_per_site and (len(records_by_url) - before) >= max_per_site:
                break

        end_pg = batch_pages[-1]
        if end_pg % 80 < batch_size or end_pg == page_cap or batch_cards == 0:
            print(
                f"    {name}: page {end_pg}/{page_cap} | total={len(records_by_url):,} (+{len(records_by_url)-before:,} new, latest_batch_date={batch_newest_iso or '?'})",
                flush=True,
            )

        if max_per_site and (len(records_by_url) - before) >= max_per_site:
            break
        if batch_cards == 0:
            empty_batches += 1
            if empty_batches >= 2:
                break
        else:
            empty_batches = 0
        # Stop cleanly once an entire batch of newest-clips pages is older than min_date
        if min_date and batch_newest_iso and batch_newest_iso < min_date:
            break

    ordered = sorted(records_by_url.values(), key=lambda r: (r.get("lastmod", ""), r.get("url", "")), reverse=True)
    npz_scope_date = "" if npz_all else min_date
    db_matched, face_matched = _run_model_fallbacks(
        ordered,
        model_index=model_index or {},
        npz_path=npz_path,
        npz_face=npz_face,
        npz_limit=npz_limit,
        npz_min_sim=npz_min_sim,
        npz_min_date=npz_scope_date,
        label=name,
    )
    for idx, rec in enumerate(ordered, start=1):
        rec["no"] = idx
    written = _write_split_json(name, ordered)
    added = len(ordered) - before
    files_note = ", ".join(p.name for p in written) if written else "none"
    db_note = f", model_db=+{db_matched:,}" if db_matched else ""
    face_note = f", npz_face=+{face_matched:,}" if face_matched else ""
    print(f"[OK] {name}: total={len(ordered):,} (+{added:,} new{db_note}{face_note}) -> {files_note}", flush=True)
    return name, len(ordered), added


def _collect_site(
    name: str,
    index_url: str,
    min_date: str,
    max_date: str,
    max_child_sitemaps: int,
    max_per_site: int,
    include_terms: list[str],
    exclude_terms: list[str],
    english_only: bool,
    enrich_pages: bool = False,
    enrich_limit: int = 500,
    model_index: dict[tuple[str, ...], str] | None = None,
    npz_path: Path | None = None,
    npz_face: bool = False,
    npz_limit: int = 500,
    npz_min_sim: float | None = None,
    npz_all: bool = False,
) -> tuple[str, int, int]:
    if name.lower() == "youjizz.com":
        return _collect_youjizz(
            name=name,
            min_date=min_date,
            max_date=max_date,
            max_per_site=max_per_site,
            include_terms=include_terms,
            exclude_terms=exclude_terms,
            english_only=english_only,
            model_index=model_index,
            npz_path=npz_path,
            npz_face=npz_face,
            npz_limit=npz_limit,
            npz_min_sim=npz_min_sim,
            npz_all=npz_all,
        )
    session = requests.Session()
    records_by_url = _load_existing(name, min_date, english_only)
    before = len(records_by_url)
    touched_urls: list[str] = []

    # Recursive BFS expansion: handles 1-level, 2-level, and 3-level nested <sitemapindex> + &amp; in <loc>
    queue: deque[str] = deque([index_url])
    visited_sitemaps: set[str] = set()
    leaf_sitemaps: list[str] = []
    model_sitemaps: list[str] = []
    known_models: set[str] = set()
    processed_leaf_sitemaps = 0

    def _process_leaf_xml(xml: str) -> None:
        nonlocal processed_leaf_sitemaps
        processed_leaf_sitemaps += 1
        for m in URL_BLOCK_RE.finditer(xml):
            block = m.group(1)
            loc_m = LOC_RE.search(block)
            if not loc_m:
                continue
            lm_m = LASTMOD_RE.search(block)
            pub_m = PUB_DATE_RE.search(block)
            lm = (pub_m.group(1) if pub_m else "") or (lm_m.group(1) if lm_m else "")
            u = html_lib.unescape(loc_m.group(1).strip())
            if not _is_video_url(u, name):
                continue
            existing_rec = records_by_url.get(u)
            if existing_rec is not None and existing_rec.get("thumbnail") and existing_rec.get("duration") and existing_rec.get("models"):
                continue
            vt_m = VIDEO_TITLE_RE.search(block)
            title = html_lib.unescape(vt_m.group(1).strip()) if vt_m and vt_m.group(1).strip() else _title_from_url(u)
            if existing_rec is None and not _passes_filters(u, title, lm, min_date, max_date, include_terms, exclude_terms, english_only):
                continue
            dur_m = VIDEO_DUR_RE.search(block)
            dur_str = dur_m.group(1).strip() if dur_m else ""
            cloc_m = VIDEO_CONTENT_RE.search(block)
            content_url = html_lib.unescape(cloc_m.group(1).strip()) if cloc_m else ""
            raw_tags = [html_lib.unescape(t.strip()) for t in VIDEO_TAG_RE.findall(block) if t.strip()]
            tags = _filter_tags_to_models(raw_tags, known_models, model_index) if (known_models or model_index) else []
            if not tags and known_models:
                seen_m: set[str] = set()
                for cat_raw in VIDEO_CAT_RE.findall(block):
                    for part in html_lib.unescape(cat_raw).split(","):
                        nm = part.strip()
                        low = nm.lower()
                        if nm and low in known_models and low not in seen_m:
                            seen_m.add(low)
                            tags.append(nm)
            imgs = _extract_images(block)
            thumb = imgs[0] if imgs else ""
            if existing_rec is not None:
                if thumb and not existing_rec.get("thumbnail"):
                    existing_rec["thumbnail"] = thumb
                if dur_str and not existing_rec.get("duration"):
                    existing_rec["duration"] = dur_str
                if content_url and not existing_rec.get("content_url"):
                    existing_rec["content_url"] = content_url
                if tags and not existing_rec.get("models"):
                    existing_rec["models"] = tags
                if lm and not existing_rec.get("upload_date"):
                    existing_rec["upload_date"] = _format_upload_date(lm)
                    existing_rec["lastmod"] = lm
                continue
            sid_m = re.search(r"/(\d{4,})/", u) or re.search(r"-(\d{4,})(?:/|$)", u)
            rec = {
                "no": 0,
                "title": title,
                "url": u,
                "scene_id": sid_m.group(1) if sid_m else "",
                "upload_date": _format_upload_date(lm) if lm else "",
                "lastmod": lm,
                "duration": dur_str,
                "host": name,
                "subsite": name,
                "models": tags,
                "thumbnail": thumb,
            }
            if content_url:
                rec["content_url"] = content_url
            records_by_url[u] = rec
            touched_urls.append(u)
            if max_per_site and (len(records_by_url) - before) >= max_per_site:
                break

    # Step 1: expand sitemapindex levels to collect leaf video sitemaps (and model sitemaps if present)
    while queue:
        sm_url = queue.popleft()
        if sm_url in visited_sitemaps:
            continue
        visited_sitemaps.add(sm_url)

        try:
            xml = _fetch_xml(session, sm_url)
        except Exception as exc:
            if sm_url == index_url:
                print(f"[!] {name}: failed to fetch {index_url} ({exc})", flush=True)
            continue

        if "<sitemapindex" in xml.lower():
            children: list[str] = []
            for m in SITEMAP_BLOCK_RE.finditer(xml):
                block = m.group(1)
                loc_m = LOC_RE.search(block)
                if not loc_m:
                    continue
                loc_url = html_lib.unescape(loc_m.group(1).strip())
                if "sitemap_models" in loc_url.lower() and loc_url not in model_sitemaps:
                    model_sitemaps.append(loc_url)
                if not _is_video_sitemap(loc_url, name):
                    continue
                lm_m = LASTMOD_RE.search(block)
                lm = lm_m.group(1) if lm_m else ""
                if min_date and lm and lm < min_date:
                    continue
                if loc_url not in visited_sitemaps:
                    children.append(loc_url)
            vid_only = [u for u in children if any(k in u.lower() for k in ("video", "movie", "post-sitemap", "vids"))]
            if vid_only:
                children = vid_only
            if max_child_sitemaps > 0 and len(children) > max_child_sitemaps:
                half = max_child_sitemaps // 2
                children = children[:half] + children[-(max_child_sitemaps - half):]
            if children and all("sitemap" in c.lower() for c in children) and len(children) > 10:
                leaf_sitemaps.extend(children)
            else:
                for c_url in children:
                    queue.append(c_url)
            continue

        if model_sitemaps and not known_models:
            known_models = _load_known_models(session, model_sitemaps)
            print(f"[+] {name}: loaded {len(known_models):,} known models from {len(model_sitemaps)} model sitemaps", flush=True)
        _process_leaf_xml(xml)
        if max_per_site and (len(records_by_url) - before) >= max_per_site:
            break
        if max_child_sitemaps > 0 and processed_leaf_sitemaps >= max_child_sitemaps:
            break

    # Step 2: fetch leaf video sitemaps sequentially with keep-alive session (avoids 429 rate limits)
    if leaf_sitemaps:
        if model_sitemaps and not known_models:
            known_models = _load_known_models(session, model_sitemaps)
            print(f"[+] {name}: loaded {len(known_models):,} known models from {len(model_sitemaps)} model sitemaps", flush=True)
        if max_child_sitemaps > 0:
            leaf_sitemaps = leaf_sitemaps[:max_child_sitemaps]
        total_leaves = len(leaf_sitemaps)
        failed_leaves = 0

        for idx, u in enumerate(leaf_sitemaps, start=1):
            try:
                xml = _fetch_xml(session, u)
                _process_leaf_xml(xml)
            except Exception as exc:
                failed_leaves += 1
                print(f"[!] {name}: failed {u} ({exc})", flush=True)
            if idx % 25 == 0 or idx == total_leaves:
                with_models = sum(1 for r in records_by_url.values() if r.get("models"))
                print(f"    {name}: {idx}/{total_leaves} sitemaps ({len(records_by_url):,} urls, {with_models:,} with models, {failed_leaves} failed)", flush=True)
            if max_per_site and (len(records_by_url) - before) >= max_per_site:
                break

    # Optional direct-page enrichment for records missing thumbnail, duration, or models
    enriched_count = 0
    if enrich_pages:
        cand_urls = touched_urls if min_date else list(records_by_url.keys())
        to_enrich = [
            records_by_url[u]
            for u in cand_urls
            if u in records_by_url
            and (not records_by_url[u].get("thumbnail") or not records_by_url[u].get("duration") or not records_by_url[u].get("models"))
        ]
        if enrich_limit > 0:
            to_enrich = to_enrich[:enrich_limit]
        if to_enrich:
            with ThreadPoolExecutor(max_workers=12) as epool:
                enriched_count = sum(1 for ok in epool.map(_enrich_record_from_page, to_enrich) if ok)

    # Sort newest first
    ordered = sorted(records_by_url.values(), key=lambda r: (r.get("lastmod", ""), r.get("url", "")), reverse=True)

    # Tier 2 (model.json n-gram title matching) & Tier 3 (.npz thumbnail face matching)
    # By default, Tier-3 face matching is scoped to lastmod >= min_date (latest current dates)
    # unless --npz-all is explicitly passed for a manual full-archive run.
    npz_scope_date = "" if npz_all else min_date
    db_matched, face_matched = _run_model_fallbacks(
        ordered,
        model_index=model_index or {},
        npz_path=npz_path,
        npz_face=npz_face,
        npz_limit=npz_limit,
        npz_min_sim=npz_min_sim,
        npz_min_date=npz_scope_date,
        label=name,
    )

    for idx, rec in enumerate(ordered, start=1):
        rec["no"] = idx

    written = _write_split_json(name, ordered)
    added = len(ordered) - before
    files_note = ", ".join(p.name for p in written) if written else "none"
    enrich_note = f", enriched={enriched_count:,}" if enrich_pages else ""
    db_note = f", model_db=+{db_matched:,}" if db_matched else ""
    face_note = f", npz_face=+{face_matched:,}" if face_matched else ""
    print(f"[OK] {name}: total={len(ordered):,} (+{added:,} new{enrich_note}{db_note}{face_note}) -> {files_note}", flush=True)
    return name, len(ordered), added


def _split_csv(val: str) -> list[str]:
    return [x.strip().lower() for x in (val or "").split(",") if x.strip()]


def _parse_site_range(spec: str, total: int) -> set[int]:
    """Parse 1-based site range like '1-3', '4-8', '1,3,5', or '1-3,7' into 0-based indices."""
    idxs: set[int] = set()
    for part in (spec or "").split(","):
        p = part.strip()
        if not p:
            continue
        if "-" in p:
            a_s, b_s = p.split("-", 1)
            if a_s.strip().isdigit() and b_s.strip().isdigit():
                a, b = int(a_s.strip()), int(b_s.strip())
                lo, hi = min(a, b), max(a, b)
                for n in range(lo, hi + 1):
                    if 1 <= n <= total:
                        idxs.add(n - 1)
        elif p.isdigit():
            n = int(p)
            if 1 <= n <= total:
                idxs.add(n - 1)
    return idxs


def main() -> int:
    parser = argparse.ArgumentParser(description="Fetch daily sitemaps into dailysitemap/*.json with filtering")
    parser.add_argument("--min-date", default=MIN_DATE, help="Minimum YYYY-MM-DD lastmod date (default: empty = all dates)")
    parser.add_argument("--max-date", default="", help="Optional maximum YYYY-MM-DD lastmod date (empty = continuous future dates)")
    parser.add_argument("--today-only", action="store_true", help="Only fetch URLs with lastmod >= today's UTC date (used by daily cron)")
    parser.add_argument("--sites", default="", help="Comma-separated sites to include (empty = all)")
    parser.add_argument("--site-range", default="", help="1-based site index range or list (e.g. '1-3', '4-8', '1,3,5')")
    parser.add_argument("--exclude-sites", default="", help="Comma-separated sites to skip")
    parser.add_argument("--include", default="", help="Comma-separated keywords/studios/models to include (e.g. brazzers,naughty america)")
    parser.add_argument("--exclude", default="", help="Comma-separated keywords to exclude (e.g. gay,trans,hentai)")
    parser.add_argument("--all-languages", action="store_true", help="Keep non-English language mirrors (/de/, /es/, /fr/, etc.)")
    parser.add_argument("--max-child-sitemaps", type=int, default=0, help="Max child sitemaps per site index (0 = unlimited)")
    parser.add_argument("--max-per-site", type=int, default=0, help="Optional cap on new URLs per site (0 = unlimited)")
    parser.add_argument("--workers", type=int, default=4, help="Parallel site workers (default: 4)")
    parser.add_argument("--enrich-pages", action="store_true", help="Directly fetch new video pages to fill missing thumbnail, duration, models, upload_date")
    parser.add_argument("--no-enrich-pages", action="store_true", help="Disable automatic direct-page enrichment on --min-date/--today-only runs")
    parser.add_argument("--enrich-limit", type=int, default=500, help="Max new/incomplete video pages to enrich per site (default: 500; 0 = unlimited)")
    parser.add_argument("--model-db", default="", help="Path to model.json database for Tier-2 title matching (auto-detected if omitted)")
    parser.add_argument("--no-model-db", action="store_true", help="Disable Tier-2 model.json title matching")
    parser.add_argument("--npz-face", action="store_true", help="Enable Tier-3 512-d ArcFace .npz thumbnail face matching for records still missing models")
    parser.add_argument("--npz-all", action="store_true", help="Manual override: run Tier-3 .npz face matching across ALL dates (not just --min-date latest records)")
    parser.add_argument("--no-npz-face", action="store_true", help="Disable Tier-3 .npz thumbnail face matching")
    parser.add_argument("--npz-path", default="", help="Path to pornstars_db_embeddings.npz (auto-detected if omitted)")
    parser.add_argument("--npz-limit", type=int, default=500, help="Max unmatched thumbnails to face-match per site (default: 500; 0 = unlimited)")
    parser.add_argument("--npz-min-sim", type=float, default=None, help="Minimum cosine similarity for .npz face matching (default: 0.40)")
    parser.add_argument("--match-json", default="", help="Run Tier-2 (model.json) + Tier-3 (.npz face) directly on an existing JSON file and update it in place")
    args = parser.parse_args()

    if args.today_only:
        args.min_date = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    enrich_pages = (args.enrich_pages or bool(args.min_date)) and not args.no_enrich_pages

    model_db_path = None if args.no_model_db else _resolve_model_db_path(args.model_db)
    model_index = load_model_matcher(model_db_path) if model_db_path else {}
    if model_index:
        print(f"[+] Loaded {len(model_index):,} n-gram model entries from {model_db_path}", flush=True)

    npz_path = None if args.no_npz_face else _resolve_npz_path(args.npz_path)
    npz_face = (args.npz_face or args.npz_all or bool(args.min_date)) and not args.no_npz_face and (npz_path is not None)

    if args.match_json:
        target_path = Path(args.match_json)
        if not target_path.is_file():
            print(f"[!] File not found: {target_path}", flush=True)
            return 1
        records: list[dict] = []
        with target_path.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if "{" not in line:
                    continue
                try:
                    records.append(json.loads(line.strip().rstrip(",")))
                except Exception:
                    continue
        db_m, face_m = _run_model_fallbacks(
            records,
            model_index=model_index,
            npz_path=npz_path,
            npz_face=bool(args.npz_face and not args.no_npz_face and npz_path is not None),
            npz_limit=args.npz_limit,
            npz_min_sim=args.npz_min_sim,
            label=target_path.name,
        )
        with target_path.open("wb") as fh:
            fh.write(b"[\n")
            for idx, r in enumerate(records):
                if idx:
                    fh.write(b",\n")
                fh.write(json.dumps(r, ensure_ascii=False).encode("utf-8"))
            fh.write(b"\n]\n")
        total_with = sum(1 for r in records if r.get("models"))
        print(f"[DONE] {target_path}: {total_with:,}/{len(records):,} now have models (model_db=+{db_m:,}, npz_face=+{face_m:,})", flush=True)
        return 0

    inc_sites = set(_split_csv(args.sites))
    exc_sites = set(_split_csv(args.exclude_sites))
    range_idxs = _parse_site_range(args.site_range, len(DAILY_SITEMAP_SOURCES))
    include_terms = _split_csv(args.include)
    exclude_terms = _split_csv(args.exclude)
    english_only = not args.all_languages

    sources = [
        (name, url)
        for idx, (name, url) in enumerate(DAILY_SITEMAP_SOURCES)
        if (not inc_sites or name.lower() in inc_sites)
        and (not range_idxs or idx in range_idxs)
        and name.lower() not in exc_sites
    ]

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    print(
        f"[+] Fetching daily sitemaps ({len(sources)} site(s), lastmod >= {args.min_date}"
        + (f", <= {args.max_date}" if args.max_date else "")
        + (f", include={include_terms}" if include_terms else "")
        + (f", exclude={exclude_terms}" if exclude_terms else "")
        + f", english_only={english_only}) into {OUT_DIR}...\n",
        flush=True,
    )

    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futs = [
            pool.submit(
                _collect_site,
                name,
                url,
                args.min_date,
                args.max_date,
                args.max_child_sitemaps,
                args.max_per_site,
                include_terms,
                exclude_terms,
                english_only,
                enrich_pages,
                args.enrich_limit,
                model_index,
                npz_path,
                npz_face,
                args.npz_limit,
                args.npz_min_sim,
                args.npz_all,
            )
            for name, url in sources
        ]
        results = [f.result() for f in futs]

    total_all = sum(r[1] for r in results)
    added_all = sum(r[2] for r in results)
    print(f"\n[+] Done: {total_all:,} total URLs across {len(results)} sites (+{added_all:,} new).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
