import argparse
import base64
import codecs
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import html as html_lib
import json
import os
import random
import re
import shutil
import string
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, urljoin, urlparse, urlunparse
import requests
import yt_dlp
from yt_dlp.extractor.common import InfoExtractor
from yt_dlp.extractor.txxx import decode_base64 as txxx_decode_base64

DEFAULT_WARP_CLI = r"C:\Program Files\Cloudflare\Cloudflare WARP\warp-cli.exe"
VOE_API_KEY = os.getenv("VOE_API_KEY", "K5npPDVzWDk6TVmDXmPnnCuOPVYvFBjA05dqDrBzUW3cnVhOFyvXi28aqer7sM3h")
BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

WARP_MODE_MAP = {
    "DnsOverHttps": "doh",
    "DnsOverTls": "dot",
    "Warp": "warp",
    "WarpWithDnsOverHttps": "warp+doh",
    "WarpWithDnsOverTls": "warp+dot",
    "WarpProxy": "proxy",
    "TunnelOnly": "tunnel_only",
}
TUNNEL_MODES = {"Warp", "WarpWithDnsOverHttps", "WarpWithDnsOverTls", "TunnelOnly"}


def _unpack_all_packer_js(text: str) -> str:
    """Unpack all Dean Edwards eval(function(p,a,c,k,e,d)...) blocks in text."""
    alphabet = "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
    unpacked_chunks: list[str] = []
    pattern = re.compile(
        r"eval\(function\(p,a,c,k,e,[dr]\)\{.*?\}\('(.*?)',(\d+),(\d+),'(.*?)'\.split\('\|'\)",
        re.S,
    )
    for m in pattern.finditer(text):
        payload, radix, _count, symtab = (
            m.group(1),
            int(m.group(2)),
            int(m.group(3)),
            m.group(4).split("|"),
        )

        def _replace(match: re.Match) -> str:
            word = match.group(0)
            try:
                idx = 0
                for ch in word:
                    idx = idx * radix + alphabet.index(ch)
                if idx < len(symtab) and symtab[idx]:
                    return symtab[idx]
            except ValueError:
                pass
            return word

        unpacked_chunks.append(re.sub(r"\b\w+\b", _replace, payload))
    return "\n".join(unpacked_chunks)


# ---------------------------------------------------------------------------
# Reusable Base Extractor for Packed-JS / JWPlayer / VideoJS Embed Hosts
# ---------------------------------------------------------------------------

class _PackedEmbedIE(InfoExtractor):
    """Base extractor for embed hosts that expose .m3u8/.mp4 in raw or packed JS."""

    _EXTRA_URL_PATTERNS: tuple[str, ...] = (
        r'["\'](https?://[^"\'\s<>\\]+\.m3u8[^"\'\s<>\\]*)["\']',
        r'["\'](https?://[^"\'\s<>\\]+\.mp4[^"\'\s<>\\]*)["\']',
        r'file\s*:\s*["\'](https?://[^"\'\s<>\\]+)["\']',
        r'src\s*:\s*["\'](https?://[^"\'\s<>\\]+(?:\.m3u8|\.mp4)[^"\'\s<>\\]*)["\']',
    )

    def _normalize_embed_url(self, url: str) -> str:
        return url

    def _extract_from_embed_html(self, html: str, page_url: str, video_id: str) -> list[dict]:
        unpacked = _unpack_all_packer_js(html)
        blob = unpacked + "\n" + html
        origin = f"{urlparse(page_url).scheme}://{urlparse(page_url).netloc}/"
        stream_headers = {"User-Agent": BROWSER_UA, "Referer": origin, "Origin": origin.rstrip("/")}

        candidates: list[str] = []
        seen: set[str] = set()
        for pat in self._EXTRA_URL_PATTERNS:
            for raw_u in re.findall(pat, blob, re.I):
                u = html_lib.unescape(raw_u).replace("\\/", "/")
                if u.startswith("//"):
                    u = "https:" + u
                if not u.startswith("http") or u in seen:
                    continue
                low = u.lower()
                if any(bad in low for bad in ("/thumb", "preview_", ".jpg", ".png", ".webp", ".vtt", ".srt", "jwplayer", "imasdk")):
                    continue
                seen.add(u)
                candidates.append(u)

        formats: list[dict] = []
        for idx, media_url in enumerate(candidates):
            low = media_url.lower()
            if ".m3u8" in low or "master.txt" in low:
                m3u8_fmts = self._extract_m3u8_formats(
                    media_url,
                    video_id,
                    ext="mp4",
                    m3u8_id=f"hls-{idx}" if idx else "hls",
                    headers=stream_headers,
                    fatal=False,
                )
                for f in m3u8_fmts:
                    f.setdefault("http_headers", {}).update(stream_headers)
                formats.extend(m3u8_fmts)
            elif ".mp4" in low:
                formats.append(
                    {
                        "url": media_url,
                        "format_id": f"mp4-{idx}" if idx else "mp4",
                        "ext": "mp4",
                        "http_headers": stream_headers,
                    }
                )
        return formats

    def _real_extract(self, url: str) -> dict:
        video_id = self._match_id(url)
        embed_url = self._normalize_embed_url(url)
        headers = {"User-Agent": BROWSER_UA, "Accept-Language": "en-US,en;q=0.9"}
        webpage = self._download_webpage(embed_url, video_id, headers=headers)
        title = (
            self._og_search_title(webpage, default=None)
            or self._html_extract_title(webpage)
            or f"{self.IE_NAME}_{video_id}"
        )
        formats = self._extract_from_embed_html(webpage, embed_url, video_id)
        if not formats:
            raise yt_dlp.utils.ExtractorError(f"No playable streams found on {self.IE_NAME}")
        return {"id": hashlib.md5(video_id.encode()).hexdigest()[:12], "title": title, "formats": formats}


# ---------------------------------------------------------------------------
# Embed Hosting Provider Extractors
# ---------------------------------------------------------------------------

class StreamtapeIE(InfoExtractor):
    IE_NAME = "streamtape"
    _VALID_URL = (
        r"https?://(?:www\.)?"
        r"(?:streamtape\.(?:com|to|net|xyz|cc|site)|advtpe\.com|shavetape\.[a-z]+|"
        r"tapepops\.[a-z]+|adblocktape\.[a-z]+|strtape\.cloud|stape\.fun)/[ev]/(?P<id>[A-Za-z0-9]+)"
    )

    def _real_extract(self, url: str) -> dict:
        video_id = self._match_id(url)
        webpage = self._download_webpage(
            url,
            video_id,
            headers={"User-Agent": BROWSER_UA, "Accept-Language": "en-US,en;q=0.9"},
        )
        title = (
            self._og_search_title(webpage, default=None)
            or self._html_extract_title(webpage)
            or f"streamtape_{video_id}"
        )

        m = re.search(
            r"getElementById\(['\"]robotlink['\"]\)\.innerHTML\s*=\s*['\"]([^'\"]+)['\"]\s*\+\s*(?:''\s*\+\s*)?\(['\"]([^'\"]+)['\"]\)((?:\.substring\(\d+\))+)",
            webpage,
        )
        if not m:
            raise yt_dlp.utils.ExtractorError("Could not extract Streamtape video link")

        prefix, tail, subs = m.group(1), m.group(2), m.group(3)
        offset = sum(int(n) for n in re.findall(r"\.substring\((\d+)\)", subs))
        raw_url = prefix + tail[offset:]
        if raw_url.startswith("//"):
            video_url = "https:" + raw_url
        elif raw_url.startswith("/"):
            video_url = "https:/" + raw_url
        else:
            video_url = raw_url
        if "stream=1" not in video_url:
            video_url += "&stream=1"

        return {
            "id": video_id,
            "title": title,
            "formats": [
                {
                    "url": video_url,
                    "format_id": "mp4",
                    "ext": "mp4",
                    "http_headers": {"User-Agent": BROWSER_UA, "Referer": url},
                }
            ],
        }


class VoeIE(InfoExtractor):
    IE_NAME = "voe"
    _VALID_URL = r"https?://(?:www\.)?(?:voe\.sx|voe-unblock\.[a-z]+|loritrainingstate\.com)/(?:e/)?(?P<id>[A-Za-z0-9]+)"

    @staticmethod
    def _decode_voe_blob(blob: str) -> dict:
        s = codecs.decode(blob, "rot_13")
        for tok in ("@$", "^^", "~@", "%?", "*~", "!!", "#&"):
            s = s.replace(tok, "")
        s = base64.b64decode(s + "===").decode("utf-8", "ignore")
        s = "".join(chr(ord(c) - 3) for c in s)[::-1]
        s = base64.b64decode(s + "===").decode("utf-8", "ignore")
        return json.loads(s)

    def _real_extract(self, url: str) -> dict:
        video_id = self._match_id(url)
        headers = {"User-Agent": BROWSER_UA, "Accept-Language": "en-US,en;q=0.9"}
        webpage = self._download_webpage(url, video_id, headers=headers)

        redir = re.search(r"window\.location\.href\s*=\s*['\"](https?://[^'\"]+)['\"]", webpage)
        page_url = url
        if redir:
            page_url = redir.group(1)
            webpage = self._download_webpage(
                page_url,
                video_id,
                note="Following VOE redirect",
                headers=headers,
            )

        title = (
            self._og_search_title(webpage, default=None)
            or self._html_extract_title(webpage)
            or f"voe_{video_id}"
        )

        formats = []
        page_origin = f"{urlparse(page_url).scheme}://{urlparse(page_url).netloc}/"
        stream_headers = {"User-Agent": BROWSER_UA, "Referer": page_origin}

        json_m = re.search(
            r'<script[^>]+type=["\']application/json["\'][^>]*>(.*?)</script>',
            webpage,
            re.S,
        )
        if json_m:
            try:
                arr = json.loads(json_m.group(1).strip())
                if isinstance(arr, list) and arr and isinstance(arr[0], str):
                    data = self._decode_voe_blob(arr[0])
                    if data.get("title"):
                        title = data["title"]
                    hls_url = data.get("source")
                    if hls_url and ".m3u8" in hls_url:
                        m3u8_fmts = self._extract_m3u8_formats(
                            hls_url,
                            video_id,
                            ext="mp4",
                            m3u8_id="hls",
                            headers=stream_headers,
                            fatal=False,
                        )
                        for f in m3u8_fmts:
                            f.setdefault("http_headers", {}).update(stream_headers)
                        formats.extend(m3u8_fmts)
                    direct = data.get("direct_access_url")
                    if direct and direct.startswith("http"):
                        formats.append(
                            {
                                "url": direct,
                                "format_id": "direct",
                                "ext": "mp4",
                                "http_headers": stream_headers,
                            }
                        )
            except Exception:
                pass

        if not formats:
            hls_m = re.search(r"['\"]hls['\"]\s*:\s*['\"]([^'\"]+)['\"]", webpage)
            if hls_m:
                cand = hls_m.group(1)
                if not cand.startswith("http"):
                    try:
                        cand = base64.b64decode(cand + "===").decode("utf-8", "ignore")
                    except Exception:
                        cand = ""
                if cand.startswith("http"):
                    formats.extend(
                        self._extract_m3u8_formats(
                            cand,
                            video_id,
                            ext="mp4",
                            m3u8_id="hls",
                            headers=stream_headers,
                            fatal=False,
                        )
                    )

        if not formats:
            raise yt_dlp.utils.ExtractorError("Could not extract playable streams from VOE")

        return {"id": hashlib.md5(video_id.encode()).hexdigest()[:12], "title": title, "formats": formats}


