"""
adultupdater.py — Mainstream 42-Studio Latest & Upcoming Video Updater

Combines:
  1. ThePornDB API (https://api.theporndb.net/scenes) for all 42 mainstream studios
     - Uses permanent cdn.theporndb.net background.large posters (avoids expired signed URLs)
     - Supports latest releases, future/upcoming releases, or both
  2. Official RSS Feed parser (--rss <url> or built-in Dorcel Club RSS)
  3. Generic sitemap.xml / sitemapindex parser (--sitemap <url>)

Pure Python 3 standard library — zero pip installs required.

Usage examples:
  python adultupdater.py --list
  python adultupdater.py --mode upcoming --sites all
  python adultupdater.py --mode latest --sites vixen,brazzers,blacked --limit 10
  python adultupdater.py --mode all --sites 1,2,3 --output updates.json
  python adultupdater.py --rss https://www.dorcelclub.com/en/rss.xml
  python adultupdater.py --sitemap https://example.com/sitemap.xml
"""

from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

TPDB_API = "https://api.theporndb.net"
TPDB_KEY = "PtiKfhDr8QiUS0DkaRkMp52vhtJWfwX6hZKCdsHe44d21535"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# 42 Mainstream Studios: (serial, key, display_name, tpdb_param_type, tpdb_param_value, official_url)
STUDIOS: list[tuple[int, str, str, str, str, str]] = [
    (1, "brazzers", "Brazzers", "site", "brazzers-exxtra", "https://www.brazzers.com/videos"),
    (2, "vixen", "Vixen", "site_id", "3372", "https://www.vixen.com/videos"),
    (3, "blacked", "Blacked", "site_id", "200", "https://www.blacked.com/videos"),
    (4, "blackedraw", "Blacked Raw", "site", "blacked-raw", "https://www.blackedraw.com/videos"),
    (5, "tushy", "Tushy", "site_id", "3417", "https://www.tushy.com/videos"),
    (6, "tushyraw", "Tushy Raw", "site", "tushy-raw", "https://www.tushyraw.com/videos"),
    (7, "deeper", "Deeper", "site_id", "3373", "https://www.deeper.com/videos"),
    (8, "slayed", "Slayed", "site", "slayed", "https://www.slayed.com/videos"),
    (9, "milfy", "MILFY", "site", "milfy", "https://www.milfy.com/videos"),
    (10, "wifey", "WIFEY", "site", "wifey", "https://www.wifey.com/videos"),
    (11, "realitykings", "Reality Kings", "site", "rk-prime", "https://www.realitykings.com/"),
    (12, "naughtyamerica", "Naughty America", "site", "naughty-office", "https://www.naughtyamerica.com/new-porn-videos"),
    (13, "bangbros", "Bang Bros", "site", "bangbus", "https://www.bangbros.com/videos"),
    (14, "evilangel", "Evil Angel", "site", "evil-angel", "https://www.evilangel.com/en/movies"),
    (15, "julesjordan", "Jules Jordan", "site", "jules-jordan", "https://www.julesjordan.com/trial/categories/movies.html"),
    (16, "puretaboo", "Pure Taboo", "site", "pure-taboo", "https://www.puretaboo.com/en/videos"),
    (17, "girlsway", "Girlsway", "site", "girlsway", "https://www.girlsway.com/en/videos"),
    (18, "dorcelclub", "Dorcel Club", "site", "dorcel-club", "https://www.dorcelclub.com/en/"),
    (19, "metart", "MetArt", "site", "metart", "https://www.metart.com/movies"),
    (20, "sexart", "SexArt", "site", "sexart", "https://www.sexart.com/movies"),
    (21, "xart", "X-Art", "site", "x-art", "https://www.x-art.com/videos/"),
    (22, "nubilefilms", "Nubile Films", "site", "nubile-films", "https://nubilefilms.com/video/gallery"),
    (23, "nubilesporn", "Nubiles Porn", "site", "nubiles-porn", "https://nubiles-porn.com/video/recent"),
    (24, "momsteachsex", "Moms Teach Sex", "site", "moms-teach-sex", "https://momsteachsex.com/video/gallery"),
    (25, "girlsonlyporn", "Girls Only Porn", "site", "girls-only-porn", "https://girlsonlyporn.com/video/recent"),
    (26, "nfbusty", "NF Busty", "site", "nf-busty", "https://nfbusty.com/video/recent"),
    (27, "hotcrazymess", "Hot Crazy Mess", "site", "hot-crazy-mess", "https://hotcrazymess.com/video/recent"),
    (28, "thatsitcomshow", "That Sitcom Show", "site", "that-sitcom-show", "https://thatsitcomshow.com/video/recent"),
    (29, "sislovesme", "Sis Loves Me", "site", "sis-loves-me", "https://www.sislovesme.com/movies"),
    (30, "familystrokes", "Family Strokes", "site", "family-strokes", "https://www.familystrokes.com/movies"),
    (31, "myfamilypies", "My Family Pies", "site", "my-family-pies", "https://www.myfamilypies.com/movies"),
    (32, "propertysex", "Property Sex", "site", "property-sex", "https://www.propertysex.com/scenes"),
    (33, "faketaxi", "Fake Taxi", "site", "fake-taxi", "https://www.faketaxi.com/"),
    (34, "publicagent", "Public Agent", "site", "public-agent", "https://www.publicagent.com/"),
    (35, "fakehub", "FakeHub Originals", "site", "fake-hub-originals", "https://www.fakehub.com/scenes"),
    (36, "trueanal", "True Anal", "site", "true-anal", "https://tour.trueanal.com/scenes"),
    (37, "allanal", "All Anal", "site", "all-anal", "https://tour.allanal.com/scenes"),
    (38, "sweetsinner", "Sweet Sinner", "site", "sweet-sinner", "https://www.sweetsinner.com/en/videos"),
    (39, "hardx", "Hard X", "site", "hardx", "https://www.hardx.com/en/movies"),
    (40, "eroticax", "Erotica X", "site", "erotica-x", "https://www.eroticax.com/en/movies"),
    (41, "mofos", "Mofos", "site", "mofos", "https://www.mofos.com/scenes"),
    (42, "digitalplayground", "Digital Playground", "site", "digital-playground", "https://www.digitalplayground.com/scenes"),
]

DEFAULT_RSS_FEEDS = {
    "dorcelclub": "https://www.dorcelclub.com/en/rss.xml",
}

