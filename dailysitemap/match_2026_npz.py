#!/usr/bin/env python3
"""Resumable, pipelined Tier-3 .npz thumbnail face matcher for 2026 unmatched records."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import io
import json
from pathlib import Path
from queue import Queue
import sys
import threading
import time
from PIL import Image
import requests

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import fetch_daily_sitemaps as fds
from pornstar_db import MIN_ACCURACY_BENCHMARK, PornstarMatcher

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def _download_pil(url: str, timeout: int = 12) -> Image.Image | None:
    for attempt in range(2):
        try:
            r = requests.get(url, headers={"User-Agent": UA}, timeout=timeout)
            if r.status_code == 200 and r.content:
                return Image.open(io.BytesIO(r.content)).convert("RGB")
        except Exception:
            if attempt == 0:
                time.sleep(0.3)
    return None


def _merge_back(progress_path: Path, nomod_path: Path, matched_out: Path) -> None:
    matched_by_url: dict[str, dict] = {}
    if progress_path.is_file():
        with progress_path.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if "{" not in line:
                    continue
                try:
                    obj = json.loads(line)
                    if obj.get("models"):
                        matched_by_url[obj["url"]] = obj
                except Exception:
                    continue

    if not matched_by_url:
        print("[merge] No newly matched records to merge.", flush=True)
        return

    print(f"[merge] Merging {len(matched_by_url):,} face-matched 2026 records into fullvideosporn*.json ...", flush=True)
    records = fds._load_existing("fullvideosporn.com", "", True)
    applied = 0
    matched_records: list[dict] = []
    for u, info in matched_by_url.items():
        rec = records.get(u)
        if rec is not None and not rec.get("models"):
            rec["models"] = info["models"]
            rec["model_match_source"] = "npz_face"
            if info.get("similarity") is not None:
                rec["model_face_similarity"] = info["similarity"]
            applied += 1
            matched_records.append(rec)

    ordered = sorted(records.values(), key=lambda r: (r.get("lastmod", ""), r.get("url", "")), reverse=True)
    for idx, rec in enumerate(ordered, start=1):
        rec["no"] = idx

    written = fds._write_split_json("fullvideosporn.com", ordered)
    still_missing = [r for r in ordered if not r.get("models")]
    with nomod_path.open("wb") as fh:
        fh.write(b"[\n")
        for idx, r in enumerate(still_missing):
            if idx:
                fh.write(b",\n")
            fh.write(json.dumps(r, ensure_ascii=False).encode("utf-8"))
        fh.write(b"\n]\n")

    with matched_out.open("wb") as fh:
        fh.write(b"[\n")
        for idx, r in enumerate(matched_records):
            if idx:
                fh.write(b",\n")
            fh.write(json.dumps(r, ensure_ascii=False).encode("utf-8"))
        fh.write(b"\n]\n")

    print(
        f"[merge] Done! Applied +{applied:,} face matches -> {[p.name for p in written]}; "
        f"nomodelsfound.json now has {len(still_missing):,} records; "
        f"saved {len(matched_records):,} matches to {matched_out.name}",
        flush=True,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Match 2026 unmatched records via .npz thumbnail face matching")
    parser.add_argument("--year", default="2026", help="Year prefix on lastmod (default: 2026)")
    parser.add_argument("--min-sim", type=float, default=MIN_ACCURACY_BENCHMARK)
    parser.add_argument("--top-k", type=int, default=3)
    parser.add_argument("--dl-workers", type=int, default=8, help="Concurrent thumbnail download threads")
    parser.add_argument("--limit", type=int, default=0, help="Optional max records to process (0 = all)")
    parser.add_argument("--merge-only", action="store_true", help="Only merge existing progress file into JSONs")
    args = parser.parse_args()

    nomod_path = HERE / "nomodelsfound.json"
    progress_path = HERE / f"npz_{args.year}_progress.jsonl"
    matched_out = HERE / f"matched_{args.year}_npz.json"

    if args.merge_only:
        _merge_back(progress_path, nomod_path, matched_out)
        return 0

    done_urls: set[str] = set()
    prev_matched = 0
    if progress_path.is_file():
        with progress_path.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if "{" not in line:
                    continue
                try:
                    obj = json.loads(line)
                    u = obj.get("url")
                    if u:
                        done_urls.add(u)
                        if obj.get("models"):
                            prev_matched += 1
                except Exception:
                    continue

    targets: list[dict] = []
    with nomod_path.open("r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if "{" not in line:
                continue
            r = json.loads(line.strip().rstrip(","))
            if str(r.get("lastmod") or "").startswith(f"{args.year}-") and r.get("thumbnail"):
                if r["url"] not in done_urls:
                    targets.append(r)

    if args.limit > 0:
        targets = targets[: args.limit]

    print(
        f"[npz-{args.year}] Pending={len(targets):,} (already checked={len(done_urls):,}, "
        f"previously matched={prev_matched:,})",
        flush=True,
    )
    if not targets:
        _merge_back(progress_path, nomod_path, matched_out)
        return 0

    npz_path = fds._resolve_npz_path()
    if not npz_path:
        print("[!] Could not find pornstars_db_embeddings.npz", flush=True)
        return 1

    stem = npz_path.stem
    db_path = npz_path.with_name(stem[: -len("_embeddings")] + ".json") if stem.endswith("_embeddings") else npz_path.with_suffix(".json")
    print(f"[npz-{args.year}] Loading PornstarMatcher from {npz_path} ...", flush=True)
    matcher = PornstarMatcher(db_path)

    q: Queue = Queue(maxsize=64)
    SENTINEL = object()

    def _producer() -> None:
        with ThreadPoolExecutor(max_workers=args.dl_workers) as pool:
            def _fetch(rec: dict):
                return rec, _download_pil(rec["thumbnail"])
            for item in pool.map(_fetch, targets):
                q.put(item)
        q.put(SENTINEL)

    prod_t = threading.Thread(target=_producer, daemon=True)
    prod_t.start()

    t0 = time.time()
    checked = 0
    matched_now = 0
    total_targets = len(targets)

    with progress_path.open("a", encoding="utf-8") as log_fh:
        while True:
            item = q.get()
            if item is SENTINEL:
                break
            rec, img = item
            checked += 1
            names: list[str] = []
            best_sim = None
            err = ""
            if img is None:
                err = "download_failed"
            else:
                try:
                    hits = matcher.match_pil_image(img, min_sim=args.min_sim, top_k=args.top_k)
                    seen_low: set[str] = set()
                    for h in hits or []:
                        nm = (h.get("name") or "").strip() if isinstance(h, dict) else ""
                        if nm and nm.lower() not in seen_low:
                            seen_low.add(nm.lower())
                            names.append(nm)
                    if names and hits and isinstance(hits[0], dict):
                        best_sim = hits[0].get("similarity") or hits[0].get("score")
                        matched_now += 1
                except Exception as exc:
                    err = str(exc)

            row = {"url": rec["url"], "models": names}
            if best_sim is not None:
                row["similarity"] = best_sim
            if err:
                row["error"] = err
            log_fh.write(json.dumps(row, ensure_ascii=False) + "\n")

            if checked % 25 == 0:
                log_fh.flush()
            if checked % 50 == 0 or checked == total_targets:
                elapsed = max(0.01, time.time() - t0)
                rate = checked / elapsed
                eta_min = (total_targets - checked) / max(rate, 0.01) / 60.0
                print(
                    f"[npz-{args.year}] {checked:,}/{total_targets:,} ({checked*100/total_targets:.1f}%) | "
                    f"+{matched_now:,} matched ({matched_now*100/checked:.1f}%) | "
                    f"{rate:.2f} img/s | ETA {eta_min:.1f} min",
                    flush=True,
                )

    prod_t.join(timeout=5)
    _merge_back(progress_path, nomod_path, matched_out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
