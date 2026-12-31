#!/usr/bin/env python3
"""Generate a visually stunning static GitHub Pages report.html (+ docs/index.html & docs/report.html)
showing ONLY the current run's URLs with the exact 5-category match probability breakdown:
  1. Upload Date %
  2. Models %
  3. Duration %
  4. Title %
  5. Thumbnail %
plus which .json site best matched and started download / VOE upload.
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent

# Exact max weights from videofinder.py
MAX_PTS = {
    "date": 30.0,
    "models": 35.0,
    "duration": 30.0,
    "title": 30.0,
    "image": 25.0,
}


def extract_videofinder_data(html_path: Path) -> dict | None:
    if not html_path.is_file():
        return None
    text = html_path.read_text(encoding="utf-8", errors="replace")
    m = re.search(r"const\s+DATA\s*=\s*(\{.*?\});\s*\n", text, re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(1))
    except Exception:
        return None


def _host_of(url: str) -> str:
    return (urlparse(url or "").hostname or "").lower().removeprefix("www.")


def _fmt_dur(sec_or_str) -> str:
    if not sec_or_str:
        return ""
    s = str(sec_or_str).strip()
    if s.isdigit():
        secs = int(s)
        m, r = divmod(secs, 60)
        h, m = divmod(m, 60)
        return f"{h}:{m:02d}:{r:02d}" if h else f"{m}:{r:02d}"
    return s


def _pct(pts, max_pts: float) -> float:
    try:
        val = float(pts or 0.0)
    except Exception:
        val = 0.0
    if val <= 0:
        return 0.0
    return min(100.0, round((val / max_pts) * 100.0, 1))


def normalize_run_item(raw: dict) -> dict:
    vf = raw.get("videofinder") or {}
    q = vf.get("query") or {}
    dl = vf.get("download") or {}
    stats = vf.get("stats") or {}
    raw_matches = vf.get("matches") or []

    url = str(raw.get("url") or q.get("url") or "").strip()
    studio = str(raw.get("studio") or q.get("studio") or _host_of(url)).strip()
    title = str(raw.get("title") or q.get("title") or q.get("slug_title") or url).strip()
    models = raw.get("models") or q.get("models") or []
    if isinstance(models, str):
        models = [m.strip() for m in models.split(",") if m.strip()]
    date = str(raw.get("date") or q.get("upload_date") or "").strip()
    duration = str(raw.get("duration") or _fmt_dur(q.get("duration_sec")) or "").strip()
    image = str(raw.get("image") or q.get("image_path") or "").strip()

    dl_status = str(dl.get("status") or "").upper()
    voe_watch = str(dl.get("voe_watch_url") or dl.get("voe_url") or "").strip()
    match_url = str(dl.get("match_url") or dl.get("url") or "").strip()
    matched = bool(raw.get("matched")) or dl_status in ("DOWNLOADED", "UPLOADED", "OK", "SUCCESS") or bool(voe_watch)

    candidates = []
    for idx, m in enumerate(raw_matches[:20], start=1):
        rec = m.get("record") or {}
        bd = m.get("breakdown") or {}
        c_url = str(rec.get("url") or "").strip()
        src_file = str(m.get("source_file") or "")
        c_host = str(rec.get("host") or _host_of(c_url) or src_file.replace(".json", ""))
        score = float(m.get("score") or 0.0)
        conf = str(m.get("confidence") or m.get("tier") or ("EXACT" if score >= 120 else "HIGH" if score >= 85 else "MEDIUM" if score >= 55 else "LOW"))

        p_date = _pct(bd.get("date"), MAX_PTS["date"])
        p_models = _pct(bd.get("models"), MAX_PTS["models"])
        p_dur = _pct(bd.get("duration"), MAX_PTS["duration"])
        p_title = _pct(bd.get("title"), MAX_PTS["title"])
        p_thumb = _pct(bd.get("image"), MAX_PTS["image"])
        p_overall = round((p_date + p_models + p_dur + p_title + p_thumb) / 5.0, 1)

        is_selected = bool(match_url and c_url and (c_url == match_url or match_url in (m.get("mirrors") or [])))
        candidates.append({
            "rank": idx,
            "score": round(score, 2),
            "confidence": conf,
            "source_file": src_file or f"{c_host}.json",
            "host": c_host,
            "title": str(rec.get("title") or ""),
            "url": c_url,
            "upload_date": str(rec.get("upload_date") or ""),
            "duration": _fmt_dur(rec.get("duration")),
            "models": rec.get("models") or [],
            "thumbnail": str(m.get("thumbnail") or rec.get("thumbnail") or ""),
            "selected": is_selected,
            "pts": {
                "date": round(float(bd.get("date") or 0.0), 1),
                "models": round(float(bd.get("models") or 0.0), 1),
                "duration": round(float(bd.get("duration") or 0.0), 1),
                "title": round(float(bd.get("title") or 0.0), 1),
                "thumbnail": round(float(bd.get("image") or 0.0), 1),
                "subsite": round(float(bd.get("subsite") or 0.0), 1),
            },
            "cats": {
                "date": p_date,
                "models": p_models,
                "duration": p_dur,
                "title": p_title,
                "thumbnail": p_thumb,
                "overall": p_overall,
            },
        })

    best = next((c for c in candidates if c["selected"]), candidates[0] if candidates else None)
    attempts = dl.get("attempts") or []
    reason = str(raw.get("reason") or "").strip()
    if not matched and not reason:
        errs = [a.get("error") for a in attempts if isinstance(a, dict) and a.get("error")]
        reason = str(errs[0]) if errs else f"No downloadable match found ({len(candidates)} candidate(s) checked)"

    return {
        "url": url,
        "studio": studio,
        "title": title,
        "models": models,
        "date": date,
        "duration": duration,
        "image": image,
        "status": "matched" if matched else "unmatched",
        "best_json": best["source_file"] if best else "",
        "best_site": best["host"] if best else _host_of(match_url),
        "best_match": best,
        "match_url": match_url or (best["url"] if best else ""),
        "voe_watch_url": voe_watch,
        "voe_speed_mib_s": dl.get("voe_speed_mib_s"),
        "total_scanned": stats.get("total_scanned") or 0,
        "elapsed_sec": stats.get("elapsed_sec") or 0,
        "unique_candidates": stats.get("unique_candidates") or len(candidates),
        "reason": reason,
        "candidates": candidates,
        "updated_at": str(raw.get("updated_at") or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")),
    }


HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>5-Category Match Probability Report &bull; VOE Downloader</title>
  <link rel="preconnect" href="https://fonts.googleapis.com" />
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />
  <link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&display=swap" rel="stylesheet" />
  <style>
    :root {
      --bg: #060911;
      --panel: rgba(15, 22, 38, 0.86);
      --panel2: rgba(20, 30, 52, 0.92);
      --border: rgba(148, 163, 184, 0.16);
      --text: #f1f5f9;
      --muted: #94a3b8;
      --green: #10b981;
      --green-bg: rgba(16, 185, 129, 0.14);
      --rose: #f43f5e;
      --rose-bg: rgba(244, 63, 94, 0.14);
      --indigo: #6366f1;
      --cyan: #06b6d4;
      --amber: #f59e0b;
    }
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body {
      font-family: 'Inter', system-ui, -apple-system, sans-serif;
      background:
        radial-gradient(ellipse 80% 50% at 15% -10%, rgba(99, 102, 241, 0.24), transparent 60%),
        radial-gradient(ellipse 70% 45% at 85% 0%, rgba(16, 185, 129, 0.16), transparent 55%),
        var(--bg);
      color: var(--text);
      min-height: 100vh;
      line-height: 1.5;
    }
    .wrap { max-width: 1320px; margin: 0 auto; padding: 28px 20px 64px; }
    header {
      display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
      gap: 16px; margin-bottom: 24px;
    }
    .brand { display: flex; align-items: center; gap: 14px; }
    .logo {
      width: 46px; height: 46px; border-radius: 14px;
      background: linear-gradient(135deg, var(--indigo), var(--cyan));
      display: grid; place-items: center; font-weight: 800; font-size: 20px; color: #fff;
      box-shadow: 0 8px 28px rgba(99, 102, 241, 0.4);
    }
    h1 { font-size: 1.55rem; font-weight: 800; letter-spacing: -0.02em; }
    .sub { color: var(--muted); font-size: 0.85rem; margin-top: 2px; }
    .pill-live {
      display: inline-flex; align-items: center; gap: 8px;
      padding: 8px 14px; border-radius: 999px;
      background: var(--panel); border: 1px solid var(--border);
      font-size: 0.8rem; color: var(--muted);
    }
    .dot { width: 8px; height: 8px; border-radius: 50%; background: var(--green); box-shadow: 0 0 10px var(--green); }

    /* KPIs */
    .kpis { display: grid; grid-template-columns: repeat(auto-fit, minmax(190px, 1fr)); gap: 14px; margin-bottom: 22px; }
    .kpi { background: var(--panel); border: 1px solid var(--border); border-radius: 16px; padding: 16px 20px; }
    .kpi-label { font-size: 0.72rem; text-transform: uppercase; letter-spacing: 0.08em; color: var(--muted); font-weight: 700; }
    .kpi-val { font-size: 1.85rem; font-weight: 800; margin-top: 4px; }
    .kpi.green .kpi-val { color: var(--green); }
    .kpi.rose .kpi-val { color: var(--rose); }
    .kpi.cyan .kpi-val { color: var(--cyan); }

    /* Filter Bar */
    .toolbar {
      display: flex; flex-wrap: wrap; gap: 10px; align-items: center;
      background: var(--panel); border: 1px solid var(--border); border-radius: 14px;
      padding: 12px 14px; margin-bottom: 22px;
    }
    .tab {
      border: 1px solid var(--border); background: transparent; color: var(--muted);
      padding: 7px 14px; border-radius: 10px; font-weight: 600; font-size: 0.83rem; cursor: pointer;
    }
    .tab.active { background: var(--indigo); color: #fff; border-color: var(--indigo); }
    .tab.active.green { background: var(--green); border-color: var(--green); color: #022c22; }
    .tab.active.rose { background: var(--rose); border-color: var(--rose); color: #fff; }
    .search {
      flex: 1; min-width: 220px; padding: 8px 13px; border-radius: 10px;
      background: rgba(6, 9, 17, 0.7); border: 1px solid var(--border); color: var(--text);
      font-size: 0.86rem; outline: none;
    }

    /* Scene Card */
    .scene {
      background: var(--panel); border: 1px solid var(--border); border-radius: 20px;
      overflow: hidden; margin-bottom: 26px; box-shadow: 0 14px 40px rgba(0, 0, 0, 0.38);
    }
    .scene.matched { border-color: rgba(16, 185, 129, 0.38); }
    .scene.unmatched { border-color: rgba(244, 63, 94, 0.38); }

    .scene-top {
      display: flex; gap: 20px; flex-wrap: wrap; padding: 20px;
      border-bottom: 1px solid var(--border);
    }
    .poster {
      width: 250px; max-width: 100%; aspect-ratio: 16 / 9; border-radius: 12px;
      overflow: hidden; background: #0f172a; flex-shrink: 0;
      display: flex; align-items: center; justify-content: center;
    }
    .poster img { width: 100%; height: 100%; object-fit: cover; display: block; }
    .info { flex: 1; min-width: 260px; display: flex; flex-direction: column; gap: 10px; }
    .badges { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
    .st-badge {
      padding: 4px 11px; border-radius: 999px; font-size: 0.72rem; font-weight: 800;
      letter-spacing: 0.05em; text-transform: uppercase;
    }
    .st-badge.matched { background: var(--green); color: #022c22; }
    .st-badge.unmatched { background: var(--rose); color: #fff; }
    .studio-tag {
      padding: 4px 10px; border-radius: 999px; font-size: 0.73rem; font-weight: 700;
      background: rgba(99, 102, 241, 0.22); color: #c7d2fe; border: 1px solid rgba(99, 102, 241, 0.4);
      text-transform: uppercase;
    }
    .json-best-pill {
      padding: 4px 11px; border-radius: 999px; font-size: 0.74rem; font-weight: 800;
      background: rgba(6, 182, 212, 0.18); color: #67e8f9; border: 1px solid rgba(6, 182, 212, 0.42);
    }
    .scene-title { font-size: 1.16rem; font-weight: 800; }
    .input-url { font-size: 0.78rem; color: var(--muted); word-break: break-all; }
    .input-url a { color: #93c5fd; text-decoration: none; }
    .input-url a:hover { text-decoration: underline; }
    .actions { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 2px; }
    .btn {
      display: inline-flex; align-items: center; gap: 6px; text-decoration: none;
      padding: 8px 13px; border-radius: 10px; font-size: 0.8rem; font-weight: 700;
      border: 1px solid var(--border); background: rgba(255,255,255,0.06); color: var(--text);
    }
    .btn.voe { background: linear-gradient(135deg, var(--green), var(--cyan)); border: none; color: #022c22; }
    .btn.primary { background: var(--indigo); border: none; color: #fff; }

    /* 5-Category Match Probability Cards */
    .cats-section { padding: 18px 20px; border-bottom: 1px solid var(--border); background: rgba(6, 9, 17, 0.35); }
    .sec-title {
      font-size: 0.78rem; font-weight: 800; text-transform: uppercase; letter-spacing: 0.08em;
      color: var(--muted); margin-bottom: 12px; display: flex; justify-content: space-between; flex-wrap: wrap; gap: 8px;
    }
    .cats-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: 12px; }
    .cat-box {
      background: var(--panel2); border: 1px solid var(--border); border-radius: 14px;
      padding: 13px 14px; display: flex; flex-direction: column; gap: 6px;
    }
    .cat-head { display: flex; justify-content: space-between; align-items: center; }
    .cat-name { font-size: 0.76rem; font-weight: 700; text-transform: uppercase; letter-spacing: 0.05em; color: var(--muted); }
    .cat-pct { font-size: 1.05rem; font-weight: 800; }
    .pct-hi { color: var(--green); }
    .pct-mid { color: var(--amber); }
    .pct-lo { color: var(--rose); }
    .bar { height: 7px; border-radius: 999px; background: rgba(148, 163, 184, 0.16); overflow: hidden; }
    .bar-in { height: 100%; border-radius: 999px; }
    .bar-hi { background: linear-gradient(90deg, var(--green), var(--cyan)); }
    .bar-mid { background: linear-gradient(90deg, var(--amber), #fbbf24); }
    .bar-lo { background: linear-gradient(90deg, var(--rose), #fb7185); }
    .cat-val { font-size: 0.75rem; color: #cbd5e1; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .cat-val small { color: var(--muted); }
    .thumb-pair { display: flex; align-items: center; gap: 6px; margin-top: 2px; }
    .thumb-pair img { width: 64px; height: 36px; object-fit: cover; border-radius: 6px; border: 1px solid var(--border); }

    /* All Matched .json Sites Comparison Table */
    .table-section { padding: 16px 20px 20px; }
    .table-wrap { overflow-x: auto; border-radius: 12px; border: 1px solid var(--border); }
    table { width: 100%; border-collapse: collapse; font-size: 0.82rem; }
    th {
      text-align: left; padding: 11px 12px; font-size: 0.72rem; text-transform: uppercase;
      letter-spacing: 0.06em; color: var(--muted); background: rgba(6, 9, 17, 0.75);
      border-bottom: 1px solid var(--border); white-space: nowrap;
    }
    td { padding: 11px 12px; border-bottom: 1px solid rgba(148,163,184,0.09); vertical-align: middle; }
    tr:last-child td { border-bottom: none; }
    tr.best-row { background: rgba(16, 185, 129, 0.1); }
    .site-cell { min-width: 210px; }
    .json-name { font-weight: 800; color: #67e8f9; font-size: 0.82rem; }
    .best-tag {
      display: inline-block; margin-left: 6px; padding: 2px 7px; border-radius: 6px;
      font-size: 0.66rem; font-weight: 800; background: var(--green); color: #022c22;
    }
    .row-title { font-size: 0.75rem; color: var(--muted); margin-top: 2px; max-width: 300px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .row-title a { color: #cbd5e1; text-decoration: none; }
    .row-title a:hover { color: var(--cyan); text-decoration: underline; }
    .mini-cell { min-width: 92px; }
    .mini-pct { font-weight: 700; font-size: 0.78rem; margin-bottom: 3px; }
    .mini-bar { height: 5px; border-radius: 999px; background: rgba(148,163,184,0.16); overflow: hidden; }
    .conf { padding: 3px 8px; border-radius: 6px; font-size: 0.7rem; font-weight: 800; }
    .conf-EXACT { background: rgba(16,185,129,0.22); color: #6ee7b7; }
    .conf-HIGH { background: rgba(59,130,246,0.24); color: #93c5fd; }
    .conf-MEDIUM { background: rgba(245,158,11,0.24); color: #fcd34d; }
    .conf-LOW { background: rgba(148,163,184,0.2); color: #cbd5e1; }
    .empty { text-align: center; padding: 60px 20px; color: var(--muted); }
    footer { text-align: center; margin-top: 32px; color: var(--muted); font-size: 0.8rem; }
    footer a { color: var(--cyan); text-decoration: none; }
  </style>
</head>
<body>
  <div class="wrap">
    <header>
      <div class="brand">
        <div class="logo">5C</div>
        <div>
          <h1>5-Category Match Probability Report</h1>
          <div class="sub">Upload Date &bull; Models &bull; Duration &bull; Title &bull; Thumbnail &mdash; Best Matched .json Site &amp; VOE Status</div>
        </div>
      </div>
      <div style="display:flex;flex-wrap:wrap;align-items:center;gap:8px">
        <a href="match-report.html" style="display:inline-flex;align-items:center;gap:6px;padding:8px 14px;border-radius:999px;background:rgba(6,182,212,0.16);border:1px solid rgba(6,182,212,0.45);color:#67e8f9;font-size:0.8rem;font-weight:700;text-decoration:none">Match-Only Audit &rarr;</a>
        <div class="pill-live">
          <span class="dot"></span>
          <span>__RUN_META__ &bull; __UPDATED_AT__</span>
        </div>
      </div>
    </header>

    <section class="kpis">
      <div class="kpi"><div class="kpi-label">Run Input URLs</div><div class="kpi-val" id="kTotal">0</div></div>
      <div class="kpi green"><div class="kpi-label">Matched &amp; VOE Uploaded</div><div class="kpi-val" id="kMatched">0</div></div>
      <div class="kpi rose"><div class="kpi-label">Unmatched / Failed</div><div class="kpi-val" id="kUnmatched">0</div></div>
      <div class="kpi cyan"><div class="kpi-label">Match Rate</div><div class="kpi-val" id="kRate">0%</div></div>
    </section>

    <section class="toolbar">
      <button class="tab active" data-st="all">All (<span id="tAll">0</span>)</button>
      <button class="tab green" data-st="matched">Matched (<span id="tMatched">0</span>)</button>
      <button class="tab rose" data-st="unmatched">Unmatched (<span id="tUnmatched">0</span>)</button>
      <input id="searchBox" class="search" type="search" placeholder="Search input URL, title, models, or .json site..." />
    </section>

    <main id="root"></main>

    <footer>
      Auto-generated after each run by <a href="https://github.com/dokkarrr/githubautoadult" target="_blank" rel="noopener">dokkarrr/githubautoadult</a>
    </footer>
  </div>

  <script>
    const ITEMS = __REPORT_DATA_JSON__;
    let filterSt = "all", q = "";

    function esc(s) {
      return String(s || "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
    }
    function pctCls(p) { return p >= 75 ? "hi" : p >= 40 ? "mid" : "lo"; }

    function miniBar(p, pts, maxPts) {
      const c = pctCls(p);
      return `<div class="mini-pct pct-${c}">${pts.toFixed(1)} <span style="color:var(--muted);font-weight:500">/ ${maxPts.toFixed(1)}</span></div><div class="mini-bar"><div class="bar-in bar-${c}" style="width:${p}%"></div></div>`;
    }

    function catCard(label, p, pts, maxPts, inputVal, matchVal, thumbHtml) {
      const c = pctCls(p);
      return `
        <div class="cat-box">
          <div class="cat-head">
            <span class="cat-name">${label}</span>
            <span class="cat-pct pct-${c}">${pts.toFixed(1)} <small style="font-size:0.74rem;color:var(--muted);font-weight:600">out of ${maxPts.toFixed(1)}</small></span>
          </div>
          <div style="font-size:0.72rem;color:var(--muted);margin-top:-2px">${p}% match</div>
          <div class="bar"><div class="bar-in bar-${c}" style="width:${p}%"></div></div>
          ${thumbHtml || `
            <div class="cat-val" title="${esc(inputVal)}"><small>In:</small> ${esc(inputVal || "—")}</div>
            <div class="cat-val" title="${esc(matchVal)}"><small>Match:</small> ${esc(matchVal || "—")}</div>
          `}
        </div>`;
    }

    function renderScene(it) {
      const isMatch = it.status === "matched";
      const cls = isMatch ? "matched" : "unmatched";
      const best = it.best_match;
      const cats = best ? best.cats : { date: 0, models: 0, duration: 0, title: 0, thumbnail: 0, overall: 0 };
      const pts = (best && best.pts) ? best.pts : { date: 0, models: 0, duration: 0, title: 0, thumbnail: 0, subsite: 0 };
      const thumbPair = `
        <div class="thumb-pair">
          ${it.image ? `<img src="${esc(it.image)}" title="Input Thumbnail" onerror="this.style.display='none'" />` : ""}
          <span style="color:var(--muted);font-size:0.75rem">vs</span>
          ${best && best.thumbnail ? `<img src="${esc(best.thumbnail)}" title="Matched Thumbnail" onerror="this.style.display='none'" />` : `<span style="color:var(--muted);font-size:0.75rem">—</span>`}
        </div>`;

      const rows = (it.candidates || []).map(c => {
        const cp = c.pts || { date: 0, models: 0, duration: 0, title: 0, thumbnail: 0, subsite: 0 };
        return `
        <tr class="${c.selected ? "best-row" : ""}">
          <td><strong>#${c.rank}</strong></td>
          <td class="site-cell">
            <div>
              <span class="json-name">${esc(c.source_file)}</span>
              ${c.selected ? `<span class="best-tag">BEST &bull; DOWNLOADED</span>` : ""}
            </div>
            <div class="row-title"><a href="${esc(c.url)}" target="_blank" rel="noopener" title="${esc(c.title)}">${esc(c.title || c.url)}</a></div>
          </td>
          <td class="mini-cell">${miniBar(c.cats.date, cp.date, 30.0)}</td>
          <td class="mini-cell">${miniBar(c.cats.models, cp.models, 35.0)}</td>
          <td class="mini-cell">${miniBar(c.cats.duration, cp.duration, 30.0)}</td>
          <td class="mini-cell">${miniBar(c.cats.title, cp.title, 30.0)}</td>
          <td class="mini-cell">${miniBar(c.cats.thumbnail, cp.thumbnail, 25.0)}</td>
          <td>
            <div style="font-weight:800;margin-bottom:3px">${c.score} <span style="color:var(--muted);font-weight:500">(${c.cats.overall}%)</span></div>
            <span class="conf conf-${esc(c.confidence)}">${esc(c.confidence)}</span>
          </td>
        </tr>`;
      }).join("");

      return `
        <article class="scene ${cls}">
          <div class="scene-top">
            <div class="poster">
              ${it.image ? `<img src="${esc(it.image)}" alt="${esc(it.title)}" onerror="this.remove()" />` : `<span style="color:var(--muted);font-weight:700">${esc(it.studio)}</span>`}
            </div>
            <div class="info">
              <div class="badges">
                <span class="st-badge ${cls}">${isMatch ? "Matched &bull; Uploaded to VOE" : "Unmatched / Failed"}</span>
                <span class="studio-tag">${esc(it.studio)}</span>
                ${it.best_json ? `<span class="json-best-pill">Best .json: ${esc(it.best_json)} (${best ? best.score : 0} pts &bull; ${cats.overall}%)</span>` : ""}
              </div>
              <div class="scene-title">${esc(it.title)}</div>
              <div class="input-url">Input URL: <a href="${esc(it.url)}" target="_blank" rel="noopener">${esc(it.url)}</a></div>
              <div class="actions">
                ${it.voe_watch_url ? `<a class="btn voe" href="${esc(it.voe_watch_url)}" target="_blank" rel="noopener">&#9654; Watch on VOE${it.voe_speed_mib_s ? ` (${it.voe_speed_mib_s} MiB/s)` : ""}</a>` : ""}
                ${it.match_url ? `<a class="btn" href="${esc(it.match_url)}" target="_blank" rel="noopener">Downloaded Source (${esc(it.best_site)})</a>` : ""}
                <a class="btn primary" href="${esc(it.url)}" target="_blank" rel="noopener">Studio Scene</a>
              </div>
              ${!isMatch && it.reason ? `<div style="color:#fda4af;font-size:0.82rem;margin-top:4px">${esc(it.reason)}</div>` : ""}
            </div>
          </div>

          <div class="cats-section">
            <div class="sec-title">
              <span>5-Category Score Card &mdash; Best Match (${esc(it.best_json || "None")})</span>
              <span>Total Score: <strong style="color:#fff">${best ? best.score : 0}</strong>${pts.subsite ? ` (incl. Subsite/Studio ${pts.subsite.toFixed(1)} out of 17.0)` : ""} &bull; <strong style="color:#6ee7b7">${cats.overall}%</strong></span>
            </div>
            <div class="cats-grid">
              ${catCard("1. Upload Date", cats.date, pts.date, 30.0, it.date, best ? best.upload_date : "")}
              ${catCard("2. Models", cats.models, pts.models, 35.0, (it.models || []).join(", "), best ? (best.models || []).join(", ") : "")}
              ${catCard("3. Duration", cats.duration, pts.duration, 30.0, it.duration, best ? best.duration : "")}
              ${catCard("4. Title", cats.title, pts.title, 30.0, it.title, best ? best.title : "")}
              ${catCard("5. Thumbnail", cats.thumbnail, pts.thumbnail, 25.0, "", "", thumbPair)}
            </div>
          </div>

          <div class="table-section">
            <div class="sec-title">
              <span>Matched .json Sites Comparison (${(it.candidates || []).length} candidates across ${Number(it.total_scanned || 0).toLocaleString()} scanned URLs)</span>
            </div>
            ${rows ? `
              <div class="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Rank</th>
                      <th>Site .json &amp; Matched Video</th>
                      <th>Upload Date</th>
                      <th>Models</th>
                      <th>Duration</th>
                      <th>Title</th>
                      <th>Thumbnail</th>
                      <th>Overall</th>
                    </tr>
                  </thead>
                  <tbody>${rows}</tbody>
                </table>
              </div>` : `<div style="color:var(--muted);font-size:0.84rem">No candidate .json site matches found.</div>`}
          </div>
        </article>`;
    }

    function init() {
      const total = ITEMS.length;
      const matched = ITEMS.filter(x => x.status === "matched").length;
      const unmatched = total - matched;
      document.getElementById("kTotal").textContent = total;
      document.getElementById("kMatched").textContent = matched;
      document.getElementById("kUnmatched").textContent = unmatched;
      document.getElementById("kRate").textContent = (total ? ((matched / total) * 100).toFixed(1) : "0.0") + "%";
      document.getElementById("tAll").textContent = total;
      document.getElementById("tMatched").textContent = matched;
      document.getElementById("tUnmatched").textContent = unmatched;
      render();
    }

    function render() {
      const s = q.trim().toLowerCase();
      const list = ITEMS.filter(it => {
        if (filterSt !== "all" && it.status !== filterSt) return false;
        if (s) {
          const hay = `${it.url} ${it.title} ${it.studio} ${(it.models || []).join(" ")} ${it.best_json} ${(it.candidates || []).map(c => c.source_file + " " + c.title).join(" ")}`.toLowerCase();
          if (!hay.includes(s)) return false;
        }
        return true;
      });
      document.getElementById("root").innerHTML = list.length ? list.map(renderScene).join("") : `<div class="empty">No URLs match the current filter.</div>`;
    }

    document.querySelectorAll(".tab").forEach(b => b.addEventListener("click", () => {
      document.querySelectorAll(".tab").forEach(x => x.classList.remove("active"));
      b.classList.add("active");
      filterSt = b.dataset.st;
      render();
    }));
    document.getElementById("searchBox").addEventListener("input", e => { q = e.target.value; render(); });
    init();
  </script>
</body>
</html>
"""


