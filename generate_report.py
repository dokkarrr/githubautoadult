#!/usr/bin/env python3
"""Generate a static, visually stunning report.html (+ docs/index.html & docs/report.html)
for GitHub Pages showing Matched/VOE-Uploaded vs Unmatched/Failed studio videos.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote, urlparse

ROOT = Path(__file__).resolve().parent


def _infer_studio(url: str) -> str:
    host = (urlparse(url).hostname or "").lower().removeprefix("www.")
    mapping = {
        "naughtyamerica.com": "Naughty America",
        "brazzers.com": "Brazzers",
        "vixen.com": "Vixen",
        "blacked.com": "Blacked",
        "blackedraw.com": "Blacked Raw",
        "tushy.com": "Tushy",
        "tushyraw.com": "Tushy Raw",
        "deeper.com": "Deeper",
        "slayed.com": "Slayed",
        "milfy.com": "Milfy",
        "wifey.com": "Wifey",
        "bellesa.co": "Bellesa",
        "bellesahouse.com": "Bellesa House",
        "nubilefilms.com": "Nubile Films",
        "nubiles-porn.com": "Nubiles Porn",
        "nubilesporn.com": "Nubiles Porn",
        "momsteachsex.com": "Moms Teach Sex",
        "nfbusty.com": "NF Busty",
        "girlsonlyporn.com": "Girls Only Porn",
        "hotcrazymess.com": "Hot Crazy Mess",
        "thatsitcomshow.com": "That Sitcom Show",
        "realitykings.com": "Reality Kings",
        "mofos.com": "Mofos",
        "twistys.com": "Twistys",
        "babes.com": "Babes",
        "digitalplayground.com": "Digital Playground",
        "fakehub.com": "FakeHub",
        "sexyhub.com": "SexyHub",
        "teamskeet.com": "TeamSkeet",
    }
    if host in mapping:
        return mapping[host]
    for dom, label in mapping.items():
        if host.endswith(dom):
            return label
    return host.split(".")[0].title() if host else "Unknown"


def _title_from_url(url: str) -> str:
    parts = [p for p in urlparse(url).path.split("/") if p]
    if not parts:
        return url
    slug = unquote(parts[-1])
    slug = re.sub(r"\.(?:html?|php)$", "", slug, flags=re.I)
    slug = re.sub(r"-\d{4,}$", "", slug)
    return " ".join(re.sub(r"[-_]+", " ", slug).split()).title() or url


def load_all_entries(root: Path = ROOT) -> list[dict]:
    by_url: dict[str, dict] = {}

    # 1. Rich metadata from voe_report_data.json (if present)
    data_path = root / "voe_report_data.json"
    if data_path.is_file():
        try:
            raw = json.loads(data_path.read_text(encoding="utf-8", errors="replace"))
            if isinstance(raw, list):
                for item in raw:
                    if not isinstance(item, dict):
                        continue
                    u = str(item.get("url") or "").strip()
                    if not u:
                        continue
                    by_url[u] = {
                        "url": u,
                        "studio": str(item.get("studio") or _infer_studio(u)),
                        "title": str(item.get("title") or _title_from_url(u)),
                        "models": item.get("models") if isinstance(item.get("models"), list) else (
                            [m.strip() for m in str(item.get("models") or "").split(",") if m.strip()]
                        ),
                        "date": str(item.get("date") or ""),
                        "duration": str(item.get("duration") or ""),
                        "image": str(item.get("image") or ""),
                        "status": str(item.get("status") or "unmatched").lower(),
                        "matched_url": str(item.get("matched_url") or ""),
                        "reason": str(item.get("reason") or ""),
                        "updated_at": str(item.get("updated_at") or ""),
                    }
        except Exception:
            pass

    # 2. Errors / unmatched from errors_facing_urls.txt
    err_path = root / "errors_facing_urls.txt"
    if err_path.is_file():
        for line in err_path.read_text(encoding="utf-8", errors="replace").splitlines():
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            # Format: main_url + matched_url = reason
            m = re.match(r"^(https?://\S+)\s+\+\s+(\S+)\s+=\s+(.+)$", s)
            if m:
                u, matched_u, reason = m.group(1).strip(), m.group(2).strip(), m.group(3).strip()
            elif s.startswith(("http://", "https://")):
                u, matched_u, reason = s.split()[0], "", "Unmatched / Download failed"
            else:
                continue
            if matched_u.lower() == "none":
                matched_u = ""
            if u not in by_url:
                by_url[u] = {
                    "url": u,
                    "studio": _infer_studio(u),
                    "title": _title_from_url(u),
                    "models": [],
                    "date": "",
                    "duration": "",
                    "image": "",
                    "status": "unmatched",
                    "matched_url": matched_u,
                    "reason": reason,
                    "updated_at": "",
                }
            elif by_url[u].get("status") != "matched":
                by_url[u]["status"] = "unmatched"
                if reason:
                    by_url[u]["reason"] = reason
                if matched_u and not by_url[u].get("matched_url"):
                    by_url[u]["matched_url"] = matched_u

    # 3. Matched & uploaded to VOE from alreadydownloaduploadedurls.txt (always overrides unmatched)
    done_path = root / "alreadydownloaduploadedurls.txt"
    if done_path.is_file():
        for line in done_path.read_text(encoding="utf-8", errors="replace").splitlines():
            s = line.strip()
            if not s or s.startswith("#") or not s.startswith(("http://", "https://")):
                continue
            u = s.split()[0]
            if u not in by_url:
                by_url[u] = {
                    "url": u,
                    "studio": _infer_studio(u),
                    "title": _title_from_url(u),
                    "models": [],
                    "date": "",
                    "duration": "",
                    "image": "",
                    "status": "matched",
                    "matched_url": "",
                    "reason": "Downloaded & uploaded to VOE",
                    "updated_at": "",
                }
            else:
                by_url[u]["status"] = "matched"
                if not by_url[u].get("reason") or "FAILED" in by_url[u]["reason"].upper():
                    by_url[u]["reason"] = "Downloaded & uploaded to VOE"

    entries = list(by_url.values())
    # Sort: newest updated_at first, then matched before unmatched, then studio/title
    entries.sort(
        key=lambda e: (
            e.get("updated_at") or "",
            1 if e.get("status") == "matched" else 0,
            e.get("date") or "",
        ),
        reverse=True,
    )
    return entries


HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>VOE Auto-Downloader &bull; Match Report</title>
  <link rel="preconnect" href="https://fonts.googleapis.com" />
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />
  <link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&display=swap" rel="stylesheet" />
  <style>
    :root {
      --bg: #070a12;
      --bg2: #0e1424;
      --card: rgba(18, 25, 43, 0.78);
      --card-hover: rgba(26, 36, 61, 0.92);
      --border: rgba(148, 163, 184, 0.14);
      --text: #f1f5f9;
      --muted: #94a3b8;
      --green: #10b981;
      --green-soft: rgba(16, 185, 129, 0.15);
      --rose: #f43f5e;
      --rose-soft: rgba(244, 63, 94, 0.15);
      --indigo: #6366f1;
      --cyan: #06b6d4;
      --amber: #f59e0b;
    }
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body {
      font-family: 'Inter', system-ui, -apple-system, sans-serif;
      background:
        radial-gradient(ellipse 80% 50% at 15% -10%, rgba(99, 102, 241, 0.22), transparent 60%),
        radial-gradient(ellipse 70% 45% at 85% 0%, rgba(16, 185, 129, 0.15), transparent 55%),
        radial-gradient(ellipse 60% 40% at 50% 100%, rgba(244, 63, 94, 0.10), transparent 60%),
        var(--bg);
      color: var(--text);
      min-height: 100vh;
      line-height: 1.5;
    }
    .wrap { max-width: 1400px; margin: 0 auto; padding: 28px 22px 64px; }
    header {
      display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
      gap: 16px; margin-bottom: 28px;
    }
    .brand { display: flex; align-items: center; gap: 14px; }
    .logo {
      width: 46px; height: 46px; border-radius: 14px;
      background: linear-gradient(135deg, var(--indigo), var(--cyan));
      display: grid; place-items: center; font-weight: 800; font-size: 20px; color: #fff;
      box-shadow: 0 8px 28px rgba(99, 102, 241, 0.38);
    }
    h1 { font-size: 1.65rem; font-weight: 800; letter-spacing: -0.02em; }
    .subtitle { color: var(--muted); font-size: 0.88rem; margin-top: 2px; }
    .updated-pill {
      display: inline-flex; align-items: center; gap: 8px;
      padding: 8px 14px; border-radius: 999px;
      background: var(--card); border: 1px solid var(--border);
      font-size: 0.82rem; color: var(--muted); backdrop-filter: blur(12px);
    }
    .dot {
      width: 8px; height: 8px; border-radius: 50%; background: var(--green);
      box-shadow: 0 0 10px var(--green);
    }

    /* KPI Grid */
    .kpis {
      display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
      gap: 16px; margin-bottom: 24px;
    }
    .kpi {
      background: var(--card); border: 1px solid var(--border); border-radius: 18px;
      padding: 20px 22px; backdrop-filter: blur(14px);
      transition: transform .18s ease, border-color .18s ease;
    }
    .kpi:hover { transform: translateY(-2px); border-color: rgba(148, 163, 184, 0.3); }
    .kpi-label { font-size: 0.78rem; text-transform: uppercase; letter-spacing: 0.08em; color: var(--muted); font-weight: 600; }
    .kpi-val { font-size: 2rem; font-weight: 800; margin-top: 6px; letter-spacing: -0.03em; }
    .kpi-sub { font-size: 0.8rem; color: var(--muted); margin-top: 4px; }
    .kpi.green .kpi-val { color: var(--green); }
    .kpi.rose .kpi-val { color: var(--rose); }
    .kpi.cyan .kpi-val { color: var(--cyan); }
    .bar-track {
      height: 7px; background: rgba(148, 163, 184, 0.14); border-radius: 999px;
      overflow: hidden; margin-top: 12px;
    }
    .bar-fill {
      height: 100%; border-radius: 999px;
      background: linear-gradient(90deg, var(--green), var(--cyan));
      transition: width .5s ease;
    }

    /* Controls */
    .controls {
      display: flex; flex-wrap: wrap; align-items: center; gap: 12px;
      background: var(--card); border: 1px solid var(--border); border-radius: 16px;
      padding: 14px 16px; margin-bottom: 16px; backdrop-filter: blur(14px);
    }
    .tabs { display: flex; gap: 6px; flex-wrap: wrap; }
    .tab {
      border: 1px solid var(--border); background: transparent; color: var(--muted);
      padding: 8px 14px; border-radius: 10px; font-weight: 600; font-size: 0.84rem;
      cursor: pointer; transition: all .15s ease;
    }
    .tab:hover { color: var(--text); border-color: rgba(148, 163, 184, 0.35); }
    .tab.active { background: var(--indigo); color: #fff; border-color: var(--indigo); box-shadow: 0 4px 16px rgba(99,102,241,0.35); }
    .tab.active.green { background: var(--green); border-color: var(--green); box-shadow: 0 4px 16px rgba(16,185,129,0.35); }
    .tab.active.rose { background: var(--rose); border-color: var(--rose); box-shadow: 0 4px 16px rgba(244,63,94,0.35); }

    .search-box {
      flex: 1; min-width: 220px; position: relative;
    }
    .search-box input {
      width: 100%; padding: 9px 14px; border-radius: 10px;
      background: rgba(7, 10, 18, 0.65); border: 1px solid var(--border);
      color: var(--text); font-size: 0.88rem; outline: none;
    }
    .search-box input:focus { border-color: var(--cyan); }
    .select {
      padding: 9px 12px; border-radius: 10px;
      background: rgba(7, 10, 18, 0.75); border: 1px solid var(--border);
      color: var(--text); font-size: 0.84rem; outline: none; cursor: pointer;
    }

    /* Studio Pills */
    .studios {
      display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 22px;
    }
    .studio-pill {
      display: inline-flex; align-items: center; gap: 6px;
      padding: 6px 12px; border-radius: 999px; font-size: 0.78rem; font-weight: 600;
      background: var(--card); border: 1px solid var(--border); color: var(--muted);
      cursor: pointer; transition: all .15s ease;
    }
    .studio-pill:hover { color: var(--text); border-color: rgba(148,163,184,0.35); }
    .studio-pill.active { background: rgba(6, 182, 212, 0.18); border-color: var(--cyan); color: #fff; }
    .studio-pill .cnt {
      padding: 1px 7px; border-radius: 999px; background: rgba(255,255,255,0.08); font-size: 0.72rem;
    }

    /* Cards Grid */
    .grid {
      display: grid; grid-template-columns: repeat(auto-fill, minmax(320px, 1fr));
      gap: 18px;
    }
    .card {
      background: var(--card); border: 1px solid var(--border); border-radius: 18px;
      overflow: hidden; display: flex; flex-direction: column;
      transition: transform .18s ease, border-color .18s ease, box-shadow .18s ease;
    }
    .card:hover {
      transform: translateY(-3px); border-color: rgba(148, 163, 184, 0.32);
      box-shadow: 0 14px 36px rgba(0, 0, 0, 0.45);
    }
    .thumb {
      position: relative; width: 100%; aspect-ratio: 16 / 9;
      background: linear-gradient(135deg, #131c33, #1e293b);
      overflow: hidden; display: flex; align-items: center; justify-content: center;
    }
    .thumb img { width: 100%; height: 100%; object-fit: cover; display: block; }
    .thumb-placeholder {
      font-weight: 800; font-size: 1.05rem; letter-spacing: 0.06em; text-transform: uppercase;
      color: rgba(255,255,255,0.28); text-align: center; padding: 12px;
    }
    .badge {
      position: absolute; top: 10px; left: 10px;
      padding: 4px 10px; border-radius: 999px; font-size: 0.7rem; font-weight: 700;
      letter-spacing: 0.04em; text-transform: uppercase; backdrop-filter: blur(8px);
    }
    .badge.matched { background: rgba(16, 185, 129, 0.9); color: #022c22; }
    .badge.unmatched { background: rgba(244, 63, 94, 0.9); color: #fff; }
    .studio-tag {
      position: absolute; top: 10px; right: 10px;
      padding: 4px 10px; border-radius: 999px; font-size: 0.7rem; font-weight: 600;
      background: rgba(7, 10, 18, 0.76); border: 1px solid rgba(255,255,255,0.14); color: #e2e8f0;
      backdrop-filter: blur(8px);
    }
    .dur-tag {
      position: absolute; bottom: 8px; right: 10px;
      padding: 2px 8px; border-radius: 6px; font-size: 0.72rem; font-weight: 600;
      background: rgba(7, 10, 18, 0.82); color: #f8fafc;
    }
    .body { padding: 15px 16px 16px; display: flex; flex-direction: column; gap: 10px; flex: 1; }
    .title {
      font-size: 0.95rem; font-weight: 700; color: var(--text);
      display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden;
    }
    .meta { display: flex; flex-wrap: wrap; gap: 8px; font-size: 0.76rem; color: var(--muted); }
    .models { display: flex; flex-wrap: wrap; gap: 6px; }
    .model-chip {
      padding: 3px 9px; border-radius: 999px; font-size: 0.72rem; font-weight: 600;
      background: rgba(99, 102, 241, 0.16); color: #c7d2fe; border: 1px solid rgba(99, 102, 241, 0.28);
    }
    .reason {
      font-size: 0.76rem; padding: 8px 10px; border-radius: 10px; word-break: break-word;
    }
    .reason.matched { background: var(--green-soft); color: #6ee7b7; border: 1px solid rgba(16, 185, 129, 0.25); }
    .reason.unmatched { background: var(--rose-soft); color: #fda4af; border: 1px solid rgba(244, 63, 94, 0.25); }
    .links { margin-top: auto; display: flex; gap: 8px; padding-top: 6px; }
    .btn {
      flex: 1; text-align: center; text-decoration: none;
      padding: 8px 10px; border-radius: 10px; font-size: 0.78rem; font-weight: 600;
      background: rgba(255, 255, 255, 0.06); border: 1px solid var(--border); color: var(--text);
      transition: all .15s ease;
    }
    .btn:hover { background: rgba(99, 102, 241, 0.25); border-color: var(--indigo); }
    .btn.primary { background: linear-gradient(135deg, var(--indigo), var(--cyan)); border: none; color: #fff; }

    .load-more-wrap { text-align: center; margin-top: 28px; }
    .load-more {
      padding: 11px 28px; border-radius: 12px; border: 1px solid var(--border);
      background: var(--card); color: var(--text); font-weight: 700; font-size: 0.88rem;
      cursor: pointer; transition: all .15s ease;
    }
    .load-more:hover { border-color: var(--cyan); background: var(--card-hover); }
    .empty { text-align: center; padding: 64px 20px; color: var(--muted); font-size: 0.95rem; }
    footer { text-align: center; margin-top: 48px; color: var(--muted); font-size: 0.8rem; }
    footer a { color: var(--cyan); text-decoration: none; }
  </style>
</head>
<body>
  <div class="wrap">
    <header>
      <div class="brand">
        <div class="logo">V</div>
        <div>
          <h1>VOE Auto-Downloader &bull; Live Match Report</h1>
          <div class="subtitle">Automatic GitHub Pages dashboard &mdash; Matched &amp; Uploaded to VOE vs Unmatched / Failed</div>
        </div>
      </div>
      <div class="updated-pill">
        <span class="dot"></span>
        <span>Updated: __UPDATED_AT__</span>
      </div>
    </header>

    <section class="kpis">
      <div class="kpi">
        <div class="kpi-label">Total Tracked URLs</div>
        <div class="kpi-val" id="kpiTotal">0</div>
        <div class="kpi-sub">Across all selected studios</div>
      </div>
      <div class="kpi green">
        <div class="kpi-label">Matched &amp; Uploaded to VOE</div>
        <div class="kpi-val" id="kpiMatched">0</div>
        <div class="kpi-sub" id="kpiMatchedSub">0% of total</div>
      </div>
      <div class="kpi rose">
        <div class="kpi-label">Unmatched / Failed</div>
        <div class="kpi-val" id="kpiUnmatched">0</div>
        <div class="kpi-sub" id="kpiUnmatchedSub">Needs retry or missing match</div>
      </div>
      <div class="kpi cyan">
        <div class="kpi-label">Match Success Rate</div>
        <div class="kpi-val" id="kpiRate">0%</div>
        <div class="bar-track"><div class="bar-fill" id="kpiBar" style="width:0%"></div></div>
      </div>
    </section>

    <section class="controls">
      <div class="tabs">
        <button class="tab active" data-status="all">All (<span id="tabAll">0</span>)</button>
        <button class="tab green" data-status="matched">Matched &amp; VOE (<span id="tabMatched">0</span>)</button>
        <button class="tab rose" data-status="unmatched">Unmatched / Failed (<span id="tabUnmatched">0</span>)</button>
      </div>
      <div class="search-box">
        <input type="search" id="searchInput" placeholder="Search title, model, studio, URL, or error reason..." />
      </div>
      <select id="sortSelect" class="select">
        <option value="default">Sort: Latest First</option>
        <option value="studio">Sort: Studio A–Z</option>
        <option value="title">Sort: Title A–Z</option>
      </select>
    </section>

    <section class="studios" id="studioPills"></section>
    <main class="grid" id="cardsGrid"></main>
    <div class="load-more-wrap" id="loadMoreWrap" style="display:none;">
      <button class="load-more" id="loadMoreBtn">Load More</button>
    </div>

    <footer>
      Auto-generated by <a href="https://github.com/dokkarrr/githubautoadult" target="_blank" rel="noopener">dokkarrr/githubautoadult</a>
      &bull; Studio catalog from <a href="https://github.com/dokkarrr/adultinfo" target="_blank" rel="noopener">dokkarrr/adultinfo</a>
    </footer>
  </div>

  <script>
    const DATA = __REPORT_DATA_JSON__;
    const PAGE_SIZE = 60;
    let state = { status: "all", studio: "ALL", q: "", sort: "default", shown: PAGE_SIZE };

    function esc(s) {
      return String(s || "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
    }

    function initStats() {
      const total = DATA.length;
      const matched = DATA.filter(d => d.status === "matched").length;
      const unmatched = total - matched;
      const rate = total ? ((matched / total) * 100).toFixed(1) : "0.0";
      document.getElementById("kpiTotal").textContent = total.toLocaleString();
      document.getElementById("kpiMatched").textContent = matched.toLocaleString();
      document.getElementById("kpiUnmatched").textContent = unmatched.toLocaleString();
      document.getElementById("kpiRate").textContent = rate + "%";
      document.getElementById("kpiMatchedSub").textContent = rate + "% matched & uploaded";
      document.getElementById("kpiUnmatchedSub").textContent = (total ? ((unmatched / total) * 100).toFixed(1) : "0.0") + "% unmatched";
      document.getElementById("kpiBar").style.width = rate + "%";
      document.getElementById("tabAll").textContent = total.toLocaleString();
      document.getElementById("tabMatched").textContent = matched.toLocaleString();
      document.getElementById("tabUnmatched").textContent = unmatched.toLocaleString();

      const counts = {};
      for (const d of DATA) {
        const st = d.studio || "Unknown";
        counts[st] = (counts[st] || 0) + 1;
      }
      const sorted = Object.entries(counts).sort((a, b) => b[1] - a[1]);
      const pillsEl = document.getElementById("studioPills");
      pillsEl.innerHTML =
        `<button class="studio-pill active" data-studio="ALL">All Studios <span class="cnt">${total.toLocaleString()}</span></button>` +
        sorted.map(([st, cnt]) =>
          `<button class="studio-pill" data-studio="${esc(st)}">${esc(st)} <span class="cnt">${cnt.toLocaleString()}</span></button>`
        ).join("");
      pillsEl.querySelectorAll(".studio-pill").forEach(btn => {
        btn.addEventListener("click", () => {
          pillsEl.querySelectorAll(".studio-pill").forEach(b => b.classList.remove("active"));
          btn.classList.add("active");
          state.studio = btn.dataset.studio;
          state.shown = PAGE_SIZE;
          render();
        });
      });
    }

    function filtered() {
      const q = state.q.trim().toLowerCase();
      let arr = DATA.filter(d => {
        if (state.status !== "all" && d.status !== state.status) return false;
        if (state.studio !== "ALL" && (d.studio || "Unknown") !== state.studio) return false;
        if (q) {
          const hay = `${d.title} ${d.studio} ${(d.models || []).join(" ")} ${d.url} ${d.reason}`.toLowerCase();
          if (!hay.includes(q)) return false;
        }
        return true;
      });
      if (state.sort === "studio") arr = [...arr].sort((a, b) => (a.studio || "").localeCompare(b.studio || ""));
      else if (state.sort === "title") arr = [...arr].sort((a, b) => (a.title || "").localeCompare(b.title || ""));
      return arr;
    }

    function cardHTML(d) {
      const isMatch = d.status === "matched";
      const badgeCls = isMatch ? "matched" : "unmatched";
      const badgeTxt = isMatch ? "Matched &bull; VOE" : "Unmatched";
      const thumb = d.image
        ? `<img loading="lazy" src="${esc(d.image)}" alt="${esc(d.title)}" onerror="this.remove()" />`
        : `<div class="thumb-placeholder">${esc(d.studio || "VIDEO")}</div>`;
      const models = (d.models || []).slice(0, 6).map(m => `<span class="model-chip">${esc(m)}</span>`).join("");
      const metaParts = [];
      if (d.date) metaParts.push(`<span>&#128197; ${esc(d.date)}</span>`);
      if (d.updated_at) metaParts.push(`<span>&#9201; ${esc(d.updated_at.slice(0, 10))}</span>`);
      const reasonTxt = d.reason || (isMatch ? "Downloaded & uploaded to VOE" : "No match found");
      return `
        <article class="card">
          <div class="thumb">
            ${thumb}
            <span class="badge ${badgeCls}">${badgeTxt}</span>
            <span class="studio-tag">${esc(d.studio || "Studio")}</span>
            ${d.duration ? `<span class="dur-tag">${esc(d.duration)}</span>` : ""}
          </div>
          <div class="body">
            <div class="title" title="${esc(d.title)}">${esc(d.title || d.url)}</div>
            ${metaParts.length ? `<div class="meta">${metaParts.join("")}</div>` : ""}
            ${models ? `<div class="models">${models}</div>` : ""}
            <div class="reason ${badgeCls}">${esc(reasonTxt)}</div>
            <div class="links">
              <a class="btn primary" href="${esc(d.url)}" target="_blank" rel="noopener">Open Scene</a>
              ${d.matched_url ? `<a class="btn" href="${esc(d.matched_url)}" target="_blank" rel="noopener">Matched Source</a>` : ""}
            </div>
          </div>
        </article>`;
    }

    function render() {
      const list = filtered();
      const grid = document.getElementById("cardsGrid");
      const wrap = document.getElementById("loadMoreWrap");
      if (!list.length) {
        grid.innerHTML = `<div class="empty" style="grid-column:1/-1">No videos match the current filter.</div>`;
        wrap.style.display = "none";
        return;
      }
      const slice = list.slice(0, state.shown);
      grid.innerHTML = slice.map(cardHTML).join("");
      if (list.length > state.shown) {
        wrap.style.display = "block";
        document.getElementById("loadMoreBtn").textContent =
          `Load More (${slice.length.toLocaleString()} / ${list.length.toLocaleString()})`;
      } else {
        wrap.style.display = "none";
      }
    }

    document.querySelectorAll(".tab").forEach(btn => {
      btn.addEventListener("click", () => {
        document.querySelectorAll(".tab").forEach(b => b.classList.remove("active"));
        btn.classList.add("active");
        state.status = btn.dataset.status;
        state.shown = PAGE_SIZE;
        render();
      });
    });
    document.getElementById("searchInput").addEventListener("input", e => {
      state.q = e.target.value;
      state.shown = PAGE_SIZE;
      render();
    });
    document.getElementById("sortSelect").addEventListener("change", e => {
      state.sort = e.target.value;
      render();
    });
    document.getElementById("loadMoreBtn").addEventListener("click", () => {
      state.shown += PAGE_SIZE;
      render();
    });

    initStats();
    render();
  </script>
</body>
</html>
"""


def generate_report(root: Path = ROOT) -> tuple[int, int, int]:
    entries = load_all_entries(root)
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    data_json = json.dumps(entries, ensure_ascii=False).replace("</", "<\\/")
    html_out = HTML_TEMPLATE.replace("__UPDATED_AT__", now_str).replace("__REPORT_DATA_JSON__", data_json)

    docs_dir = root / "docs"
    docs_dir.mkdir(parents=True, exist_ok=True)
    for dest in (root / "report.html", docs_dir / "report.html", docs_dir / "index.html"):
        dest.write_text(html_out, encoding="utf-8")

    matched = sum(1 for e in entries if e.get("status") == "matched")
    unmatched = len(entries) - matched
    print(f"[report] Generated report.html + docs/index.html + docs/report.html: total={len(entries):,} (matched={matched:,}, unmatched={unmatched:,})", flush=True)
    return len(entries), matched, unmatched


if __name__ == "__main__":
    generate_report()
