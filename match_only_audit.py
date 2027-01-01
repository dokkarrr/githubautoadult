#!/usr/bin/env python3
"""Match-Only Audit & Stunning GitHub Pages Report Generator (NO Download / NO VOE Upload).

Audits single, multiple, all 28 studios, input queue, or custom selected URLs against
single, multiple, or all dailysitemap/*.json databases using the exact same scoring &
strict highest-match verification gate as videofinder.py — in a single streaming multi-query
pass (~20-50x faster than running videofinder.py per URL).

Outputs:
  - match_only_report.json
  - match_report.html
  - docs/match-report.html  (live at https://dokkarrr.github.io/githubautoadult/match-report.html)
  - optional docs/index.html when --set-as-homepage is passed
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
import time
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import studio_catalog as sc  # noqa: E402
import videofinder as vf  # noqa: E402

MAX_PTS = {
    "date": 30.0,
    "models": 35.0,
    "duration": 30.0,
    "title": 30.0,
    "image": 25.0,
}

_SKIP_NON_SITEMAPS = {
    "voe_uploads.json",
    "model.json",
    "current_run_report.json",
    "voe_report_data.json",
    "match_only_report.json",
    "xxvideoss.org.json",
    "pornhoarder_sitemap.json",
}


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


def _select_sitemap_files(json_dir: Path, match_sites: list[str] | None) -> list[Path]:
    json_files = list(sorted(json_dir.glob("*.json")))
    daily_dir = json_dir / "dailysitemap"
    if daily_dir.is_dir():
        json_files.extend(sorted(daily_dir.glob("*.json")))

    selected = [s.strip().lower() for s in (match_sites or []) if s.strip() and s.strip().lower() != "all"]
    target: list[Path] = []
    for jf in json_files:
        jlow = jf.name.lower()
        if jlow.startswith("brazzers") or jlow in _SKIP_NON_SITEMAPS:
            continue
        if selected and not vf._json_matches_selected_sites(jf.name, selected):
            continue
        target.append(jf)
    return target


def _build_query_from_studio_item(item: dict, studio: str) -> tuple[vf.QueryInput, dict]:
    url = str(item.get("url") or "").strip()
    raw_models = item.get("models") or []
    if isinstance(raw_models, list):
        models = [str(m).strip() for m in raw_models if str(m).strip()]
    else:
        models = [m.strip() for m in str(raw_models).split(",") if m.strip()]

    title = str(item.get("title") or "").strip()
    rel_date = str(item.get("release_date") or item.get("upload_date") or item.get("date") or "").strip()
    dur_raw = item.get("duration_seconds")
    if isinstance(dur_raw, (int, float)) and dur_raw > 0:
        dur_sec = int(dur_raw)
        dur_str = _fmt_dur(dur_sec)
    else:
        dur_str = str(item.get("video_length") or item.get("duration") or "").strip()
        dur_sec = vf.parse_duration_seconds(dur_str) if dur_str else 0
        if dur_sec and not dur_str:
            dur_str = _fmt_dur(dur_sec)
    poster = str(item.get("poster_image") or item.get("image") or item.get("thumbnail") or "").strip()

    q = vf.extract_query_from_url(url, fetch_page=False)
    if studio:
        q.studio = studio.lower()
    if models:
        q.models = models
    if title:
        q.title = title
    if rel_date:
        q.upload_date = rel_date
    if dur_sec:
        q.duration_sec = dur_sec
    if poster:
        q.image_path = poster

    meta = {
        "url": url,
        "studio": q.studio or studio or _host_of(url),
        "title": q.title or q.slug_title or url,
        "models": q.models,
        "date": q.upload_date,
        "duration": dur_str or _fmt_dur(q.duration_sec),
        "image": q.image_path,
    }
    return q, meta


def collect_audit_queries(
    studio_single: str = "queue",
    studios_multi: str = "",
    custom_urls: str = "",
    filter_models: str = "",
    max_urls: int = 30,
    skip_uploaded: bool = True,
    root: Path = ROOT,
) -> tuple[list[tuple[vf.QueryInput, dict]], str]:
    """Collect studio scenes to audit (NO download / NO upload)."""
    done_urls, _, _ = sc.read_skip_urls(root=root) if skip_uploaded else (set(), set(), set())
    model_matchers = sc.compile_model_matchers(filter_models)
    cap = max_urls if max_urls > 0 else 500
    out: list[tuple[vf.QueryInput, dict]] = []
    seen_urls: set[str] = set()

    # Optional metadata index from mainstudioinputfile/adultupdater_output.json for queue/custom URLs
    updater_by_url: dict[str, dict] = {}
    upd_path = root / "mainstudioinputfile" / "adultupdater_output.json"
    if upd_path.is_file():
        try:
            raw_upd = json.loads(upd_path.read_text(encoding="utf-8", errors="replace"))
            upd_list = raw_upd if isinstance(raw_upd, list) else (raw_upd.get("scenes") or raw_upd.get("items") or [])
            for it in upd_list:
                if isinstance(it, dict) and it.get("url"):
                    updater_by_url[str(it["url"]).strip().rstrip("/").lower()] = it
        except Exception:
            pass

    def _add_url_from_db(url: str, fallback_studio: str = "") -> None:
        u = (url or "").strip()
        if not u.startswith(("http://", "https://")):
            return
        uk = u.rstrip("/").lower()
        if uk in seen_urls:
            return
        if skip_uploaded and sc.url_in_set(u, done_urls):
            return
        upd_item = updater_by_url.get(uk)
        if upd_item:
            q, meta = _build_query_from_studio_item(upd_item, fallback_studio or str(upd_item.get("studio") or ""))
        else:
            q = vf.extract_query_from_url(u, fetch_page=False)
            if not q.models and not q.upload_date and not q.duration_sec:
                try:
                    q = vf.extract_query_from_url(u, fetch_page=True)
                except Exception:
                    pass
            st = fallback_studio or q.studio or _host_of(u)
            meta = {
                "url": u,
                "studio": st,
                "title": q.title or q.slug_title or u,
                "models": list(q.models or []),
                "date": q.upload_date or "",
                "duration": _fmt_dur(q.duration_sec),
                "image": q.image_path or "",
            }
        if model_matchers and not sc.item_matches_models(meta, model_matchers):
            return
        seen_urls.add(uk)
        out.append((q, meta))

    # Mode 1: Custom selected URLs pasted by user
    if (custom_urls or "").strip():
        raw_parts = re.split(r"[\s,]+", custom_urls.strip())
        for part in raw_parts:
            if part.startswith(("http://", "https://")):
                _add_url_from_db(part)
                if len(out) >= cap:
                    break
        return out, f"Selected URLs ({len(out)})"

    # Mode 2 (Default): Input queue file (mainstudioinputfile/input_studio_urls_queue.txt)
    if not (studios_multi or "").strip() and (studio_single or "").strip().lower() in ("queue", "input_studio_urls_queue.txt", ""):
        q_path = root / sc.INPUT_QUEUE_FILE
        urls = vf.read_studio_url_file(q_path) if q_path.is_file() else []
        for u in urls:
            _add_url_from_db(u)
            if len(out) >= cap:
                break
        label = f"input_studio_urls_queue.txt ({len(out)} URLs)"
        if filter_models.strip():
            label += f" | Models: {filter_models.strip()}"
        return out, label

    # Mode 3: Single / Multiple / All 28 studios from dokkarrr/adultinfo
    selected_studios = sc.resolve_selected_studios(studio_single, studios_multi)
    fetched = sc.fetch_studios_parallel(selected_studios, root=root)

    # Round-robin across multiple studios so every chosen studio is evenly represented within max_urls
    buckets: list[tuple[str, list[dict]]] = []
    for st, items in fetched:
        filtered = []
        for it in items:
            u = str(it.get("url") or "").strip()
            if not u.startswith(("http://", "https://")):
                continue
            if skip_uploaded and sc.url_in_set(u, done_urls):
                continue
            if model_matchers and not sc.item_matches_models(it, model_matchers):
                continue
            filtered.append(it)
        if filtered:
            buckets.append((st, filtered))

    idx_ptrs = [0] * len(buckets)
    while len(out) < cap and buckets:
        progressed = False
        for bi, (st, items) in enumerate(buckets):
            if len(out) >= cap:
                break
            while idx_ptrs[bi] < len(items):
                it = items[idx_ptrs[bi]]
                idx_ptrs[bi] += 1
                u = str(it.get("url") or "").strip()
                uk = u.rstrip("/").lower()
                if uk in seen_urls:
                    continue
                seen_urls.add(uk)
                out.append(_build_query_from_studio_item(it, st))
                progressed = True
                break
        if not progressed:
            break

    if len(selected_studios) == len(sc.ALL_STUDIOS):
        scope_label = "All 28 Studios"
    elif len(selected_studios) <= 4:
        scope_label = ", ".join(selected_studios)
    else:
        scope_label = f"{len(selected_studios)} Studios ({', '.join(selected_studios[:3])}...)"
    if filter_models.strip():
        scope_label += f" | Models: {filter_models.strip()}"
    return out, scope_label



_STREAM_CHECK_CACHE: dict[str, tuple[bool, str]] = {}


def verify_third_party_stream_exists(url: str) -> tuple[bool, str]:
    """Verify a 3rd-party candidate URL has a real, existing playable media stream (no video download)."""
    u = (url or "").strip()
    if not u.startswith(("http://", "https://")):
        return False, "invalid URL"
    if u in _STREAM_CHECK_CACHE:
        return _STREAM_CHECK_CACHE[u]
    try:
        import adult  # noqa: E402
        import yt_dlp  # noqa: E402
        ydl_opts = {
            "quiet": True,
            "no_warnings": True,
            "skip_download": True,
            "socket_timeout": 15,
            "format": "bestvideo+bestaudio/best",
        }
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            for ie_cls in reversed(getattr(adult, "CUSTOM_EXTRACTORS", [])):
                try:
                    ie = ie_cls(ydl)
                    ydl._ies[ie.ie_key()] = ie
                    ydl._ies_instances[ie.ie_key()] = ie
                except Exception:
                    pass
            if hasattr(ydl, "_ies") and isinstance(ydl._ies, dict):
                custom_keys = [ie_cls.ie_key() for ie_cls in getattr(adult, "CUSTOM_EXTRACTORS", [])]
                reordered = {k: ydl._ies[k] for k in custom_keys if k in ydl._ies}
                for k, v in ydl._ies.items():
                    if k not in reordered:
                        reordered[k] = v
                ydl._ies = reordered
            info = ydl.extract_info(u, download=False)
            if isinstance(info, dict):
                media_u = str(info.get("url") or "")
                fmts = info.get("formats") or []
                if media_u.startswith("http") or any(isinstance(f, dict) and str(f.get("url") or "").startswith("http") for f in fmts):
                    _STREAM_CHECK_CACHE[u] = (True, "stream exists")
                    return True, "stream exists"
        _STREAM_CHECK_CACHE[u] = (False, "no playable stream returned")
        return False, "no playable stream returned"
    except Exception as exc:
        msg = str(exc).replace("\n", " ")[:90]
        _STREAM_CHECK_CACHE[u] = (False, msg)
        return False, msg


def run_batch_match_audit(
    queries: list[tuple[vf.QueryInput, dict]],
    json_dir: Path,
    match_sites: list[str] | None = None,
    min_candidate_score: float = 35.0,
    strict_min_score: float = 85.0,
    top_k: int = 15,
    fetch_thumbs: bool = True,
    check_streams: bool = True,
) -> tuple[list[dict], dict]:
    """Single-pass parallel multi-query scanner over all selected dailysitemap/*.json files."""
    t0 = time.perf_counter()
    target_files = _select_sitemap_files(json_dir, match_sites)
    n_q = len(queries)
    if n_q == 0 or not target_files:
        return [], {
            "total_scanned": 0,
            "elapsed_sec": 0.0,
            "scanned_files": [f.name for f in target_files],
            "file_stats": [],
        }

    # Precompute tokens, dates, and Stage-1 byte prefilter terms for every query
    q_prep: list[dict] = []
    term_to_qidxs: dict[bytes, list[int]] = {}
    fallback_qidxs: list[int] = []  # queries with no byte prefilter terms (rare)

    for qi, (q, _meta) in enumerate(queries):
        t_toks = vf.tokenize(q.title)
        s_toks = vf.tokenize(q.slug_title)
        all_toks = t_toks | s_toks
        for m in q.models:
            all_toks |= vf.tokenize(m)
        q_date = vf.parse_date(q.upload_date)

        terms: list[str] = []
        for m in q.models:
            terms.extend([w for w in vf.normalize_text(m).split() if len(w) >= 3])
        if q.scene_id:
            terms.append(q.scene_id)
        if not q.models:
            for tok in sorted(all_toks, key=len, reverse=True)[:5]:
                if tok not in terms:
                    terms.append(tok)

        bterms = list(dict.fromkeys(t.encode("utf-8") for t in terms if t))
        if not bterms:
            fallback_qidxs.append(qi)
        else:
            for bt in bterms:
                term_to_qidxs.setdefault(bt, []).append(qi)

        q_prep.append({
            "query": q,
            "title_tokens": t_toks,
            "slug_tokens": s_toks,
            "q_date": q_date,
        })

    all_bterms = sorted(term_to_qidxs.keys(), key=len, reverse=True)
    combined_rx = re.compile(b'|'.join(re.escape(bt) for bt in all_bterms)) if all_bterms else None

    def _scan_one_file(jf: Path) -> tuple[str, int, int, dict[int, list[dict]]]:
        file_scanned = 0
        file_hits = 0
        hits_by_q: dict[int, list[dict]] = {}

        def _eval_line(raw_bytes: bytes, candidate_qis: set[int]) -> None:
            nonlocal file_hits
            s = raw_bytes.decode("utf-8", errors="replace").strip().rstrip(",")
            try:
                rec = json.loads(s)
            except json.JSONDecodeError:
                return
            for qi in candidate_qis:
                qp = q_prep[qi]
                score, bd = vf.score_metadata(
                    rec, qp["query"], qp["title_tokens"], qp["slug_tokens"], qp["q_date"]
                )
                if score >= min_candidate_score:
                    rec_clean = dict(rec)
                    if rec_clean.get("url", "").startswith("https://pornhoarder.tv/"):
                        rec_clean["url"] = rec_clean["url"].replace("https://pornhoarder.tv/", "https://pornhoarder.gd/")
                    hits_by_q.setdefault(qi, []).append(
                        {"score": score, "source_file": jf.name, "breakdown": bd, "record": rec_clean}
                    )
                    file_hits += 1

        with jf.open("rb") as f:
            tail = b""
            while True:
                chunk = f.read(4 * 1024 * 1024)
                if not chunk:
                    break
                buf = tail + chunk
                nl = buf.rfind(b"\n")
                if nl >= 0:
                    part, tail = buf[: nl + 1], buf[nl + 1 :]
                else:
                    tail = buf
                    continue
                file_scanned += part.count(b'{"')
                low = part.lower()

                span_qis: dict[tuple[int, int], set[int]] = {}
                if combined_rx is not None:
                    for mm in combined_rx.finditer(low):
                        hit_bt = mm.group(0)
                        qis_for_bt = term_to_qidxs.get(hit_bt)
                        if not qis_for_bt:
                            continue
                        idx = mm.start()
                        ls = low.rfind(b"\n", 0, idx) + 1
                        le = low.find(b"\n", idx)
                        if le == -1:
                            le = len(low)
                        span_qis.setdefault((ls, le), set()).update(qis_for_bt)

                for (ls, le), qis in span_qis.items():
                    raw_line = part[ls:le]
                    if b"{" in raw_line:
                        _eval_line(raw_line, qis)

                if fallback_qidxs:
                    fb_set = set(fallback_qidxs)
                    for raw_line in part.splitlines():
                        if b"{" in raw_line:
                            _eval_line(raw_line, fb_set)

            if tail and b"{" in tail:
                file_scanned += tail.count(b'{"') or 1
                low_t = tail.lower()
                qis_t: set[int] = set(fallback_qidxs)
                for bt in all_bterms:
                    if bt in low_t:
                        qis_t.update(term_to_qidxs[bt])
                if qis_t:
                    _eval_line(tail, qis_t)

        return jf.name, file_scanned, file_hits, hits_by_q

    workers = min(8, len(target_files), max(4, (os.cpu_count() or 2) * 2))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        file_results = list(pool.map(_scan_one_file, target_files))

    total_scanned = 0
    file_stats: list[dict] = []
    combined_by_q: list[list[dict]] = [[] for _ in range(n_q)]
    for fname, f_scanned, f_hits, hits_by_q in file_results:
        total_scanned += f_scanned
        file_stats.append({"file": fname, "scanned": f_scanned, "hits": f_hits})
        for qi, items in hits_by_q.items():
            combined_by_q[qi].extend(items)
        print(f"Scanned {fname}: {f_scanned:,} records -> {f_hits} total hit(s)", flush=True)

    # Deduplicate canonical mirrors and take top shortlist per query
    shortlists: list[list[dict]] = []
    unique_counts: list[int] = []
    for qi in range(n_q):
        dedup_map: dict[str, dict] = {}
        for item in sorted(
            combined_by_q[qi],
            key=lambda x: (x["score"], not vf.canonical_video_key(x["record"].get("url", ""))[1]),
            reverse=True,
        ):
            key, _ = vf.canonical_video_key(item["record"].get("url", ""))
            if key not in dedup_map:
                item["mirrors"] = []
                dedup_map[key] = item
            else:
                m_url = item["record"].get("url", "")
                if m_url and m_url != dedup_map[key]["record"].get("url") and m_url not in dedup_map[key]["mirrors"]:
                    dedup_map[key]["mirrors"].append(m_url)
        unique_counts.append(len(dedup_map))
        sl = sorted(dedup_map.values(), key=lambda x: x["score"], reverse=True)[: max(top_k, 12)]
        shortlists.append(sl)

    # Stage 3: Concurrent thumbnail comparison across all shortlisted candidates (shared signature cache!)
    if fetch_thumbs:
        img_urls: set[str] = set()
        for qi, (q, _meta) in enumerate(queries):
            if q.image_path:
                img_urls.add(q.image_path)
                for cand in shortlists[qi]:
                    rec = cand["record"]
                    thumb = str(rec.get("thumbnail") or rec.get("thumbnail_url") or rec.get("image") or "").strip()
                    cand["thumbnail"] = thumb
                    if thumb:
                        img_urls.add(thumb)

        sig_cache: dict[str, object] = {}
        if img_urls:
            print(f"[thumbs] Computing visual signatures for {len(img_urls)} unique thumbnail(s)...", flush=True)
            url_list = list(img_urls)
            with ThreadPoolExecutor(max_workers=16) as pool:
                sigs = list(pool.map(vf.compute_image_signature, url_list))
            sig_cache = dict(zip(url_list, sigs))

        for qi, (q, _meta) in enumerate(queries):
            q_sig = sig_cache.get(q.image_path) if q.image_path else None
            for cand in shortlists[qi]:
                thumb = cand.get("thumbnail") or str(cand["record"].get("thumbnail") or "")
                cand["thumbnail"] = thumb
                if q_sig is not None and thumb:
                    c_sig = sig_cache.get(thumb)
                    if c_sig is not None:
                        sim = vf.compare_image_signatures(q_sig, c_sig)
                        img_pts = round(25.0 * sim, 2)
                        cand["image_similarity_pct"] = round(sim * 100.0, 1)
                        cand["breakdown"]["image"] = img_pts
                        cand["score"] = round(cand["score"] + img_pts, 2)

    elapsed_total = round(time.perf_counter() - t0, 2)
    speeds = vf._load_server_speed_map()
    blocked_hosts = set(vf.SKIP_DOWNLOAD_HOSTS) | (
        set(vf.GITHUB_IP_BLOCKED_HOSTS) if os.getenv("GITHUB_ACTIONS", "").lower() == "true" else set()
    )

    # Finalize ranked results + strict highest-match evaluation for every scene
    audit_items: list[dict] = []
    for qi, (q, meta) in enumerate(queries):
        sl = shortlists[qi]

        def _rank_key(item: dict) -> tuple[float, float, float]:
            c3, s2 = vf._match_core3_and_sec(item)
            return (float(item.get("score") or 0.0), c3, s2)

        sl.sort(key=_rank_key, reverse=True)
        sl = sl[:top_k]
        for item in sl:
            item["confidence"] = vf.confidence_label(item["score"])

        # Apply exact strict highest-match gate (Core-3: models+date+duration first, then title+image)
        verified: list[dict] = []
        first_reject = ""
        for item in sl:
            ok, reason = vf._passes_strict_match_gate(item, query=q, min_score=strict_min_score)
            item["strict_ok"] = ok
            item["strict_reason"] = reason
            if ok:
                verified.append(item)
            elif not first_reject:
                first_reject = reason

        best_verified = None
        if verified:
            reordered = vf._reorder_eligible_by_speed(verified, skip_hosts=blocked_hosts, min_score=strict_min_score)
            if check_streams:
                cand_urls = [str((c.get("record") or {}).get("url") or "").strip() for c in reordered]
                with ThreadPoolExecutor(max_workers=min(12, max(1, len(cand_urls)))) as spool:
                    checks = list(spool.map(verify_third_party_stream_exists, cand_urls))
                for cand, (s_ok, s_msg) in zip(reordered, checks):
                    cand["stream_exists"] = s_ok
                    cand["stream_note"] = s_msg
                    if s_ok:
                        if best_verified is None:
                            best_verified = cand
                    else:
                        cand["strict_ok"] = False
                        cand["strict_reason"] = f"dead/missing stream ({s_msg})"
                if best_verified is None and not first_reject:
                    first_reject = "matched 3rd-party URL(s) have no working media stream"
            else:
                best_verified = reordered[0] if reordered else verified[0]

        is_matched = best_verified is not None
        best_url = str((best_verified["record"].get("url") if best_verified else "") or "")

        candidates_out: list[dict] = []
        for idx, m in enumerate(sl, start=1):
            rec = m["record"]
            bd = m.get("breakdown") or {}
            c_url = str(rec.get("url") or "").strip()
            src_file = str(m.get("source_file") or "")
            c_host = str(rec.get("host") or _host_of(c_url) or src_file.replace(".json", ""))
            score = float(m.get("score") or 0.0)
            conf = str(m.get("confidence") or vf.confidence_label(score))

            p_date = _pct(bd.get("date"), MAX_PTS["date"])
            p_models = _pct(bd.get("models"), MAX_PTS["models"])
            p_dur = _pct(bd.get("duration"), MAX_PTS["duration"])
            p_title = _pct(bd.get("title"), MAX_PTS["title"])
            p_thumb = _pct(bd.get("image"), MAX_PTS["image"])
            p_overall = round((p_date + p_models + p_dur + p_title + p_thumb) / 5.0, 1)

            is_best = bool(is_matched and best_url and c_url == best_url)
            candidates_out.append({
                "rank": idx,
                "score": round(score, 2),
                "confidence": conf,
                "strict_ok": bool(m.get("strict_ok")),
                "strict_reason": str(m.get("strict_reason") or ""),
                "source_file": src_file or f"{c_host}.json",
                "host": c_host,
                "est_speed_mib_s": round(speeds.get(vf._normalize_server_host(c_url), 5.0), 1),
                "title": str(rec.get("title") or ""),
                "url": c_url,
                "upload_date": str(rec.get("upload_date") or ""),
                "duration": _fmt_dur(rec.get("duration")),
                "models": rec.get("models") or [],
                "thumbnail": str(m.get("thumbnail") or rec.get("thumbnail") or ""),
                "selected": is_best,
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

        best_out = next((c for c in candidates_out if c["selected"]), candidates_out[0] if candidates_out else None)
        reason_str = (
            best_verified.get("strict_reason", "Strict match verified")
            if is_matched
            else (f"Rejected: {first_reject}" if first_reject else "No candidates found in selected .json database(s)")
        )
        matched_sites = sorted({c["source_file"] for c in candidates_out if c["strict_ok"]})

        audit_items.append({
            "url": meta["url"],
            "studio": meta["studio"],
            "title": meta["title"],
            "models": meta["models"],
            "date": meta["date"],
            "duration": meta["duration"],
            "image": meta["image"],
            "status": "matched" if is_matched else "unmatched",
            "confidence": best_out["confidence"] if (is_matched and best_out) else "UNMATCHED",
            "best_json": best_out["source_file"] if best_out else "",
            "best_site": best_out["host"] if best_out else "",
            "best_match": best_out,
            "match_url": best_url or (best_out["url"] if best_out else ""),
            "matched_jsons": matched_sites,
            "total_scanned": total_scanned,
            "elapsed_sec": elapsed_total,
            "unique_candidates": unique_counts[qi],
            "reason": reason_str,
            "candidates": candidates_out,
        })

    summary = {
        "total_scanned": total_scanned,
        "elapsed_sec": elapsed_total,
        "scanned_files": [f.name for f in target_files],
        "file_stats": file_stats,
        "strict_min_score": strict_min_score,
    }
    return audit_items, summary


HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Match-Only Audit Report &bull; 5-Category Probability Explorer</title>
  <link rel="preconnect" href="https://fonts.googleapis.com" />
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />
  <link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&display=swap" rel="stylesheet" />
  <style>
    :root {
      --bg: #060911;
      --panel: rgba(15, 22, 38, 0.88);
      --panel2: rgba(20, 30, 52, 0.94);
      --border: rgba(148, 163, 184, 0.16);
      --text: #f1f5f9;
      --muted: #94a3b8;
      --green: #10b981;
      --rose: #f43f5e;
      --indigo: #6366f1;
      --cyan: #06b6d4;
      --amber: #f59e0b;
      --purple: #a855f7;
    }
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body {
      font-family: 'Inter', system-ui, -apple-system, sans-serif;
      background:
        radial-gradient(ellipse 80% 50% at 15% -10%, rgba(99, 102, 241, 0.25), transparent 60%),
        radial-gradient(ellipse 70% 45% at 85% 0%, rgba(6, 182, 212, 0.18), transparent 55%),
        radial-gradient(ellipse 60% 40% at 50% 100%, rgba(16, 185, 129, 0.10), transparent 60%),
        var(--bg);
      color: var(--text);
      min-height: 100vh;
      line-height: 1.5;
    }
    .wrap { max-width: 1360px; margin: 0 auto; padding: 26px 20px 64px; }
    header {
      display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
      gap: 16px; margin-bottom: 20px;
    }
    .brand { display: flex; align-items: center; gap: 14px; }
    .logo {
      width: 48px; height: 48px; border-radius: 14px;
      background: linear-gradient(135deg, var(--cyan), var(--indigo));
      display: grid; place-items: center; font-weight: 800; font-size: 19px; color: #fff;
      box-shadow: 0 8px 28px rgba(6, 182, 212, 0.38);
    }
    h1 { font-size: 1.55rem; font-weight: 800; letter-spacing: -0.02em; }
    .sub { color: var(--muted); font-size: 0.85rem; margin-top: 2px; }
    .nav-group { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
    .nav-pill {
      display: inline-flex; align-items: center; gap: 7px; text-decoration: none;
      padding: 8px 14px; border-radius: 999px; font-size: 0.8rem; font-weight: 700;
      background: var(--panel); border: 1px solid var(--border); color: var(--text);
      transition: border-color 0.15s, background 0.15s;
    }
    .nav-pill:hover { border-color: var(--cyan); background: rgba(6, 182, 212, 0.14); }
    .nav-pill.mode-badge {
      background: rgba(168, 85, 247, 0.16); border-color: rgba(168, 85, 247, 0.45); color: #e9d5ff;
    }
    .dot { width: 8px; height: 8px; border-radius: 50%; background: var(--cyan); box-shadow: 0 0 10px var(--cyan); }

    /* Scope Banner */
    .scope-bar {
      display: flex; flex-wrap: wrap; gap: 10px; align-items: center; justify-content: space-between;
      background: var(--panel); border: 1px solid var(--border); border-radius: 14px;
      padding: 12px 16px; margin-bottom: 18px; font-size: 0.82rem; color: var(--muted);
    }
    .scope-bar strong { color: var(--text); }
    .scope-chips { display: flex; flex-wrap: wrap; gap: 8px; }
    .chip {
      padding: 4px 10px; border-radius: 8px; background: rgba(255,255,255,0.05);
      border: 1px solid var(--border); color: #cbd5e1; font-size: 0.76rem; font-weight: 600;
    }

    /* KPIs */
    .kpis { display: grid; grid-template-columns: repeat(auto-fit, minmax(190px, 1fr)); gap: 14px; margin-bottom: 18px; }
    .kpi { background: var(--panel); border: 1px solid var(--border); border-radius: 16px; padding: 16px 20px; }
    .kpi-label { font-size: 0.72rem; text-transform: uppercase; letter-spacing: 0.08em; color: var(--muted); font-weight: 700; }
    .kpi-val { font-size: 1.85rem; font-weight: 800; margin-top: 4px; }
    .kpi-sub { font-size: 0.75rem; color: var(--muted); margin-top: 2px; }
    .kpi.green .kpi-val { color: var(--green); }
    .kpi.rose .kpi-val { color: var(--rose); }
    .kpi.cyan .kpi-val { color: var(--cyan); }
    .kpi.purple .kpi-val { color: #c084fc; font-size: 1.25rem; padding-top: 6px; }

    /* Site Coverage Pills */
    .site-strip {
      background: var(--panel); border: 1px solid var(--border); border-radius: 16px;
      padding: 14px 16px; margin-bottom: 18px;
    }
    .strip-head {
      display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 8px;
      font-size: 0.74rem; text-transform: uppercase; letter-spacing: 0.08em; color: var(--muted); font-weight: 800;
      margin-bottom: 10px;
    }
    .site-pills { display: flex; flex-wrap: wrap; gap: 8px; }
    .site-pill {
      display: inline-flex; align-items: center; gap: 6px; cursor: pointer;
      padding: 6px 11px; border-radius: 10px; font-size: 0.78rem; font-weight: 700;
      background: rgba(6, 9, 17, 0.7); border: 1px solid var(--border); color: #cbd5e1;
      transition: all 0.15s;
    }
    .site-pill:hover { border-color: var(--cyan); color: #fff; }
    .site-pill.active { background: rgba(6, 182, 212, 0.22); border-color: var(--cyan); color: #67e8f9; }
    .site-pill .cnt {
      padding: 1px 7px; border-radius: 999px; font-size: 0.72rem;
      background: rgba(16, 185, 129, 0.2); color: #6ee7b7;
    }

    /* Filter & Copy Toolbar */
    .toolbar {
      display: flex; flex-wrap: wrap; gap: 10px; align-items: center;
      background: var(--panel); border: 1px solid var(--border); border-radius: 14px;
      padding: 12px 14px; margin-bottom: 22px;
    }
    .tab {
      border: 1px solid var(--border); background: transparent; color: var(--muted);
      padding: 7px 13px; border-radius: 10px; font-weight: 600; font-size: 0.82rem; cursor: pointer;
    }
    .tab.active { background: var(--indigo); color: #fff; border-color: var(--indigo); }
    .tab.active.green { background: var(--green); border-color: var(--green); color: #022c22; }
    .tab.active.rose { background: var(--rose); border-color: var(--rose); color: #fff; }
    .sel {
      padding: 8px 11px; border-radius: 10px; background: rgba(6, 9, 17, 0.8);
      border: 1px solid var(--border); color: var(--text); font-size: 0.82rem; font-weight: 600;
    }
    .search {
      flex: 1; min-width: 210px; padding: 8px 13px; border-radius: 10px;
      background: rgba(6, 9, 17, 0.75); border: 1px solid var(--border); color: var(--text);
      font-size: 0.85rem; outline: none;
    }
    .copy-btn {
      padding: 7px 12px; border-radius: 10px; font-size: 0.78rem; font-weight: 700; cursor: pointer;
      border: 1px solid var(--border); background: rgba(255,255,255,0.06); color: var(--text);
    }
    .copy-btn:hover { border-color: var(--cyan); background: rgba(6, 182, 212, 0.14); }

    /* Scene Card */
    .scene {
      background: var(--panel); border: 1px solid var(--border); border-radius: 20px;
      overflow: hidden; margin-bottom: 24px; box-shadow: 0 14px 40px rgba(0, 0, 0, 0.38);
    }
    .scene.matched { border-color: rgba(16, 185, 129, 0.42); }
    .scene.unmatched { border-color: rgba(244, 63, 94, 0.42); }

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
    .info { flex: 1; min-width: 260px; display: flex; flex-direction: column; gap: 9px; }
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
    .scene-title { font-size: 1.15rem; font-weight: 800; }
    .input-url { font-size: 0.78rem; color: var(--muted); word-break: break-all; }
    .input-url a { color: #93c5fd; text-decoration: none; }
    .input-url a:hover { text-decoration: underline; }
    .reason-line { font-size: 0.81rem; padding: 6px 10px; border-radius: 8px; display: inline-block; }
    .reason-line.ok { background: rgba(16, 185, 129, 0.12); color: #6ee7b7; border: 1px solid rgba(16, 185, 129, 0.28); }
    .reason-line.bad { background: rgba(244, 63, 94, 0.12); color: #fda4af; border: 1px solid rgba(244, 63, 94, 0.28); }
    .actions { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 2px; }
    .btn {
      display: inline-flex; align-items: center; gap: 6px; text-decoration: none;
      padding: 7px 13px; border-radius: 10px; font-size: 0.8rem; font-weight: 700;
      border: 1px solid var(--border); background: rgba(255,255,255,0.06); color: var(--text);
    }
    .btn.best { background: linear-gradient(135deg, var(--green), var(--cyan)); border: none; color: #022c22; }
    .btn.primary { background: var(--indigo); border: none; color: #fff; }

    /* 5-Category Cards */
    .cats-section { padding: 16px 20px; border-bottom: 1px solid var(--border); background: rgba(6, 9, 17, 0.35); }
    .sec-title {
      font-size: 0.77rem; font-weight: 800; text-transform: uppercase; letter-spacing: 0.08em;
      color: var(--muted); margin-bottom: 12px; display: flex; justify-content: space-between; flex-wrap: wrap; gap: 8px;
    }
    .cats-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: 12px; }
    .cat-box {
      background: var(--panel2); border: 1px solid var(--border); border-radius: 14px;
      padding: 13px 14px; display: flex; flex-direction: column; gap: 6px;
    }
    .cat-box.core { border-color: rgba(99, 102, 241, 0.36); }
    .cat-head { display: flex; justify-content: space-between; align-items: center; }
    .cat-name { font-size: 0.74rem; font-weight: 700; text-transform: uppercase; letter-spacing: 0.05em; color: var(--muted); }
    .core-tag {
      font-size: 0.62rem; font-weight: 800; padding: 1px 5px; border-radius: 4px;
      background: rgba(99, 102, 241, 0.25); color: #c7d2fe; margin-left: 4px;
    }
    .cat-pct { font-size: 1.02rem; font-weight: 800; }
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

    /* Table */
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
    tr.best-row { background: rgba(16, 185, 129, 0.11); }
    .site-cell { min-width: 220px; }
    .json-name { font-weight: 800; color: #67e8f9; font-size: 0.82rem; }
    .best-tag {
      display: inline-block; margin-left: 6px; padding: 2px 7px; border-radius: 6px;
      font-size: 0.66rem; font-weight: 800; background: var(--green); color: #022c22;
    }
    .gate-tag {
      display: inline-block; margin-left: 5px; padding: 2px 6px; border-radius: 6px;
      font-size: 0.65rem; font-weight: 700;
    }
    .gate-ok { background: rgba(16, 185, 129, 0.2); color: #6ee7b7; }
    .gate-no { background: rgba(244, 63, 94, 0.2); color: #fda4af; }
    .row-title { font-size: 0.75rem; color: var(--muted); margin-top: 2px; max-width: 310px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .row-title a { color: #cbd5e1; text-decoration: none; }
    .row-title a:hover { color: var(--cyan); text-decoration: underline; }
    .mini-cell { min-width: 90px; }
    .mini-pct { font-weight: 700; font-size: 0.78rem; margin-bottom: 3px; }
    .mini-bar { height: 5px; border-radius: 999px; background: rgba(148,163,184,0.16); overflow: hidden; }
    .conf { padding: 3px 8px; border-radius: 6px; font-size: 0.7rem; font-weight: 800; }
    .conf-EXACT { background: rgba(16,185,129,0.22); color: #6ee7b7; }
    .conf-HIGH { background: rgba(59,130,246,0.24); color: #93c5fd; }
    .conf-MEDIUM { background: rgba(245,158,11,0.24); color: #fcd34d; }
    .conf-LOW { background: rgba(148,163,184,0.2); color: #cbd5e1; }
    .empty { text-align: center; padding: 60px 20px; color: var(--muted); }
    .toast {
      position: fixed; bottom: 22px; right: 22px; padding: 10px 16px; border-radius: 12px;
      background: #0f172a; border: 1px solid var(--cyan); color: #fff; font-size: 0.84rem; font-weight: 700;
      box-shadow: 0 10px 30px rgba(0,0,0,0.5); opacity: 0; pointer-events: none; transition: opacity 0.2s;
    }
    .toast.show { opacity: 1; }
    footer { text-align: center; margin-top: 32px; color: var(--muted); font-size: 0.8rem; }
    footer a { color: var(--cyan); text-decoration: none; }
  </style>
</head>
<body>
  <div class="wrap">
    <header>
      <div class="brand">
        <div class="logo">MA</div>
        <div>
          <h1>Match-Only Audit Report</h1>
          <div class="sub">Strict Core-3 (Models &bull; Upload Date &bull; Duration) + Title &amp; Thumbnail Probability &mdash; Zero Download / Zero Upload</div>
        </div>
      </div>
      <div class="nav-group">
        <span class="nav-pill mode-badge"><span class="dot"></span> MATCH-ONLY AUDIT</span>
        <a class="nav-pill" href="index.html">&larr; VOE Download Report</a>
      </div>
    </header>

    <section class="scope-bar">
      <div><strong>Scope:</strong> <span id="scopeText"></span></div>
      <div class="scope-chips" id="scopeChips"></div>
    </section>

    <section class="kpis">
      <div class="kpi"><div class="kpi-label">Scenes Audited</div><div class="kpi-val" id="kTotal">0</div><div class="kpi-sub" id="kScanned">0 records scanned</div></div>
      <div class="kpi green"><div class="kpi-label">Verified Matched</div><div class="kpi-val" id="kMatched">0</div><div class="kpi-sub" id="kTiers">EXACT / HIGH</div></div>
      <div class="kpi rose"><div class="kpi-label">Unmatched / Rejected</div><div class="kpi-val" id="kUnmatched">0</div><div class="kpi-sub">Failed strict gate or not found</div></div>
      <div class="kpi cyan"><div class="kpi-label">Match Rate</div><div class="kpi-val" id="kRate">0%</div><div class="kpi-sub" id="kElapsed">0s scan</div></div>
      <div class="kpi purple"><div class="kpi-label">Top .json Database</div><div class="kpi-val" id="kTopSite">&mdash;</div><div class="kpi-sub" id="kTopSiteSub">Most verified matches</div></div>
    </section>

    <section class="site-strip" id="siteStrip">
      <div class="strip-head">
        <span>Verified Matches by .json Database (click to filter)</span>
        <span id="dbCountLabel"></span>
      </div>
      <div class="site-pills" id="sitePills"></div>
    </section>

    <section class="toolbar">
      <button class="tab active" data-st="all">All (<span id="tAll">0</span>)</button>
      <button class="tab green" data-st="matched">Matched (<span id="tMatched">0</span>)</button>
      <button class="tab rose" data-st="unmatched">Unmatched (<span id="tUnmatched">0</span>)</button>
      <select id="studioFilter" class="sel"><option value="all">All Studios</option></select>
      <input id="searchBox" class="search" type="search" placeholder="Search studio URL, title, models, or .json database..." />
      <button class="copy-btn" id="btnCopyMatched" title="Copy all matched studio URLs">Copy Matched URLs</button>
      <button class="copy-btn" id="btnCopyUnmatched" title="Copy all unmatched studio URLs">Copy Unmatched URLs</button>
    </section>

    <main id="root"></main>

    <footer>
      Generated by <a href="https://github.com/dokkarrr/githubautoadult" target="_blank" rel="noopener">dokkarrr/githubautoadult</a> &bull; Match-Only Mode (No Downloads, No VOE Uploads) &bull; __UPDATED_AT__
    </footer>
  </div>

  <div class="toast" id="toast"></div>

  <script>
    const META = __AUDIT_META_JSON__;
    const ITEMS = __AUDIT_ITEMS_JSON__;
    let filterSt = "all", filterSite = "all", filterStudio = "all", q = "";

    function esc(s) {
      return String(s || "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
    }
    function pctCls(p) { return p >= 75 ? "hi" : p >= 40 ? "mid" : "lo"; }
    function showToast(msg) {
      const t = document.getElementById("toast");
      t.textContent = msg;
      t.classList.add("show");
      setTimeout(() => t.classList.remove("show"), 2200);
    }

    function miniBar(p, pts, maxPts) {
      const c = pctCls(p);
      return `<div class="mini-pct pct-${c}">${pts.toFixed(1)} <span style="color:var(--muted);font-weight:500">/ ${maxPts.toFixed(1)}</span></div><div class="mini-bar"><div class="bar-in bar-${c}" style="width:${p}%"></div></div>`;
    }

    function catCard(label, isCore, p, pts, maxPts, inputVal, matchVal, thumbHtml) {
      const c = pctCls(p);
      return `
        <div class="cat-box ${isCore ? "core" : ""}">
          <div class="cat-head">
            <span class="cat-name">${label}${isCore ? `<span class="core-tag">CORE</span>` : ""}</span>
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
              ${c.selected ? `<span class="best-tag">BEST MATCH</span>` : ""}
              <span class="gate-tag ${c.strict_ok ? "gate-ok" : "gate-no"}" title="${esc(c.strict_reason)}">${c.strict_ok ? "PASS" : "LOW/REJECT"}</span>
            </div>
            <div class="row-title"><a href="${esc(c.url)}" target="_blank" rel="noopener" title="${esc(c.title)}">${esc(c.title || c.url)}</a></div>
          </td>
          <td class="mini-cell">${miniBar(c.cats.models, cp.models, 35.0)}</td>
          <td class="mini-cell">${miniBar(c.cats.date, cp.date, 30.0)}</td>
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
                <span class="st-badge ${cls}">${isMatch ? `Matched &bull; ${esc(it.confidence)}` : "Unmatched"}</span>
                <span class="studio-tag">${esc(it.studio)}</span>
                ${it.best_json ? `<span class="json-best-pill">${isMatch ? "Best .json:" : "Closest .json:"} ${esc(it.best_json)} (${best ? best.score : 0} pts &bull; ${cats.overall}%)</span>` : ""}
                ${(it.matched_jsons || []).length > 1 ? `<span class="chip">${it.matched_jsons.length} verified .json mirrors</span>` : ""}
              </div>
              <div class="scene-title">${esc(it.title)}</div>
              <div class="input-url">Input URL: <a href="${esc(it.url)}" target="_blank" rel="noopener">${esc(it.url)}</a></div>
              <div><span class="reason-line ${isMatch ? "ok" : "bad"}">${isMatch ? "&#10003; " : "&#10007; "}${esc(it.reason)}</span></div>
              <div class="actions">
                ${isMatch && it.match_url ? `<a class="btn best" href="${esc(it.match_url)}" target="_blank" rel="noopener">Open Best Match (${esc(it.best_site)})</a>` : ""}
                <a class="btn primary" href="${esc(it.url)}" target="_blank" rel="noopener">Studio Scene</a>
              </div>
            </div>
          </div>

          <div class="cats-section">
            <div class="sec-title">
              <span>5-Category Score Card &mdash; ${isMatch ? "Best Match" : "Closest Runner-Up"} (${esc(it.best_json || "None")})</span>
              <span>Total Score: <strong style="color:#fff">${best ? best.score : 0}</strong>${pts.subsite ? ` (incl. Subsite/Studio ${pts.subsite.toFixed(1)} out of 17.0)` : ""} &bull; <strong style="color:#6ee7b7">${cats.overall}%</strong></span>
            </div>
            <div class="cats-grid">
              ${catCard("1. Models", true, cats.models, pts.models, 35.0, (it.models || []).join(", "), best ? (best.models || []).join(", ") : "")}
              ${catCard("2. Upload Date", true, cats.date, pts.date, 30.0, it.date, best ? best.upload_date : "")}
              ${catCard("3. Duration", true, cats.duration, pts.duration, 30.0, it.duration, best ? best.duration : "")}
              ${catCard("4. Title", false, cats.title, pts.title, 30.0, it.title, best ? best.title : "")}
              ${catCard("5. Thumbnail", false, cats.thumbnail, pts.thumbnail, 25.0, "", "", thumbPair)}
            </div>
          </div>

          <div class="table-section">
            <div class="sec-title">
              <span>Matched .json Sites Comparison (${(it.candidates || []).length} candidate(s) &bull; ${it.unique_candidates || 0} unique hits across ${Number(it.total_scanned || 0).toLocaleString()} scanned URLs)</span>
            </div>
            ${rows ? `
              <div class="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Rank</th>
                      <th>Site .json &amp; Candidate Video</th>
                      <th>Models</th>
                      <th>Upload Date</th>
                      <th>Duration</th>
                      <th>Title</th>
                      <th>Thumbnail</th>
                      <th>Overall</th>
                    </tr>
                  </thead>
                  <tbody>${rows}</tbody>
                </table>
              </div>` : `<div style="color:var(--muted);font-size:0.84rem">No candidate .json site matches found in the selected database(s).</div>`}
          </div>
        </article>`;
    }

    function filteredList() {
      const s = q.trim().toLowerCase();
      return ITEMS.filter(it => {
        if (filterSt !== "all" && it.status !== filterSt) return false;
        if (filterStudio !== "all" && (it.studio || "").toLowerCase() !== filterStudio) return false;
        if (filterSite !== "all") {
          const okFiles = it.matched_jsons || [];
          const hasAny = (it.candidates || []).some(c => c.source_file === filterSite && c.strict_ok);
          if (!okFiles.includes(filterSite) && !hasAny) return false;
        }
        if (s) {
          const hay = `${it.url} ${it.title} ${it.studio} ${(it.models || []).join(" ")} ${it.best_json} ${(it.candidates || []).map(c => c.source_file + " " + c.title).join(" ")}`.toLowerCase();
          if (!hay.includes(s)) return false;
        }
        return true;
      });
    }

    function render() {
      const list = filteredList();
      document.getElementById("root").innerHTML = list.length
        ? list.map(renderScene).join("")
        : `<div class="empty">No scenes match the current filter.</div>`;
    }

    function init() {
      const total = ITEMS.length;
      const matchedItems = ITEMS.filter(x => x.status === "matched");
      const matched = matchedItems.length;
      const unmatched = total - matched;
      const exactCnt = matchedItems.filter(x => x.confidence === "EXACT").length;
      const highCnt = matchedItems.filter(x => x.confidence === "HIGH").length;

      document.getElementById("scopeText").textContent = META.scope || "Match Audit";
      document.getElementById("scopeChips").innerHTML = `
        <span class="chip">DBs: ${esc(META.db_scope || "All")} (${(META.scanned_files || []).length} files)</span>
        <span class="chip">Min Score: &ge; ${META.strict_min_score || 85}</span>
        <span class="chip">Updated: ${esc(META.updated_at || "")}</span>`;

      document.getElementById("kTotal").textContent = total;
      document.getElementById("kScanned").textContent = `${Number(META.total_scanned || 0).toLocaleString()} .json records scanned`;
      document.getElementById("kMatched").textContent = matched;
      document.getElementById("kTiers").textContent = `${exactCnt} EXACT \u2022 ${highCnt} HIGH`;
      document.getElementById("kUnmatched").textContent = unmatched;
      document.getElementById("kRate").textContent = (total ? ((matched / total) * 100).toFixed(1) : "0.0") + "%";
      document.getElementById("kElapsed").textContent = `Completed in ${META.elapsed_sec || 0}s`;
      document.getElementById("tAll").textContent = total;
      document.getElementById("tMatched").textContent = matched;
      document.getElementById("tUnmatched").textContent = unmatched;

      // Site coverage pills
      const siteCounts = {};
      for (const it of matchedItems) {
        const seenSite = new Set();
        for (const c of (it.candidates || [])) {
          if (c.strict_ok && !seenSite.has(c.source_file)) {
            seenSite.add(c.source_file);
            siteCounts[c.source_file] = (siteCounts[c.source_file] || 0) + 1;
          }
        }
      }
      const sortedSites = Object.entries(siteCounts).sort((a, b) => b[1] - a[1]);
      if (sortedSites.length) {
        document.getElementById("kTopSite").textContent = sortedSites[0][0];
        document.getElementById("kTopSiteSub").textContent = `${sortedSites[0][1]} / ${total} verified match(es)`;
      }
      document.getElementById("dbCountLabel").textContent = `${(META.scanned_files || []).length} .json database file(s) scanned`;
      const pillsEl = document.getElementById("sitePills");
      pillsEl.innerHTML =
        `<button class="site-pill active" data-site="all">All Databases <span class="cnt">${matched}</span></button>` +
        sortedSites.map(([sf, cnt]) => `<button class="site-pill" data-site="${esc(sf)}">${esc(sf)} <span class="cnt">${cnt}</span></button>`).join("");
      pillsEl.querySelectorAll(".site-pill").forEach(btn => btn.addEventListener("click", () => {
        pillsEl.querySelectorAll(".site-pill").forEach(x => x.classList.remove("active"));
        btn.classList.add("active");
        filterSite = btn.dataset.site;
        render();
      }));

      // Studio filter dropdown
      const studios = [...new Set(ITEMS.map(x => (x.studio || "").toLowerCase()).filter(Boolean))].sort();
      const sfSel = document.getElementById("studioFilter");
      for (const st of studios) {
        const opt = document.createElement("option");
        opt.value = st;
        opt.textContent = `${st.toUpperCase()} (${ITEMS.filter(x => (x.studio || "").toLowerCase() === st).length})`;
        sfSel.appendChild(opt);
      }
      sfSel.addEventListener("change", e => { filterStudio = e.target.value; render(); });

      // Copy buttons
      document.getElementById("btnCopyMatched").addEventListener("click", () => {
        const urls = filteredList().filter(x => x.status === "matched").map(x => x.url).join("\n");
        if (!urls) return showToast("No matched URLs in current view");
        navigator.clipboard.writeText(urls).then(() => showToast(`Copied ${urls.split("\n").length} matched studio URL(s)!`));
      });
      document.getElementById("btnCopyUnmatched").addEventListener("click", () => {
        const urls = filteredList().filter(x => x.status === "unmatched").map(x => x.url).join("\n");
        if (!urls) return showToast("No unmatched URLs in current view");
        navigator.clipboard.writeText(urls).then(() => showToast(`Copied ${urls.split("\n").length} unmatched studio URL(s)!`));
      });

      render();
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


def write_match_report(
    items: list[dict],
    summary: dict,
    scope_label: str,
    db_scope_label: str,
    root: Path = ROOT,
    set_as_homepage: bool = False,
) -> tuple[int, int, int]:
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    meta = {
        "scope": scope_label,
        "db_scope": db_scope_label,
        "updated_at": now_str,
        **summary,
    }

    (root / "match_only_report.json").write_text(
        json.dumps({"meta": meta, "items": items}, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )

    meta_json = json.dumps(meta, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    light_items = []
    for it in items:
        best = it.get("best_match")
        cands = []
        for c in (it.get("candidates") or [])[:5]:
            cands.append({
                "rank": c.get("rank"),
                "score": c.get("score"),
                "confidence": c.get("confidence"),
                "strict_ok": c.get("strict_ok"),
                "strict_reason": c.get("strict_reason"),
                "source_file": c.get("source_file"),
                "host": c.get("host"),
                "title": (c.get("title") or "")[:90],
                "url": c.get("url"),
                "upload_date": c.get("upload_date"),
                "duration": c.get("duration"),
                "models": (c.get("models") or [])[:4],
                "thumbnail": c.get("thumbnail"),
                "selected": c.get("selected"),
                "pts": c.get("pts"),
                "cats": c.get("cats"),
            })
        light_items.append({
            "url": it.get("url"),
            "studio": it.get("studio"),
            "title": (it.get("title") or "")[:120],
            "models": (it.get("models") or [])[:6],
            "date": it.get("date"),
            "duration": it.get("duration"),
            "image": it.get("image"),
            "status": it.get("status"),
            "confidence": it.get("confidence"),
            "best_json": it.get("best_json"),
            "best_site": it.get("best_site"),
            "best_match": cands[0] if (cands and best and cands[0].get("url") == best.get("url")) else best,
            "match_url": it.get("match_url"),
            "matched_jsons": it.get("matched_jsons"),
            "total_scanned": it.get("total_scanned"),
            "elapsed_sec": it.get("elapsed_sec"),
            "unique_candidates": it.get("unique_candidates"),
            "reason": it.get("reason"),
            "candidates": cands,
        })
    items_json = json.dumps(light_items, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    html_out = (
        HTML_TEMPLATE
        .replace("__AUDIT_META_JSON__", meta_json)
        .replace("__AUDIT_ITEMS_JSON__", items_json)
        .replace("__UPDATED_AT__", now_str)
    )

    docs_dir = root / "docs"
    docs_dir.mkdir(parents=True, exist_ok=True)
    (docs_dir / ".nojekyll").write_text("", encoding="utf-8")

    targets = [root / "match_report.html", docs_dir / "match-report.html"]
    if set_as_homepage:
        targets.append(docs_dir / "index.html")
    for p in targets:
        p.write_text(html_out, encoding="utf-8")

    matched = sum(1 for x in items if x["status"] == "matched")
    unmatched = len(items) - matched
    # Write clean lightweight databasematchonly.json & unmatchonly.json
    matched_rows = []
    unmatched_rows = []
    m_sl, u_sl = 0, 0
    for it in items:
        best = it.get("best_match") or {}
        score = round(float(best.get("score") or 0.0), 2)
        if it.get("status") == "matched":
            m_sl += 1
            conf = str(it.get("confidence") or "EXACT").lower()
            working_mirrors = [
                {
                    "url": c.get("url") or "",
                    "thumbnail": c.get("thumbnail") or "",
                    "site": c.get("host") or c.get("source_file") or "",
                    "score": round(float(c.get("score") or 0.0), 2),
                }
                for c in (it.get("candidates") or [])
                if c.get("strict_ok") and c.get("url")
            ]
            matched_rows.append({
                "sl_no": m_sl,
                "total_match_score": f"{score:.2f} out of 167.0",
                "status": "exact matched" if conf == "exact" else f"{conf} matched",
                "main_studio_url": it.get("url") or "",
                "upload_date": it.get("date") or "",
                "models_name": it.get("models") or [],
                "main_thumbnail_url": it.get("image") or "",
                "third_party_studio_url": it.get("match_url") or best.get("url") or "",
                "third_party_thumbnail": best.get("thumbnail") or "",
                "third_party_mirrors": working_mirrors,
            })
        else:
            u_sl += 1
            unmatched_rows.append({
                "sl_no": u_sl,
                "total_match_score": f"{score:.2f} out of 167.0",
                "status": "unmatched",
                "main_studio_url": it.get("url") or "",
                "upload_date": it.get("date") or "",
                "models_name": it.get("models") or [],
                "main_thumbnail_url": it.get("image") or "",
                "third_party_studio_url": best.get("url") or "",
                "third_party_thumbnail": best.get("thumbnail") or "",
            })

    def _fmt_flat_rows(rows: list[dict]) -> str:
        j = lambda v: json.dumps(v, ensure_ascii=False)
        blocks = []
        for r in rows:
            blocks.append(
                "{\n"
                f'  "sl_no": {j(r["sl_no"])}, "total_match_score": {j(r["total_match_score"])}, "status": {j(r["status"])},\n'
                f'  "main_studio_url": {j(r["main_studio_url"])},\n'
                f'  "upload_date": {j(r["upload_date"])}, "models_name": {j(r["models_name"])},\n'
                f'  "main_thumbnail_url": {j(r["main_thumbnail_url"])},\n'
                f'  "third_party_studio_url": {j(r["third_party_studio_url"])},\n'
                f'  "third_party_thumbnail": {j(r["third_party_thumbnail"])}'
                + (f',\n  "third_party_mirrors": {j(r["third_party_mirrors"])}' if r.get("third_party_mirrors") else '')
                + '\n}'
                ""
            )
        return "[\n" + ",\n".join(blocks) + "\n]\n" if blocks else "[]\n"

    (root / "databasematchonly.json").write_text(_fmt_flat_rows(matched_rows), encoding="utf-8")
    (root / "unmatchonly.json").write_text(_fmt_flat_rows(unmatched_rows), encoding="utf-8")

    print(
        f"[match-audit] Generated lightweight report: {len(items)} scene(s) "
        f"(matched={matched}, unmatched={unmatched}) -> docs/match-report.html ({(docs_dir / 'match-report.html').stat().st_size / 1024:.1f} KiB)",
        flush=True,
    )
    print(f"[match-audit] Wrote databasematchonly.json ({len(matched_rows)} rows) & unmatchonly.json ({len(unmatched_rows)} rows)", flush=True)
    return len(items), matched, unmatched



def _push_private_json_file(fname: str, path: Path) -> bool:
    import base64, urllib.request
    tok = (os.getenv("VOE_DB_TOKEN") or "").strip()
    if not tok or not path.is_file():
        return False
    hdrs = {
        "Authorization": f"Bearer {tok}",
        "Accept": "application/vnd.github+json",
        "User-Agent": "githubautoadult",
        "Content-Type": "application/json",
    }
    api_url = f"https://api.github.com/repos/dokkarrr/voedatabase-private/contents/{fname}"
    sha = None
    try:
        cur = json.loads(urllib.request.urlopen(urllib.request.Request(api_url + "?ref=main", headers=hdrs), timeout=20).read().decode("utf-8"))
        sha = cur.get("sha")
    except Exception:
        pass
    payload = {
        "message": f"Incremental update {fname} from match-only-report.yml",
        "branch": "main",
        "content": base64.b64encode(path.read_bytes()).decode("ascii"),
    }
    if sha:
        payload["sha"] = sha
    try:
        req = urllib.request.Request(api_url, data=json.dumps(payload).encode("utf-8"), headers=hdrs, method="PUT")
        urllib.request.urlopen(req, timeout=30)
        print(f"[private-db] Synced {fname} -> dokkarrr/voedatabase-private/{fname}", flush=True)
        return True
    except Exception as exc:
        print(f"[warn] Private sync failed for {fname}: {exc}", flush=True)
        return False


def _fmt_flat_rows(rows: list[dict]) -> str:
    j = lambda v: json.dumps(v, ensure_ascii=False)
    blocks = []
    for r in rows:
        block = (
            "{\n"
            f'  "sl_no": {j(r["sl_no"])}, "total_match_score": {j(r["total_match_score"])}, "status": {j(r["status"])},\n'
            f'  "main_studio_url": {j(r["main_studio_url"])},\n'
            f'  "upload_date": {j(r["upload_date"])}, "models_name": {j(r["models_name"])},\n'
            f'  "main_thumbnail_url": {j(r["main_thumbnail_url"])},\n'
            f'  "third_party_studio_url": {j(r["third_party_studio_url"])},\n'
            f'  "third_party_thumbnail": {j(r["third_party_thumbnail"])}'
            + (f',\n  "third_party_mirrors": {j(r["third_party_mirrors"])}' if r.get("third_party_mirrors") else "")
            + "\n}"
        )
        blocks.append(block)
    return "[\n" + ",\n".join(blocks) + "\n]\n" if blocks else "[]\n"


def write_match_json_only(items: list[dict], root: Path = ROOT) -> tuple[int, int, int]:
    """Write ONLY databasematchonly.json & unmatchonly.json (no HTML website)."""
    matched_rows = []
    unmatched_rows = []
    m_sl, u_sl = 0, 0
    for it in items:
        best = it.get("best_match") or {}
        score = round(float(best.get("score") or 0.0), 2)
        if it.get("status") == "matched":
            m_sl += 1
            conf = str(it.get("confidence") or "EXACT").lower()
            working_mirrors = [
                {
                    "url": c.get("url") or "",
                    "thumbnail": c.get("thumbnail") or "",
                    "site": c.get("host") or c.get("source_file") or "",
                    "score": round(float(c.get("score") or 0.0), 2),
                }
                for c in (it.get("candidates") or [])
                if c.get("strict_ok") and c.get("url")
            ]
            matched_rows.append({
                "sl_no": m_sl,
                "total_match_score": f"{score:.2f} out of 167.0",
                "status": "exact matched" if conf == "exact" else f"{conf} matched",
                "main_studio_url": it.get("url") or "",
                "upload_date": it.get("date") or "",
                "models_name": it.get("models") or [],
                "main_thumbnail_url": it.get("image") or "",
                "third_party_studio_url": it.get("match_url") or best.get("url") or "",
                "third_party_thumbnail": best.get("thumbnail") or "",
                "third_party_mirrors": working_mirrors,
            })
        else:
            u_sl += 1
            unmatched_rows.append({
                "sl_no": u_sl,
                "total_match_score": f"{score:.2f} out of 167.0",
                "status": "unmatched",
                "main_studio_url": it.get("url") or "",
                "upload_date": it.get("date") or "",
                "models_name": it.get("models") or [],
                "main_thumbnail_url": it.get("image") or "",
                "third_party_studio_url": best.get("url") or "",
                "third_party_thumbnail": best.get("thumbnail") or "",
            })

    m_path = root / "databasematchonly.json"
    unmatched_urls = list(dict.fromkeys(r["main_studio_url"] for r in unmatched_rows if r.get("main_studio_url")))
    u_path = root / "unmatchonly.json"
    m_path.write_text(_fmt_flat_rows(matched_rows), encoding="utf-8")
    u_path.write_text(json.dumps(unmatched_urls, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"[match-audit] Saved databasematchonly.json ({len(matched_rows)} rows) & unmatchonly.json ({len(unmatched_urls)} URLs)", flush=True)
    return len(items), len(matched_rows), len(unmatched_rows)


def main() -> int:
    ap = argparse.ArgumentParser(description="Match-Only Batch Audit (JSON databases only, no HTML/download/upload)")
    ap.add_argument("--studio", default="queue", help="Input source: 'queue' (input_studio_urls_queue.txt, default), single studio, or 'all'")
    ap.add_argument("--studios", default="", help="Optional comma-separated multiple studios (overrides --studio)")
    ap.add_argument("--urls", default="", help="Optional selected studio URLs (comma/space separated)")
    ap.add_argument("--models", default="", help="Optional comma-separated model filter")
    ap.add_argument("--match-site", default="all", help="Single target site .json database (or 'all')")
    ap.add_argument("--match-sites", default="", help="Optional comma-separated multiple .json databases (overrides --match-site)")
    ap.add_argument("--max-urls", type=int, default=30, help="Max studio scenes to audit (0 = up to 5000)")
    ap.add_argument("--batch-size", type=int, default=50, help="Scenes per batch with incremental private repo save (default: 50)")
    ap.add_argument("--min-score", type=float, default=85.0, help="Strict minimum match score (default: 85.0)")
    ap.add_argument("--top", type=int, default=15, help="Top candidate matches to check per scene")
    ap.add_argument("--skip-uploaded", action="store_true", help="Skip URLs already in completed_voe_uploaded_urls.txt")
    ap.add_argument("--no-thumbs", action="store_true", help="Skip live thumbnail comparison (faster)")
    ap.add_argument("--no-stream-check", action="store_true", help="Skip live 3rd-party media stream existence check")
    ap.add_argument("--record-unmatched", action="store_true", help="Optionally append unmatched URLs to unmatched_and_low_score_urls.txt")
    ap.add_argument("--dir", type=Path, default=ROOT, help="Repository root directory")
    args = ap.parse_args()

    raw_sites = args.match_sites.strip() or args.match_site.strip() or "all"
    match_sites = [s.strip() for s in raw_sites.split(",") if s.strip()]
    db_scope_label = "All .json Databases" if (not match_sites or "all" in [s.lower() for s in match_sites]) else ", ".join(match_sites)

    queries, scope_label = collect_audit_queries(
        studio_single=args.studio,
        studios_multi=args.studios,
        custom_urls=args.urls,
        filter_models=args.models,
        max_urls=args.max_urls if args.max_urls > 0 else 5000,
        skip_uploaded=args.skip_uploaded,
        root=args.dir,
    )
    total_q = len(queries)
    bsz = max(10, min(100, int(args.batch_size or 50)))
    print(f"[match-audit] Collected {total_q} scene(s) | Scope: {scope_label} | DBs: {db_scope_label} | batch_size={bsz}", flush=True)

    all_items: list[dict] = []
    t_all = time.perf_counter()
    for start in range(0, total_q, bsz):
        batch = queries[start : start + bsz]
        b_no = (start // bsz) + 1
        b_tot = (total_q + bsz - 1) // bsz
        print(f"\n========== BATCH {b_no}/{b_tot} ({start + 1}-{start + len(batch)} of {total_q}) ==========", flush=True)
        b_items, b_sum = run_batch_match_audit(
            queries=batch,
            json_dir=args.dir,
            match_sites=match_sites,
            strict_min_score=args.min_score,
            top_k=args.top,
            fetch_thumbs=not args.no_thumbs,
            check_streams=not args.no_stream_check,
        )
        all_items.extend(b_items)
        t_cnt, m_cnt, u_cnt = write_match_json_only(all_items, root=args.dir)
        rate = (m_cnt / t_cnt * 100.0) if t_cnt else 0.0
        print(
            f"[batch {b_no}/{b_tot}] done in {b_sum['elapsed_sec']}s | running total: "
            f"{t_cnt}/{total_q} -> {m_cnt} MATCHED ({rate:.1f}%), {u_cnt} UNMATCHED",
            flush=True,
        )
        _push_private_json_file("databasematchonly.json", args.dir / "databasematchonly.json")
        _push_private_json_file("unmatchonly.json", args.dir / "unmatchonly.json")

    if args.record_unmatched:
        low_file = args.dir / sc.UNMATCHED_LOW_SCORE_FILE
        for it in all_items:
            if it["status"] == "unmatched" and it.get("url"):
                best = it.get("best_match") or {}
                vf.append_low_match_url(
                    low_file,
                    it["url"],
                    float(best.get("score") or 0.0),
                    str(best.get("confidence") or "NO_MATCH"),
                    it.get("reason") or "Match-only audit unmatched",
                )

    total_elapsed = round(time.perf_counter() - t_all, 2)
    total, matched, unmatched = write_match_json_only(all_items, root=args.dir)
    rate = (matched / total * 100.0) if total else 0.0
    print(
        f"\n[match-audit] FINAL SUMMARY: {total} scene(s) audited in {total_elapsed}s -> "
        f"{matched} MATCHED ({rate:.1f}%), {unmatched} UNMATCHED",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