def generate_report(root: Path = ROOT, run_label: str = "") -> tuple[int, int, int]:
    run_file = root / "current_run_report.json"
    raw_items: list[dict] = []
    if run_file.is_file():
        try:
            loaded = json.loads(run_file.read_text(encoding="utf-8", errors="replace"))
            if isinstance(loaded, list):
                raw_items = loaded
        except Exception:
            pass

    if not raw_items:
        vf_data = extract_videofinder_data(root / "video_finder_results.html")
        if vf_data:
            raw_items = [{"videofinder": vf_data}]

    items = [normalize_run_item(r) for r in raw_items if isinstance(r, dict)]
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    meta_str = run_label or f"{len(items)} URL(s) in current run"
    data_json = json.dumps(items, ensure_ascii=False).replace("</", "<\\/")
    html_out = (
        HTML_TEMPLATE
        .replace("__RUN_META__", meta_str)
        .replace("__UPDATED_AT__", now_str)
        .replace("__REPORT_DATA_JSON__", data_json)
    )

    docs_dir = root / "docs"
    docs_dir.mkdir(parents=True, exist_ok=True)
    for dest in (root / "report.html", docs_dir / "report.html", docs_dir / "index.html"):
        dest.write_text(html_out, encoding="utf-8")

    matched = sum(1 for e in items if e.get("status") == "matched")
    unmatched = len(items) - matched
    print(f"[report] 5-category report generated: {len(items)} URL(s) (matched={matched}, unmatched={unmatched})", flush=True)
    return len(items), matched, unmatched


if __name__ == "__main__":
    label = os.environ.get("REPORT_RUN_LABEL", "").strip()
    generate_report(ROOT, run_label=label)
