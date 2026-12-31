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
        st, final_u, webpage = _cffi_or_requests_get(url)
        if st != 200 or not webpage:
            webpage = self._download_webpage(
                url, video_id, headers={"User-Agent": BROWSER_UA, "Accept-Language": "en-US,en;q=0.9"},
            )
            final_u = url
        title = self._og_search_title(webpage, default=None) or self._html_extract_title(webpage) or video_id

        iframes = list(dict.fromkeys(re.findall(r'<iframe[^>]+src=["\']([^"\']+)["\']', webpage, re.I)))
        # Prefer fast API/HLS/VOE embeds over slower or Turnstile-gated hosts
        def _xxv_rank(u: str) -> int:
            ul = u.lower()
            if any(h in ul for h in ("pornflicks", "ogbnequ", "vidara")):
                return 0
            if any(h in ul for h in ("voe", "streamtape", "filemoon", "lulustream", "streamwish")):
                return 1
            if any(h in ul for h in ("my3cloud", "playmogo", "dood")):
                return 3
            return 2

        iframes.sort(key=_xxv_rank)
        formats = []
        for emb in iframes:
            if not emb.startswith("http"):
                continue
            try:
                est, efu, emb_html = _cffi_or_requests_get(emb, headers={"Referer": final_u}, timeout=20)
                if est != 200 or not emb_html:
                    continue
                # Follow VOE / mirror JS redirects (var MIRROR = 'https://...')
                m_mir = re.search(r"""(?:MIRROR|window\.location\.href)\s*=\s*['"](https?://[^'"]+)['"]""", emb_html)
                if m_mir and m_mir.group(1) != efu:
                    est2, efu2, emb_html2 = _cffi_or_requests_get(m_mir.group(1), headers={"Referer": efu}, timeout=20)
                    if est2 == 200 and emb_html2:
                        efu, emb_html = efu2, emb_html2

                emb_origin = f"{urlparse(efu).scheme}://{urlparse(efu).netloc}/"

                # 0. Vidara / PornFlicks /api/stream JSON API (e.g. stream.pornflicks.tv -> ogbnequ.com/e/<filecode>)
                if "/api/stream" in emb_html or "streaming_url" in emb_html:
                    fcode = urlparse(efu).path.rstrip("/").split("/")[-1]
                    if fcode:
                        api_url = urljoin(emb_origin, "/api/stream")
                        ast, adata = _cffi_or_requests_post_json(
                            api_url,
                            {"filecode": fcode, "device": "desktop", "codecs": ["h264", "vp9", "av1"]},
                            headers={
                                "Referer": efu,
                                "Origin": emb_origin.rstrip("/"),
                                "Content-Type": "application/json",
                            },
                            timeout=20,
                        )
                        surl = str((adata or {}).get("streaming_url") or "").strip()
                        if ast == 200 and surl.startswith("http"):
                            vhdrs = {
                                "User-Agent": BROWSER_UA,
                                "Referer": emb_origin,
                                "Origin": emb_origin.rstrip("/"),
                            }
                            m3u8_fmts = self._extract_m3u8_formats(
                                surl, fcode, ext="mp4", m3u8_id="vidara-hls", headers=vhdrs, fatal=False,
                            )
                            for mf in m3u8_fmts:
                                mf.setdefault("http_headers", {}).update(vhdrs)
                            if m3u8_fmts:
                                formats.extend(m3u8_fmts)
                            else:
                                formats.append({
                                    "url": surl,
                                    "format_id": "vidara-hls",
                                    "ext": "mp4",
                                    "protocol": "m3u8_native",
                                    "http_headers": vhdrs,
                                })

                # 1. VOE obfuscated JSON blob
                if not formats:
                    m_vj = re.search(r'<script[^>]+type=["\']application/json["\'][^>]*>(.*?)</script>', emb_html, re.I | re.S)
                    if m_vj:
                        try:
                            arr = json.loads(m_vj.group(1).strip())
                            if isinstance(arr, list) and arr and isinstance(arr[0], str):
                                vd = VoeIE._decode_voe_blob(arr[0])
                                if isinstance(vd.get("direct_access_url"), str) and vd["direct_access_url"].startswith("http"):
                                    formats.append({"url": vd["direct_access_url"], "format_id": "voe-mp4", "ext": "mp4", "http_headers": {"User-Agent": BROWSER_UA, "Referer": emb_origin}})
                                if isinstance(vd.get("source"), str) and vd["source"].startswith("http"):
                                    formats.append({"url": vd["source"], "format_id": "voe-hls", "ext": "mp4", "protocol": "m3u8_native", "http_headers": {"User-Agent": BROWSER_UA, "Referer": emb_origin}})
                        except Exception:
                            pass

                # 2. DoodStream / my3cloud /pass_md5/ resolver
                if not formats:
                    m_dood = re.search(r"""['"](/pass_md5/[^'"]+)['"]""", emb_html)
                    if m_dood:
                        m_tok = re.search(r"""\?token=([A-Za-z0-9_-]+)""", emb_html)
                        pass_url = urljoin(emb_origin, m_dood.group(1))
                        pst, _, ptxt = _cffi_or_requests_get(pass_url, headers={"Referer": efu}, timeout=20)
                        if pst == 200 and ptxt.strip().startswith("http"):
                            rnd = "".join(random.choices(string.ascii_letters + string.digits, k=10))
                            tok = m_tok.group(1) if m_tok else m_dood.group(1).rstrip("/").split("/")[-1]
                            final_mp4 = f"{ptxt.strip()}{rnd}?token={tok}&expiry={int(time.time() * 1000)}"
                            formats.append({"url": final_mp4, "format_id": "dood-mp4", "ext": "mp4", "http_headers": {"User-Agent": BROWSER_UA, "Referer": emb_origin}})

                # 3. Packed JS / direct .m3u8 or .mp4
                if not formats:
                    unpacked = _unpack_all_packer_js(emb_html)
                    search_blob = unpacked + "\n" + emb_html
                    media_urls = re.findall(r"https?://[^\s\"'<>\\]+(?:\.m3u8|\.mp4)[^\s\"'<>\\]*", search_blob, re.I)
                    for mu in media_urls:
                        if "/preview" in mu.lower():
                            continue
                        if ".m3u8" in mu.lower():
                            formats.append({"url": mu, "format_id": "hls", "ext": "mp4", "protocol": "m3u8_native", "http_headers": {"User-Agent": BROWSER_UA, "Referer": emb_origin}})
                        elif ".mp4" in mu.lower():
                            formats.append({"url": mu, "format_id": "mp4", "ext": "mp4", "http_headers": {"User-Agent": BROWSER_UA, "Referer": emb_origin}})

                # 4. Delegate to registered yt-dlp / custom embed extractors (StreamtapeIE, VoeIE, DoodIE, MixDropIE, etc.)
                if not formats:
                    try:
                        sub_info = self._downloader.extract_info(efu, download=False)
                        if sub_info and (sub_info.get("formats") or sub_info.get("url")):
                            sub_info["title"] = title
                            return sub_info
                    except Exception:
                        pass
            except Exception:
                continue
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


def _to_base36(n: int) -> str:
    chars = "0123456789abcdefghijklmnopqrstuvwxyz"
    out = []
    while n:
        n, r = divmod(n, 36)
        out.append(chars[r])
    return "".join(reversed(out)) or "0"