# Active flagship sub-sites for parent networks so daily/today releases are never missed
NETWORK_FLAGSHIPS: dict[str, list[str]] = {
    "naughtyamerica": [
        "my-friends-hot-girl",
        "my-friends-hot-mom",
        "my-sisters-hot-friend",
        "my-first-sex-teacher",
        "naughty-office",
        "dirty-wives-club",
        "ass-masterpiece",
        "big-cock-bully",
    ],
    "brazzers": ["brazzers-exxtra", "zz-series", "big-tits-at-work", "real-wife-stories"],
    "realitykings": ["rk-prime", "milf-hunter", "moms-bang-teens", "we-live-together"],
    "bangbros": ["bangbus", "bang-bros-clips", "monsters-of-cock", "ass-parade"],
}


def format_duration(seconds: Any) -> str:
    try:
        sec = int(seconds or 0)
    except (TypeError, ValueError):
        return ""
    if sec <= 0:
        return ""
    hours, rem = divmod(sec, 3600)
    mins, s = divmod(rem, 60)
    if hours > 0:
        return f"{hours}h {mins:02d}m {s:02d}s"
    return f"{mins}m {s:02d}s" if s else f"{mins} min"


def _load_proxies() -> list[str]:
    """Read PROXIES env var: host:port:user:pass entries, one per line or comma-separated."""
    proxies: list[str] = []
    for entry in re.split(r"[\s,]+", os.environ.get("PROXIES", "")):
        parts = entry.split(":", 3)
        if len(parts) != 4:
            continue
        host, port, user, password = parts
        user, password = (urllib.parse.quote(v, safe="") for v in (user, password))
        proxies.append(f"http://{user}:{password}@{host}:{port}")
    return proxies


PROXIES = _load_proxies()
PROXY_TRIES = 3  # max proxies tried per request
RETRY_STATUSES = {403, 407, 408, 429, 500, 502, 503, 504, 520, 521, 522, 523, 524}
_proxy_index = 0


def _routes() -> list[str | None]:
    """Direct connection first, then the next few proxies in rotation."""
    global _proxy_index
    count = min(PROXY_TRIES, len(PROXIES))
    picked = [PROXIES[(_proxy_index + i) % len(PROXIES)] for i in range(count)]
    if PROXIES:
        _proxy_index = (_proxy_index + 1) % len(PROXIES)
    return [None, *picked]


def _log_retry(url: str, proxy: str | None, reason: object) -> None:
    via = proxy.rsplit("@", 1)[-1] if proxy else "direct"  # never log credentials
    host = urllib.parse.urlparse(url).netloc
    print(f"  [retry] {host} failed via {via} ({type(reason).__name__ if isinstance(reason, Exception) else reason})", flush=True)


def urlopen_text(req: urllib.request.Request, timeout: int = 20) -> str:
    routes = _routes()
    # ThePornDB limits by API key, so a 429 there is handled by backoff, not by switching IP
    retry_on = RETRY_STATUSES - {429} if req.full_url.startswith(TPDB_API) else RETRY_STATUSES
    for i, proxy in enumerate(routes):
        last = i == len(routes) - 1
        # a fresh Request each time: urllib modifies the object when a proxy is set
        attempt = urllib.request.Request(req.full_url, data=req.data, headers=dict(req.header_items()), method=req.get_method())
        handlers = [urllib.request.ProxyHandler({"http": proxy, "https": proxy})] if proxy else []
        try:
            with urllib.request.build_opener(*handlers).open(attempt, timeout=timeout) as resp:
                return resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            if last or exc.code not in retry_on:
                raise
            _log_retry(req.full_url, proxy, f"HTTP {exc.code}")
        except Exception as exc:
            if last:
                raise
            _log_retry(req.full_url, proxy, exc)
    raise RuntimeError("unreachable")


def cffi_get(url: str, headers: dict[str, str] | None = None, timeout: int = 20) -> Any:
    """curl_cffi GET with the same direct-then-proxy fallback."""
    routes = _routes()
    for i, proxy in enumerate(routes):
        last = i == len(routes) - 1
        try:
            sess = cffi_requests.Session(impersonate="chrome")
            kwargs = {"proxies": {"http": proxy, "https": proxy}} if proxy else {}
            r = sess.get(url, headers=headers, timeout=timeout, **kwargs)
        except Exception as exc:
            if last:
                raise
            _log_retry(url, proxy, exc)
            continue
        if last or r.status_code not in RETRY_STATUSES:
            return r
        _log_retry(url, proxy, f"HTTP {r.status_code}")


def http_get_text(url: str, headers: dict[str, str] | None = None, timeout: int = 20) -> str:
    hdrs = {"User-Agent": UA, "Accept": "*/*"}
    if headers:
        hdrs.update(headers)
    return urlopen_text(urllib.request.Request(url, headers=hdrs), timeout=timeout)


def tpdb_get_scenes(param_key: str, param_val: str, per_page: int = 10, page: int = 1) -> list[dict[str, Any]]:
    per_page = max(1, min(int(per_page), 25))  # TPDB caps per_page at 25
    qs = urllib.parse.urlencode({param_key: param_val, "per_page": per_page, "page": page})
    url = f"{TPDB_API}/scenes?{qs}"
    headers = {
        "Authorization": f"Bearer {TPDB_KEY}",
        "Accept": "application/json",
        "User-Agent": "adultupdater/1.0",
    }
    for attempt, wait in enumerate((5, 15, 30, None)):
        try:
            body = http_get_text(url, headers=headers, timeout=20)
            payload = json.loads(body)
            return payload.get("data") or []
        except urllib.error.HTTPError as exc:
            if exc.code == 429 and wait is not None:
                ra = exc.headers.get("Retry-After", "") if exc.headers else ""
                sleep_s = max(wait, int(ra) + 1) if ra.isdigit() else wait
                print(f"  [rate-limit] 429 for {param_val}, waiting {sleep_s}s...", flush=True)
                time.sleep(sleep_s)
                continue
            print(f"  [warn] TPDB HTTP {exc.code} for {param_val}", flush=True)
            return []
        except Exception as exc:
            if attempt == 0 and wait is not None:
                time.sleep(2)
                continue
            print(f"  [warn] TPDB error for {param_val}: {exc}", flush=True)
            return []
    return []


try:
    from bs4 import BeautifulSoup
    from curl_cffi import requests as cffi_requests
except ImportError:
    BeautifulSoup = None
    cffi_requests = None