class DoodIE(InfoExtractor):
    IE_NAME = "dood"
    _VALID_URL = (
        r"https?://(?:www\.)?"
        r"(?:dood\.[a-z]+|doodstream\.[a-z]+|ds2play\.[a-z]+|ds2video\.[a-z]+|"
        r"d000d\.[a-z]+|d0000d\.[a-z]+|d-s\.io|vidply\.[a-z]+|playmogo\.[a-z]+|"
        r"playmongo\.[a-z]+|myvidplay\.[a-z]+)"
        r"/[ed]/(?P<id>[A-Za-z0-9]+)"
    )

    def _real_extract(self, url: str) -> dict:
        video_id = self._match_id(url)
        parsed = urlparse(url)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        headers = {"User-Agent": BROWSER_UA, "Accept-Language": "en-US,en;q=0.9"}
        webpage = self._download_webpage(url, video_id, headers=headers)

        pm = re.search(r"(/pass_md5/[^'\"\s]+)", webpage)
        if not pm:
            raise yt_dlp.utils.ExtractorError("Could not find Dood /pass_md5/ endpoint on page")

        tok_m = re.search(r"token=([A-Za-z0-9]+)", webpage)
        token = tok_m.group(1) if tok_m else ""
        base_stream = self._download_webpage(
            origin + pm.group(1),
            video_id,
            note="Fetching Dood stream token",
            headers={**headers, "Referer": url},
        ).strip()

        rand_pad = "".join(random.choices(string.ascii_letters + string.digits, k=10))
        expiry = int(time.time() * 1000)
        video_url = f"{base_stream}{rand_pad}?token={token}&expiry={expiry}"
        title = (
            self._og_search_title(webpage, default=None)
            or self._html_extract_title(webpage)
            or f"dood_{video_id}"
        )
        return {
            "id": video_id,
            "title": title,
            "formats": [
                {
                    "url": video_url,
                    "format_id": "mp4",
                    "ext": "mp4",
                    "http_headers": {"User-Agent": BROWSER_UA, "Referer": origin + "/"},
                }
            ],
        }


class MixDropIE(InfoExtractor):
    IE_NAME = "mixdrop"
    _VALID_URL = r"https?://(?:www\.)?(?:mixdrop\.[a-z]+|mxdrop\.[a-z]+|mdy48tn97\.com)/[ef]/(?P<id>[A-Za-z0-9]+)"

    def _real_extract(self, url: str) -> dict:
        video_id = self._match_id(url)
        parsed = urlparse(url)
        embed_url = f"{parsed.scheme}://{parsed.netloc}/e/{video_id}"
        headers = {"User-Agent": BROWSER_UA, "Accept-Language": "en-US,en;q=0.9"}
        webpage = self._download_webpage(embed_url, video_id, headers=headers)
        unpacked = _unpack_all_packer_js(webpage)
        blob = unpacked + "\n" + webpage

        m = re.search(r'MDCore\.wurl\s*=\s*["\']([^"\']+)["\']', blob)
        if not m:
            raise yt_dlp.utils.ExtractorError("Could not extract MDCore.wurl from MixDrop")
        video_url = m.group(1)
        if video_url.startswith("//"):
            video_url = "https:" + video_url

        title = (
            self._og_search_title(webpage, default=None)
            or self._html_extract_title(webpage)
            or f"mixdrop_{video_id}"
        )
        return {
            "id": video_id,
            "title": title,
            "formats": [
                {
                    "url": video_url,
                    "format_id": "mp4",
                    "ext": "mp4",
                    "http_headers": {
                        "User-Agent": BROWSER_UA,
                        "Referer": f"{parsed.scheme}://{parsed.netloc}/",
                    },
                }
            ],
        }


class LuluStreamIE(_PackedEmbedIE):
    IE_NAME = "lulustream"
    _VALID_URL = r"https?://(?:www\.)?(?:lulustream\.com|lplaygo\.com|luluvdo\.com|lulu\.st|luluvid\.com)/(?:e/|d/)?(?P<id>[A-Za-z0-9]+)"

    def _normalize_embed_url(self, url: str) -> str:
        p = urlparse(url)
        return f"{p.scheme}://{p.netloc}/e/{self._match_id(url)}"


class StreamWishIE(_PackedEmbedIE):
    IE_NAME = "streamwish"
    _VALID_URL = (
        r"https?://(?:www\.)?"
        r"(?:streamwish\.[a-z]+|vibuxer\.com|hglink\.to|dhcplay\.com|strwish\.com|"
        r"awish\.pro|dwish\.pro|hlswish\.com|embedwish\.com|sfastwish\.com|"
        r"flaswish\.com|cdnwish\.com|wishembed\.pro|filelions\.[a-z]+|"
        r"vidhide\.[a-z]+|earnvids\.[a-z]+|rpmvid\.[a-z]+)/(?:e/|f/|v/|d/)?(?P<id>[A-Za-z0-9]+)"
    )

    def _normalize_embed_url(self, url: str) -> str:
        p = urlparse(url)
        return f"{p.scheme}://{p.netloc}/e/{self._match_id(url)}"


class StreamRubyIE(_PackedEmbedIE):
    IE_NAME = "streamruby"
    _VALID_URL = (
        r"https?://(?:www\.)?(?:streamruby\.com|rubystm\.com|rubyvidhub\.com|stmruby\.com|rubyvid\.com)"
        r"/(?:embed-)?(?P<id>[A-Za-z0-9]+)(?:\.html)?"
    )

    def _normalize_embed_url(self, url: str) -> str:
        p = urlparse(url)
        return f"{p.scheme}://{p.netloc}/embed-{self._match_id(url)}.html"


class VidmolyIE(_PackedEmbedIE):
    IE_NAME = "vidmoly"
    _VALID_URL = r"https?://(?:www\.)?vidmoly\.(?:biz|to|net|me)/(?:embed-|w/)?(?P<id>[A-Za-z0-9]+)(?:\.html)?"

    def _normalize_embed_url(self, url: str) -> str:
        p = urlparse(url)
        return f"{p.scheme}://{p.netloc}/embed-{self._match_id(url)}.html"


class FileMoonIE(_PackedEmbedIE):
    IE_NAME = "filemoon"
    _VALID_URL = r"https?://(?:www\.)?(?:filemoon\.[a-z]+|moonmov\.pro|kerapoxy\.cc)/(?:e/|d/)?(?P<id>[A-Za-z0-9]+)"

    def _normalize_embed_url(self, url: str) -> str:
        p = urlparse(url)
        return f"{p.scheme}://{p.netloc}/e/{self._match_id(url)}"


class GenericEmbedHostIE(_PackedEmbedIE):
    IE_NAME = "embedhost"
    _VALID_URL = (
        r"https?://(?:www\.)?"
        r"(?:savefiles\.com|vids\.st|vidara\.so|streamplay\.to|straemplay\.org|"
        r"bysejikuar\.com|bikebyse\.com|byse\.com|bigwarp\.[a-z]+|upns\.[a-z]+|strp2p\.[a-z]+)"
        r"/(?:e/|embed-)?(?P<id>[A-Za-z0-9_-]+)(?:\.html)?"
    )


# ---------------------------------------------------------------------------
# Adult Tube & Aggregator Site Extractors
# ---------------------------------------------------------------------------