def _cffi_or_requests_get(url: str, headers: dict[str, str] | None = None, timeout: int = 25) -> tuple[int, str, str]:
    hdrs = {
        "User-Agent": BROWSER_UA,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        **(headers or {}),
    }
    try:
        r = requests.get(url, headers=hdrs, timeout=timeout)
        if r.status_code == 200 and len(r.text) > 400:
            return r.status_code, r.url, r.text
        st, fu, tx = r.status_code, r.url, r.text
    except Exception:
        st, fu, tx = 0, url, ""
    # Retry with curl_cffi Chrome TLS impersonation (omit manual User-Agent so TLS & UA fingerprint match)
    try:
        from curl_cffi import requests as cffi_req
        cffi_hdrs = {k: v for k, v in (headers or {}).items() if k.lower() != "user-agent"}
        cffi_hdrs.setdefault("Accept-Language", "en-US,en;q=0.9")
        for imp in ("chrome", "chrome124", "safari15_5"):
            try:
                cr = cffi_req.get(url, headers=cffi_hdrs, impersonate=imp, timeout=timeout, allow_redirects=True)
                if cr.status_code == 200 and len(cr.text) > 400:
                    return cr.status_code, str(cr.url), cr.text
                st, fu, tx = cr.status_code, str(cr.url), cr.text
            except Exception:
                continue
    except Exception:
        pass
    return st, fu, tx


def _cffi_or_requests_post_json(
    url: str, payload: dict, headers: dict | None = None, timeout: int = 20
) -> tuple[int, dict]:
    """POST JSON with curl_cffi Chrome TLS impersonation (fallback to requests)."""
    try:
        from curl_cffi import requests as cffi_req
        cffi_hdrs = {k: v for k, v in (headers or {}).items() if k.lower() != "user-agent"}
        cffi_hdrs.setdefault("Accept-Language", "en-US,en;q=0.9")
        for imp in ("chrome", "chrome124"):
            try:
                cr = cffi_req.post(url, headers=cffi_hdrs, json=payload, impersonate=imp, timeout=timeout)
                if cr.status_code == 200:
                    return cr.status_code, cr.json()
            except Exception:
                continue
    except Exception:
        pass
    try:
        hdrs = {"User-Agent": BROWSER_UA, "Accept-Language": "en-US,en;q=0.9", **(headers or {})}
        r = requests.post(url, headers=hdrs, json=payload, timeout=timeout)
        if r.status_code == 200:
            return r.status_code, r.json()
        return r.status_code, {}
    except Exception:
        return 0, {}


class EpornerFastIE(InfoExtractor):
    """Reliable Eporner extractor via /embed/<vid>/ -> base36 hash -> /xhr/video/<vid> JSON API."""

    IE_NAME = "eporner_fast"
    _VALID_URL = r"https?://(?:www\.)?eporner\.com/(?:video-|hd-porn/|embed/)(?P<id>[A-Za-z0-9]+)"

    def _real_extract(self, url: str) -> dict:
        vid = self._match_id(url)
        embed_url = f"https://www.eporner.com/embed/{vid}/"
        st, _, html = _cffi_or_requests_get(embed_url, headers={"Referer": "https://www.eporner.com/"})
        if st != 200:
            st, _, html = _cffi_or_requests_get(url, headers={"Referer": "https://www.eporner.com/"})
        if st != 200:
            raise yt_dlp.utils.ExtractorError(f"Eporner returned HTTP {st}")

        title = self._html_extract_title(html) or f"eporner_{vid}"
        title = re.sub(r"\s*[-|]\s*EPORNER.*$", "", title, flags=re.I).strip() or f"eporner_{vid}"
        mh = re.search(r"""hash\s*[:=]\s*['"]([0-9a-f]{32})['"]""", html, re.I)
        if not mh:
            raise yt_dlp.utils.ExtractorError("Could not extract 32-hex hash on Eporner embed/page")
        h = mh.group(1)
        b36 = "".join(_to_base36(int(h[i : i + 8], 16)) for i in range(0, 32, 8))

        xhr_url = (
            f"https://www.eporner.com/xhr/video/{vid}"
            f"?hash={b36}&domain=www.eporner.com&fallback=false&embed=true&supportedFormats=mp4"
        )
        xst, _, xtxt = _cffi_or_requests_get(xhr_url, headers={"Referer": embed_url, "Accept": "application/json, */*"})
        if xst != 200:
            raise yt_dlp.utils.ExtractorError(f"Eporner XHR returned HTTP {xst}")
        data = json.loads(xtxt)
        sources = data.get("sources") or {}
        formats = []
        for fmt_key, is_mp4 in (("mp4", True), ("hls", False)):
            bucket = sources.get(fmt_key) or {}
            if not isinstance(bucket, dict):
                continue
            for lbl, obj in bucket.items():
                if not isinstance(obj, dict):
                    continue
                src = str(obj.get("src") or "").strip()
                if not src.startswith("http"):
                    continue
                hm = re.search(r"(\d{3,4})p", f"{lbl} {src}", re.I)
                height = int(hm.group(1)) if hm else 0
                formats.append({
                    "url": src,
                    "format_id": f"{'mp4' if is_mp4 else 'hls'}-{lbl}",
                    "ext": "mp4",
                    "height": height or None,
                    "preference": 10 if is_mp4 else 1,
                    "protocol": "https" if is_mp4 else "m3u8_native",
                    "http_headers": {"User-Agent": BROWSER_UA, "Referer": embed_url},
                })
        if not formats:
            raise yt_dlp.utils.ExtractorError("No playable formats returned by Eporner XHR")
        return {"id": vid, "title": title, "formats": formats}


class XozillaFastIE(InfoExtractor):
    """Reliable Xozilla extractor using curl_cffi Chrome TLS + /embed/<id> + xozilla.live fallback."""

    IE_NAME = "xozilla_fast"
    _VALID_URL = r"https?://(?:www\.)?xozilla\.(?:com|live)/(?:videos?|embed)/(?P<id>\d+)"

    def _real_extract(self, url: str) -> dict:
        vid = self._match_id(url)
        alt_live = re.sub(r"xozilla\.com", "xozilla.live", url, flags=re.I)
        html = ""
        used_url = url
        last_st = 0
        for cand in dict.fromkeys([
            url,
            f"https://www.xozilla.com/embed/{vid}",
            alt_live,
            f"https://www.xozilla.live/embed/{vid}",
        ]):
            st, fu, txt = _cffi_or_requests_get(cand, headers={"Referer": "https://www.xozilla.com/"})
            last_st = st
            if st == 200 and ("video_url" in txt or "/get_file/" in txt or "<source" in txt.lower()):
                html = txt
                used_url = fu
                break
        if not html:
            raise yt_dlp.utils.ExtractorError(f"Could not fetch Xozilla page/embed for {vid} (last HTTP {last_st})")

        title = self._html_extract_title(html) or f"xozilla_{vid}"
        title = re.sub(r"\s*[-|]\s*Xozilla.*$", "", title, flags=re.I).strip() or f"xozilla_{vid}"
        lc_m = re.search(r"license_code\s*:\s*['\"]([^'\"]+)['\"]", html)
        license_code = lc_m.group(1) if lc_m else ""
        raw_pairs = re.findall(r"(video_(?:alt_)?url\d*)\s*:\s*['\"]([^'\"]+)['\"]", html)
        labels = dict(re.findall(r"(video_(?:alt_)?url\d*)_text\s*:\s*['\"]([^'\"]+)['\"]", html))

        formats = []
        seen = set()
        for key, raw_u in raw_pairs:
            dec = _kvs_decode_url(html_lib.unescape(raw_u.strip()), license_code)
            if not dec.startswith("http") or dec in seen:
                continue
            seen.add(dec)
            lbl = labels.get(key, key)
            hm = re.search(r"(\d{3,4})p", f"{lbl} {dec}", re.I)
            height = int(hm.group(1)) if hm else (720 if "hd" in f"{lbl} {dec}".lower() else 480)
            formats.append({
                "url": dec,
                "format_id": lbl or key,
                "ext": "mp4",
                "height": height,
                "http_headers": {"User-Agent": BROWSER_UA, "Referer": used_url},
            })
        if not formats:
            raise yt_dlp.utils.ExtractorError(f"No KVS streams found on Xozilla {vid}")
        return {"id": vid, "title": title, "formats": formats}


