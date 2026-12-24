#!/usr/bin/env python3
"""Daily sitemap XML collector (>= 2026-12-01 continuously).

Fetches daily-updated sitemaps into dailysitemap/<site>.json in videofinder.py-compatible format.
Only keeps URLs with <lastmod> >= 2026-12-01 (1 December 2026 onward).
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import gzip
import json
import re
from pathlib import Path
from urllib.parse import unquote, urlparse
import requests

MIN_DATE = "2026-12-01"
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
VIDEO_TITLE_RE = re.compile(r"<video:title>\s*(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?\s*</video:title>", re.S | re.I)


def _fetch_xml(session: requests.Session, url: str) -> str:
    r = session.get(url, headers=HDRS, timeout=25, allow_redirects=True)
    r.raise_for_status()
    raw = r.content
    if url.lower().endswith(".gz") or raw[:2] == b"\x1f\x8b":
        try:
            raw = gzip.decompress(raw)
        except Exception:
            pass
    return raw.decode("utf-8", errors="replace")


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


def _is_video_url(url: str) -> bool:
    low = url.lower()
    if any(skip in low for skip in ("/tag/", "/tags/", "/category/", "/categories/", "/models/", "/pornstar/", "/search/", "/page/", "/login", "/register")):
        return False
    return True


def _load_existing(path: Path) -> dict[str, dict]:
    existing: dict[str, dict] = {}
    if not path.is_file():
        return existing
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if "{" not in line:
                continue
            try:
                rec = json.loads(line.strip().rstrip(","))
                u = rec.get("url")
                if u and str(rec.get("lastmod") or "") >= MIN_DATE:
                    existing[u] = rec
            except Exception:
                continue
    return existing


def _collect_site(name: str, index_url: str, min_date: str, max_child_sitemaps: int, max_per_site: int) -> tuple[str, int, int]:
    session = requests.Session()
    out_path = OUT_DIR / f"{name}.json"
    records_by_url = _load_existing(out_path)
    before = len(records_by_url)

    try:
        root_xml = _fetch_xml(session, index_url)
    except Exception as exc:
        print(f"[!] {name}: failed to fetch {index_url} ({exc})", flush=True)
        return name, before, 0

    child_urls: list[str] = []
    if "<sitemapindex" in root_xml.lower():
        for m in SITEMAP_BLOCK_RE.finditer(root_xml):
            block = m.group(1)
            loc_m = LOC_RE.search(block)
            if not loc_m:
                continue
            lm_m = LASTMOD_RE.search(block)
            lm = lm_m.group(1) if lm_m else ""
            # Only follow child sitemaps updated >= min_date (or without lastmod)
            if lm and lm < min_date:
                continue
            child_urls.append(loc_m.group(1).strip())
        # Prefer newest/most recent sitemaps (often at start or end)
        if len(child_urls) > max_child_sitemaps:
            half = max_child_sitemaps // 2
            child_urls = child_urls[:half] + child_urls[-(max_child_sitemaps - half):]
    else:
        child_urls = [index_url]

    for sm_url in child_urls:
        if max_per_site and (len(records_by_url) - before) >= max_per_site:
            break
        try:
            xml = root_xml if sm_url == index_url else _fetch_xml(session, sm_url)
        except Exception:
            continue
        for m in URL_BLOCK_RE.finditer(xml):
            block = m.group(1)
            loc_m = LOC_RE.search(block)
            lm_m = LASTMOD_RE.search(block)
            if not loc_m or not lm_m:
                continue
            lm = lm_m.group(1)
            if lm < min_date:
                continue
            u = loc_m.group(1).strip()
            if not _is_video_url(u) or u in records_by_url:
                continue
            vt_m = VIDEO_TITLE_RE.search(block)
            title = vt_m.group(1).strip() if vt_m and vt_m.group(1).strip() else _title_from_url(u)
            records_by_url[u] = {
                "no": 0,
                "title": title,
                "url": u,
                "upload_date": _format_upload_date(lm),
                "lastmod": lm,
                "host": name,
            }
            if max_per_site and (len(records_by_url) - before) >= max_per_site:
                break

    # Sort newest first and write clean one-record-per-line JSON
    ordered = sorted(records_by_url.values(), key=lambda r: (r.get("lastmod", ""), r.get("url", "")), reverse=True)
    for idx, rec in enumerate(ordered, start=1):
        rec["no"] = idx

    if ordered:
        with out_path.open("w", encoding="utf-8") as fh:
            fh.write("[\n")
            fh.write(",\n".join(json.dumps(r, ensure_ascii=False) for r in ordered))
            fh.write("\n]\n")

    added = len(ordered) - before
    print(f"[OK] {name}: total={len(ordered):,} (+{added:,} new, >= {min_date})", flush=True)
    return name, len(ordered), added


def main() -> int:
    parser = argparse.ArgumentParser(description="Fetch daily sitemaps (>= 2026-12-01) into dailysitemap/*.json")
    parser.add_argument("--min-date", default=MIN_DATE, help=f"Minimum YYYY-MM-DD lastmod date (default: {MIN_DATE})")
    parser.add_argument("--max-child-sitemaps", type=int, default=20, help="Max child sitemaps per site index (default: 20)")
    parser.add_argument("--max-per-site", type=int, default=0, help="Optional cap on new URLs per site (0 = unlimited)")
    parser.add_argument("--workers", type=int, default=4, help="Parallel site workers (default: 4)")
    args = parser.parse_args()

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    print(f"[+] Fetching daily sitemaps (lastmod >= {args.min_date}) into {OUT_DIR}...\n", flush=True)

    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futs = [
            pool.submit(_collect_site, name, url, args.min_date, args.max_child_sitemaps, args.max_per_site)
            for name, url in DAILY_SITEMAP_SOURCES
        ]
        results = [f.result() for f in futs]

    total_all = sum(r[1] for r in results)
    added_all = sum(r[2] for r in results)
    print(f"\n[+] Done: {total_all:,} total URLs across {len(results)} sites (+{added_all:,} new).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