class TxxxNetworkIE(InfoExtractor):
    IE_NAME = "txxx_network"
    _VALID_URL = (
        r"https?://(?:www\.)?"
        r"(?P<host>fullvideosporn\.com|sextu\.com|txxx\.(?:com|tube)|hclips\.com|"
        r"upornia\.com|hotmovs\.com|tubezaur\.com|vjav\.com|voyeurhit\.com|"
        r"tubecup\.(?:com|org)|inporn\.com|privatehomeclips\.com|shemalez\.com|"
        r"manysex\.com|pornzog\.com)"
        r"/(?:(?:[a-z]{2}/)?videos?/(?P<id>\d+)|embed\.php\?id=(?P<embed_id>\d+))"
    )

    def _real_extract(self, url: str) -> dict:
        m = re.match(self._VALID_URL, url)
        host = m.group("host")
        video_id = m.group("id") or m.group("embed_id")
        embed_url = f"https://{host}/embed.php?id={video_id}"
        webpage = self._download_webpage(
            embed_url,
            video_id,
            headers={"User-Agent": BROWSER_UA, "Referer": f"https://{host}/"},
        )

        title_m = re.search(r'title:\s*"([^"]+)"', webpage)
        title = html_lib.unescape(title_m.group(1)) if title_m else f"{host}_{video_id}"

        enc_m = re.search(r"window\.initPlayer\(\{.*?\},\s*'([^']+)'", webpage, re.S)
        if not enc_m:
            raise yt_dlp.utils.ExtractorError(f"Could not locate encoded video data on {host}")

        items = json.loads(txxx_decode_base64(enc_m.group(1)))
        quality_rank = {"_lq": 360, "_hq": 720, "_vhq": 1080}
        formats = []
        for idx, item in enumerate(items):
            enc_url = item.get("video_url")
            if not enc_url:
                continue
            raw_u = txxx_decode_base64(enc_url)
            full_u = urljoin(f"https://{host}", raw_u)
            fmt_label = (item.get("format") or f"fmt_{idx}").replace(".mp4", "")
            formats.append(
                {
                    "url": full_u,
                    "format_id": fmt_label.lstrip("_") or str(idx),
                    "ext": "mp4",
                    "height": quality_rank.get(fmt_label),
                    "http_headers": {"User-Agent": BROWSER_UA, "Referer": embed_url},
                }
            )

        if not formats:
            raise yt_dlp.utils.ExtractorError(f"No playable formats found on {host}")

        return {"id": hashlib.md5(video_id.encode()).hexdigest()[:12], "title": title, "formats": formats}


class TrendyFapIE(InfoExtractor):
    IE_NAME = "trendyfap"
    _VALID_URL = r"https?://(?:www\.)?trendyfap\.com/watch/[^/]+_(?P<id>\d+)\.html"

    def _real_extract(self, url: str) -> dict:
        video_id = self._match_id(url)
        webpage = self._download_webpage(
            url,
            video_id,
            headers={"User-Agent": BROWSER_UA, "Accept-Language": "en-US,en;q=0.9"},
        )
        title = self._og_search_title(webpage, default=None) or self._html_extract_title(webpage) or f"trendyfap_{video_id}"

        raw_urls = re.findall(r"https?://[^\s\"'<>\\]+streamproxy\.php[^\s\"'<>\\]*", webpage, re.I)
        seen = set()
        formats = []
        for raw_u in raw_urls:
            clean_u = html_lib.unescape(raw_u)
            if clean_u in seen:
                continue
            seen.add(clean_u)
            qs = parse_qs(urlparse(clean_u).query)
            q_label = (qs.get("q") or ["mp4"])[0]
            h_match = re.search(r"(\d+)", q_label)
            height = int(h_match.group(1)) if h_match else None
            formats.append(
                {
                    "url": clean_u,
                    "format_id": q_label,
                    "ext": "mp4",
                    "height": height,
                    "http_headers": {"User-Agent": BROWSER_UA, "Referer": url},
                }
            )

        if not formats:
            raise yt_dlp.utils.ExtractorError("No streamproxy video URLs found on trendyfap.com")

        return {"id": hashlib.md5(video_id.encode()).hexdigest()[:12], "title": title, "formats": formats}


class XXVideossIE(InfoExtractor):
    IE_NAME = "xxvideoss"
    _VALID_URL = r"https?://(?:www\.)?xxvideoss\.org/(?P<id>[^/?#]+)/?"

    def _real_extract(self, url: str) -> dict:
        video_id = self._match_id(url)
        webpage = self._download_webpage(
            url,
            video_id,
            headers={"User-Agent": BROWSER_UA, "Accept-Language": "en-US,en;q=0.9"},
        )
        title = self._og_search_title(webpage, default=None) or self._html_extract_title(webpage) or video_id

        iframes = re.findall(r'<iframe[^>]+src=["\']([^"\']+)["\']', webpage, re.I)
        formats = []
        for emb in iframes:
            if not emb.startswith("http"):
                continue
            try:
                emb_html = self._download_webpage(
                    emb,
                    video_id,
                    note=f"Downloading embed {urlparse(emb).netloc}",
                    headers={"User-Agent": BROWSER_UA, "Referer": url},
                )
            except Exception:
                continue

            unpacked = _unpack_all_packer_js(emb_html)
            search_blob = unpacked + "\n" + emb_html
            media_urls = re.findall(r"https?://[^\s\"'<>\\]+(?:\.m3u8|\.mp4)[^\s\"'<>\\]*", search_blob, re.I)
            emb_origin = f"{urlparse(emb).scheme}://{urlparse(emb).netloc}/"
            for mu in media_urls:
                if ".m3u8" in mu.lower():
                    try:
                        m3u8_fmts = self._extract_m3u8_formats(
                            mu,
                            video_id,
                            ext="mp4",
                            m3u8_id="hls",
                            headers={"User-Agent": BROWSER_UA, "Referer": emb_origin},
                            fatal=False,
                        )
                        for f in m3u8_fmts:
                            f.setdefault("http_headers", {}).update({"User-Agent": BROWSER_UA, "Referer": emb_origin})
                        formats.extend(m3u8_fmts)
                    except Exception:
                        pass
                elif ".mp4" in mu.lower():
                    formats.append(
                        {
                            "url": mu,
                            "ext": "mp4",
                            "http_headers": {"User-Agent": BROWSER_UA, "Referer": emb_origin},
                        }
                    )
            if formats:
                break

        if not formats:
            raise yt_dlp.utils.ExtractorError("No playable streams found in xxvideoss.org embeds")

        return {"id": hashlib.md5(video_id.encode()).hexdigest()[:12], "title": title, "formats": formats}


class AllPornStreamIE(InfoExtractor):
    IE_NAME = "allpornstream"
    _VALID_URL = r"https?://(?:www\.)?allpornstream\.com/post/(?P<id>[0-9a-f-]+)(?:/[^/?#]+)?"
    _HOST_PRIORITY = (
        "streamtape", "voe", "mixdrop", "lulustream", "streamwish",
        "streamruby", "vidmoly", "filemoon", "dood", "playmogo",
    )

    def _real_extract(self, url: str) -> dict:
        video_id = self._match_id(url)
        webpage = self._download_webpage(
            url,
            video_id,
            headers={"User-Agent": BROWSER_UA, "Accept-Language": "en-US,en;q=0.9"},
        )
        raw_embeds = list(dict.fromkeys(re.findall(r'embed_?[uU]rl\\?"\s*:\s*\\?"(https?://[^"\\]+)', webpage)))
        if not raw_embeds:
            raise yt_dlp.utils.ExtractorError("No embed URLs found on allpornstream.com post")

        def _rank(u: str) -> int:
            low = u.lower()
            for i, h in enumerate(self._HOST_PRIORITY):
                if h in low:
                    return i
            return len(self._HOST_PRIORITY)

        ordered = sorted(raw_embeds, key=_rank)
        last_err = None
        for emb in ordered:
            try:
                info = self._downloader.extract_info(emb, download=False)
                if info and (info.get("formats") or info.get("url")):
                    return info
            except Exception as exc:
                last_err = exc
        raise yt_dlp.utils.ExtractorError(f"All embeds failed on allpornstream.com: {last_err}")


class PornHD3xIE(InfoExtractor):
    IE_NAME = "pornhd3x"
    _VALID_URL = r"https?://(?:www\d*\.)?(?:pornhd3x|brazzers3x)\.(?:tv|me|com)/movies/(?P<id>[^/?#]+)"
    _COOKIE_SEED = (
        "n1sqcua67bcq9826avrbi6m49vd7shxkn985mhodk06twz87wwxtp3dqiicks2df"
        "yud213k6ygiomq01s94e4tr9v0k887bkyud213k6ygiomq01s94e4tr9v0k887bk"
        "qocxzw39esdyfhvtkpzq9n4e7at4kc6k8sxom08bl4dukp16h09oplu7zov4m5f8"
    )
    _MD5_SALT = "98126avrbi6m49vd7shxkn985"

    def _real_extract(self, url: str) -> dict:
        slug = self._match_id(url)
        webpage = self._download_webpage(
            url,
            slug,
            headers={"User-Agent": BROWSER_UA, "Accept-Language": "en-US,en;q=0.9"},
        )
        title = (
            self._og_search_title(webpage, default=None)
            or self._html_extract_title(webpage)
            or slug
        )

        ep_ids = list(dict.fromkeys(re.findall(r'episode-id=["\']([^"\']+)["\']', webpage)))
        if not ep_ids:
            m_uuid = re.search(r'id=["\']uuid["\'][^>]+value=["\']([^"\']+)["\']', webpage)
            if m_uuid:
                ep_ids = [m_uuid.group(1)]
        if not ep_ids:
            raise yt_dlp.utils.ExtractorError("Could not find episode ID on pornhd3x")

        parsed = urlparse(url)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        formats = []

        for ep_id in ep_ids:
            token = "".join(random.choices(string.ascii_lowercase + string.digits, k=6))
            cookie_name = self._COOKIE_SEED[13:37] + ep_id + self._COOKIE_SEED[40:64]
            self._set_cookie(parsed.netloc, cookie_name, token)
            digest = hashlib.md5((ep_id + token + self._MD5_SALT).encode()).hexdigest()
            api_url = f"{origin}/ajax/get_sources/{ep_id}/{digest}?count=1&mobile=0"
            data = self._download_json(
                api_url,
                ep_id,
                note="Fetching pornhd3x video sources",
                headers={
                    "User-Agent": BROWSER_UA,
                    "Referer": url,
                    "X-Requested-With": "XMLHttpRequest",
                },
                fatal=False,
            )
            if not isinstance(data, dict):
                continue
            for item in data.get("playlist") or []:
                for src in item.get("sources") or []:
                    file_url = src.get("file")
                    if not file_url:
                        continue
                    label = str(src.get("label") or "")
                    h_m = re.search(r"(\d+)", label)
                    height = int(h_m.group(1)) if h_m else None
                    if ".m3u8" in file_url.lower():
                        m3u8_fmts = self._extract_m3u8_formats(
                            file_url,
                            ep_id,
                            ext="mp4",
                            m3u8_id=f"hls-{label}" if label else "hls",
                            headers={"User-Agent": BROWSER_UA},
                            fatal=False,
                        )
                        for f in m3u8_fmts:
                            if height and not f.get("height"):
                                f["height"] = height
                            f.setdefault("http_headers", {})["User-Agent"] = BROWSER_UA
                        formats.extend(m3u8_fmts)
                    else:
                        formats.append(
                            {
                                "url": file_url,
                                "format_id": label or "mp4",
                                "ext": "mp4",
                                "height": height,
                                "http_headers": {"User-Agent": BROWSER_UA},
                            }
                        )
            if formats:
                break

        if not formats:
            raise yt_dlp.utils.ExtractorError("No playable streams returned by pornhd3x")

        return {"id": ep_ids[0], "title": title, "formats": formats}


