#!/usr/bin/env python3
"""Daily sitemap XML collector (>= 2026-12-01 continuously).

Fetches daily-updated sitemaps into dailysitemap/<site>.json in videofinder.py-compatible format.
Only keeps URLs with <lastmod> >= 2026-12-01 (1 December 2026 onward).
"""
from __future__ import annotations

import argparse
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import gzip
import hashlib
import html as html_lib
import json
import random
import re
import string
import time
from pathlib import Path
from urllib.parse import unquote, urljoin, urlparse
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
    for attempt in range(3):
        try:
            r = session.get(url, headers=HDRS, timeout=30, allow_redirects=True)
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
            if attempt < 2:
                time.sleep(1.0 * (attempt + 1))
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
) -> tuple[str, int, int]:
    session = requests.Session()
    records_by_url = _load_existing(name, min_date, english_only)
    before = len(records_by_url)
    touched_urls: list[str] = []

    # Recursive BFS expansion: handles 1-level, 2-level, and 3-level nested <sitemapindex> + &amp; in <loc>
    queue: deque[str] = deque([index_url])
    visited_sitemaps: set[str] = set()
    processed_leaf_sitemaps = 0

    while queue:
        if max_per_site and (len(records_by_url) - before) >= max_per_site:
            break
        if max_child_sitemaps > 0 and processed_leaf_sitemaps >= max_child_sitemaps:
            break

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
                if not _is_video_sitemap(loc_url, name):
                    continue
                lm_m = LASTMOD_RE.search(block)
                lm = lm_m.group(1) if lm_m else ""
                if min_date and lm and lm < min_date:
                    continue
                if loc_url not in visited_sitemaps:
                    children.append(loc_url)
            vid_only = [u for u in children if any(k in u.lower() for k in ("video", "movie", "post-sitemap"))]
            if vid_only:
                children = vid_only
            if max_child_sitemaps > 0 and len(children) > max_child_sitemaps:
                half = max_child_sitemaps // 2
                children = children[:half] + children[-(max_child_sitemaps - half):]
            for c_url in children:
                queue.append(c_url)
            continue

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
            if existing_rec is not None and existing_rec.get("thumbnail") and existing_rec.get("duration"):
                continue
            vt_m = VIDEO_TITLE_RE.search(block)
            title = html_lib.unescape(vt_m.group(1).strip()) if vt_m and vt_m.group(1).strip() else _title_from_url(u)
            if existing_rec is None and not _passes_filters(u, title, lm, min_date, max_date, include_terms, exclude_terms, english_only):
                continue
            dur_m = VIDEO_DUR_RE.search(block)
            dur_str = dur_m.group(1).strip() if dur_m else ""
            cloc_m = VIDEO_CONTENT_RE.search(block)
            content_url = html_lib.unescape(cloc_m.group(1).strip()) if cloc_m else ""
            tags = [html_lib.unescape(t.strip()) for t in VIDEO_TAG_RE.findall(block) if t.strip()]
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

    # Sort newest first and write clean JSON (auto-splitting if > 95 MiB)
    ordered = sorted(records_by_url.values(), key=lambda r: (r.get("lastmod", ""), r.get("url", "")), reverse=True)
    for idx, rec in enumerate(ordered, start=1):
        rec["no"] = idx

    written = _write_split_json(name, ordered)
    added = len(ordered) - before
    files_note = ", ".join(p.name for p in written) if written else "none"
    enrich_note = f", enriched={enriched_count:,}" if enrich_pages else ""
    print(f"[OK] {name}: total={len(ordered):,} (+{added:,} new{enrich_note}) -> {files_note}", flush=True)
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
    args = parser.parse_args()

    if args.today_only:
        args.min_date = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    enrich_pages = (args.enrich_pages or bool(args.min_date)) and not args.no_enrich_pages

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