class FpoFastIE(InfoExtractor):
    """Selects true highest <source label="720p/1080p/2160p"> on fpo.xxx instead of generic 480p."""

    IE_NAME = "fpo_fast"
    _VALID_URL = r"https?://(?:www\.)?fpo\.xxx/videos?/(?P<id>\d+)"

    def _real_extract(self, url: str) -> dict:
        vid = self._match_id(url)
        st, fu, html = _cffi_or_requests_get(url)
        if st != 200 or not html:
            raise yt_dlp.utils.ExtractorError(f"fpo.xxx returned HTTP {st}")
        title = self._og_search_title(html, default=None) or self._html_extract_title(html) or f"fpo_{vid}"
        title = re.sub(r"\s*[-|]\s*FPO.*$", "", title, flags=re.I).strip() or f"fpo_{vid}"
        lc_m = re.search(r"license_code\s*:\s*['\"]([^'\"]+)['\"]", html)
        lc = lc_m.group(1) if lc_m else ""
        formats = []
        seen = set()

        def _add(raw_u: str, lbl: str):
            u = _kvs_decode_url(html_lib.unescape(raw_u.strip()), lc)
            if not u.startswith("http") or u in seen or "/preview" in u.lower():
                return
            seen.add(u)
            low = f"{lbl} {u}".lower()
            hm = re.search(r"(2160|1440|1080|720|480|360)p?", low)
            height = int(hm.group(1)) if hm else (720 if ("hq" in low or "hd" in low) else 480)
            formats.append({"url": u, "format_id": lbl or f"{height}p", "ext": "mp4", "height": height, "http_headers": {"User-Agent": BROWSER_UA, "Referer": fu}})

        for tag in re.findall(r"<source\b[^>]+>", html, re.I):
            sm = re.search(r"""src\s*=\s*['"]([^'"]+)['"]""", tag, re.I)
            if sm:
                lm = re.search(r"""(?:label|title|data-res)\s*=\s*['"]([^'"]+)['"]""", tag, re.I)
                _add(sm.group(1), lm.group(1) if lm else "")
        raw_pairs = re.findall(r"(video_(?:alt_)?url\d*)\s*:\s*['\"]([^'\"]+)['\"]", html)
        labels = dict(re.findall(r"(video_(?:alt_)?url\d*)_text\s*:\s*['\"]([^'\"]+)['\"]", html))
        for k, ru in raw_pairs:
            _add(ru, labels.get(k, k))
        if not formats:
            raise yt_dlp.utils.ExtractorError(f"No streams found on fpo.xxx/{vid}")
        return {"id": vid, "title": title, "formats": formats}


class YouJizzFastIE(InfoExtractor):
    """Fast YouJizz extractor parsing dataEncodings directly (prefers direct HTTPS MP4 for aiohttp+uvloop, HLS fallback)."""

    IE_NAME = "youjizz_fast"
    _VALID_URL = r"https?://(?:www\.)?youjizz\.com/videos/(?:embed/|[^/?#]+-)(?P<id>\d+)(?:\.html)?"

    def _real_extract(self, url: str) -> dict:
        vid = self._match_id(url)
        st, fu, html = _cffi_or_requests_get(url)
        if st != 200 or not html:
            raise yt_dlp.utils.ExtractorError(f"youjizz.com returned HTTP {st}")
        title = self._og_search_title(html, default=None) or self._html_extract_title(html) or f"youjizz_{vid}"
        title = re.sub(r"\s*[-|]\s*YouJizz.*$", "", title, flags=re.I).strip() or f"youjizz_{vid}"

        m_enc = re.search(r"dataEncodings\s*=\s*(\[.*?\]);", html, re.S)
        if not m_enc:
            raise yt_dlp.utils.ExtractorError(f"No dataEncodings found on youjizz.com/{vid}")
        try:
            encs = json.loads(m_enc.group(1))
        except Exception as exc:
            raise yt_dlp.utils.ExtractorError(f"Invalid dataEncodings JSON on youjizz.com/{vid}: {exc}")

        formats = []
        seen = set()
        hdrs = {"User-Agent": BROWSER_UA, "Referer": "https://www.youjizz.com/"}
        for enc in encs:
            if not isinstance(enc, dict):
                continue
            raw_u = str(enc.get("filename") or "").strip()
            if not raw_u:
                continue
            if raw_u.startswith("//"):
                raw_u = "https:" + raw_u
            elif not raw_u.startswith("http"):
                continue
            if raw_u in seen:
                continue
            seen.add(raw_u)
            q_raw = str(enc.get("quality") or enc.get("name") or "")
            hm = re.search(r"(\d{3,4})", q_raw)
            height = int(hm.group(1)) if hm else None
            is_hls = ".m3u8" in raw_u.lower() or "/_hls/" in raw_u.lower()
            if is_hls:
                formats.append({
                    "url": raw_u,
                    "format_id": f"hls-{height or 'auto'}",
                    "ext": "mp4",
                    "height": height,
                    "preference": 1,
                    "protocol": "m3u8_native",
                    "http_headers": hdrs,
                })
            else:
                formats.append({
                    "url": raw_u,
                    "format_id": f"mp4-{height or 'sd'}",
                    "ext": "mp4",
                    "height": height,
                    "preference": 10,
                    "protocol": "https",
                    "http_headers": hdrs,
                })
        if not formats:
            raise yt_dlp.utils.ExtractorError(f"No playable streams found on youjizz.com/{vid}")
        return {"id": vid, "title": title, "formats": formats}


