#!/usr/bin/env python3
"""Generate a visually stunning static GitHub Pages report.html (+ docs/index.html & docs/report.html)
showing ONLY the current run's URLs: whether each matched & downloaded/uploaded to VOE or went
unmatched, which site was selected to download, and ALL candidate match probabilities.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent


def extract_videofinder_data(html_path: Path) -> dict | None:
    """Extract embedded `const DATA = {...};` JSON from videofinder.py's video_finder_results.html."""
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


def normalize_run_item(raw: dict) -> dict:
    """Normalize a single run item (wrapping videofinder DATA) into a compact report object."""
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
    voe_embed = str(dl.get("voe_url") or "").strip()
    match_url = str(dl.get("match_url") or dl.get("url") or "").strip()
    matched = bool(raw.get("matched")) or dl_status in ("DOWNLOADED", "UPLOADED", "OK", "SUCCESS") or bool(voe_watch)

    candidates = []
    for idx, m in enumerate(raw_matches[:20], start=1):
        rec = m.get("record") or {}
        c_url = str(rec.get("url") or "").strip()
        c_host = str(rec.get("host") or _host_of(c_url) or m.get("source_file", "").replace(".json", ""))
        score = float(m.get("score") or 0.0)
        # Convert videofinder score (~0..180) to intuitive 0..100% display bar
        pct = min(100.0, round((score / 160.0) * 100.0, 1)) if score > 0 else 0.0
        conf = str(m.get("confidence") or m.get("tier") or ("EXACT" if score >= 120 else "HIGH" if score >= 85 else "MEDIUM" if score >= 55 else "LOW"))
        is_selected = bool(match_url and c_url and (c_url == match_url or match_url in (m.get("mirrors") or [])))
        candidates.append({
            "rank": idx,
            "score": round(score, 2),
            "pct": pct,
            "confidence": conf,
            "host": c_host,
            "source_file": str(m.get("source_file") or ""),
            "title": str(rec.get("title") or ""),
            "url": c_url,
            "upload_date": str(rec.get("upload_date") or ""),
            "duration": _fmt_dur(rec.get("duration")),
            "models": rec.get("models") or [],
            "thumbnail": str(m.get("thumbnail") or rec.get("thumbnail") or ""),
            "breakdown": m.get("breakdown") or {},
            "selected": is_selected,
        })

    attempts = dl.get("attempts") or []
    reason = str(raw.get("reason") or "").strip()
    if matched and not reason:
        site_name = _host_of(match_url) or (candidates[0]["host"] if candidates else "source")
        reason = f"Matched on {site_name} (score {dl.get('score', candidates[0]['score'] if candidates else '')}) — Downloaded & Uploaded to VOE"
    elif not matched and not reason:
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
        "download_status": dl_status or ("DOWNLOADED" if matched else "UNMATCHED"),
        "match_site": _host_of(match_url),
        "match_url": match_url,
        "match_score": dl.get("score"),
        "match_confidence": str(dl.get("confidence") or ""),
        "voe_watch_url": voe_watch,
        "voe_embed_url": voe_embed,
        "voe_speed_mib_s": dl.get("voe_speed_mib_s"),
        "total_scanned": stats.get("total_scanned") or 0,
        "elapsed_sec": stats.get("elapsed_sec") or 0,
        "unique_candidates": stats.get("unique_candidates") or len(candidates),
        "attempts": attempts,
        "reason": reason,
        "candidates": candidates,
        "updated_at": str(raw.get("updated_at") or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")),
    }


HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>VOE Run Match Report &bull; Live Probabilities</title>
  <link rel="preconnect" href="https://fonts.googleapis.com" />
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />
  <link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&display=swap" rel="stylesheet" />
  <style>
    :root {
      --bg: #060911;
      --panel: rgba(15, 22, 38, 0.84);
      --panel2: rgba(22, 32, 54, 0.9);
      --border: rgba(148, 163, 184, 0.15);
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
    .wrap { max-width: 1280px; margin: 0 auto; padding: 28px 20px 64px; }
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
    h1 { font-size: 1.6rem; font-weight: 800; letter-spacing: -0.02em; }
    .sub { color: var(--muted); font-size: 0.86rem; margin-top: 2px; }
    .pill-live {
      display: inline-flex; align-items: center; gap: 8px;
      padding: 8px 14px; border-radius: 999px;
      background: var(--panel); border: 1px solid var(--border);
      font-size: 0.8rem; color: var(--muted); backdrop-filter: blur(12px);
    }
    .dot { width: 8px; height: 8px; border-radius: 50%; background: var(--green); box-shadow: 0 0 10px var(--green); }

    /* KPI row */
    .kpis { display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 14px; margin-bottom: 22px; }
    .kpi {
      background: var(--panel); border: 1px solid var(--border); border-radius: 16px;
      padding: 18px 20px; backdrop-filter: blur(14px);
    }
    .kpi-label { font-size: 0.74rem; text-transform: uppercase; letter-spacing: 0.08em; color: var(--muted); font-weight: 700; }
    .kpi-val { font-size: 1.9rem; font-weight: 800; margin-top: 4px; letter-spacing: -0.03em; }
    .kpi.green .kpi-val { color: var(--green); }
    .kpi.rose .kpi-val { color: var(--rose); }
    .kpi.cyan .kpi-val { color: var(--cyan); }

    /* Toolbar */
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
    .search:focus { border-color: var(--cyan); }

    /* Scene Card */
    .scene-card {
      background: var(--panel); border: 1px solid var(--border); border-radius: 20px;
      overflow: hidden; margin-bottom: 24px; backdrop-filter: blur(14px);
      box-shadow: 0 12px 36px rgba(0, 0, 0, 0.35);
    }
    .scene-card.matched { border-color: rgba(16, 185, 129, 0.35); }
    .scene-card.unmatched { border-color: rgba(244, 63, 94, 0.35); }

    .scene-head {
      display: flex; gap: 20px; flex-wrap: wrap; padding: 20px;
      border-bottom: 1px solid var(--border);
    }
    .scene-poster {
      width: 260px; max-width: 100%; aspect-ratio: 16 / 9; border-radius: 12px;
      overflow: hidden; background: #0f172a; flex-shrink: 0; position: relative;
      display: flex; align-items: center; justify-content: center;
    }
    .scene-poster img { width: 100%; height: 100%; object-fit: cover; display: block; }
    .scene-info { flex: 1; min-width: 260px; display: flex; flex-direction: column; gap: 10px; }
    .status-row { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
    .status-badge {
      padding: 4px 11px; border-radius: 999px; font-size: 0.72rem; font-weight: 800;
      letter-spacing: 0.05em; text-transform: uppercase;
    }
    .status-badge.matched { background: var(--green); color: #022c22; }
    .status-badge.unmatched { background: var(--rose); color: #fff; }
    .studio-badge {
      padding: 4px 10px; border-radius: 999px; font-size: 0.74rem; font-weight: 700;
      background: rgba(99, 102, 241, 0.2); color: #c7d2fe; border: 1px solid rgba(99, 102, 241, 0.35);
      text-transform: uppercase;
    }
    .scene-title { font-size: 1.18rem; font-weight: 800; color: var(--text); }
    .meta-row { display: flex; flex-wrap: wrap; gap: 12px; font-size: 0.8rem; color: var(--muted); }
    .chips { display: flex; flex-wrap: wrap; gap: 6px; }
    .chip {
      padding: 3px 9px; border-radius: 999px; font-size: 0.74rem; font-weight: 600;
      background: rgba(6, 182, 212, 0.14); color: #67e8f9; border: 1px solid rgba(6, 182, 212, 0.28);
    }

    /* Download & VOE Result Banner */
    .dl-banner {
      margin-top: 4px; padding: 13px 15px; border-radius: 12px;
      display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 12px;
    }
    .dl-banner.matched { background: var(--green-bg); border: 1px solid rgba(16, 185, 129, 0.35); }
    .dl-banner.unmatched { background: var(--rose-bg); border: 1px solid rgba(244, 63, 94, 0.35); }
    .dl-text { font-size: 0.85rem; }
    .dl-text strong { color: #fff; }
    .dl-actions { display: flex; flex-wrap: wrap; gap: 8px; }
    .btn {
      display: inline-flex; align-items: center; gap: 6px; text-decoration: none;
      padding: 8px 13px; border-radius: 10px; font-size: 0.8rem; font-weight: 700;
      border: 1px solid var(--border); background: rgba(255,255,255,0.06); color: var(--text);
      transition: all .15s ease;
    }
    .btn:hover { transform: translateY(-1px); border-color: var(--cyan); }
    .btn.voe { background: linear-gradient(135deg, var(--green), var(--cyan)); border: none; color: #022c22; }
    .btn.primary { background: var(--indigo); border: none; color: #fff; }

    /* Candidates / Probabilities Section */
    .cands-wrap { padding: 16px 20px 20px; }
    .cands-header {
      display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 10px;
      margin-bottom: 12px;
    }
    .cands-title { font-size: 0.86rem; font-weight: 700; color: var(--muted); text-transform: uppercase; letter-spacing: 0.06em; }
    .toggle-btn {
      background: rgba(255,255,255,0.06); border: 1px solid var(--border); color: var(--text);
      padding: 5px 12px; border-radius: 8px; font-size: 0.78rem; font-weight: 600; cursor: pointer;
    }
    .cand-list { display: flex; flex-direction: column; gap: 10px; }
    .cand {
      display: flex; gap: 14px; flex-wrap: wrap; align-items: center;
      padding: 12px 14px; border-radius: 12px;
      background: rgba(6, 9, 17, 0.55); border: 1px solid var(--border);
    }
    .cand.winner {
      background: rgba(16, 185, 129, 0.1); border-color: rgba(16, 185, 129, 0.55);
      box-shadow: 0 0 0 1px rgba(16, 185, 129, 0.25);
    }
    .cand-rank {
      width: 34px; height: 34px; border-radius: 10px; flex-shrink: 0;
      display: grid; place-items: center; font-weight: 800; font-size: 0.84rem;
      background: rgba(255,255,255,0.07); color: var(--text);
    }
    .cand.winner .cand-rank { background: var(--green); color: #022c22; }
    .cand-thumb {
      width: 112px; height: 63px; border-radius: 8px; object-fit: cover;
      background: #0f172a; flex-shrink: 0;
    }
    .cand-body { flex: 1; min-width: 220px; }
    .cand-top { display: flex; flex-wrap: wrap; align-items: center; gap: 7px; margin-bottom: 4px; }
    .conf {
      padding: 2px 8px; border-radius: 6px; font-size: 0.7rem; font-weight: 800; letter-spacing: 0.04em;
    }
    .conf-EXACT { background: rgba(16,185,129,0.22); color: #6ee7b7; }
    .conf-HIGH { background: rgba(59,130,246,0.24); color: #93c5fd; }
    .conf-MEDIUM { background: rgba(245,158,11,0.24); color: #fcd34d; }
    .conf-LOW { background: rgba(148,163,184,0.2); color: #cbd5e1; }
    .site-pill {
      padding: 2px 8px; border-radius: 6px; font-size: 0.72rem; font-weight: 700;
      background: rgba(99, 102, 241, 0.2); color: #c7d2fe;
    }
    .win-pill {
      padding: 2px 8px; border-radius: 6px; font-size: 0.7rem; font-weight: 800;
      background: var(--green); color: #022c22;
    }
    .cand-title { font-size: 0.88rem; font-weight: 600; color: var(--text); margin-bottom: 6px; }
    .cand-title a { color: var(--text); text-decoration: none; }
    .cand-title a:hover { color: var(--cyan); text-decoration: underline; }
    .prob-bar-row { display: flex; align-items: center; gap: 10px; margin-bottom: 6px; }
    .prob-track { flex: 1; max-width: 240px; height: 6px; border-radius: 999px; background: rgba(148,163,184,0.16); overflow: hidden; }
    .prob-fill { height: 100%; border-radius: 999px; background: linear-gradient(90deg, var(--indigo), var(--cyan), var(--green)); }
    .score-num { font-size: 0.78rem; font-weight: 800; color: #e2e8f0; }
    .bd-row { display: flex; flex-wrap: wrap; gap: 5px; }
    .bd {
      font-size: 0.7rem; padding: 2px 7px; border-radius: 6px;
      background: rgba(255,255,255,0.05); color: var(--muted); border: 1px solid var(--border);
    }
    .empty { text-align: center; padding: 60px 20px; color: var(--muted); }
    footer { text-align: center; margin-top: 36px; color: var(--muted); font-size: 0.8rem; }
    footer a { color: var(--cyan); text-decoration: none; }
  </style>
</head>
<body>
  <div class="wrap">
    <header>
      <div class="brand">
        <div class="logo">V</div>
        <div>
          <h1>VOE Run Match Report</h1>
          <div class="sub">Current Run Only &mdash; Matched vs Unmatched URLs, All Candidate Site Probabilities &amp; VOE Downloads</div>
        </div>
      </div>
      <div class="pill-live">
        <span class="dot"></span>
        <span>__RUN_META__ &bull; __UPDATED_AT__</span>
      </div>
    </header>

    <section class="kpis">
      <div class="kpi">
        <div class="kpi-label">This Run URLs</div>
        <div class="kpi-val" id="kTotal">0</div>
      </div>
      <div class="kpi green">
        <div class="kpi-label">Matched &amp; Uploaded to VOE</div>
        <div class="kpi-val" id="kMatched">0</div>
      </div>
      <div class="kpi rose">
        <div class="kpi-label">Unmatched / Failed</div>
        <div class="kpi-val" id="kUnmatched">0</div>
      </div>
      <div class="kpi cyan">
        <div class="kpi-label">Run Match Rate</div>
        <div class="kpi-val" id="kRate">0%</div>
      </div>
    </section>

    <section class="toolbar">
      <button class="tab active" data-st="all">All (<span id="tAll">0</span>)</button>
      <button class="tab green" data-st="matched">Matched &amp; VOE (<span id="tMatched">0</span>)</button>
      <button class="tab rose" data-st="unmatched">Unmatched (<span id="tUnmatched">0</span>)</button>
      <input id="searchBox" class="search" type="search" placeholder="Filter by title, model, studio, matched site..." />
    </section>

    <main id="scenesRoot"></main>

    <footer>
      Auto-generated after each run by <a href="https://github.com/dokkarrr/githubautoadult" target="_blank" rel="noopener">dokkarrr/githubautoadult</a>
    </footer>
  </div>

  <script>
    const ITEMS = __REPORT_DATA_JSON__;
    let filterStatus = "all";
    let searchQ = "";

    function esc(s) {
      return String(s || "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
    }

    function initKpis() {
      const total = ITEMS.length;
      const matched = ITEMS.filter(x => x.status === "matched").length;
      const unmatched = total - matched;
      const rate = total ? ((matched / total) * 100).toFixed(1) : "0.0";
      document.getElementById("kTotal").textContent = total;
      document.getElementById("kMatched").textContent = matched;
      document.getElementById("kUnmatched").textContent = unmatched;
      document.getElementById("kRate").textContent = rate + "%";
      document.getElementById("tAll").textContent = total;
      document.getElementById("tMatched").textContent = matched;
      document.getElementById("tUnmatched").textContent = unmatched;
    }

    function renderCandidate(c) {
      const bd = c.breakdown || {};
      const bdPills = Object.entries(bd)
        .filter(([, v]) => Number(v) > 0)
        .map(([k, v]) => `<span class="bd">${esc(k)}: <strong>${Number(v).toFixed(1)}</strong></span>`)
        .join("");
      return `
        <div class="cand ${c.selected ? "winner" : ""}">
          <div class="cand-rank">#${c.rank}</div>
          ${c.thumbnail ? `<img class="cand-thumb" loading="lazy" src="${esc(c.thumbnail)}" alt="" onerror="this.style.display='none'" />` : ""}
          <div class="cand-body">
            <div class="cand-top">
              <span class="conf conf-${esc(c.confidence)}">${esc(c.confidence)}</span>
              <span class="site-pill">${esc(c.host)}</span>
              ${c.selected ? `<span class="win-pill">&#10003; SELECTED &amp; DOWNLOADED</span>` : ""}
              ${c.upload_date ? `<span class="bd">&#128197; ${esc(c.upload_date)}</span>` : ""}
              ${c.duration ? `<span class="bd">&#9201; ${esc(c.duration)}</span>` : ""}
            </div>
            <div class="cand-title"><a href="${esc(c.url)}" target="_blank" rel="noopener">${esc(c.title || c.url)}</a></div>
            <div class="prob-bar-row">
              <div class="prob-track"><div class="prob-fill" style="width:${c.pct}%"></div></div>
              <span class="score-num">Score ${c.score} (${c.pct}%)</span>
            </div>
            ${bdPills ? `<div class="bd-row">${bdPills}</div>` : ""}
          </div>
        </div>`;
    }

    function renderScene(it, idx) {
      const isMatch = it.status === "matched";
      const cls = isMatch ? "matched" : "unmatched";
      const models = (it.models || []).map(m => `<span class="chip">${esc(m)}</span>`).join("");
      const cands = it.candidates || [];
      const openByDefault = ITEMS.length <= 5;
      const cid = "cands_" + idx;
      const speedTxt = it.voe_speed_mib_s ? ` &bull; Upload ${it.voe_speed_mib_s} MiB/s` : "";
      const dlText = isMatch
        ? `<strong>Matched &amp; Downloaded from ${esc(it.match_site || "source")}</strong>` +
          (it.match_score ? ` (Score <strong>${it.match_score}</strong> &bull; ${esc(it.match_confidence)})` : "") +
          speedTxt
        : `<strong>Unmatched / Failed:</strong> ${esc(it.reason)}`;

      return `
        <article class="scene-card ${cls}">
          <div class="scene-head">
            <div class="scene-poster">
              ${it.image ? `<img src="${esc(it.image)}" alt="${esc(it.title)}" onerror="this.remove()" />` : `<span style="color:var(--muted);font-weight:700">${esc(it.studio)}</span>`}
            </div>
            <div class="scene-info">
              <div class="status-row">
                <span class="status-badge ${cls}">${isMatch ? "Matched &bull; Uploaded to VOE" : "Unmatched / Failed"}</span>
                <span class="studio-badge">${esc(it.studio)}</span>
                ${it.total_scanned ? `<span class="bd">Scanned ${Number(it.total_scanned).toLocaleString()} URLs in ${it.elapsed_sec}s</span>` : ""}
              </div>
              <div class="scene-title">${esc(it.title)}</div>
              <div class="meta-row">
                ${it.date ? `<span>&#128197; ${esc(it.date)}</span>` : ""}
                ${it.duration ? `<span>&#9201; ${esc(it.duration)}</span>` : ""}
                <span>&#128269; ${it.unique_candidates || cands.length} candidate(s) found</span>
              </div>
              ${models ? `<div class="chips">${models}</div>` : ""}
              <div class="dl-banner ${cls}">
                <div class="dl-text">${dlText}</div>
                <div class="dl-actions">
                  ${it.voe_watch_url ? `<a class="btn voe" href="${esc(it.voe_watch_url)}" target="_blank" rel="noopener">&#9654; Watch on VOE</a>` : ""}
                  ${it.match_url ? `<a class="btn" href="${esc(it.match_url)}" target="_blank" rel="noopener">Downloaded Source (${esc(it.match_site)})</a>` : ""}
                  <a class="btn primary" href="${esc(it.url)}" target="_blank" rel="noopener">Studio Scene</a>
                </div>
              </div>
            </div>
          </div>
          <div class="cands-wrap">
            <div class="cands-header">
              <div class="cands-title">All Match Probabilities Across Sites (${cands.length} shown)</div>
              ${cands.length ? `<button class="toggle-btn" onclick="const el=document.getElementById('${cid}'); el.style.display=el.style.display==='none'?'flex':'none';">Toggle Probabilities</button>` : ""}
            </div>
            ${cands.length
              ? `<div class="cand-list" id="${cid}" style="display:${openByDefault ? "flex" : "none"}">${cands.map(renderCandidate).join("")}</div>`
              : `<div style="color:var(--muted);font-size:0.84rem">No candidate matches found across sitemap databases.</div>`
            }
          </div>
        </article>`;
    }

    function render() {
      const q = searchQ.trim().toLowerCase();
      const list = ITEMS.filter(it => {
        if (filterStatus !== "all" && it.status !== filterStatus) return false;
        if (q) {
          const hay = `${it.title} ${it.studio} ${(it.models || []).join(" ")} ${it.url} ${it.match_site} ${it.reason} ${(it.candidates || []).map(c => c.host + " " + c.title).join(" ")}`.toLowerCase();
          if (!hay.includes(q)) return false;
        }
        return true;
      });
      const root = document.getElementById("scenesRoot");
      root.innerHTML = list.length ? list.map(renderScene).join("") : `<div class="empty">No URLs in this run match the current filter.</div>`;
    }

    document.querySelectorAll(".tab").forEach(btn => {
      btn.addEventListener("click", () => {
        document.querySelectorAll(".tab").forEach(b => b.classList.remove("active"));
        btn.classList.add("active");
        filterStatus = btn.dataset.st;
        render();
      });
    });
    document.getElementById("searchBox").addEventListener("input", e => {
      searchQ = e.target.value;
      render();
    });

    initKpis();
    render();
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

    # Fallback: if no current_run_report.json exists, read latest video_finder_results.html directly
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
    print(f"[report] Current-run report generated: {len(items)} URL(s) (matched={matched}, unmatched={unmatched})", flush=True)
    return len(items), matched, unmatched


if __name__ == "__main__":
    import os
    label = os.environ.get("REPORT_RUN_LABEL", "").strip()
    generate_report(ROOT, run_label=label)