class PornHoarderIE(InfoExtractor):
    IE_NAME = "pornhoarder"
    _VALID_URL = r"https?://(?:www\.)?pornhoarder\.(?:gd|tv|st|net)/(?:pornvideo/[^/]+/(?P<id>[^/?#]+)|player\.php\?.*)"
    _PLAYER_RE = re.compile(
        r'(?:<iframe[^>]+src=["\']|"embedUrl"\s*:\s*")(https?://[^"\']+player\.php\?[^"\']+)',
        re.IGNORECASE,
    )
    _IFRAME_RE = re.compile(r'<iframe[^>]+src=["\'](https?://[^"\']+)["\']', re.IGNORECASE)

    def _real_extract(self, url: str) -> dict:
        parsed = urlparse(url)
        if parsed.netloc.lower().replace("www.", "") in ("pornhoarder.tv", "pornhoarder.st"):
            fetch_url = urlunparse(parsed._replace(netloc="pornhoarder.gd"))
        else:
            fetch_url = url

        video_id = re.sub(r"[^A-Za-z0-9_-]", "", parsed.path.rstrip("/").split("/")[-1])[:32] or "pornhoarder"
        headers = {"User-Agent": BROWSER_UA, "Accept-Language": "en-US,en;q=0.9"}

        title = None
        if "player.php" in fetch_url:
            player_url = fetch_url
            referer = "https://pornhoarder.gd/"
        else:
            webpage = self._download_webpage(fetch_url, video_id, headers=headers)
            m = self._PLAYER_RE.search(webpage)
            if not m:
                raise yt_dlp.utils.ExtractorError("player.php URL not found on PornHoarder page")
            player_url = m.group(1).replace("\\/", "/")
            title = self._og_search_title(webpage, default=None)
            if title:
                title = re.sub(r"\s*\|\s*PornHoarder\.[a-z]+\s*$", "", title, flags=re.I).strip()
            referer = fetch_url

        p = urlparse(player_url)
        player_html = self._download_webpage(
            player_url,
            video_id,
            note="Resolving PornHoarder embed host",
            data=b"play=",
            headers={
                **headers,
                "Referer": referer,
                "Origin": f"{p.scheme}://{p.netloc}",
                "Content-Type": "application/x-www-form-urlencoded",
            },
        )
        embed_url = None
        for m in self._IFRAME_RE.finditer(player_html):
            cand = m.group(1)
            if "player.php" not in cand:
                embed_url = cand
                break
        if not embed_url:
            raise yt_dlp.utils.ExtractorError("Embed iframe not found in PornHoarder player.php response")

        self.to_screen(f"Resolved PornHoarder embed: {embed_url}")
        return self.url_result(embed_url, video_title=title)


def _kvs_decode_url(video_url: str, license_code: str) -> str:
    """Decode KVS 'function/0/<url>' obfuscated video URLs using license_code."""
    if not video_url.startswith("function/0/"):
        return video_url
    url = video_url[len("function/0/"):]
    parts = url.split("/")
    if len(parts) < 6 or not license_code:
        return url
    hash_str = parts[5]
    if len(hash_str) < 32:
        return url

    # Standard KVS license_code permutation
    lc = re.sub(r"[^1-9]", "1", license_code.replace("$", ""))
    if len(lc) < 16:
        return url
    half = len(lc) // 2
    n = int(lc[:half]) + int(lc[half:])
    digits = [int(ch) for ch in str(n)]
    shifts: list[int] = []
    for i in range(16):
        s = digits[i % len(digits)]
        shifts.append(s)
    # KVS swaps characters in the first 32 chars of the hash
    chars = list(hash_str[:32])
    tail = hash_str[32:]
    indices = []
    for i in range(32):
        acc = i
        for j in range(i, 32):
            acc += shifts[j % len(shifts)]
        indices.append(acc % 32)
    for i in range(31, -1, -1):
        j = indices[i]
        chars[i], chars[j] = chars[j], chars[i]
    parts[5] = "".join(chars) + tail
    return "/".join(parts)


class HQPornerIE(InfoExtractor):
    IE_NAME = "hqporner"
    _VALID_URL = r"https?://(?:www\.)?hqporner\.com/hdporn/(?P<id>[^/?#]+)\.html"

    def _real_extract(self, url: str) -> dict:
        video_id = self._match_id(url)
        headers = {"User-Agent": BROWSER_UA, "Accept-Language": "en-US,en;q=0.9"}
        webpage = self._download_webpage(url, video_id, headers=headers)
        title = (
            self._og_search_title(webpage, default=None)
            or self._html_extract_title(webpage)
            or video_id
        )

        m = re.search(r'<iframe[^>]+src=["\']((?:https?:)?//[^"\']*mydaddy\.cc[^"\']+)["\']', webpage, re.I)
        if not m:
            raise yt_dlp.utils.ExtractorError("Could not find mydaddy.cc player iframe on HQPorner")
        iframe_url = m.group(1)
        if iframe_url.startswith("//"):
            iframe_url = "https:" + iframe_url

        iframe_html = self._download_webpage(
            iframe_url,
            video_id,
            note="Fetching HQPorner player iframe",
            headers={**headers, "Referer": url},
        )
        formats = []
        seen = set()
        for raw_u in re.findall(r'((?:https?:)?//[^"\'\s<>\\]+\.mp4[^"\'\s<>\\]*)', iframe_html, re.I):
            u = "https:" + raw_u if raw_u.startswith("//") else raw_u
            if u in seen:
                continue
            seen.add(u)
            h_m = re.search(r"(\d{3,4})p?\.mp4", u, re.I)
            height = int(h_m.group(1)) if h_m else None
            formats.append(
                {
                    "url": u,
                    "format_id": f"{height}p" if height else "mp4",
                    "ext": "mp4",
                    "height": height,
                    "http_headers": {"User-Agent": BROWSER_UA, "Referer": iframe_url},
                }
            )
        if not formats:
            raise yt_dlp.utils.ExtractorError("No MP4 streams found in HQPorner mydaddy.cc iframe")
        return {"id": hashlib.md5(video_id.encode()).hexdigest()[:12], "title": title, "formats": formats}


class SxyPrnIE(InfoExtractor):
    IE_NAME = "sxyprn"
    _VALID_URL = r"https?://(?:www\.)?sxyprn\.(?:com|net)/post/(?P<id>[A-Za-z0-9]+)\.html"

    @staticmethod
    def _ssut51(s: str) -> int:
        return sum(int(ch) for ch in s if ch.isdigit())

    def _real_extract(self, url: str) -> dict:
        video_id = self._match_id(url)
        parsed = urlparse(url)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        headers = {"User-Agent": BROWSER_UA, "Accept-Language": "en-US,en;q=0.9"}
        webpage = self._download_webpage(url, video_id, headers=headers)
        title = (
            self._og_search_title(webpage, default=None)
            or self._html_extract_title(webpage)
            or video_id
        )

        m = re.search(r"data-vnfo=['\"](\{[^'\"]+\})['\"]", webpage)
        if not m:
            raise yt_dlp.utils.ExtractorError("Could not find data-vnfo on SxyPrn page")
        vnfo = json.loads(html_lib.unescape(m.group(1)))
        formats = []
        for key, val in vnfo.items():
            if not isinstance(val, str):
                continue
            parts = val.split("/")
            if len(parts) < 8:
                continue
            # SxyPrn token transformation
            num = int(parts[5]) - self._ssut51(parts[6]) - self._ssut51(parts[7])
            parts[1] = parts[1] + "8"
            parts[5] = str(num)
            video_url = origin + "/".join(parts)
            formats.append(
                {
                    "url": video_url,
                    "format_id": key,
                    "ext": "mp4",
                    "http_headers": {"User-Agent": BROWSER_UA, "Referer": url},
                }
            )
        if not formats:
            raise yt_dlp.utils.ExtractorError("No playable streams decoded from SxyPrn")
        return {"id": hashlib.md5(video_id.encode()).hexdigest()[:12], "title": title, "formats": formats}


CUSTOM_EXTRACTORS = [
    # Tube & aggregator sites
    TxxxNetworkIE,
    TrendyFapIE,
    XXVideossIE,
    AllPornStreamIE,
    PornHD3xIE,
    PornHoarderIE,
    HQPornerIE,
    SxyPrnIE,
    # Embed hosting providers
    AllPornStreamIE,
    PornHD3xIE,
    PornHoarderIE,
    # Embed hosting providers
    StreamtapeIE,
    VoeIE,
    DoodIE,
    MixDropIE,
    LuluStreamIE,
    StreamWishIE,
    StreamRubyIE,
    VidmolyIE,
    FileMoonIE,
    GenericEmbedHostIE,
]

