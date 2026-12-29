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
import html as html_lib
import json
import re
import time
from pathlib import Path
from urllib.parse import unquote, urlparse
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
) -> tuple[str, int, int]:
    session = requests.Session()
    records_by_url = _load_existing(name, min_date, english_only)
    before = len(records_by_url)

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
            if max_per_site and (len(records_by_url) - before) >= max_per_site:
                break

    # Sort newest first and write clean JSON (auto-splitting if > 95 MiB)
    ordered = sorted(records_by_url.values(), key=lambda r: (r.get("lastmod", ""), r.get("url", "")), reverse=True)
    for idx, rec in enumerate(ordered, start=1):
        rec["no"] = idx

    written = _write_split_json(name, ordered)
    added = len(ordered) - before
    files_note = ", ".join(p.name for p in written) if written else "none"
    print(f"[OK] {name}: total={len(ordered):,} (+{added:,} new) -> {files_note}", flush=True)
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
    args = parser.parse_args()

    if args.today_only:
        args.min_date = datetime.now(timezone.utc).strftime("%Y-%m-%d")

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