NA_LIVE_URL = "https://www.naughtyamerica.com/new-porn-videos"

# All 9 Vixen Media Group sites (from vixen (1).py): direct _next/data/<buildId>/videos.json
VIXEN_NEXT_SITES: dict[str, tuple[str, str, str]] = {
    "vixen": ("Vixen", "https://www.vixen.com", "Cp8fNsieRdJx4oM24DfKY"),
    "blacked": ("Blacked", "https://www.blacked.com", "MkzUeKWY2F4TRuYoGoVSe"),
    "blackedraw": ("Blacked Raw", "https://www.blackedraw.com", "km2Dm_0tkZbvz7DNg7j4z"),
    "tushy": ("Tushy", "https://www.tushy.com", "VAzTOsz6kFlwfB89Wc8N9"),
    "tushyraw": ("Tushy Raw", "https://www.tushyraw.com", "wJeBsTCV8iMjqt24tm82L"),
    "deeper": ("Deeper", "https://www.deeper.com", "6rUA9PGYNZBRrazRwxEfH"),
    "slayed": ("Slayed", "https://www.slayed.com", "1xduAq6J8zfc_7uE78S79"),
    "milfy": ("MILFY", "https://www.milfy.com", "mqY8GhheH_9RwuOr7l8MF"),
    "wifey": ("WIFEY", "https://www.wifey.com", "XCWHhPHB3MUahO_wWuKpD"),
}


def _vixen_pick_thumb(images_obj: dict[str, Any] | None) -> str:
    if not isinstance(images_obj, dict):
        return ""
    listing = images_obj.get("listing")
    if not isinstance(listing, list) or not listing:
        return ""
    chosen = None
    for img in listing:
        if not isinstance(img, dict):
            continue
        w = img.get("width") or 0
        h = img.get("height") or 0
        src = str(img.get("src") or "")
        if "mainLandscape" in src or w > h:
            chosen = img
            break
    if chosen is None:
        chosen = listing[0] if isinstance(listing[0], dict) else {}
    webp = chosen.get("webp") if isinstance(chosen.get("webp"), dict) else {}
    if webp.get("src"):
        return str(webp["src"])
    if chosen.get("src"):
        return str(chosen["src"])
    highdpi = chosen.get("highdpi") if isinstance(chosen.get("highdpi"), dict) else {}
    return str(highdpi.get("double") or "")


P1_TOUR_SITES: dict[str, tuple[str, str]] = {
    "brazzers": ("Brazzers", "https://www.brazzers.com"),
    "realitykings": ("Reality Kings", "https://www.realitykings.com"),
    "bangbros": ("Bang Bros", "https://www.bangbros.com"),
    "propertysex": ("Property Sex", "https://www.propertysex.com"),
    "faketaxi": ("Fake Taxi", "https://www.faketaxi.com"),
    "publicagent": ("Public Agent", "https://www.publicagent.com"),
    "fakehub": ("FakeHub Originals", "https://www.fakehub.com"),
    "mofos": ("Mofos", "https://www.mofos.com"),
    "digitalplayground": ("Digital Playground", "https://www.digitalplayground.com"),
}


def fetch_p1_tour_live(site_key: str, today_str: str, limit: int = 24) -> list[dict[str, Any]]:
    """Direct Project1 / Aylo official tour API fetcher (Brazzers, Reality Kings, Bang Bros, etc.)."""
    cfg = P1_TOUR_SITES.get(site_key)
    if not cfg:
        return []
    label, origin = cfg
    try:
        page_html = http_get_text(origin + "/", timeout=20)
        m = re.search(r'"instanceToken"\s*:\s*"([^"]+)"', page_html) or re.search(r'"jwt"\s*:\s*"([^"]+)"', page_html)
        if not m:
            return []
        tok = m.group(1)
        api_url = (
            f"https://site-api.project1service.com/v2/releases"
            f"?type=scene&limit={max(1, min(limit, 50))}&offset=0&orderBy=-dateReleased"
        )
        body = http_get_text(
            api_url,
            headers={"instance": tok, "Origin": origin, "Referer": origin + "/", "Accept": "application/json"},
            timeout=20,
        )
        rows = (json.loads(body)).get("result") or []
    except Exception as exc:
        print(f"  [warn] P1 live fetch failed for {site_key}: {exc}", flush=True)
        return []

    out: list[dict[str, Any]] = []
    for s in rows:
        sid = s.get("id")
        title = html.unescape(str(s.get("title") or "").strip())
        if not sid or not title:
            continue
        slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
        release_date = str(s.get("dateReleased") or "").strip()[:10]
        is_upcoming = bool(release_date and release_date > today_str)
        actors = [
            str(a.get("name") or "").strip()
            for a in (s.get("actors") or [])
            if isinstance(a, dict) and str(a.get("name") or "").strip()
        ]
        poster = ""
        images = s.get("images") or {}
        if isinstance(images, dict):
            poster_obj = images.get("poster") or images.get("cover") or {}
            if isinstance(poster_obj, dict):
                # Prefer landscape/large jpeg
                for grp in poster_obj.values():
                    if isinstance(grp, dict):
                        for sz in ("xl", "lg", "md", "sm"):
                            u = (grp.get(sz) or {}).get("url") if isinstance(grp.get(sz), dict) else ""
                            if u:
                                poster = str(u)
                                break
                    if poster:
                        break
        dur_sec = 0
        if str(s.get("duration") or "").isdigit():
            dur_sec = int(s["duration"])
        out.append({
            "title": title,
            "url": f"{origin}/video/{sid}/{slug}",
            "studio": label,
            "models": actors,
            "poster_image": poster,
            "video_length": format_duration(dur_sec),
            "duration_seconds": dur_sec,
            "release_date": release_date,
            "status": "upcoming" if is_upcoming else "released",
            "source": f"{origin.replace('https://www.', '')}_direct",
        })
    return out


ANAL_TOUR_SITES: dict[str, tuple[str, str]] = {
    "trueanal": ("True Anal", "https://tour.trueanal.com"),
    "allanal": ("All Anal", "https://tour.allanal.com"),
}

METART_SITES: dict[str, tuple[str, str]] = {
    "metart": ("MetArt", "https://www.metart.com"),
    "sexart": ("SexArt", "https://www.sexart.com"),
}

TEAMSKEET_SITES: dict[str, tuple[str, str]] = {
    "sislovesme": ("Sis Loves Me", "https://www.sislovesme.com"),
    "familystrokes": ("Family Strokes", "https://www.familystrokes.com"),
    "myfamilypies": ("My Family Pies", "https://www.myfamilypies.com"),
}