SUPPORTED_SUMMARY = [
    ("TxxxNetworkIE", "fullvideosporn.com, sextu.com, txxx.com, hclips.com, upornia.com, hotmovs.com, tubezaur.com, vjav.com, voyeurhit.com, tubecup.com, inporn.com, shemalez.com, manysex.com, pornzog.com"),
    ("PornHoarderIE", "pornhoarder.gd, pornhoarder.tv, pornhoarder.st, pornhoarder.net"),
    ("PornHD3xIE", "pornhd3x.tv, pornhd3x.me, brazzers3x.com, brazzers3x.me"),
    ("HQPornerIE", "hqporner.com (via mydaddy.cc)"),
    ("SxyPrnIE", "sxyprn.com, sxyprn.net"),
    ("AllPornStreamIE", "allpornstream.com/post/..."),
    ("XXVideossIE", "xxvideoss.org"),
    ("TrendyFapIE", "trendyfap.com"),
    ("StreamtapeIE", "streamtape.*, advtpe.com, shavetape.*, tapepops.*, adblocktape.*, strtape.cloud, stape.fun"),
    ("VoeIE", "voe.sx, voe-unblock.*, loritrainingstate.com"),
    ("DoodIE", "dood.*, doodstream.*, ds2play.*, ds2video.*, d000d.*, d-s.io, vidply.*, playmogo.*, myvidplay.*"),
    ("MixDropIE", "mixdrop.*, mxdrop.*, mdy48tn97.com"),
    ("LuluStreamIE", "lulustream.com, lplaygo.com, luluvdo.com, lulu.st, luluvid.com"),
    ("StreamWishIE", "streamwish.*, vibuxer.com, hglink.to, dhcplay.com, strwish.com, awish.pro, dwish.pro, hlswish.com, embedwish.com, filelions.*, vidhide.*, earnvids.*, rpmvid.*"),
    ("StreamRubyIE", "streamruby.com, rubystm.com, rubyvidhub.com, stmruby.com, rubyvid.com"),
    ("VidmolyIE", "vidmoly.biz, vidmoly.to, vidmoly.net, vidmoly.me"),
    ("FileMoonIE", "filemoon.*, moonmov.pro, kerapoxy.cc"),
    ("GenericEmbedHostIE", "savefiles.com, vids.st, vidara.so, streamplay.to, bysejikuar.com, bigwarp.*, upns.*, strp2p.*"),
    ("Built-in yt-dlp", "pornhub, xvideos, xhamster, xnxx, spankbang, redtube, youporn, eporner, tnaflix, noodlemagazine, porntrex, freepornvideos.xxx, 4kporno.xxx, xmegadrive.com, watchporn.to, pxp.news, xozilla.com, xxxi.porn, pornoflix.com, fpo.xxx, porn00.tv + 1800+ yt-dlp sites"),
]
SUPPORTED_SUMMARY = [
    ("TxxxNetworkIE", "fullvideosporn.com, sextu.com, txxx.com, hclips.com, upornia.com, hotmovs.com, tubezaur.com, vjav.com, voyeurhit.com, tubecup.com, inporn.com, shemalez.com, manysex.com, pornzog.com"),
    ("PornHoarderIE", "pornhoarder.gd, pornhoarder.tv, pornhoarder.st, pornhoarder.net"),
    ("PornHD3xIE", "pornhd3x.tv, pornhd3x.me, brazzers3x.com, brazzers3x.me"),
    ("AllPornStreamIE", "allpornstream.com/post/..."),
    ("XXVideossIE", "xxvideoss.org"),
    ("TrendyFapIE", "trendyfap.com"),
    ("StreamtapeIE", "streamtape.*, advtpe.com, shavetape.*, tapepops.*, adblocktape.*, strtape.cloud, stape.fun"),
    ("VoeIE", "voe.sx, voe-unblock.*, loritrainingstate.com"),
    ("DoodIE", "dood.*, doodstream.*, ds2play.*, ds2video.*, d000d.*, d-s.io, vidply.*, playmogo.*, myvidplay.*"),
    ("MixDropIE", "mixdrop.*, mxdrop.*, mdy48tn97.com"),
    ("LuluStreamIE", "lulustream.com, lplaygo.com, luluvdo.com, lulu.st, luluvid.com"),
    ("StreamWishIE", "streamwish.*, vibuxer.com, hglink.to, dhcplay.com, strwish.com, awish.pro, dwish.pro, hlswish.com, embedwish.com, filelions.*, vidhide.*, earnvids.*, rpmvid.*"),
    ("StreamRubyIE", "streamruby.com, rubystm.com, rubyvidhub.com, stmruby.com, rubyvid.com"),
    ("VidmolyIE", "vidmoly.biz, vidmoly.to, vidmoly.net, vidmoly.me"),
    ("FileMoonIE", "filemoon.*, moonmov.pro, kerapoxy.cc"),
    ("GenericEmbedHostIE", "savefiles.com, vids.st, vidara.so, streamplay.to, bysejikuar.com, bigwarp.*, upns.*, strp2p.*"),
    ("Built-in yt-dlp", "pornhub, xvideos, xhamster, xnxx, spankbang, redtube, youporn, eporner, tnaflix, noodlemagazine, porntrex, freepornvideos.xxx, 4kporno.xxx, xmegadrive.com, watchporn.to, pxp.news, xozilla.com, xxxi.porn, pornoflix.com, fpo.xxx, porn00.tv + 1800+ yt-dlp sites"),
]


# ---------------------------------------------------------------------------
# Cloudflare WARP Helpers
# ---------------------------------------------------------------------------

def find_warp_cli() -> str | None:
    found = shutil.which("warp-cli")
    if found:
        return found
    if Path(DEFAULT_WARP_CLI).is_file():
        return DEFAULT_WARP_CLI
    return None