CUSTOM_EXTRACTORS = [
    # Tube & aggregator sites
    EpornerFastIE,
    FpoFastIE,
    YouJizzFastIE,
    XozillaFastIE,
    TxxxNetworkIE,
    TrendyFapIE,
    XXVideossIE,
    AllPornStreamIE,
    PornHD3xIE,
    PornHoarderIE,
    HQPornerIE,
    SxyPrnIE,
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
    ("EpornerFastIE", "eporner.com (native /embed/ -> /xhr/video/ MP4 API)"),
    ("YouJizzFastIE", "youjizz.com (direct dataEncodings MP4/HLS API)"),
    ("XozillaFastIE", "xozilla.com, xozilla.live (curl_cffi + /embed/ KVS)"),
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
    ("Built-in yt-dlp", "pornhub, xvideos, xhamster, xnxx, spankbang, redtube, youporn, tnaflix, noodlemagazine, porntrex, freepornvideos.xxx, 4kporno.xxx, xmegadrive.com, watchporn.to, pxp.news, xxxi.porn, pornoflix.com, fpo.xxx, porn00.tv + 1800+ yt-dlp sites"),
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
# Winning High-Speed Default Engine: aiohttp + uvloop + zero-copy os.pwrite()
# ---------------------------------------------------------------------------

def build_ydl_opts(
    output_dir: Path,
    fmt: str,
    list_formats: bool = False,
    test: bool = False,
    proxy: str | None = None,
    connections: int = 32,
) -> dict:
    """Build yt-dlp options for metadata extraction and fallback downloads."""
    output_dir.mkdir(parents=True, exist_ok=True)
    opts = {
        "outtmpl": str(output_dir / "%(title).60s [%(id).24s].%(ext)s"),
        "trim_file_name": 100,
        "format": fmt,
        "merge_output_format": "mp4",
        "noplaylist": True,
        "continuedl": True,
        "retries": 8,
        "fragment_retries": 8,
        "socket_timeout": 25,
        "hls_prefer_native": True,
        "concurrent_fragment_downloads": max(4, min(connections, 32)),
        "buffersize": 1024 * 1024,
        "windowsfilenames": True,
        "test": test,
    }
    if list_formats:
        opts["listformats"] = True
    if proxy:
        opts["proxy"] = proxy
    return opts


def _install_uvloop_once() -> None:
    try:
        import uvloop  # type: ignore
        uvloop.install()
    except Exception:
        pass


def _cookie_header_from_jar(cookies_jar, target_url: str) -> str:
    if cookies_jar is None:
        return ""
    host = (urlparse(target_url).hostname or "").lower()
    pairs: list[str] = []
    try:
        for c in cookies_jar:
            dom = (getattr(c, "domain", "") or "").lstrip(".").lower()
            if not dom or host == dom or host.endswith("." + dom):
                pairs.append(f"{c.name}={c.value}")
    except Exception:
        pass
    return "; ".join(pairs)


def _build_aiohttp_chunk_plan(total_size: int, chunk_mb: float, keep_alive: bool) -> list[tuple[int, int]]:
    """Build optimal byte-range chunks:
    - keep-alive CDNs (fpvcdn, eporner, ahcdn, etc.): uniform ~3 MiB (or la-tuned) chunks keep
      100% of transfer inside CDN fast-burst windows over warm HTTP/1.1 sockets (170-326 MiB/s!).
    - Connection: close CDNs (zload.cc): large 64 MiB chunks with tapered tail chunks cut TLS handshakes.
    """
    base_sz = max(512 * 1024, int(chunk_mb * 1024 * 1024))
    chunks: list[tuple[int, int]] = []
    pos = 0
    if keep_alive and base_sz <= 8 * 1024 * 1024:
        while pos < total_size:
            end = min(total_size - 1, pos + base_sz - 1)
            chunks.append((pos, end))
            pos = end + 1
        return chunks

    mid_thr = int(total_size * 0.80)
    tail_thr = int(total_size * 0.92)
    mid_sz = max(8 * 1024 * 1024, base_sz // 4)
    tail_sz = max(4 * 1024 * 1024, base_sz // 8)
    while pos < total_size:
        sz = tail_sz if pos >= tail_thr else (mid_sz if pos >= mid_thr else base_sz)
        end = min(total_size - 1, pos + sz - 1)
        chunks.append((pos, end))
        pos = end + 1
    return chunks


def _select_auto_chunk_mb(cdn_url: str, keep_alive: bool) -> float:
    low = (cdn_url or "").lower()
    # Only zload.cc (watchporn.to) lacks a burst buffer -> keep burst chunks for fpo.xxx & other KVS CDNs!
    if not keep_alive or "zload.cc" in low:
        return 64.0
    # videos*.fpo.xxx bursts ~512 KiB per Range request before throttling (~128 KiB/s):
    # 0.5 MiB chunks keep 100% of every request inside the fast burst window!
    if ".fpo.xxx" in low:
        return 0.5
    # pcdn.cdntrex.com (porntrex.com): 1.5 MiB chunks reduce tail stragglers on 100-200 MiB files
    if "cdntrex.com" in low:
        return 1.5
    # cdne-mobile.youjizz.com bursts ~1 MiB per Range request before throttling to ?rate= (~854 KiB/s)
    if "youjizz.com" in low:
        return 1.0
    m_la = re.search(r"[?&]la=(\d+)", cdn_url)
    if m_la:
        return round(max(0.75, min(3.0, (int(m_la.group(1)) - 128) / 1024.0)), 2)
    return 3.0


def _aiohttp_range_download(
    media_url: str,
    dest_path: Path,
    headers: dict[str, str],
    cookies_jar=None,
    proxy: str | None = None,
    max_connections: int = 32,
) -> bool:
    """Winning aiohttp + uvloop + zero-copy os.pwrite() adaptive HTTP Range downloader.
    Auto-tunes zero-throttle concurrency (up to max_connections), uses HTTP/1.1 multi-socket
    keep-alive with 3 MiB burst chunks, multiplicative AIMD backoff on 429/503, and atomic rename.
    """
    if max_connections <= 1:
        return False
    if proxy and not proxy.lower().startswith(("http://", "https://")):
        return False
    try:
        import aiohttp
        import asyncio
    except ImportError:
        return False

    req_headers = {"User-Agent": BROWSER_UA, **{k: v for k, v in (headers or {}).items() if v}}
    cookie_hdr = _cookie_header_from_jar(cookies_jar, media_url)
    if cookie_hdr and "Cookie" not in req_headers:
        req_headers["Cookie"] = cookie_hdr

    async def _run() -> bool:
        cap = max(2, min(64, int(max_connections)))
        connector = aiohttp.TCPConnector(
            limit=cap,
            limit_per_host=cap,
            ttl_dns_cache=300,
            enable_cleanup_closed=True,
        )
        timeout = aiohttp.ClientTimeout(total=None, connect=15, sock_read=40)

        async with aiohttp.ClientSession(connector=connector, timeout=timeout, headers=req_headers) as sess:
            # 1. Range probe to resolve final CDN URL, Content-Length, Accept-Ranges & keep-alive
            #    Retries once on cold-cache HTTP 200 (e.g. Varnish/EdgeCast CDNs like youjizz.com return 200
            #    on the very first uncached Range request and 206 immediately once warmed).
            total_size = 0
            final_url = media_url
            keep_alive = True
            server_hdr = "unknown"
            try:
                for p_att in range(2):
                    async with sess.get(
                        final_url,
                        headers={"Range": "bytes=0-1023" if p_att else "bytes=0-0"},
                        proxy=proxy,
                        allow_redirects=True,
                    ) as probe:
                        final_url = str(probe.url)
                        keep_alive = probe.headers.get("Connection", "").lower() != "close"
                        server_hdr = probe.headers.get("Server", "unknown")
                        if probe.status == 206:
                            cr = probe.headers.get("Content-Range", "")
                            m_sz = re.search(r"/(\d+)$", cr)
                            if not m_sz:
                                return False
                            total_size = int(m_sz.group(1))
                            await probe.read()
                            break
                        if probe.status == 200 and probe.headers.get("Accept-Ranges", "").lower() == "bytes":
                            cl = probe.headers.get("Content-Length", "")
                            if cl.isdigit() and int(cl) >= 1024 * 1024:
                                total_size = int(cl)
                                probe.close()
                                if p_att == 0:
                                    await asyncio.sleep(0.25)
                                    continue
                                break
                        return False
            except Exception:
                return False
            if total_size < 1024 * 1024:
                return False

            if total_size < 1024 * 1024:
                return False

            dest_path.parent.mkdir(parents=True, exist_ok=True)
            if dest_path.exists() and dest_path.stat().st_size == total_size:
                print(f"[aiohttp-pwrite] Already downloaded: {dest_path}  {(urlparse(req_headers.get('Referer') or media_url).netloc or urlparse(final_url).netloc).lower().removeprefix('www.')}", flush=True)
                return True

            # 2. Zero-overhead smart initial concurrency (saves 8-12s per video vs sequential probing!)
            #    Known strict-cap zload.cc starts cleanly at 5 workers; keep-alive CDNs launch at full cap (32)
            #    and rely on real-time multiplicative AIMD (32->16->8->4) if any 429/503 occurs!
            final_low = final_url.lower()
            if "zload.cc" in final_low:
                conns = max(1, min(5, cap))
            elif "youjizz.com" in final_low:
                conns = max(1, min(16, cap))
            elif not keep_alive:
                conns = max(1, min(8, cap))
            else:
                conns = cap
            chunk_mb = _select_auto_chunk_mb(final_url, keep_alive)
            chunks = _build_aiohttp_chunk_plan(total_size, chunk_mb=chunk_mb, keep_alive=keep_alive)
            cdn_host = urlparse(final_url).netloc
            site_label = (urlparse(req_headers.get("Referer") or media_url).netloc or cdn_host).lower().removeprefix("www.")

            print(
                f"[aiohttp+uvloop] {dest_path.name}  {site_label}\n"
                f"[aiohttp+uvloop] CDN={cdn_host} ({server_hdr}, keep-alive={keep_alive}) | "
                f"{total_size / 1048576:.2f} MiB | workers={conns} | chunk={chunk_mb:g} MiB ({len(chunks)} chunks)  {site_label}",
                flush=True,
            )

            # 3. Pre-allocate .part file and stream directly via zero-copy os.pwrite()
            part_path = dest_path.with_suffix(dest_path.suffix + ".part")
            fd = os.open(str(part_path), os.O_CREAT | os.O_RDWR | os.O_TRUNC | getattr(os, "O_BINARY", 0), 0o644)
            os.ftruncate(fd, total_size)
            has_pwrite = hasattr(os, "pwrite")

            work_q: asyncio.Queue[tuple[int, int, int]] = asyncio.Queue()
            for s, e in chunks:
                work_q.put_nowait((s, e, 0))

            downloaded = 0
            retries_429_503 = 0
            recent_throttles: list[float] = []
            last_throttle_t = 0.0
            last_aimd_t = time.perf_counter()
            active_limit = conns
            active_now = 0
            cond = asyncio.Condition()
            abort_err: list[str] = []
            t0 = time.perf_counter()
            last_log_t = t0

            async def _acquire() -> None:
                nonlocal active_now
                async with cond:
                    while active_now >= active_limit and not abort_err:
                        await cond.wait()
                    active_now += 1

            async def _release() -> None:
                nonlocal active_now
                async with cond:
                    active_now = max(0, active_now - 1)
                    cond.notify_all()

            async def worker(wid: int) -> None:
                nonlocal downloaded, retries_429_503, last_throttle_t, last_aimd_t, active_limit, last_log_t
                if not keep_alive and wid > 0:
                    await asyncio.sleep(0.20 * wid)
                while not abort_err:
                    try:
                        s, e, att = work_q.get_nowait()
                    except asyncio.QueueEmpty:
                        return
                    cur = s
                    await _acquire()
                    try:
                        async with sess.get(final_url, headers={"Range": f"bytes={cur}-{e}"}, proxy=proxy) as r:
                            if r.status in (429, 503):
                                now_t = time.perf_counter()
                                retries_429_503 += 1
                                last_throttle_t = now_t
                                recent_throttles[:] = [t for t in recent_throttles if now_t - t <= 15.0]
                                recent_throttles.append(now_t)
                                if len(recent_throttles) >= 2 and (now_t - last_aimd_t) >= 3.0 and active_limit > 1:
                                    active_limit = max(4, active_limit // 2) if active_limit >= 8 else max(1, active_limit - 1)
                                    last_aimd_t = now_t
                                    recent_throttles.clear()
                                    print(f"  [AIMD] HTTP {r.status} -> cutting workers to {active_limit}", flush=True)
                                if att >= 12:
                                    abort_err.append(f"Chunk {s}-{e} exceeded retries (HTTP {r.status})")
                                    return
                                ra = r.headers.get("Retry-After")
                                wait_s = float(ra) if ra and ra.isdigit() else min(10.0, 1.0 * (att + 1) + random.uniform(0.2, 0.7))
                                await asyncio.sleep(wait_s)
                                work_q.put_nowait((cur, e, att + 1))
                                continue

                            # Guard against cold-cache HTTP 200 at non-zero offset (would write byte 0 at cur!)
                            if r.status == 200 and cur > 0:
                                r.close()
                                if att >= 8:
                                    abort_err.append(f"Chunk {s}-{e} returned HTTP 200 for non-zero Range")
                                    return
                                await asyncio.sleep(0.4 * (att + 1))
                                work_q.put_nowait((cur, e, att + 1))
                                continue

                            if r.status not in (200, 206):
                                if att >= 6:
                                    abort_err.append(f"Chunk {s}-{e} HTTP {r.status}")
                                    return
                                await asyncio.sleep(0.8 * (att + 1))
                                work_q.put_nowait((cur, e, att + 1))
                                continue

                            async for blk in r.content.iter_chunked(256 * 1024):
                                if abort_err:
                                    return
                                if not blk:
                                    continue
                                rem = e - cur + 1
                                if len(blk) > rem:
                                    blk = blk[:rem]
                                if has_pwrite:
                                    os.pwrite(fd, blk, cur)
                                else:
                                    os.lseek(fd, cur, os.SEEK_SET)
                                    os.write(fd, blk)
                                n = len(blk)
                                cur += n
                                downloaded += n

                                now_t = time.perf_counter()
                                if active_limit < conns and (now_t - max(last_throttle_t, last_aimd_t)) >= 45.0:
                                    active_limit += 1
                                    last_aimd_t = now_t
                                    async with cond:
                                        cond.notify_all()
                                if (now_t - last_log_t) >= 2.0:
                                    last_log_t = now_t
                                    spd = (downloaded / 1048576.0) / max(now_t - t0, 1e-6)
                                    pct = (downloaded / total_size) * 100.0
                                    print(
                                        f"  [aiohttp+uvloop] {pct:5.1f}% of {total_size/1048576:6.1f} MiB | "
                                        f"avg={spd:6.2f} MiB/s ({spd*8.3886:6.1f} Mbps) | w={active_limit} | 429/503={retries_429_503}  {site_label}",
                                        flush=True,
                                    )
                                if cur > e:
                                    break

                            if not abort_err and cur <= e:
                                if att >= 10:
                                    abort_err.append(f"Chunk {s}-{e} truncated at {cur}")
                                    return
                                await asyncio.sleep(min(4.0, 0.5 * (att + 1)))
                                work_q.put_nowait((cur, e, att + 1))
                    except Exception as exc:
                        if att >= 8:
                            abort_err.append(f"Chunk {s}-{e} error: {exc}")
                            return
                        await asyncio.sleep(min(5.0, 0.6 * (att + 1)))
                        work_q.put_nowait((cur, e, att + 1))
                    finally:
                        await _release()

            try:
                await asyncio.gather(*(worker(i) for i in range(conns)))
            finally:
                os.close(fd)

            if abort_err or downloaded != total_size:
                print(
                    f"[aiohttp+uvloop] Incomplete ({downloaded}/{total_size}, err={abort_err[:1]}); falling back to yt-dlp  {site_label}",
                    flush=True,
                )
                part_path.unlink(missing_ok=True)
                return False

            elapsed = max(time.perf_counter() - t0, 1e-6)
            spd = (total_size / 1048576.0) / elapsed
            if dest_path.exists():
                dest_path.unlink()
            os.replace(part_path, dest_path)
            print(
                f"[aiohttp+uvloop] DONE: {total_size/1048576:.2f} MiB in {elapsed:.2f}s "
                f"({spd:.2f} MiB/s | {spd*8.3886:.1f} Mbps | w={conns}->{active_limit} | 429/503={retries_429_503})  {site_label}",
                flush=True,
            )
            return True

    _install_uvloop_once()
    try:
        return asyncio.run(_run())
    except KeyboardInterrupt:
        raise
    except Exception as exc:
        print(f"[aiohttp+uvloop] Fallback to native yt-dlp ({exc})  {(urlparse(req_headers.get('Referer') or media_url).netloc).lower().removeprefix('www.')}", flush=True)
        return False


def _strip_fake_image_ts_prefix(data: bytes) -> bytes:
    """Strip fake PNG/JPEG/GIF disguise headers prepended to MPEG-TS segments (e.g. cdnamz.me / pornhd3x)."""
    if len(data) < 376 or data[0] == 0x47:
        return data
    if data.startswith((b"\x89PNG", b"\xff\xd8\xff", b"GIF8", b"RIFF")):
        search_lim = min(len(data) - 376, 8192)
        idx = data.find(b"\x47", 4, search_lim)
        while idx != -1:
            if data[idx + 188] == 0x47 and (idx + 376 >= len(data) or data[idx + 376] == 0x47):
                return data[idx:]
            idx = data.find(b"\x47", idx + 1, search_lim)
    return data


def _aiohttp_hls_download(
    m3u8_url: str,
    dest_path: Path,
    headers: dict[str, str],
    cookies_jar=None,
    proxy: str | None = None,
    max_connections: int = 32,
) -> bool:
    """Winning aiohttp + uvloop 32-worker parallel HLS (.m3u8) downloader + instant ffmpeg -c copy remux."""
    if max_connections <= 1 or not shutil.which("ffmpeg"):
        return False
    if proxy and not proxy.lower().startswith(("http://", "https://")):
        return False
    try:
        import aiohttp
        import asyncio
        import tempfile
    except ImportError:
        return False

    req_headers = {"User-Agent": BROWSER_UA, **{k: v for k, v in (headers or {}).items() if v}}
    cookie_hdr = _cookie_header_from_jar(cookies_jar, m3u8_url)
    if cookie_hdr and "Cookie" not in req_headers:
        req_headers["Cookie"] = cookie_hdr

    async def _run() -> bool:
        cap = max(4, min(32, int(max_connections)))
        connector = aiohttp.TCPConnector(limit=cap, limit_per_host=cap, ttl_dns_cache=300, enable_cleanup_closed=True)
        timeout = aiohttp.ClientTimeout(total=None, connect=15, sock_read=30)

        async with aiohttp.ClientSession(connector=connector, timeout=timeout, headers=req_headers) as sess:
            async with sess.get(m3u8_url, proxy=proxy, allow_redirects=True) as mr:
                if mr.status != 200:
                    return False
                media_url = str(mr.url)
                txt = await mr.text(errors="replace")

            if "#EXT-X-STREAM-INF" in txt:
                variants: list[tuple[int, str]] = []
                lines = [l.strip() for l in txt.splitlines() if l.strip()]
                for i, ln in enumerate(lines):
                    if ln.startswith("#EXT-X-STREAM-INF") and i + 1 < len(lines) and not lines[i + 1].startswith("#"):
                        bw_m = re.search(r"BANDWIDTH=(\d+)", ln)
                        variants.append((int(bw_m.group(1)) if bw_m else 0, urljoin(media_url, lines[i + 1])))
                if variants:
                    variants.sort(key=lambda x: x[0], reverse=True)
                    async with sess.get(variants[0][1], proxy=proxy, allow_redirects=True) as vr:
                        if vr.status != 200:
                            return False
                        media_url = str(vr.url)
                        txt = await vr.text(errors="replace")

            # Let native yt-dlp handle AES-128 encrypted playlists cleanly
            if "#EXT-X-KEY" in txt and "METHOD=NONE" not in txt:
                return False

            init_url = ""
            m_map = re.search(r'#EXT-X-MAP:URI="([^"]+)"', txt)
            if m_map:
                init_url = urljoin(media_url, m_map.group(1))

            seg_urls = [urljoin(media_url, ln.strip()) for ln in txt.splitlines() if ln.strip() and not ln.strip().startswith("#")]
            if not seg_urls:
                return False

            workers = min(cap, len(seg_urls))
            tmp_dir = Path(tempfile.mkdtemp(prefix="hls_aiohttp_"))
            site_label = (urlparse(req_headers.get("Referer") or m3u8_url).netloc or urlparse(m3u8_url).netloc).lower().removeprefix("www.")
            print(
                f"[aiohttp+uvloop HLS] {dest_path.name} | {len(seg_urls)} segments | workers={workers}  {site_label}",
                flush=True,
            )

            q: asyncio.Queue[tuple[int, str, int]] = asyncio.Queue()
            if init_url:
                q.put_nowait((-1, init_url, 0))
            for idx, su in enumerate(seg_urls):
                q.put_nowait((idx, su, 0))

            downloaded = 0
            done_segs = 0
            retries = 0
            abort_err: list[str] = []
            t0 = time.perf_counter()

            async def seg_worker() -> None:
                nonlocal downloaded, done_segs, retries
                while not abort_err:
                    try:
                        idx, su, att = q.get_nowait()
                    except asyncio.QueueEmpty:
                        return
                    try:
                        async with sess.get(su, proxy=proxy) as sr:
                            if sr.status in (429, 503):
                                retries += 1
                                if att >= 10:
                                    abort_err.append(f"Seg {idx} HTTP {sr.status}")
                                    return
                                await asyncio.sleep(min(6.0, 0.7 * (att + 1)))
                                q.put_nowait((idx, su, att + 1))
                                continue
                            if sr.status != 200:
                                if att >= 6:
                                    abort_err.append(f"Seg {idx} HTTP {sr.status}")
                                    return
                                await asyncio.sleep(0.5 * (att + 1))
                                q.put_nowait((idx, su, att + 1))
                                continue
                            raw = await sr.read()
                            if idx >= 0 and not init_url:
                                raw = _strip_fake_image_ts_prefix(raw)
                            (tmp_dir / ("init.bin" if idx == -1 else f"seg_{idx:06d}.bin")).write_bytes(raw)
                            downloaded += len(raw)
                            if idx >= 0:
                                done_segs += 1
                    except Exception as exc:
                        if att >= 8:
                            abort_err.append(f"Seg {idx}: {exc}")
                            return
                        await asyncio.sleep(min(4.0, 0.5 * (att + 1)))
                        q.put_nowait((idx, su, att + 1))

            try:
                await asyncio.gather(*(seg_worker() for _ in range(workers)))
                if abort_err or done_segs != len(seg_urls):
                    return False

                elapsed = max(time.perf_counter() - t0, 1e-6)
                spd = (downloaded / 1048576.0) / elapsed
                raw_joined = tmp_dir / ("joined.mp4" if init_url else "joined.ts")
                with raw_joined.open("wb") as out_f:
                    if init_url and (tmp_dir / "init.bin").is_file():
                        out_f.write((tmp_dir / "init.bin").read_bytes())
                    for idx in range(len(seg_urls)):
                        out_f.write((tmp_dir / f"seg_{idx:06d}.bin").read_bytes())

                dest_path.parent.mkdir(parents=True, exist_ok=True)
                remux_path = dest_path.with_suffix(".mp4")
                remux = subprocess.run(
                    ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(raw_joined), "-c", "copy", "-movflags", "+faststart", str(remux_path)],
                    check=False,
                )
                if remux.returncode != 0 or not remux_path.is_file() or remux_path.stat().st_size < 10240:
                    return False
                if remux_path != dest_path:
                    os.replace(remux_path, dest_path)
                print(
                    f"[aiohttp+uvloop HLS] DONE: {downloaded/1048576:.2f} MiB in {elapsed:.2f}s "
                    f"({spd:.2f} MiB/s | {spd*8.3886:.1f} Mbps | 429/503={retries})  {site_label}",
                    flush=True,
                )
                return True
            finally:
                shutil.rmtree(tmp_dir, ignore_errors=True)

    _install_uvloop_once()
    try:
        return asyncio.run(_run())
    except KeyboardInterrupt:
        raise
    except Exception as exc:
        print(f"[aiohttp+uvloop HLS] Fallback to native yt-dlp ({exc})  {(urlparse(req_headers.get('Referer') or m3u8_url).netloc).lower().removeprefix('www.')}", flush=True)
        return False


def _try_fast_download(ydl: yt_dlp.YoutubeDL, info: dict, opts: dict, connections: int) -> str | None:
    """Default aiohttp + uvloop + os.pwrite() engine for both direct HTTP MP4 and HLS (.m3u8) streams."""
    if opts.get("test") or connections <= 1:
        return None
    if info.get("requested_formats"):
        return None
    proto = (info.get("protocol") or "").lower()
    media_url = info.get("url") or ""
    if not media_url.startswith("http"):
        return None
    dest_path = Path(ydl.prepare_filename(info))
    headers = dict(info.get("http_headers") or {})
    if "Referer" not in headers and info.get("webpage_url"):
        headers["Referer"] = info["webpage_url"]

    if "m3u8" in proto or ".m3u8" in media_url.lower():
        if dest_path.suffix.lower() != ".mp4":
            dest_path = dest_path.with_suffix(".mp4")
        ok = _aiohttp_hls_download(
            m3u8_url=media_url,
            dest_path=dest_path,
            headers=headers,
            cookies_jar=getattr(ydl, "cookiejar", None),
            proxy=opts.get("proxy"),
            max_connections=connections,
        )
        return str(dest_path) if ok else None

    if "dash" in proto or ".mpd" in media_url.lower():
        return None

    ok = _aiohttp_range_download(
        media_url=media_url,
        dest_path=dest_path,
        headers=headers,
        cookies_jar=getattr(ydl, "cookiejar", None),
        proxy=opts.get("proxy"),
        max_connections=connections,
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
    """Universal fallback for unknown adult sites: HTML5 <source>, KVS flashvars, embed iframes, or packed JS."""
    st, _, html = _cffi_or_requests_get(url, timeout=20)
    if st != 200 or not html:
        return None

    # 1. HTML5 <source src="..." label="2160p/1080p/720p"> tags (4kporno.xxx, fpo.xxx, freepornvideos.xxx, etc.)
    src_formats = []
    seen_s = set()
    for tag in re.findall(r"<source\b[^>]+>", html, re.I):
        sm = re.search(r"""src\s*=\s*['"]([^'"]+)['"]""", tag, re.I)
        if not sm:
            continue
        u = html_lib.unescape(sm.group(1).strip())
        if not u.startswith("http") or u in seen_s or "/preview" in u.lower():
            continue
        seen_s.add(u)
        lm = re.search(r"""(?:label|title|data-res)\s*=\s*['"]([^'"]+)['"]""", tag, re.I)
        lbl = lm.group(1) if lm else "mp4"
        hm = re.search(r"(\d{3,4})p", f"{lbl} {u}", re.I)
        src_formats.append({
            "url": u,
            "format_id": lbl,
            "ext": "mp4",
            "height": int(hm.group(1)) if hm else None,
            "http_headers": {"User-Agent": BROWSER_UA, "Referer": url},
        })
    if src_formats:
        title_m = re.search(r"<title[^>]*>(.*?)</title>", html, re.S | re.I)
        title = html_lib.unescape(title_m.group(1).strip()) if title_m else urlparse(url).netloc
        return {"id": hashlib.md5(url.encode()).hexdigest()[:12], "title": title, "formats": src_formats}

    # 2. KVS flashvars (video_url / video_alt_url* + license_code)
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
            formats.append({
                "url": decoded,
                "format_id": key,
                "ext": "mp4",
                "http_headers": {"User-Agent": BROWSER_UA, "Referer": url},
            })
        if formats:
            title_m = re.search(r"<title[^>]*>(.*?)</title>", html, re.S | re.I)
            title = html_lib.unescape(title_m.group(1).strip()) if title_m else urlparse(url).netloc
            return {"id": hashlib.md5(url.encode()).hexdigest()[:12], "title": title, "formats": formats}

    # 3. Known embed iframes via registered extractors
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

    # 4. Packed JS / direct .m3u8 or .mp4 URLs
    blob = _unpack_all_packer_js(html) + "\n" + html
    media = re.findall(r'["\'](https?://[^"\'\s<>\\]+(?:\.m3u8|\.mp4)[^"\'\s<>\\]*)["\']', blob, re.I)
    for mu in media:
        low = mu.lower()
        if any(bad in low for bad in ("preview", "thumb", "trailer", "promo")):
            continue
        return {
            "id": hashlib.md5(url.encode()).hexdigest()[:12],
            "title": urlparse(url).netloc,
            "formats": [{
                "url": mu,
                "format_id": "hls" if ".m3u8" in low else "mp4",
                "ext": "mp4",
                "http_headers": {"User-Agent": BROWSER_UA, "Referer": url},
            }],
        }
    return None


def _run_yt_dlp(url: str, opts: dict, list_formats: bool = False, connections: int = 32) -> str | None:
    """Extract stream via yt-dlp/custom extractors and download via aiohttp+uvloop+os.pwrite() by default."""
    return _run_yt_dlp_once(url, dict(opts), list_formats=list_formats, connections=connections)


def _run_yt_dlp_once(url: str, opts: dict, list_formats: bool = False, connections: int = 32) -> str | None:
    with create_ydl(opts) as ydl:
        try:
            if list_formats:
                ydl.extract_info(url, download=False)
                return None
            if not opts.get("test") and connections > 1:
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
    connections: int = 32,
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
    connections: int = 32,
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
    print(f"[voe-upload] Uploading {fp.name} ({size_mb:.2f} MiB)  voe.sx", flush=True)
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
    print(f"[voe-upload] Uploaded in {elapsed:.1f}s ({speed_mb:.2f} MiB/s) -> {embed_url}  voe.sx", flush=True)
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
        default=32,
        help="Max parallel connections for aiohttp+uvloop+os.pwrite() engine (auto-tuned per CDN; default: 32; set 1 for native yt-dlp)",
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




def get_next_voe_number(db_path: str | Path = "voedatabase.json") -> int:
    p = Path(db_path)
    if not p.is_file():
        return 1
    try:
        data = json.loads(p.read_text(encoding="utf-8", errors="replace"))
        if isinstance(data, list) and data:
            return max(int(item.get("slno") or item.get("no") or 0) for item in data if isinstance(item, dict)) + 1
    except Exception:
        pass
    return 1


def probe_video_resolution(file_path: str | Path) -> str:
    """Return max video resolution like '1920x1080' via ffprobe, or '' if unavailable."""
    try:
        if not file_path or not Path(file_path).is_file() or not shutil.which("ffprobe"):
            return ""
        raw = subprocess.check_output(
            [
                "ffprobe", "-v", "error", "-select_streams", "v:0",
                "-show_entries", "stream=width,height", "-of", "json", str(file_path),
            ],
            stderr=subprocess.DEVNULL,
            timeout=15,
        )
        streams = json.loads(raw.decode("utf-8", errors="replace")).get("streams") or []
        if streams and streams[0].get("width") and streams[0].get("height"):
            return f"{streams[0]['width']}x{streams[0]['height']}"
    except Exception:
        pass
    return ""


def append_voe_database_entry(
    voe_link: str,
    studio_url: str = "",
    download_url: str = "",
    studio_title: str = "",
    studio_upload_date: str = "",
    studio_thumbnail: str = "",
    models: list[str] | str = "",
    studio_subsite: str = "",
    runtime: str | int = "",
    file_size: str = "",
    max_resolution: str = "",
    match_rates: dict | None = None,
    voe_no: int | None = None,
    db_path: str | Path = "voedatabase.json",
) -> dict:
    """Append a numbered record (1, 2, 3...) to voedatabase.json in the repo."""
    from datetime import datetime, timezone
    p = Path(db_path)
    entries: list[dict] = []
    if p.is_file():
        try:
            loaded = json.loads(p.read_text(encoding="utf-8", errors="replace"))
            if isinstance(loaded, list):
                entries = loaded
        except Exception:
            entries = []

    norm_studio = (studio_url or "").strip().rstrip("/").lower()
    norm_voe = (voe_link or "").strip().rstrip("/").lower()
    for existing in entries:
        if not isinstance(existing, dict):
            continue
        ex_st = str(existing.get("studio_url") or "").strip().rstrip("/").lower()
        ex_voe = str(existing.get("voe_link") or "").strip().rstrip("/").lower()
        if (norm_studio and ex_st == norm_studio) or (norm_voe and ex_voe == norm_voe):
            print(f"[voe-db] Duplicate skipped (already saved as slno={existing.get('slno') or existing.get('no')}): {studio_url or voe_link}", flush=True)
            return existing

    next_no = voe_no if (voe_no and voe_no > 0) else (
        max((int(x.get("slno") or x.get("no") or 0) for x in entries if isinstance(x, dict)), default=0) + 1
    )
    if isinstance(models, list):
        models_val = [str(m).strip() for m in models if str(m).strip()]
    else:
        models_val = [m.strip() for m in str(models or "").split(",") if m.strip()]

    rec = {
        "slno": next_no,
        "voe_title": str(next_no),
        "voe_link": voe_link,
        "studio_url": studio_url,
        "studio_thumbnail": studio_thumbnail,
        "download_url": download_url,
        "studio_title": studio_title,
        "models": models_val,
        "studio_subsite": str(studio_subsite or "").strip(),
        "runtime": str(runtime or "").strip(),
        "file_size": str(file_size or "").strip(),
        "max_resolution": str(max_resolution or "").strip(),
        "match_rates": match_rates or {},
        "studio_upload_date": studio_upload_date,
        "voe_upload_date": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
    }
    entries.append(rec)
    def _fmt_entry(it: dict) -> str:
        j = lambda v: json.dumps(v, ensure_ascii=False)
        return (
            f"{{\n"
            f'  "slno": {j(it.get("slno"))}, "voe_title": {j(it.get("voe_title"))}, "voe_link": {j(it.get("voe_link"))},\n'
            f'  "studio_url": {j(it.get("studio_url"))},\n'
            f'  "studio_thumbnail": {j(it.get("studio_thumbnail"))}, "download_url": {j(it.get("download_url"))},\n'
            f'  "studio_title": {j(it.get("studio_title"))},\n'
            f'  "models": {j(it.get("models"))}, "studio_subsite": {j(it.get("studio_subsite"))},\n'
            f'  "runtime": {j(it.get("runtime"))}, "file_size": {j(it.get("file_size"))}, "max_resolution": {j(it.get("max_resolution"))},\n'
            f'  "match_rates": {j(it.get("match_rates"))},\n'
            f'  "studio_upload_date": {j(it.get("studio_upload_date"))}, "voe_upload_date": {j(it.get("voe_upload_date"))}\n'
            f"}}"
        )
    p.write_text("[\n" + ",\n".join(_fmt_entry(item) for item in entries) + "\n]\n", encoding="utf-8")
    print(f"[voe-db] Saved #{next_no} to {p.name}", flush=True)
    voe_tok = (os.getenv("VOE_DB_TOKEN") or "").strip()
    if voe_tok:
        try:
            api_url = "https://api.github.com/repos/dokkarrr/voedatabase-private/contents/voedatabase.json"
            hdrs = {
                "Authorization": f"Bearer {voe_tok}",
                "Accept": "application/vnd.github+json",
                "User-Agent": "githubautoadult",
                "Content-Type": "application/json",
            }
            cur_sha = None
            try:
                cur_resp = requests.get(api_url + "?ref=main", headers=hdrs, timeout=15)
                if cur_resp.status_code == 200:
                    cur_sha = cur_resp.json().get("sha")
            except Exception:
                pass
            payload = {
                "message": f"Add slno #{next_no} to private voedatabase.json",
                "branch": "main",
                "content": base64.b64encode(p.read_bytes()).decode("ascii"),
            }
            if cur_sha:
                payload["sha"] = cur_sha
            pr = requests.put(api_url, headers=hdrs, json=payload, timeout=20)
            if pr.status_code in (200, 201):
                print(f"[voe-db] Synced #{next_no} immediately to private repo dokkarrr/voedatabase-private", flush=True)
            else:
                print(f"[voe-db] Immediate private sync HTTP {pr.status_code} (will retry at end of run)", flush=True)
        except Exception as exc:
            print(f"[voe-db] Immediate private sync error: {exc} (will retry at end of run)", flush=True)
    return rec


if __name__ == "__main__":
    raise SystemExit(main())