GAMMA_SITES: dict[str, tuple[str, str, str, str]] = {
    "evilangel": ("Evil Angel", "https://www.evilangel.com/en/movies", "https://www.evilangel.com", ""),
    "girlsway": ("Girlsway", "https://www.puretaboo.com/en/videos", "https://www.girlsway.com", "sitename:girlsway"),
    "puretaboo": ("Pure Taboo", "https://www.puretaboo.com/en/videos", "https://www.puretaboo.com", "sitename:puretaboo"),
    "eroticax": ("Erotica X", "https://www.eroticax.com/en/movies", "https://www.eroticax.com", "sitename:eroticax"),
    "hardx": ("Hard X", "https://www.eroticax.com/en/movies", "https://www.hardx.com", "sitename:hardx"),
    "sweetsinner": ("Sweet Sinner", "https://www.puretaboo.com/en/videos", "https://www.sweetsinner.com", "sitename:sweetsinner"),
}
_GAMMA_KEY_CACHE: dict[str, tuple[str, str]] = {}


def fetch_gamma_live(site_key: str, today_str: str, limit: int = 15) -> list[dict[str, Any]]:
    """Direct Gamma / AdultTime Algolia fetcher for Evil Angel, Girlsway, Pure Taboo, Erotica X, Hard X, Sweet Sinner."""
    cfg = GAMMA_SITES.get(site_key)
    if not cfg:
        return []
    label, key_url, origin, filt = cfg
    try:
        cached = _GAMMA_KEY_CACHE.get(key_url)
        if not cached:
            page_html = http_get_text(key_url, timeout=15)
            app_m = re.search(r'applicationID[\'"]?\s*[:=]\s*[\'"]([A-Z0-9]+)[\'"]', page_html, re.I)
            key_m = re.search(r'apiKey[\'"]?\s*[:=]\s*[\'"]([^\'"]+)[\'"]', page_html, re.I)
            if not key_m:
                return []
            cached = ((app_m.group(1) if app_m else "TSMKFA364Q"), key_m.group(1))
            _GAMMA_KEY_CACHE[key_url] = cached
        app_id, api_key = cached
        params = f"hitsPerPage={max(1, min(limit, 24))}&page=0"
        if filt:
            params += "&filters=" + urllib.parse.quote(filt)
        req = urllib.request.Request(
            f"https://{app_id.lower()}-dsn.algolia.net/1/indexes/all_scenes_latest_desc/query",
            data=json.dumps({"params": params}).encode("utf-8"),
            method="POST",
            headers={
                "Content-Type": "application/json",
                "X-Algolia-Application-Id": app_id,
                "X-Algolia-API-Key": api_key,
                "User-Agent": UA,
            },
        )
        hits = json.loads(urlopen_text(req, timeout=15)).get("hits") or []
    except Exception as exc:
        print(f"  [warn] Gamma fetch failed for {site_key}: {exc}", flush=True)
        return []

    out: list[dict[str, Any]] = []
    for h in hits:
        title = html.unescape(str(h.get("title") or "").strip())
        if not title:
            continue
        clip_id = h.get("clip_id") or h.get("objectID") or ""
        slug = str(h.get("url_title") or re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-"))
        url = f"{origin}/en/video/{slug}/{clip_id}" if clip_id else origin
        release_date = str(h.get("release_date") or "").strip()[:10]
        is_upcoming = bool(release_date and release_date > today_str)
        actors = [
            str(a.get("name") if isinstance(a, dict) else a).strip()
            for a in (h.get("actors") or [])
            if str(a.get("name") if isinstance(a, dict) else a).strip()
        ]
        poster = str(h.get("pictures", {}).get("nsfw", {}).get("top", {}).get("1920x1080") or "") if isinstance(h.get("pictures"), dict) else ""
        if not poster:
            poster = str(h.get("image") or h.get("thumb") or "")
        if poster and poster.startswith("//"):
            poster = "https:" + poster
        dur_sec = int(h.get("length") or 0) if str(h.get("length") or "").isdigit() else 0
        out.append({
            "title": title,
            "url": url,
            "studio": label,
            "models": actors,
            "poster_image": poster,
            "video_length": format_duration(dur_sec),
            "duration_seconds": dur_sec,
            "release_date": release_date,
            "status": "upcoming" if is_upcoming else "released",
            "source": f"{origin.replace('https://www.', '')}_direct",
        })
    return out


def fetch_anal_tour_live(site_key: str, today_str: str, limit: int = 10) -> list[dict[str, Any]]:
    """Direct __NEXT_DATA__ fetcher for tour.trueanal.com and tour.allanal.com."""
    cfg = ANAL_TOUR_SITES.get(site_key)
    if not cfg:
        return []
    label, origin = cfg
    try:
        raw_html = http_get_text(f"{origin}/scenes", headers={"Referer": origin + "/"}, timeout=20)
        m = re.search(r'<script id="__NEXT_DATA__"[^>]*>([\s\S]*?)</script>', raw_html)
        if not m:
            return []
        nd = json.loads(m.group(1))
        pp = (nd.get("props") or {}).get("pageProps") or {}
        scenes = pp.get("scenes") or pp.get("contents") or []
        if isinstance(scenes, dict):
            scenes = scenes.get("data") or []
    except Exception as exc:
        print(f"  [warn] Anal tour fetch failed for {site_key}: {exc}", flush=True)
        return []

    out: list[dict[str, Any]] = []
    for s in scenes:
        if not isinstance(s, dict):
            continue
        title = html.unescape(str(s.get("title") or "").strip())
        slug = str(s.get("slug") or "").strip()
        if not title or not slug:
            continue
        release_date = str(s.get("publish_date") or s.get("date") or "").strip()[:10].replace("/", "-")
        is_upcoming = bool(release_date and release_date > today_str)
        models = [
            str(p.get("name") or "").strip()
            for p in (s.get("models") or s.get("actors") or [])
            if isinstance(p, dict) and str(p.get("name") or "").strip()
        ]
        poster = str(s.get("thumb") or s.get("poster") or s.get("trailer_screencap") or "")
        out.append({
            "title": title,
            "url": f"{origin}/scenes/{slug}",
            "studio": label,
            "models": models,
            "poster_image": poster,
            "video_length": str(s.get("duration") or ""),
            "duration_seconds": 0,
            "release_date": release_date,
            "status": "upcoming" if is_upcoming else "released",
            "source": f"{origin.replace('https://', '')}_direct",
        })
        if len(out) >= limit:
            break
    return out


def fetch_metart_live(site_key: str, today_str: str, limit: int = 24) -> list[dict[str, Any]]:
    """Direct official JSON fetcher for MetArt and SexArt."""
    cfg = METART_SITES.get(site_key)
    if not cfg:
        return []
    label, origin = cfg
    try:
        api_url = f"{origin}/api/movies?galleryType=MOVIE&first={max(1, min(limit, 24))}&page=1&order=DATE&direction=DESC"
        body = http_get_text(api_url, headers={"Accept": "application/json", "Referer": origin + "/movies"}, timeout=20)
        rows = (json.loads(body)).get("galleries") or []
    except Exception as exc:
        print(f"  [warn] MetArt fetch failed for {site_key}: {exc}", flush=True)
        return []

    out: list[dict[str, Any]] = []
    for g in rows:
        if not isinstance(g, dict):
            continue
        title = html.unescape(str(g.get("name") or "").strip())
        path = str(g.get("path") or "").strip()
        if not title or not path:
            continue
        release_date = str(g.get("publishedAt") or "").strip()[:10]
        is_upcoming = bool(release_date and release_date > today_str)
        models = [
            str(m.get("name") or "").strip()
            for m in (g.get("models") or [])
            if isinstance(m, dict) and str(m.get("name") or "").strip()
        ]
        poster = str(g.get("coverCleanImagePath") or g.get("coverImagePath") or "")
        if poster and poster.startswith("/"):
            poster = f"https://cdn.metartnetwork.com{poster}"
        dur_sec = int(g.get("runtime") or 0) if str(g.get("runtime") or "").isdigit() else 0
        out.append({
            "title": title,
            "url": f"{origin}{path}",
            "studio": label,
            "models": models,
            "poster_image": poster,
            "video_length": format_duration(dur_sec),
            "duration_seconds": dur_sec,
            "release_date": release_date,
            "status": "upcoming" if is_upcoming else "released",
            "source": f"{origin.replace('https://www.', '')}_direct",
        })
    return out


def fetch_teamskeet_live(site_key: str, today_str: str, limit: int = 28) -> list[dict[str, Any]]:
    """Direct HTML fetcher for TeamSkeet sites (Sis Loves Me, Family Strokes, My Family Pies)."""
    cfg = TEAMSKEET_SITES.get(site_key)
    if not cfg or BeautifulSoup is None:
        return []
    label, origin = cfg
    try:
        raw_html = http_get_text(f"{origin}/movies", headers={"Referer": origin + "/"}, timeout=20)
        soup = BeautifulSoup(raw_html, "html.parser")
    except Exception as exc:
        print(f"  [warn] TeamSkeet fetch failed for {site_key}: {exc}", flush=True)
        return []

    out: list[dict[str, Any]] = []
    for a in soup.select("a.vcard"):
        href = (a.get("href") or "").strip()
        if not href:
            continue
        scene_url = href if href.startswith("http") else f"{origin}{href}"
        title = html.unescape((a.get("title") or a.get_text(" ", strip=True) or "").strip())
        if not title:
            continue
        img = a.select_one("img")
        poster = ""
        if img:
            poster = (img.get("data-src") or img.get("src") or "").strip()
            if poster.startswith("//"):
                poster = "https:" + poster
        date_m = re.search(r"(\d{4}-\d{2}-\d{2})", a.get_text(" "))
        release_date = date_m.group(1) if date_m else ""
        out.append({
            "title": title,
            "url": scene_url,
            "studio": label,
            "models": [],
            "poster_image": poster,
            "video_length": "",
            "duration_seconds": 0,
            "release_date": release_date,
            "status": "upcoming" if (release_date and release_date > today_str) else "released",
            "source": f"{origin.replace('https://www.', '')}_direct",
        })
        if len(out) >= limit:
            break
    return out


def fetch_vixen_live(site_key: str, today_str: str, limit: int = 12) -> list[dict[str, Any]]:
    """Direct Vixen Media Group Page-1 fetcher (from vixen (1).py) including upcoming releases."""
    cfg = VIXEN_NEXT_SITES.get(site_key)
    if not cfg:
        return []
    label, base_url, fallback_bid = cfg
    videos_url = f"{base_url}/videos"

    def _get(url: str) -> tuple[int, str]:
        if cffi_requests is not None:
            try:
                r = cffi_get(url, headers={"Referer": videos_url})
            except Exception:
                return 0, ""
            return r.status_code, r.text
        try:
            return 200, http_get_text(url, headers={"Referer": videos_url}, timeout=20)
        except urllib.error.HTTPError as exc:
            return exc.code, ""
        except Exception:
            return 0, ""

    edges: list[Any] = []
    detected_bid = ""
    for probe_url in (videos_url, f"{base_url}/"):
        st, raw_html = _get(probe_url)
        if st == 200 and raw_html:
            m = re.search(r'<script id="__NEXT_DATA__"[^>]*>([\s\S]*?)</script>', raw_html)
            if m:
                try:
                    nd = json.loads(m.group(1))
                    detected_bid = nd.get("buildId") or detected_bid
                    pp = (nd.get("props") or {}).get("pageProps") or {}
                    edges = pp.get("edges") or []
                    if edges:
                        break
                except Exception:
                    pass
            if not detected_bid:
                bm = re.search(r'"buildId"\s*:\s*"([^"]+)"', raw_html) or re.search(r"/_next/static/([^/]+)/_buildManifest\.js", raw_html)
                if bm:
                    detected_bid = bm.group(1)

    if not edges:
        for bid in dict.fromkeys([b for b in (detected_bid, fallback_bid) if b]):
            st, body = _get(f"{base_url}/_next/data/{bid}/videos.json")
            if st == 200 and body and body.lstrip().startswith("{"):
                try:
                    data = json.loads(body)
                    edges = ((data.get("pageProps") or {}).get("edges")) or []
                    if edges:
                        break
                except Exception:
                    pass

    out: list[dict[str, Any]] = []
    for edge in edges:
        node = edge.get("node") if isinstance(edge, dict) and "node" in edge else edge
        if not isinstance(node, dict):
            continue
        slug = str(node.get("slug") or "").strip()
        if not slug:
            continue
        release_date = str(node.get("releaseDate") or "").strip()[:10]
        is_upcoming = bool(node.get("isUpcoming")) or (bool(release_date) and release_date > today_str)
        models = [
            str(m.get("name") or "").strip()
            for m in (node.get("modelsSlugged") or [])
            if isinstance(m, dict) and str(m.get("name") or "").strip()
        ]
        out.append({
            "title": html.unescape(str(node.get("title") or "").strip()),
            "url": f"{videos_url}/{slug}",
            "studio": label,
            "models": models,
            "poster_image": _vixen_pick_thumb(node.get("images")),
            "video_length": str(node.get("runLengthFormatted") or "").strip(),
            "duration_seconds": 0,
            "release_date": release_date,
            "status": "upcoming" if is_upcoming else "released",
            "source": f"{base_url.replace('https://www.', '')}_direct",
        })
        if len(out) >= limit:
            break
    return out


def _na_normalize_url(url: str) -> str:
    url = (url or "").strip()
    return "https:" + url if url.startswith("//") else url


def _na_parse_date(date_text: str) -> str:
    txt = (date_text or "").strip()
    if not txt:
        return ""
    for fmt in ("%b %d, %Y", "%B %d, %Y", "%Y-%m-%d"):
        try:
            return dt.datetime.strptime(txt, fmt).date().isoformat()
        except ValueError:
            continue
    return txt


def fetch_naughty_america_live(today_str: str, limit: int = 24) -> list[dict[str, Any]]:
    """Direct Naughty America Page-1 fetcher (from scraper.py) for instant today/latest updates."""
    if BeautifulSoup is None or cffi_requests is None:
        return []
    try:
        resp = cffi_get(NA_LIVE_URL)
        if resp.status_code != 200:
            return []
        raw_html = resp.text
        idx = raw_html.find("scene-grid-item")
        if idx == -1:
            return []
        soup = BeautifulSoup(raw_html[max(0, idx - 64):], "html.parser")
    except Exception as exc:
        print(f"  [warn] Naughty America live fetch failed: {exc}", flush=True)
        return []

    out: list[dict[str, Any]] = []
    for item in soup.select(".scene-grid-item"):
        link = item.select_one("a.contain-img") or item.select_one('a[href*="/scene/"]')
        if not link:
            continue
        scene_url = _na_normalize_url(link.get("href", ""))
        if not scene_url:
            continue

        date_el = item.select_one("p.entry-date")
        raw_date = "".join(date_el.find_all(string=True, recursive=False)).strip() if date_el else ""
        release_date = _na_parse_date(raw_date)

        image_url = ""
        img = item.select_one("img.main-scene-img") or item.select_one("img")
        if img:
            raw = (
                img.get("srcset")
                or img.get("data-srcset")
                or img.get("src")
                or img.get("data-src")
                or ""
            ).strip()
            if raw:
                image_url = _na_normalize_url(raw.split(",")[0].split()[0])
        if not image_url:
            for source in item.select("picture source"):
                srcset = source.get("srcset") or source.get("data-srcset") or ""
                if srcset:
                    tokens = srcset.split(",")[0].split()
                    if tokens:
                        image_url = _na_normalize_url(tokens[0])
                        break

        site_el = item.select_one("a.site-title")
        sub_studio = site_el.get_text(strip=True) if site_el else "Naughty America"
        rt_el = item.select_one("p.scene-runtime")
        runtime = rt_el.get_text(strip=True) if rt_el else ""
        dur_m = re.search(r"(\d+)\s*min", runtime, re.I)
        dur_sec = int(dur_m.group(1)) * 60 if dur_m else 0
        models = [
            a.get_text(strip=True)
            for a in item.select("p.contain-actors a")
            if a.get_text(strip=True)
        ]
        title = html.unescape((link.get("title") or "").strip())
        status = "upcoming" if (release_date and release_date > today_str) else "released"

        out.append({
            "title": title,
            "url": scene_url,
            "studio": f"{sub_studio} (Naughty America)" if sub_studio != "Naughty America" else "Naughty America",
            "models": models,
            "poster_image": image_url,
            "video_length": runtime,
            "duration_seconds": dur_sec,
            "release_date": release_date,
            "status": status,
            "source": "naughtyamerica.com_direct",
        })
        if len(out) >= limit:
            break
    return out


def normalize_tpdb_scene(scene: dict[str, Any], studio_name: str, fallback_url: str, today_str: str) -> dict[str, Any]:
    title = html.unescape(str(scene.get("title") or "").strip())
    models: list[str] = []
    for p in scene.get("performers") or []:
        if isinstance(p, dict):
            name = str(p.get("name") or (p.get("parent") or {}).get("name") or "").strip()
            if name and name not in models:
                models.append(name)

    release_date = str(scene.get("date") or "").strip()[:10]
    bg = scene.get("background") if isinstance(scene.get("background"), dict) else {}
    poster = (
        bg.get("large")
        or bg.get("medium")
        or bg.get("full")
        or scene.get("poster")
        or scene.get("image")
        or ""
    )
    scene_url = str(scene.get("url") or "").strip() or fallback_url
    site_obj = scene.get("site") if isinstance(scene.get("site"), dict) else {}
    studio_label = str(site_obj.get("name") or studio_name).strip()
    status = "upcoming" if (release_date and release_date > today_str) else "released"

    return {
        "title": title,
        "url": scene_url,
        "studio": studio_label,
        "models": models,
        "poster_image": str(poster or ""),
        "video_length": format_duration(scene.get("duration")),
        "duration_seconds": int(scene.get("duration") or 0) if str(scene.get("duration") or "").isdigit() else 0,
        "release_date": release_date,
        "status": status,
        "source": "theporndb_api",
    }


def fetch_rss_feed(rss_url: str, studio_name: str = "RSS Feed", limit: int = 25) -> list[dict[str, Any]]:
    """Parse standard RSS 2.0 / Atom feeds."""
    items: list[dict[str, Any]] = []
    today_str = dt.date.today().isoformat()
    try:
        xml_text = http_get_text(rss_url, headers={"Accept": "application/rss+xml, application/xml, text/xml"}, timeout=20)
        root = ET.fromstring(xml_text)
    except Exception as exc:
        print(f"  [warn] RSS failed ({rss_url}): {exc}", flush=True)
        return []

    for node in root.findall(".//item")[:limit]:
        title = html.unescape((node.findtext("title") or "").strip())
        link = (node.findtext("link") or "").strip()
        pub_date = (node.findtext("pubDate") or "").strip()
        release_date = ""
        m = re.search(r"(\d{1,2})\s+([A-Za-z]{3})\s+(\d{4})", pub_date)
        if m:
            try:
                release_date = dt.datetime.strptime(f"{m.group(1)} {m.group(2)} {m.group(3)}", "%d %b %Y").date().isoformat()
            except ValueError:
                release_date = pub_date
        else:
            release_date = pub_date[:10]

        poster = ""
        enc = node.find("enclosure")
        if enc is not None and enc.attrib.get("url"):
            poster = enc.attrib["url"]
        if not poster:
            desc = node.findtext("description") or ""
            im = re.search(r'<img[^>]+src=["\']([^"\']+)["\']', desc, re.I)
            if im:
                poster = im.group(1)

        items.append({
            "title": title,
            "url": link,
            "studio": studio_name,
            "models": [],
            "poster_image": poster,
            "video_length": "",
            "duration_seconds": 0,
            "release_date": release_date,
            "status": "upcoming" if (release_date and release_date > today_str) else "released",
            "source": f"rss:{rss_url}",
        })
    return items


def fetch_sitemap_xml(sitemap_url: str, limit: int = 25) -> list[dict[str, Any]]:
    """Parse sitemap.xml or sitemapindex to list the newest URLs."""
    results: list[dict[str, Any]] = []
    today_str = dt.date.today().isoformat()
    try:
        xml_text = http_get_text(sitemap_url, headers={"Accept": "application/xml, text/xml"}, timeout=20)
        root = ET.fromstring(xml_text)
    except Exception as exc:
        print(f"  [warn] Sitemap failed ({sitemap_url}): {exc}", flush=True)
        return []

    ns = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    url_nodes = root.findall(".//sm:url", ns) or root.findall(".//url")
    if not url_nodes:
        # Handle sitemapindex (return child sitemap URLs)
        sm_nodes = root.findall(".//sm:sitemap", ns) or root.findall(".//sitemap")
        for node in sm_nodes[:limit]:
            loc = (node.findtext("sm:loc", namespaces=ns) or node.findtext("loc") or "").strip()
            lastmod = (node.findtext("sm:lastmod", namespaces=ns) or node.findtext("lastmod") or "").strip()[:10]
            if loc:
                results.append({
                    "title": loc.rstrip("/").split("/")[-1],
                    "url": loc,
                    "studio": "Sitemap Index",
                    "models": [],
                    "poster_image": "",
                    "video_length": "",
                    "duration_seconds": 0,
                    "release_date": lastmod,
                    "status": "released",
                    "source": f"sitemap:{sitemap_url}",
                })
        return results

    for node in url_nodes[:limit]:
        loc = (node.findtext("sm:loc", namespaces=ns) or node.findtext("loc") or "").strip()
        lastmod = (node.findtext("sm:lastmod", namespaces=ns) or node.findtext("lastmod") or "").strip()[:10]
        if not loc:
            continue
        slug = loc.rstrip("/").split("/")[-1].replace("-", " ").title()
        results.append({
            "title": slug,
            "url": loc,
            "studio": urllib.parse.urlparse(loc).netloc,
            "models": [],
            "poster_image": "",
            "video_length": "",
            "duration_seconds": 0,
            "release_date": lastmod,
            "status": "upcoming" if (lastmod and lastmod > today_str) else "released",
            "source": f"sitemap:{sitemap_url}",
        })
    return results


def select_studios(spec: str) -> list[tuple[int, str, str, str, str, str]]:
    raw = (spec or "all").strip().lower()
    if raw == "all":
        return list(STUDIOS)
    by_num = {str(s[0]): s for s in STUDIOS}
    by_key = {s[1]: s for s in STUDIOS}
    by_name = {s[2].lower(): s for s in STUDIOS}
    chosen: list[tuple[int, str, str, str, str, str]] = []
    seen: set[int] = set()
    for part in raw.split(","):
        tok = part.strip().lower()
        match = by_num.get(tok) or by_key.get(re.sub(r"[^a-z0-9]+", "", tok)) or by_name.get(tok)
        if match and match[0] not in seen:
            chosen.append(match)
            seen.add(match[0])
        elif tok:
            print(f"WARN: unknown studio '{part.strip()}' skipped", flush=True)
    return chosen


def main() -> int:
    ap = argparse.ArgumentParser(description="Fetch latest & upcoming video updates across 42 mainstream studios")
    ap.add_argument("--list", action="store_true", help="List all 42 supported studios and exit")
    ap.add_argument("--sites", default="all", help="all, or comma-separated serials/keys (e.g. 1,2,3 or vixen,brazzers)")
    ap.add_argument("--mode", choices=["from-today", "today", "upcoming", "latest", "all"], default="from-today", help="Default 'from-today' keeps only today's date and future/upcoming updates")
    ap.add_argument("--today", action="store_true", help="Shortcut for --mode today (only today's releases)")
    ap.add_argument("--limit", type=int, default=5, help="Max scenes fetched per studio (1-25, default 5)")
    ap.add_argument("--delay", type=float, default=1.1, help="Seconds between API requests (default 1.1)")
    ap.add_argument("--output", default="adultupdater_output.json", help="Output JSON file path")
    ap.add_argument("--rss", action="append", default=[], help="Optional RSS feed URL to include (repeatable)")
    ap.add_argument("--sitemap", action="append", default=[], help="Optional sitemap.xml URL to include (repeatable)")
    args = ap.parse_args()

    if args.list:
        for num, key, name, _, _, url in STUDIOS:
            print(f"{num:2d}. {name:20s} ({key:17s}) {url}")
        return 0

    selected = select_studios(args.sites)
    if not selected and not args.rss and not args.sitemap:
        print("ERROR: No valid studios or feeds selected.", file=sys.stderr)
        return 1

    today_str = dt.date.today().isoformat()
    mode = "today" if args.today else args.mode
    all_items: list[dict[str, Any]] = []

    print(f"adultupdater.py | mode={mode} | studios={len(selected)} | per_site={args.limit} | today={today_str}", flush=True)

    for idx, (num, key, name, p_key, p_val, official_url) in enumerate(selected, 1):
        print(f"[{idx}/{len(selected)}] Fetching {name}...", flush=True)
        items: list[dict[str, Any]] = []

        # Direct official Naughty America Page-1 logic (from scraper.py) for instant today/latest updates
        if key == "naughtyamerica":
            items = fetch_naughty_america_live(today_str, limit=max(args.limit, 24 if mode in ("today", "from-today") else args.limit))
        # Direct official Vixen Media Group Page-1 logic (from vixen (1).py) including upcoming releases
        elif key in VIXEN_NEXT_SITES:
            items = fetch_vixen_live(key, today_str, limit=max(args.limit, 12 if mode in ("today", "from-today") else args.limit))
        # Direct official Project1 / Aylo API (Brazzers, Reality Kings, Bang Bros, etc.)
        elif key in P1_TOUR_SITES:
            items = fetch_p1_tour_live(key, today_str, limit=max(args.limit, 24 if mode in ("today", "from-today") else args.limit))
        # Direct official Gamma / AdultTime Algolia API (Evil Angel, Girlsway, Pure Taboo, Hard X, Erotica X, Sweet Sinner)
        elif key in GAMMA_SITES:
            items = fetch_gamma_live(key, today_str, limit=max(args.limit, 15 if mode in ("today", "from-today") else args.limit))
        # Direct official True Anal / All Anal (__NEXT_DATA__)
        elif key in ANAL_TOUR_SITES:
            items = fetch_anal_tour_live(key, today_str, limit=max(args.limit, 10))
        # Direct official MetArt / SexArt JSON API
        elif key in METART_SITES:
            items = fetch_metart_live(key, today_str, limit=max(args.limit, 24 if mode in ("today", "from-today") else args.limit))
        # Direct official TeamSkeet HTML
        elif key in TEAMSKEET_SITES:
            items = fetch_teamskeet_live(key, today_str, limit=max(args.limit, 28 if mode in ("today", "from-today") else args.limit))
        # Direct official Dorcel Club RSS first
        elif key in DEFAULT_RSS_FEEDS:
            items = fetch_rss_feed(DEFAULT_RSS_FEEDS[key], studio_name=name, limit=max(args.limit, 24 if mode in ("today", "from-today") else args.limit))

        # Fallback (or all other studios) via ThePornDB API
        if not items:
            flagships = NETWORK_FLAGSHIPS.get(key)
            raw_scenes: list[dict[str, Any]] = []
            if flagships:
                per_sub = max(2, min(args.limit, 5))
                for sub_idx, slug in enumerate(flagships):
                    raw_scenes.extend(tpdb_get_scenes("site", slug, per_page=per_sub, page=1))
                    if sub_idx < len(flagships) - 1 and args.delay > 0:
                        time.sleep(min(args.delay, 0.6))
            else:
                raw_scenes = tpdb_get_scenes(p_key, p_val, per_page=args.limit, page=1)
            items = [normalize_tpdb_scene(s, name, official_url, today_str) for s in raw_scenes]

        # Also check built-in RSS feed if configured (e.g. Dorcel Club) and not already fetched direct
        if key in DEFAULT_RSS_FEEDS and not any(it.get("source", "").startswith("rss:") for it in items):
            rss_items = fetch_rss_feed(DEFAULT_RSS_FEEDS[key], studio_name=name, limit=args.limit)
            items.extend(rss_items)

        if mode == "from-today":
            items = [it for it in items if it["release_date"] and it["release_date"] >= today_str]
        elif mode == "upcoming":
            items = [it for it in items if it["status"] == "upcoming"]
        elif mode == "today":
            items = [it for it in items if it["release_date"] == today_str]
        elif mode == "latest":
            items = [it for it in items if it["status"] == "released"]

        # Sort per-studio newest first and keep up to --limit (except when merging flagships on today/from-today mode)
        items.sort(key=lambda x: x.get("release_date") or "", reverse=True)
        if mode not in ("today", "from-today"):
            items = items[:args.limit]

        all_items.extend(items)
        if idx < len(selected) and args.delay > 0:
            time.sleep(args.delay)

    for rss_url in args.rss:
        print(f"[RSS] Fetching {rss_url}...", flush=True)
        rss_list = fetch_rss_feed(rss_url, limit=args.limit)
        if mode == "from-today":
            rss_list = [it for it in rss_list if it["release_date"] and it["release_date"] >= today_str]
        elif mode == "today":
            rss_list = [it for it in rss_list if it["release_date"] == today_str]
        elif mode == "upcoming":
            rss_list = [it for it in rss_list if it["status"] == "upcoming"]
        all_items.extend(rss_list)

    for sm_url in args.sitemap:
        print(f"[Sitemap] Fetching {sm_url}...", flush=True)
        sm_list = fetch_sitemap_xml(sm_url, limit=args.limit)
        if mode == "from-today":
            sm_list = [it for it in sm_list if it["release_date"] and it["release_date"] >= today_str]
        elif mode == "today":
            sm_list = [it for it in sm_list if it["release_date"] == today_str]
        elif mode == "upcoming":
            sm_list = [it for it in sm_list if it["status"] == "upcoming"]
        all_items.extend(sm_list)

    # Deduplicate by URL and sort newest/upcoming first
    seen_urls: set[str] = set()
    deduped: list[dict[str, Any]] = []
    for it in all_items:
        u = it.get("url") or ""
        sig = u or f"{it.get('studio')}|{it.get('title')}|{it.get('release_date')}"
        if sig in seen_urls:
            continue
        seen_urls.add(sig)
        deduped.append(it)

    deduped.sort(key=lambda x: (x.get("release_date") or "", x.get("studio") or ""), reverse=True)

    out_path = Path(args.output)
    if not out_path.is_absolute():
        # Bare filename -> next to this script; path with folders (e.g. zankabanka/out.json) -> relative to cwd
        if out_path.parent == Path("."):
            out_path = Path(__file__).resolve().parent / out_path
        else:
            out_path = Path.cwd() / out_path
    out_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "mode": mode,
        "today": today_str,
        "studios_checked": len(selected),
        "total_items": len(deduped),
        "upcoming_count": sum(1 for x in deduped if x["status"] == "upcoming"),
        "released_count": sum(1 for x in deduped if x["status"] == "released"),
        "items": deduped,
    }
    out_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")

    print(f"\nSaved {len(deduped)} items ({payload['upcoming_count']} upcoming, {payload['released_count']} released) -> {out_path}", flush=True)
    for it in deduped[:10]:
        models_str = ", ".join(it["models"][:3]) or "N/A"
        dur_str = it["video_length"] or "N/A"
        print(f"  [{it['status'].upper():8s}] {it['release_date'] or 'N/A'} | {it['studio']} | {it['title']} ({models_str}) [{dur_str}]")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