def warp_status(warp_cli: str) -> str:
    res = subprocess.run(
        [warp_cli, "status"],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    return (res.stdout or "") + (res.stderr or "")


def is_warp_connected(warp_cli: str) -> bool:
    for line in warp_status(warp_cli).splitlines():
        if "Status update:" in line and "Connected" in line and "Disconnected" not in line:
            return True
    return False


def get_warp_mode(warp_cli: str) -> str | None:
    res = subprocess.run(
        [warp_cli, "settings"],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    for line in (res.stdout or "").splitlines():
        if "Mode:" in line:
            return line.split("Mode:", 1)[1].strip()
    return None


def set_warp_mode(warp_cli: str, mode: str) -> None:
    subprocess.run([warp_cli, "mode", mode], capture_output=True, text=True, timeout=10, check=False)


def connect_warp(warp_cli: str, timeout_s: int = 20) -> tuple[bool, str | None]:
    prev_mode = get_warp_mode(warp_cli)
    switched_from: str | None = None
    if prev_mode and prev_mode not in TUNNEL_MODES:
        print(f"Switching Cloudflare WARP mode from {prev_mode} to warp+doh...")
        set_warp_mode(warp_cli, "warp+doh")
        switched_from = WARP_MODE_MAP.get(prev_mode)

    print("Connecting Cloudflare WARP...")
    subprocess.run([warp_cli, "connect"], capture_output=True, text=True, timeout=10, check=False)
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if is_warp_connected(warp_cli):
            time.sleep(2.0)
            print("Cloudflare WARP connected.")
            return True, switched_from
        time.sleep(0.5)
    print("Timed out waiting for Cloudflare WARP to connect.", file=sys.stderr)
    return False, switched_from


def disconnect_warp(warp_cli: str, restore_mode: str | None = None) -> None:
    print("Disconnecting Cloudflare WARP...")
    subprocess.run([warp_cli, "disconnect"], capture_output=True, text=True, timeout=10, check=False)
    if restore_mode:
        print(f"Restoring Cloudflare WARP mode to {restore_mode}...")
        set_warp_mode(warp_cli, restore_mode)


# ---------------------------------------------------------------------------
# Downloader Core
# ---------------------------------------------------------------------------

def build_ydl_opts(
    output_dir: Path,
    fmt: str,
    list_formats: bool = False,
    test: bool = False,
    proxy: str | None = None,
    connections: int = 8,
) -> dict:
    output_dir.mkdir(parents=True, exist_ok=True)
    opts = {
        "outtmpl": str(output_dir / "%(title).60s [%(id).24s].%(ext)s"),
        "trim_file_name": 100,
        "format": fmt,
        "merge_output_format": "mp4",
        "noplaylist": True,
        "continuedl": True,
        "retries": 6,
        "fragment_retries": 6,
        "socket_timeout": 25,
        "hls_prefer_native": True,
        "concurrent_fragment_downloads": max(4, min(connections * 2, 16)),
        "buffersize": 1024 * 1024,
        "windowsfilenames": True,
        "test": test,
    }
    if not test and shutil.which("aria2c"):
        c = str(max(4, min(connections * 2, 16)))
        opts["external_downloader"] = {"default": "aria2c", "m3u8": "native", "m3u8_native": "native"}
        opts["external_downloader_args"] = {
            "aria2c": [
                "-x", c, "-s", c, "-k", "1M",
                "--file-allocation=none",
                "--max-tries=8",
                "--retry-wait=2",
                "--max-file-not-found=3",
                "--timeout=30",
                "--connect-timeout=15",
            ]
        }
    if list_formats:
        opts["listformats"] = True
    if proxy:
        opts["proxy"] = proxy
    return opts


def _fast_range_download(
    media_url: str,
    dest_path: Path,
    headers: dict[str, str],
    cookies_jar=None,
    proxy: str | None = None,
    connections: int = 8,
    chunk_mb: int = 4,
) -> bool:
    """Multi-connection HTTP Range downloader for single-file MP4s. Returns True if completed."""
    if connections <= 1:
        return False

    proxies = {"http": proxy, "https": proxy} if proxy else None
    req_headers = {"User-Agent": BROWSER_UA, **{k: v for k, v in (headers or {}).items() if v}}
    probe_headers = {**req_headers, "Range": "bytes=0-1023"}

    session = requests.Session()
    if cookies_jar is not None:
        try:
            session.cookies.update(cookies_jar)
        except Exception:
            pass

    try:
        with session.get(
            media_url,
            headers=probe_headers,
            proxies=proxies,
            timeout=15,
            stream=True,
            allow_redirects=True,
        ) as probe:
            if probe.status_code != 206:
                return False
            cr = probe.headers.get("Content-Range", "")
            m = re.search(r"/(\d+)$", cr)
            if not m:
                return False
            total_size = int(m.group(1))
            final_url = probe.url
    except Exception:
        return False

    if total_size < 2 * 1024 * 1024:
        return False

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    if dest_path.exists() and dest_path.stat().st_size == total_size:
        print(f"[fast-dl] Already downloaded: {dest_path}")
        return True

    part_path = dest_path.with_suffix(dest_path.suffix + ".part")
    with open(part_path, "wb") as f:
        f.truncate(total_size)

    chunk_size = max(1, chunk_mb) * 1024 * 1024
    ranges: list[tuple[int, int]] = []
    pos = 0
    while pos < total_size:
        end = min(pos + chunk_size - 1, total_size - 1)
        ranges.append((pos, end))
        pos = end + 1

    print(
        f"[fast-dl] Destination: {dest_path}\n"
        f"[fast-dl] Using {connections} parallel connections for {total_size / (1024 * 1024):.2f} MiB ({len(ranges)} chunks)"
    )

    downloaded = 0
    lock = threading.Lock()
    file_lock = threading.Lock()
    cancel_evt = threading.Event()
    t0 = time.time()
    last_print = 0.0

    def _print_progress(force: bool = False) -> None:
        nonlocal last_print
        now = time.time()
        if not force and (now - last_print) < 0.4:
            return
        last_print = now
        elapsed = max(0.001, now - t0)
        speed = downloaded / elapsed
        pct = (downloaded / total_size) * 100.0
        eta = int((total_size - downloaded) / speed) if speed > 0 else 0
        eta_str = f"{eta // 60:02d}:{eta % 60:02d}"
        speed_mb = speed / (1024 * 1024)
        print(
            f"\r[fast-dl] {pct:5.1f}% of {total_size / (1024 * 1024):7.2f}MiB at {speed_mb:6.2f}MiB/s ETA {eta_str}  ",
            end="",
            flush=True,
        )

    def _fetch_chunk(start: int, end: int) -> None:
        nonlocal downloaded
        cur = start
        for attempt in range(5):
            if cancel_evt.is_set():
                return
            try:
                h = {**req_headers, "Range": f"bytes={cur}-{end}"}
                with session.get(
                    final_url,
                    headers=h,
                    proxies=proxies,
                    timeout=(12, 30),
                    stream=True,
                ) as resp:
                    if resp.status_code not in (200, 206):
                        raise RuntimeError(f"HTTP {resp.status_code}")
                    buf = bytearray()
                    write_pos = cur
                    for blk in resp.iter_content(chunk_size=131072):
                        if cancel_evt.is_set():
                            return
                        if not blk:
                            continue
                        buf.extend(blk)
                        if len(buf) >= 524288:
                            with file_lock:
                                with open(part_path, "r+b") as fh:
                                    fh.seek(write_pos)
                                    fh.write(buf)
                            n = len(buf)
                            write_pos += n
                            cur += n
                            buf.clear()
                            with lock:
                                downloaded += n
                                _print_progress()
                    if buf:
                        with file_lock:
                            with open(part_path, "r+b") as fh:
                                fh.seek(write_pos)
                                fh.write(buf)
                        n = len(buf)
                        cur += n
                        with lock:
                            downloaded += n
                            _print_progress()
                    if cur > end:
                        return
            except Exception:
                if attempt == 4:
                    cancel_evt.set()
                    raise
                time.sleep(0.6 * (attempt + 1))

    try:
        with ThreadPoolExecutor(max_workers=connections) as pool:
            futs = [pool.submit(_fetch_chunk, s, e) for s, e in ranges]
            for fut in as_completed(futs):
                fut.result()
        _print_progress(force=True)
        print()
        if dest_path.exists():
            dest_path.unlink()
        os.replace(part_path, dest_path)
        return True
    except KeyboardInterrupt:
        cancel_evt.set()
        raise
    except Exception as exc:
        cancel_evt.set()
        print(f"\n[fast-dl] Parallel download fallback to yt-dlp ({exc})")
        try:
            part_path.unlink(missing_ok=True)
        except Exception:
            pass
        return False


def _try_fast_download(ydl: yt_dlp.YoutubeDL, info: dict, opts: dict, connections: int) -> str | None:
    """Use multi-connection HTTP Range downloader when format is a single progressive HTTP file."""
    if opts.get("test") or opts.get("external_downloader") or connections <= 1:
        return None
    if info.get("requested_formats"):
        return None
    proto = (info.get("protocol") or "").lower()
    media_url = info.get("url") or ""
    if not media_url.startswith("http") or "m3u8" in proto or ".m3u8" in media_url.lower():
        return None
    dest_path = Path(ydl.prepare_filename(info))
    headers = dict(info.get("http_headers") or {})
    if "Referer" not in headers and info.get("webpage_url"):
        headers["Referer"] = info["webpage_url"]
    ok = _fast_range_download(
        media_url=media_url,
        dest_path=dest_path,
        headers=headers,
        cookies_jar=getattr(ydl, "cookiejar", None),
        proxy=opts.get("proxy"),
        connections=connections,
    )
    return str(dest_path) if ok else None


def create_ydl(opts: dict) -> yt_dlp.YoutubeDL:
    ydl = yt_dlp.YoutubeDL(opts)
    for ie_cls in reversed(CUSTOM_EXTRACTORS):
        ie = ie_cls(ydl)
        ydl._ies[ie.ie_key()] = ie
        ydl._ies_instances[ie.ie_key()] = ie
    custom_keys = [ie_cls.ie_key() for ie_cls in CUSTOM_EXTRACTORS]
    if hasattr(ydl, "_ies") and isinstance(ydl._ies, dict):
        reordered = {k: ydl._ies[k] for k in custom_keys if k in ydl._ies}
        for k, v in ydl._ies.items():
            if k not in reordered:
                reordered[k] = v
        ydl._ies = reordered
    return ydl


def _universal_fallback_extract(ydl: yt_dlp.YoutubeDL, url: str) -> dict | None:
    """Universal fallback for unknown adult sites: KVS flashvars, embed iframes, or packed JS."""
    import urllib.request

    req = urllib.request.Request(
        url,
        headers={"User-Agent": BROWSER_UA, "Accept-Language": "en-US,en;q=0.9"},
    )
    try:
        html = urllib.request.urlopen(req, timeout=15).read().decode("utf-8", errors="replace")
    except Exception:
        return None

    # 1. Try KVS flashvars (video_url / video_alt_url* + license_code)
    lc_m = re.search(r"license_code\s*:\s*['\"]([^'\"]+)['\"]", html)
    license_code = lc_m.group(1) if lc_m else ""
    kvs_urls = re.findall(
        r"(video_(?:alt_)?url\d*)\s*:\s*['\"]((?:function/0/)?https?://[^'\"]+)['\"]",
        html,
    )
    if kvs_urls:
        formats = []
        seen = set()
        for key, raw_u in kvs_urls:
            decoded = _kvs_decode_url(raw_u, license_code)
            if not decoded.startswith("http") or decoded in seen:
                continue
            seen.add(decoded)
            formats.append(
                {
                    "url": decoded,
                    "format_id": key,
                    "ext": "mp4",
                    "http_headers": {"User-Agent": BROWSER_UA, "Referer": url},
                }
            )
        if formats:
            title_m = re.search(r"<title[^>]*>(.*?)</title>", html, re.S | re.I)
            title = html_lib.unescape(title_m.group(1).strip()) if title_m else urlparse(url).netloc
            return {"id": hashlib.md5(url.encode()).hexdigest()[:12], "title": title, "formats": formats}

    # 2. Try known embed iframes via our registered extractors
    for emb in re.findall(r'<iframe[^>]+src=["\'](https?://[^"\']+)["\']', html, re.I):
        if any(
            h in emb.lower()
            for h in (
                "streamtape", "advtpe", "voe.", "mixdrop", "mxdrop", "lulustream",
                "lplaygo", "streamwish", "streamruby", "vidmoly", "filemoon",
                "dood", "playmogo", "savefiles", "vids.st", "vidara", "mydaddy",
                "filelions", "vidhide", "earnvids", "rpmvid",
            )
        ):
            try:
                info = ydl.extract_info(emb, download=False)
                if info and (info.get("formats") or info.get("url")):
                    return info
            except Exception:
                continue

    # 3. Try packed JS / direct .m3u8 or .mp4 URLs
    blob = _unpack_all_packer_js(html) + "\n" + html
    media = re.findall(r'["\'](https?://[^"\'\s<>\\]+(?:\.m3u8|\.mp4)[^"\'\s<>\\]*)["\']', blob, re.I)
    for mu in media:
        low = mu.lower()
        if any(bad in low for bad in ("preview", "thumb", "trailer", "promo")):
            continue
        return {
            "id": hashlib.md5(url.encode()).hexdigest()[:12],
            "title": urlparse(url).netloc,
            "formats": [
                {
                    "url": mu,
                    "format_id": "hls" if ".m3u8" in low else "mp4",
                    "ext": "mp4",
                    "http_headers": {"User-Agent": BROWSER_UA, "Referer": url},
                }
            ],
        }
    return None


_STRICT_CONCURRENCY_HOSTS = (
    "watchporn.to", "zload.cc", "fpo.xxx", "4kporno.xxx", "freepornvideos.xxx",
    "porntrex.com", "xozilla.com", "xmegadrive.com", "fullvideosporn.com",
)


def _run_yt_dlp(url: str, opts: dict, list_formats: bool = False, connections: int = 8) -> str | None:
    run_opts = dict(opts)
    url_low = (url or "").lower()
    # KVS / zload.cc CDNs return HTTP 503 (aria2c errorCode=29) when hit with >2 parallel connections
    if run_opts.get("external_downloader") and (
        "/get_file/" in url_low or any(h in url_low for h in _STRICT_CONCURRENCY_HOSTS)
    ):
        run_opts["external_downloader_args"] = {
            "aria2c": [
                "-x", "4", "-s", "4", "-k", "1M",
                "--file-allocation=none",
                "--max-tries=6",
                "--retry-wait=2",
                "--max-file-not-found=3",
                "--timeout=25",
                "--connect-timeout=15",
            ]
        }
    try:
        return _run_yt_dlp_once(url, run_opts, list_formats=list_formats, connections=connections)
    except yt_dlp.utils.DownloadError as exc:
        msg = str(exc).lower()
        # Automatic fallback: if aria2c hits HTTP 503 / errorCode=29 / 429 / exit error, retry natively with 1 connection
        if run_opts.get("external_downloader") and not list_formats and (
            "aria2c" in msg or "503" in msg or "errorcode=29" in msg or "exited with code" in msg or "429" in msg
        ):
            print(f"[!] aria2c failed ({exc}); retrying with native single-connection yt-dlp downloader...", flush=True)
            native_opts = dict(run_opts)
            native_opts.pop("external_downloader", None)
            native_opts.pop("external_downloader_args", None)
            native_opts["retries"] = 10
            native_opts["fragment_retries"] = 10
            native_opts["concurrent_fragment_downloads"] = 1
            time.sleep(2)
            return _run_yt_dlp_once(url, native_opts, list_formats=False, connections=1)
        raise


def _run_yt_dlp_once(url: str, opts: dict, list_formats: bool = False, connections: int = 8) -> str | None:
    with create_ydl(opts) as ydl:
        try:
            if list_formats:
                ydl.extract_info(url, download=False)
                return None
            if not opts.get("test") and not opts.get("external_downloader") and connections > 1:
                info = ydl.extract_info(url, download=False)
                if info:
                    fast_path = _try_fast_download(ydl, info, opts, connections=connections)
                    if fast_path:
                        return fast_path
                    info = ydl.process_ie_result(info, download=True)
                    return ydl.prepare_filename(info) if info else None
            info = ydl.extract_info(url, download=True)
            if info:
                return ydl.prepare_filename(info)
            return None
        except yt_dlp.utils.DownloadError as exc:
            if "Unsupported URL" not in str(exc):
                raise
            fallback_info = _universal_fallback_extract(ydl, url)
            if not fallback_info:
                raise
            if list_formats:
                ydl.list_formats(fallback_info)
                return None
            info = ydl.process_ie_result(fallback_info, download=False)
            if info and not opts.get("test") and connections > 1:
                fast_path = _try_fast_download(ydl, info, opts, connections=connections)
                if fast_path:
                    return fast_path
            info = ydl.process_ie_result(fallback_info, download=True)
            if info:
                return ydl.prepare_filename(info)
            return None


def download_video_result(
    url: str,
    output_dir: Path,
    fmt: str = "bestvideo+bestaudio/best",
    list_formats: bool = False,
    test: bool = False,
    proxy: str | None = None,
    use_warp: bool = False,
    warp_fallback: bool = True,
    keep_warp: bool = False,
    connections: int = 8,
) -> dict:
    """Download a video and return {'ok': bool, 'code': int, 'filename': str | None, 'error': str | None, 'used_warp': bool}."""
    opts = build_ydl_opts(
        output_dir,
        fmt,
        list_formats=list_formats,
        test=test,
        proxy=proxy,
        connections=connections,
    )
    warp_cli = find_warp_cli()
    connected_by_us = False
    restore_mode: str | None = None
    used_warp = False

    try:
        if use_warp:
            if not warp_cli:
                err = "Cloudflare WARP CLI (warp-cli) not found."
                print(err, file=sys.stderr)
                return {"ok": False, "code": 1, "filename": None, "error": err, "used_warp": False}
            cur_mode = get_warp_mode(warp_cli)
            if not is_warp_connected(warp_cli) or (cur_mode and cur_mode not in TUNNEL_MODES):
                ok, restore_mode = connect_warp(warp_cli)
                if not ok:
                    return {"ok": False, "code": 1, "filename": None, "error": "WARP connect failed", "used_warp": False}
                connected_by_us = True
            used_warp = True

        try:
            filename = _run_yt_dlp(url, opts, list_formats=list_formats, connections=connections)
            if filename:
                print(f"\nSaved to: {filename}")
            return {"ok": True, "code": 0, "filename": filename, "error": None, "used_warp": used_warp}
        except Exception as exc:
            if isinstance(exc, KeyboardInterrupt):
                raise
            print(f"Download failed: {exc}", file=sys.stderr)
            if not warp_fallback or use_warp or not warp_cli or not isinstance(exc, yt_dlp.utils.DownloadError):
                return {"ok": False, "code": 1, "filename": None, "error": str(exc), "used_warp": used_warp}
            cur_mode = get_warp_mode(warp_cli)
            if is_warp_connected(warp_cli) and cur_mode in TUNNEL_MODES:
                print("Cloudflare WARP tunnel is already connected; not retrying.", file=sys.stderr)
                return {"ok": False, "code": 1, "filename": None, "error": str(exc), "used_warp": True}

            print("\nRetrying download with Cloudflare WARP...")
            ok, restore_mode = connect_warp(warp_cli)
            if not ok:
                return {"ok": False, "code": 1, "filename": None, "error": "WARP connect failed", "used_warp": False}
            connected_by_us = True
            used_warp = True

            try:
                filename = _run_yt_dlp(url, opts, list_formats=list_formats, connections=connections)
                if filename:
                    print(f"\nSaved to: {filename}")
                return {"ok": True, "code": 0, "filename": filename, "error": None, "used_warp": True}
            except Exception as retry_exc:
                if isinstance(retry_exc, KeyboardInterrupt):
                    raise
                print(f"Download failed even with Cloudflare WARP: {retry_exc}", file=sys.stderr)
                return {"ok": False, "code": 1, "filename": None, "error": str(retry_exc), "used_warp": True}
    except KeyboardInterrupt:
        print("\nDownload cancelled.", file=sys.stderr)
        return {"ok": False, "code": 130, "filename": None, "error": "Download cancelled", "used_warp": used_warp}
    finally:
        if connected_by_us and warp_cli and not keep_warp:
            disconnect_warp(warp_cli, restore_mode=restore_mode)


def download_video(
    url: str,
    output_dir: Path,
    fmt: str,
    list_formats: bool = False,
    test: bool = False,
    proxy: str | None = None,
    use_warp: bool = False,
    warp_fallback: bool = True,
    keep_warp: bool = False,
    connections: int = 8,
) -> int:
    res = download_video_result(
        url=url,
        output_dir=output_dir,
        fmt=fmt,
        list_formats=list_formats,
        test=test,
        proxy=proxy,
        use_warp=use_warp,
        warp_fallback=warp_fallback,
        keep_warp=keep_warp,
        connections=connections,
    )
    return int(res["code"])


def _load_urls_from_file(path: Path) -> list[str]:
    urls: list[str] = []
    seen: set[str] = set()
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        u = line.strip()
        if not u or u.startswith("#") or u in seen:
            continue
        seen.add(u)
        urls.append(u)
    return urls


def _smart_trim_utf8(text: str, max_bytes: int) -> str:
    """Shorten text to <= max_bytes UTF-8 bytes cleanly on word boundaries without breaking Unicode."""
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text
    # Reserve space for a short collision-proof suffix
    budget = max(16, max_bytes - 8)
    cut = raw[:budget].decode("utf-8", errors="ignore").rstrip(" .,-_")
    if " " in cut and len(cut) > 20:
        cut = cut.rsplit(" ", 1)[0].rstrip(" .,-_")
    tag = hashlib.md5(raw).hexdigest()[:5]
    return f"{cut} [{tag}]"


def sanitize_filename(name: str, max_bytes: int = 140) -> str:
    """Clean a title into a safe cross-platform filename strictly within UTF-8 byte limits."""
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t]+', " ", (name or "").strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    if not cleaned:
        return "video"
    return _smart_trim_utf8(cleaned, max_bytes=max_bytes)


_STUDIO_DISPLAY_NAMES = {
    "naughtyamerica": "Naughty America",
    "brazzers": "Brazzers",
    "vixen": "Vixen",
    "blacked": "Blacked",
    "blackedraw": "Blacked Raw",
    "tushy": "Tushy",
    "tushyraw": "Tushy Raw",
    "deeper": "Deeper",
    "slayed": "Slayed",
    "milfy": "Milfy",
    "wifey": "Wifey",
    "bellesa": "Bellesa",
    "bellesahouse": "Bellesa House",
    "nubilefilms": "Nubile Films",
    "nubilesporn": "Nubiles Porn",
    "momsteachsex": "Moms Teach Sex",
    "nfbusty": "NF Busty",
    "girlsonlyporn": "Girls Only Porn",
    "hotcrazymess": "Hot Crazy Mess",
    "thatsitcomshow": "That Sitcom Show",
    "realitykings": "Reality Kings",
    "mofos": "Mofos",
    "twistys": "Twistys",
    "babes": "Babes",
    "digitalplayground": "Digital Playground",
    "fakehub": "FakeHub",
    "sexyhub": "SexyHub",
    "teamskeet": "TeamSkeet",
}


def build_exact_filename(
    title: str,
    upload_date: str = "",
    ext: str = ".mp4",
    max_total_bytes: int = 180,
    studio: str = "",
    models: list[str] | str = "",
) -> str:
    """Format '[Studio] <Original Title> - <Models> (<upload_date>).mp4' guaranteed <= max_total_bytes UTF-8 bytes."""
    if not ext.startswith("."):
        ext = "." + ext
    raw_st = (studio or "").strip()
    st_pretty = _STUDIO_DISPLAY_NAMES.get(raw_st.lower(), raw_st)
    st_clean = sanitize_filename(st_pretty, max_bytes=32) if st_pretty else ""

    if isinstance(models, list):
        mod_list = [str(m).strip() for m in models if str(m).strip()]
    else:
        mod_list = [m.strip() for m in str(models or "").split(",") if m.strip()]

    title_low = (title or "").lower()
    missing_mods = [m for m in mod_list if m.lower() not in title_low]
    mods_clean = sanitize_filename(", ".join(missing_mods[:4]), max_bytes=60) if missing_mods else ""

    d = sanitize_filename(upload_date, max_bytes=32) if upload_date else ""
    studio_prefix = f"[{st_clean}] " if (st_clean and st_clean.lower() not in title_low) else ""
    models_part = f" - {mods_clean}" if mods_clean else ""
    date_part = f" ({d})" if (d and d.lower() not in title_low) else ""

    overhead = (
        len(studio_prefix.encode("utf-8"))
        + len(models_part.encode("utf-8"))
        + len(date_part.encode("utf-8"))
        + len(ext.encode("utf-8"))
    )
    title_budget = max(32, max_total_bytes - overhead)
    t = sanitize_filename(title, max_bytes=title_budget)
    base = f"{studio_prefix}{t}{models_part}{date_part}"
    return f"{base}{ext}"


def rename_downloaded_file(
    current_path: str | Path,
    title: str,
    upload_date: str = "",
    studio: str = "",
    models: list[str] | str = "",
) -> Path:
    """Rename a downloaded video to '[Studio] <Original Title> - <Models> (<upload_date>).<ext>'."""
    src = Path(current_path)
    if not src.is_file() or not title:
        return src
    target_name = build_exact_filename(
        title,
        upload_date=upload_date,
        ext=src.suffix or ".mp4",
        studio=studio,
        models=models,
    )
    dst = src.with_name(target_name)
    if dst == src:
        return src
    if dst.exists():
        stem, suf = dst.stem, dst.suffix
        for i in range(2, 100):
            cand = src.with_name(f"{stem} ({i}){suf}")
            if not cand.exists():
                dst = cand
                break
    os.replace(src, dst)
    print(f"[+] Renamed downloaded file to: {dst}")
    return dst


def upload_to_voe(file_path: str | Path, api_key: str = VOE_API_KEY) -> dict:
    """High-speed streaming upload to VOE.sx using curl (with requests fallback)."""
    fp = Path(file_path)
    if not fp.is_file():
        return {"ok": False, "error": f"File not found: {fp}"}
    if not api_key:
        return {"ok": False, "error": "VOE API key is empty"}

    try:
        r = requests.get(
            f"https://voe.sx/api/upload/server?key={api_key}",
            headers={"User-Agent": BROWSER_UA},
            timeout=20,
        )
        r.raise_for_status()
        srv_data = r.json()
        upload_url = srv_data.get("result")
        if not upload_url:
            return {"ok": False, "error": f"VOE upload server missing in response: {srv_data}"}
    except Exception as exc:
        return {"ok": False, "error": f"Failed to get VOE upload server: {exc}"}

    size_mb = fp.stat().st_size / (1024 * 1024)
    print(f"[voe-upload] Uploading {fp.name} ({size_mb:.2f} MiB) to VOE.sx...", flush=True)
    t0 = time.time()

    curl_bin = shutil.which("curl") or shutil.which("curl.exe")
    raw_resp = ""
    try:
        if curl_bin:
            # Quote path & filename so commas/semicolons in titles (e.g. "Come One, Come All!") don't break curl -F
            esc_path = str(fp).replace("\\", "\\\\").replace('"', '\\"')
            esc_name = fp.name.replace("\\", "\\\\").replace('"', '\\"')
            cmd = [
                curl_bin,
                "-sS",
                "--http1.1",
                "-F", f"key={api_key}",
                "-F", f'file=@"{esc_path}";filename="{esc_name}"',
                upload_url,
            ]
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=3600, check=False)
            if proc.returncode != 0:
                return {"ok": False, "error": f"curl upload failed ({proc.returncode}): {(proc.stderr or proc.stdout)[:300]}"}
            raw_resp = (proc.stdout or "").strip()
        else:
            with fp.open("rb") as fh:
                up = requests.post(
                    upload_url,
                    data={"key": api_key},
                    files={"file": (fp.name, fh, "video/mp4")},
                    headers={"User-Agent": BROWSER_UA},
                    timeout=3600,
                )
                up.raise_for_status()
                raw_resp = up.text.strip()

        data = json.loads(raw_resp)
    except Exception as exc:
        return {"ok": False, "error": f"VOE upload error: {exc} | raw={raw_resp[:200]}"}

    elapsed = max(0.1, time.time() - t0)
    speed_mb = size_mb / elapsed

    file_code = None
    if isinstance(data, dict):
        if isinstance(data.get("file"), dict):
            file_code = data["file"].get("file_code")
        elif isinstance(data.get("files"), list) and data["files"]:
            file_code = data["files"][0].get("file_code")
        file_code = file_code or data.get("file_code") or (data.get("result") if isinstance(data.get("result"), str) else None)

    if not file_code:
        return {"ok": False, "error": f"VOE upload did not return file_code: {data}"}

    embed_url = f"https://voe.sx/e/{file_code}"
    watch_url = f"https://voe.sx/{file_code}"
    print(f"[voe-upload] Uploaded in {elapsed:.1f}s ({speed_mb:.2f} MiB/s) -> {embed_url}", flush=True)
    return {
        "ok": True,
        "file_code": file_code,
        "embed_url": embed_url,
        "watch_url": watch_url,
        "elapsed_sec": round(elapsed, 1),
        "speed_mib_s": round(speed_mb, 2),
        "raw": data,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Download videos using yt-dlp + custom adult/embed extractors.")
    parser.add_argument("urls", nargs="*", help="One or more video page URLs to download")
    parser.add_argument(
        "-i",
        "--input-file",
        type=Path,
        default=None,
        help="Text file containing one URL per line for batch downloads",
    )
    parser.add_argument(
        "-o",
        "--output",
        default="downloads",
        help="Output directory (default: ./downloads)",
    )
    parser.add_argument(
        "-f",
        "--format",
        default="bestvideo+bestaudio/best",
        help="yt-dlp format selector (default: bestvideo+bestaudio/best)",
    )
    parser.add_argument(
        "--list-formats",
        action="store_true",
        help="List available formats without downloading",
    )
    parser.add_argument(
        "--list-supported",
        action="store_true",
        help="Print all custom extractors and supported sites/hosts",
    )
    parser.add_argument(
        "--test",
        action="store_true",
        help="Download only the first 10 KB to verify the stream works",
    )
    parser.add_argument(
        "--proxy",
        default=None,
        help="Optional HTTP/SOCKS proxy URL (useful for IP-locked CDNs behind CGNAT)",
    )
    parser.add_argument(
        "--warp",
        action="store_true",
        help="Connect Cloudflare WARP before downloading",
    )
    parser.add_argument(
        "--no-warp",
        action="store_true",
        help="Disable automatic Cloudflare WARP fallback on failure",
    )
    parser.add_argument(
        "-c",
        "--connections",
        type=int,
        default=8,
        help="Parallel connections for faster MP4/HLS downloads (default: 8; set 1 to disable)",
    )
    parser.add_argument(
        "--keep-warp",
        action="store_true",
        help="Leave Cloudflare WARP connected after finishing",
    )
    args = parser.parse_args()

    if args.list_supported:
        print("Custom extractors & supported domains in adult.py:\n")
        for name, domains in SUPPORTED_SUMMARY:
            print(f"  {name:<20} -> {domains}")
        return 0

    targets = list(args.urls)
    if args.input_file:
        targets.extend(_load_urls_from_file(args.input_file))

    if not targets:
        parser.print_help()
        return 1

    out_dir = Path(args.output).resolve()
    failures = 0
    saved_files: list[str] = []
    for idx, url in enumerate(targets, 1):
        if len(targets) > 1:
            print(f"\n[{idx}/{len(targets)}] {url}")
        res = download_video_result(
            url=url,
            output_dir=out_dir,
            fmt=args.format,
            list_formats=args.list_formats,
            test=args.test,
            proxy=args.proxy,
            use_warp=args.warp,
            warp_fallback=not args.no_warp,
            keep_warp=args.keep_warp,
            connections=args.connections,
        )
        if res["ok"]:
            if res.get("filename"):
                saved_files.append(str(res["filename"]))
        else:
            failures += 1

    gh_out = os.getenv("GITHUB_OUTPUT")
    if gh_out:
        with open(gh_out, "a", encoding="utf-8") as fh:
            fh.write(f"downloaded_count={len(saved_files)}\n")
            fh.write(f"failed_count={failures}\n")
            if saved_files:
                fh.write(f"downloaded_file={saved_files[-1]}\n")

    gh_sum = os.getenv("GITHUB_STEP_SUMMARY")
    if gh_sum:
        lines = [
            "### Adult Downloader Summary",
            "",
            f"- **Succeeded:** {len(targets) - failures} / {len(targets)}",
            f"- **Failed:** {failures}",
        ]
        for sf in saved_files:
            lines.append(f"- **Saved:** `{sf}`")
        with open(gh_sum, "a", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")

    return 0 if failures == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
