"""
pornstar_db.py — Performer Database Loader & 512-d ArcFace Image/Video Matcher

Loads `pornstars_db.json` and `pornstars_db_embeddings.npz` and identifies
performers from images, local videos, direct MP4 URLs, and HLS (.m3u8) streams
using YuNet 5-point landmark alignment + 512-d ArcFace ResNet-50 embeddings.
"""

from __future__ import annotations

import concurrent.futures
import io
import json
import os
import re
import sys
import tempfile
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image

try:
    from curl_cffi import requests as cffi_requests
except ImportError:
    cffi_requests = None

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from face_engine import EMBEDDING_DIM, get_face_engine

DEFAULT_DB_PATH = HERE / "pornstars_db.json"
MIN_ACCURACY_BENCHMARK = 0.40  # Default 512-d ArcFace cosine similarity benchmark (55k gallery)
HARD_MIN_SIM = 0.34            # Hard minimum floor to suppress 1:55k false positives
STRONG_MARGIN = 0.045          # Top-1 vs top-2 margin that confirms a distinct match near threshold
MIN_DISTINCT_MARGIN = 0.025    # Min margin over nearest distinct person (eliminates ambiguous false positives)
MAX_HUBNESS_BG10 = 0.48        # Reject non-face/garbage embeddings whose top-10 cohort mean >= 0.48
MIN_COHORT_LIFT = 0.08         # Image matching: require top-1 to stand out above top-10 background cohort
VIDEO_MIN_COHORT_LIFT = 0.14   # Video matching: stricter lift to reject motion-blurred splinter clusters
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

_TOKEN_RE = re.compile(r"[a-z0-9]+")


def _norm_name(s: str) -> str:
    return " ".join(_TOKEN_RE.findall((s or "").lower()))


def _is_same_person_name(n1: str, n2: str) -> bool:
    """Detect duplicate DB entries like 'Rocco Siffredi' vs 'Rocco Siffredi Official'."""
    t1 = _norm_name(n1).split()
    t2 = _norm_name(n2).split()
    if not t1 or not t2:
        return False
    if t1 == t2:
        return True
    short, long = (t1, t2) if len(t1) <= len(t2) else (t2, t1)
    return len(short) >= 2 and long[: len(short)] == short


def _download_bytes(url: str, timeout: int = 15) -> bytes:
    if cffi_requests is not None:
        r = cffi_requests.get(url, timeout=timeout, impersonate="chrome")
        r.raise_for_status()
        return r.content
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def load_db(db_path: Path = DEFAULT_DB_PATH) -> dict[str, Any]:
    if not db_path.exists():
        return {"updated_at": "", "count": 0, "performers": []}
    try:
        data = json.loads(db_path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("performers"), list):
            return data
        if isinstance(data, list):
            return {"updated_at": "", "count": len(data), "performers": data}
    except Exception as exc:
        print(f"[warn] Could not read {db_path}: {exc}", flush=True)
    return {"updated_at": "", "count": 0, "performers": []}


def load_embeddings(db_path: Path = DEFAULT_DB_PATH) -> tuple[list[str], np.ndarray]:
    """Load (names, float32_matrix[N, D]) from the companion .npz file."""
    emb_path = db_path.with_name(db_path.stem + "_embeddings.npz")
    if not emb_path.exists():
        return [], np.zeros((0, EMBEDDING_DIM), dtype=np.float32)
    try:
        data = np.load(emb_path, allow_pickle=False)
        names = [str(x) for x in data["names"].tolist()]
        mat = np.asarray(data["embeddings"], dtype=np.float32)
        if mat.ndim == 1 and len(names) == 1:
            mat = mat.reshape(1, -1)
        return names, mat
    except Exception as exc:
        print(f"[warn] Could not read {emb_path}: {exc}", flush=True)
        return [], np.zeros((0, EMBEDDING_DIM), dtype=np.float32)


class PornstarMatcher:
    """512-d ArcFace neural face matcher for images, videos, and HLS streams."""

    def __init__(self, db_path: Path = DEFAULT_DB_PATH):
        self.db_path = db_path
        self.db = load_db(db_path)
        self.performers: list[dict[str, Any]] = self.db.get("performers") or []
        self._by_norm: dict[str, dict[str, Any]] = {}
        self._emb_names: list[str] = []
        self._emb_matrix: np.ndarray = np.zeros((0, EMBEDDING_DIM), dtype=np.float32)
        self._build_index()

    def _build_index(self) -> None:
        self._by_norm.clear()
        for p in self.performers:
            name = re.sub(r"\s+", " ", str(p.get("name") or "").strip())
            if name:
                self._by_norm[_norm_name(name)] = p
        self._emb_names, self._emb_matrix = load_embeddings(self.db_path)

    def get_info(self, name: str) -> dict[str, Any]:
        return self._by_norm.get(_norm_name(name), {"name": name, "image": "", "face": ""})

    def _analyze_embedding(
        self,
        query_emb: np.ndarray,
        min_sim: float = MIN_ACCURACY_BENCHMARK,
        top_k: int = 3,
        allow_margin_rescue: bool = True,
    ) -> dict[str, Any]:
        """
        Vectorized cosine similarity + cohort hubness check against all stored embeddings.
        Rejects garbage/non-face embeddings where the top-10 background cohort collapses high.
        """
        empty = {"hits": [], "is_garbage": False, "bg10": 0.0, "top1_name": "", "top1_sim": 0.0, "margin": 0.0, "lift": 0.0}
        if len(self._emb_names) == 0:
            return empty
        if self._emb_matrix.shape[1] != query_emb.shape[0]:
            print(
                f"[warn] Embedding dimension mismatch: DB has {self._emb_matrix.shape[1]}-d "
                f"but face_engine produces {query_emb.shape[0]}-d.",
                file=sys.stderr,
                flush=True,
            )
            return empty

        sims = self._emb_matrix @ query_emb
        k_probe = min(len(sims), max(30, top_k * 4))
        if k_probe < len(sims):
            part_idx = np.argpartition(sims, -k_probe)[-k_probe:]
        else:
            part_idx = np.arange(len(sims))
        sorted_idx = part_idx[np.argsort(sims[part_idx])[::-1]]

        # Deduplicate by performer name preserving highest similarity per performer
        ranked: list[tuple[str, float]] = []
        seen: set[str] = set()
        for idx in sorted_idx:
            nm = self._emb_names[int(idx)]
            if nm in seen:
                continue
            seen.add(nm)
            ranked.append((nm, float(sims[int(idx)])))
            if len(ranked) >= max(12, top_k):
                break

        if not ranked:
            return empty

        top1_nm, top1_s = ranked[0]
        # Find nearest DISTINCT performer (skipping duplicate entries like "Name Official")
        distinct_others = [(nm, s) for nm, s in ranked[1:] if not _is_same_person_name(top1_nm, nm)]
        top2_s = distinct_others[0][1] if distinct_others else 0.0
        bg_slice = [s for _, s in distinct_others[:10]]
        bg10 = float(np.mean(bg_slice)) if bg_slice else 0.0
        margin = top1_s - top2_s
        lift = top1_s - bg10

        # Hubness / garbage-face collapse detection:
        # Non-faces / severely misaligned crops map into a dense hub where many unrelated
        # DB entries all score high simultaneously. Reject them completely.
        is_garbage = bg10 >= MAX_HUBNESS_BG10
        if is_garbage:
            return {
                "hits": [],
                "is_garbage": True,
                "bg10": bg10,
                "top1_name": top1_nm,
                "top1_sim": top1_s,
                "margin": margin,
                "lift": lift,
            }

        threshold = max(HARD_MIN_SIM, float(min_sim))
        rescue_floor = max(HARD_MIN_SIM, threshold - 0.04) if allow_margin_rescue else threshold

        hits: list[tuple[str, float, float]] = []
        for idx_r, (nm, s) in enumerate(ranked):
            cand_lift = s - bg10
            # For #1 candidate, enforce distinct-person margin unless similarity & lift are overwhelming
            if idx_r == 0 and margin < MIN_DISTINCT_MARGIN and not (s >= 0.62 and cand_lift >= 0.15):
                continue
            if s >= threshold and cand_lift >= MIN_COHORT_LIFT:
                hits.append((nm, s, cand_lift))
                if len(hits) >= top_k:
                    break

        if not hits and allow_margin_rescue:
            if top1_s >= rescue_floor and margin >= STRONG_MARGIN and lift >= MIN_COHORT_LIFT:
                hits.append((top1_nm, top1_s, lift))

        return {
            "hits": hits,
            "is_garbage": False,
            "bg10": bg10,
            "top1_name": top1_nm,
            "top1_sim": top1_s,
            "margin": margin,
            "lift": lift,
        }

    def _match_embedding(
        self,
        query_emb: np.ndarray,
        min_sim: float = MIN_ACCURACY_BENCHMARK,
        top_k: int = 3,
        allow_margin_rescue: bool = True,
    ) -> list[tuple[str, float]]:
        info = self._analyze_embedding(query_emb, min_sim=min_sim, top_k=top_k, allow_margin_rescue=allow_margin_rescue)
        return [(nm, s) for nm, s, _ in info["hits"]]

    @staticmethod
    def _calibrated_confidence(sim: float, lift: float) -> float:
        sim_part = min(1.0, max(0.0, (sim - 0.30) / 0.40))
        lift_part = min(1.0, max(0.0, lift / 0.22))
        return round(min(1.0, max(0.0, 0.55 * sim_part + 0.45 * lift_part)), 3)

    def match_pil_image(
        self,
        pil_img: Image.Image,
        min_sim: float = MIN_ACCURACY_BENCHMARK,
        top_k: int = 10,
        include_unknown: bool = False,
    ) -> list[dict[str, Any]]:
        """
        Identify all distinct performers in a PIL image using YuNet + 512-d ArcFace.
        Clusters repeated faces of the same person within the image, rejects hubness/non-face
        false positives, and optionally reports real faces that are not in the database.
        """
        if not self._emb_names:
            return []
        threshold = max(HARD_MIN_SIM, float(min_sim))
        engine = get_face_engine()
        faces = engine.detect_and_embed_pil(pil_img, max_faces=max(12, top_k * 2))
        if not faces:
            return []

        # 1. Cluster faces of the same person inside the image (cosine >= 0.42)
        clusters: list[dict[str, Any]] = []
        for f in faces:
            emb = f["embedding"]
            qual = float(f["quality"])
            best_c = None
            best_csim = 0.42
            for cl in clusters:
                csim = float(np.dot(cl["centroid"], emb))
                if csim >= best_csim:
                    best_csim = csim
                    best_c = cl
            if best_c is not None:
                best_c["faces"].append(f)
                best_c["embs"].append(emb)
                best_c["weights"].append(qual)
                w_sum = np.sum(
                    [e * w for e, w in zip(best_c["embs"], best_c["weights"])],
                    axis=0,
                ).astype(np.float32)
                nrm = float(np.linalg.norm(w_sum))
                if nrm > 1e-12:
                    best_c["centroid"] = w_sum / nrm
            else:
                clusters.append({
                    "centroid": emb.copy(),
                    "faces": [f],
                    "embs": [emb],
                    "weights": [qual],
                })

        # 2. Analyze each distinct person cluster (rejecting hubness garbage detections)
        valid_clusters: list[tuple[int, dict[str, Any], dict[str, Any]]] = []
        candidates: list[tuple[float, float, int, str, dict[str, Any]]] = []

        for c_idx, cl in enumerate(clusters):
            c_info = self._analyze_embedding(cl["centroid"], min_sim=threshold, top_k=5)
            if c_info["is_garbage"]:
                continue
            valid_clusters.append((c_idx, cl, c_info))

            per_name: dict[str, tuple[float, float]] = {}
            for nm, sim, lift in c_info["hits"]:
                prev = per_name.get(nm)
                if prev is None or sim > prev[0]:
                    per_name[nm] = (sim, lift)
            for f in cl["faces"]:
                f_info = self._analyze_embedding(f["embedding"], min_sim=threshold, top_k=3)
                if f_info["is_garbage"]:
                    continue
                for nm, sim, lift in f_info["hits"]:
                    prev = per_name.get(nm)
                    if prev is None or sim > prev[0]:
                        per_name[nm] = (sim, lift)
            for nm, (sim, lift) in per_name.items():
                candidates.append((sim, lift, c_idx, nm, cl))

        valid_face_count = sum(len(cl["faces"]) for _, cl, _ in valid_clusters)
        valid_people_count = len(valid_clusters)

        # 3. Greedy 1-to-1 assignment so each distinct person cluster gets its best unique identity
        candidates.sort(key=lambda x: x[0], reverse=True)
        used_clusters: set[int] = set()
        used_names: set[str] = set()
        matched: list[dict[str, Any]] = []

        for sim, lift, c_idx, nm, cl in candidates:
            if c_idx in used_clusters or nm in used_names:
                continue
            used_clusters.add(c_idx)
            used_names.add(nm)
            best_f = max(cl["faces"], key=lambda x: x["quality"])
            matched.append({
                "name": nm,
                "matched": True,
                "similarity": round(sim, 4),
                "confidence": self._calibrated_confidence(sim, lift),
                "cohort_lift": round(lift, 4),
                "face_quality": round(float(best_f["quality"]), 3),
                "face_count": len(cl["faces"]),
                "box": list(best_f["box"]),
                "boxes": [list(x["box"]) for x in cl["faces"]],
                "faces_detected": valid_face_count,
                "people_detected": valid_people_count,
                "method": "face_embedding",
                "image": self.get_info(nm).get("image") or "",
                "face": self.get_info(nm).get("face") or "",
            })
            if len(matched) >= top_k:
                break

        # 4. Optionally report detected real faces that did not match anyone in the database
        if include_unknown:
            unk_idx = 0
            for c_idx, cl, c_info in sorted(
                valid_clusters,
                key=lambda item: max(f["quality"] for f in item[1]["faces"]),
                reverse=True,
            ):
                if c_idx in used_clusters:
                    continue
                best_f = max(cl["faces"], key=lambda x: x["quality"])
                # Only report clear, high-confidence real faces as Unknown Person
                if float(best_f["det_score"]) < 0.78:
                    continue
                unk_idx += 1
                matched.append({
                    "name": f"Unknown Person #{unk_idx} (Not in DB)",
                    "matched": False,
                    "similarity": round(float(c_info["top1_sim"]), 4),
                    "confidence": 0.0,
                    "cohort_lift": round(float(c_info["lift"]), 4),
                    "face_quality": round(float(best_f["quality"]), 3),
                    "face_count": len(cl["faces"]),
                    "box": list(best_f["box"]),
                    "boxes": [list(x["box"]) for x in cl["faces"]],
                    "faces_detected": valid_face_count,
                    "people_detected": valid_people_count,
                    "method": "unmatched_face",
                    "image": "",
                    "face": "",
                })

        return matched

    def match_image(
        self,
        image_url_or_path: str,
        min_sim: float = MIN_ACCURACY_BENCHMARK,
        top_k: int = 10,
        include_unknown: bool = False,
    ) -> list[dict[str, Any]]:
        if not image_url_or_path or not self._emb_names:
            return []
        try:
            if image_url_or_path.startswith(("http://", "https://")):
                raw = _download_bytes(image_url_or_path, timeout=15)
                pil_img = Image.open(io.BytesIO(raw))
            else:
                pil_img = Image.open(image_url_or_path)
            return self.match_pil_image(
                pil_img,
                min_sim=min_sim,
                top_k=top_k,
                include_unknown=include_unknown,
            )
        except Exception:
            return []

    def _sample_hls_frames(self, m3u8_url: str, num_frames: int = 10) -> list[np.ndarray]:
        """Download evenly spaced HLS (.m3u8) segments (both .ts and fMP4 .m4s with EXT-X-MAP) and extract BGR frames."""
        try:
            text = _download_bytes(m3u8_url, timeout=15).decode("utf-8", errors="replace")
        except Exception:
            return []

        if "#EXT-X-STREAM-INF" in text:
            variants: list[tuple[int, str]] = []
            lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
            for i, ln in enumerate(lines):
                if ln.startswith("#EXT-X-STREAM-INF") and i + 1 < len(lines) and not lines[i + 1].startswith("#"):
                    res_m = re.search(r"RESOLUTION=\d+x(\d+)", ln)
                    bw_m = re.search(r"BANDWIDTH=(\d+)", ln)
                    height = int(res_m.group(1)) if res_m else 0
                    bw = int(bw_m.group(1)) if bw_m else 0
                    score = height if height else bw
                    variants.append((score, urllib.parse.urljoin(m3u8_url, lines[i + 1])))
            if not variants:
                return []
            preferred = [v for v in variants if 480 <= v[0] <= 720]
            chosen_url = max(preferred, key=lambda x: x[0])[1] if preferred else max(variants, key=lambda x: x[0])[1]
            try:
                text = _download_bytes(chosen_url, timeout=15).decode("utf-8", errors="replace")
                m3u8_url = chosen_url
            except Exception:
                return []

        # Support fMP4 / AV1 / H.264 HLS streams that require an initialization segment (#EXT-X-MAP)
        init_bytes = b""
        is_fmp4 = False
        map_m = re.search(r'#EXT-X-MAP:[^\n]*URI="([^"]+)"', text)
        if map_m:
            is_fmp4 = True
            init_url = urllib.parse.urljoin(m3u8_url, map_m.group(1))
            try:
                init_bytes = _download_bytes(init_url, timeout=15)
            except Exception:
                init_bytes = b""

        seg_urls = [
            urllib.parse.urljoin(m3u8_url, ln.strip())
            for ln in text.splitlines()
            if ln.strip() and not ln.strip().startswith("#")
        ]
        if not seg_urls:
            return []

        n = len(seg_urls)
        start_i = int(n * 0.05)
        end_i = max(start_i + 1, int(n * 0.95))
        step = max(1, (end_i - start_i) // (num_frames + 1))
        chosen_segs = [seg_urls[min(n - 1, start_i + step * (i + 1))] for i in range(min(num_frames, n))]

        seg_ext = ".mp4" if is_fmp4 else ".ts"

        def _fetch_seg(args: tuple[int, str]) -> tuple[int, bytes]:
            idx, seg_u = args
            try:
                return idx, _download_bytes(seg_u, timeout=15)
            except Exception:
                return idx, b""

        seg_data: list[tuple[int, bytes]] = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            for idx, raw in pool.map(_fetch_seg, enumerate(chosen_segs)):
                if raw:
                    seg_data.append((idx, raw))

        frames: list[np.ndarray] = []
        with tempfile.TemporaryDirectory() as tmpdir:
            for idx, raw in seg_data:
                try:
                    seg_path = os.path.join(tmpdir, f"seg_{idx}{seg_ext}")
                    with open(seg_path, "wb") as f:
                        if init_bytes:
                            f.write(init_bytes)
                        f.write(raw)
                    cap = cv2.VideoCapture(seg_path)
                    if cap.isOpened():
                        # Always read frame 0 first (guaranteed keyframe on fMP4/AV1 segments;
                        # CAP_PROP_POS_FRAMES seeking fails on single-keyframe .m4s segments).
                        ok, fr0 = cap.read()
                        if ok and fr0 is not None:
                            frames.append(fr0)
                            # Grab a second frame ~40 frames later if segment is long enough
                            grabbed = 0
                            for _ in range(40):
                                if not cap.grab():
                                    break
                                grabbed += 1
                            if grabbed >= 25:
                                ok2, fr2 = cap.retrieve()
                                if ok2 and fr2 is not None:
                                    frames.append(fr2)
                        cap.release()
                except Exception:
                    continue
        return frames

    def match_video_frames(
        self,
        video_url_or_path: str,
        num_frames: int = 10,
        min_sim: float = MIN_ACCURACY_BENCHMARK,
        top_k: int = 10,
    ) -> list[dict[str, Any]]:
        """
        Sample evenly spaced video frames (skipping intro/outro 5%), cluster faces
        into distinct characters across frames, and identify each character using
        quality-weighted 512-d ArcFace centroids.
        Supports local video files, direct MP4 URLs, and HLS (.m3u8) streams.
        """
        if not video_url_or_path or not self._emb_names:
            return []

        sampled_frames: list[np.ndarray] = []
        if video_url_or_path.startswith(("http://", "https://")) and ".m3u8" in video_url_or_path.lower():
            sampled_frames = self._sample_hls_frames(video_url_or_path, num_frames=num_frames)
        else:
            cap = cv2.VideoCapture(video_url_or_path)
            if not cap.isOpened():
                return []
            try:
                total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
                if total <= 0:
                    positions = list(range(num_frames))
                else:
                    start_f = int(total * 0.05)
                    end_f = max(start_f + 1, int(total * 0.95))
                    step = max(1, (end_f - start_f) // (num_frames + 1))
                    positions = [start_f + step * (i + 1) for i in range(num_frames)]
                for pos in positions:
                    if total > 0:
                        cap.set(cv2.CAP_PROP_POS_FRAMES, pos)
                    ok, frame = cap.read()
                    if ok and frame is not None:
                        sampled_frames.append(frame)
            finally:
                cap.release()

        if not sampled_frames:
            return []

        engine = get_face_engine()
        clusters: list[dict[str, Any]] = []

        # 1. Detect all faces in each sampled frame and cluster into distinct characters
        for frame_idx, frame in enumerate(sampled_frames):
            faces = engine.detect_and_embed_bgr(frame, max_faces=8)
            for f in faces:
                emb = f["embedding"]
                qual = float(f["quality"])

                best_c = None
                best_csim = 0.42
                for cl in clusters:
                    # Avoid merging two different faces that appear in the exact same frame
                    if frame_idx in cl["frames"]:
                        continue
                    csim = float(np.dot(cl["centroid"], emb))
                    if csim >= best_csim:
                        best_csim = csim
                        best_c = cl
                if best_c is not None:
                    best_c["embs"].append(emb)
                    best_c["weights"].append(qual)
                    best_c["frames"].add(frame_idx)
                    w_sum = np.sum(
                        [e * w for e, w in zip(best_c["embs"], best_c["weights"])],
                        axis=0,
                    ).astype(np.float32)
                    nrm = float(np.linalg.norm(w_sum))
                    if nrm > 1e-12:
                        best_c["centroid"] = w_sum / nrm
                else:
                    clusters.append({
                        "centroid": emb.copy(),
                        "embs": [emb],
                        "weights": [qual],
                        "frames": {frame_idx},
                    })

        if not clusters:
            return []

        # 2. Match each distinct character cluster (rejecting hubness garbage clusters)
        threshold = max(HARD_MIN_SIM, float(min_sim))
        merged_by_name: dict[str, dict[str, Any]] = {}
        valid_clusters = 0

        for cl in sorted(clusters, key=lambda c: len(c["frames"]), reverse=True)[: max(12, top_k * 2)]:
            cl_frames = cl["frames"]
            cl_count = len(cl_frames)
            eff_min = max(HARD_MIN_SIM, threshold - 0.03) if cl_count >= 3 else threshold
            req_lift = VIDEO_MIN_COHORT_LIFT if cl_count >= 2 else max(0.18, VIDEO_MIN_COHORT_LIFT + 0.04)
            req_sim = eff_min if cl_count >= 2 else max(eff_min, 0.50)

            c_info = self._analyze_embedding(cl["centroid"], min_sim=req_sim, top_k=1)
            if c_info["is_garbage"]:
                continue
            valid_clusters += 1

            if c_info["hits"] and c_info["hits"][0][2] >= req_lift:
                nm, w_s, lift = c_info["hits"][0]
            else:
                # Single-frame fallback must meet strict single-frame verification bar
                single_req_lift = max(0.18, VIDEO_MIN_COHORT_LIFT + 0.04)
                single_req_sim = max(eff_min, 0.52)
                best_single: tuple[str, float, float] | None = None
                for emb in cl["embs"]:
                    f_info = self._analyze_embedding(emb, min_sim=single_req_sim, top_k=1)
                    if not f_info["is_garbage"] and f_info["hits"] and f_info["hits"][0][2] >= single_req_lift:
                        if best_single is None or f_info["hits"][0][1] > best_single[1]:
                            best_single = f_info["hits"][0]
                if best_single is None:
                    continue
                nm, w_s, lift = best_single

            max_s = w_s
            for emb in cl["embs"]:
                for cand_nm, cand_sim in self._match_embedding(emb, min_sim=HARD_MIN_SIM, top_k=3):
                    if cand_nm == nm and cand_sim > max_s:
                        max_s = cand_sim

            prev = merged_by_name.get(nm)
            if prev is None:
                merged_by_name[nm] = {
                    "frames": set(cl_frames),
                    "max_s": max_s,
                    "w_s": w_s,
                    "lift": lift,
                }
            else:
                prev["frames"].update(cl_frames)
                prev["max_s"] = max(prev["max_s"], max_s)
                if w_s > prev["w_s"]:
                    prev["w_s"] = w_s
                    prev["lift"] = lift

        ranked = sorted(
            merged_by_name.items(),
            key=lambda kv: (-(kv[1]["w_s"] * (1.0 + 0.08 * min(len(kv[1]["frames"]), 10))), -len(kv[1]["frames"]), -kv[1]["max_s"]),
        )[:top_k]

        return [
            {
                "name": nm,
                "matched": True,
                "frame_hits": len(info["frames"]),
                "max_similarity": round(info["max_s"], 4),
                "weighted_similarity": round(info["w_s"], 4),
                "confidence": self._calibrated_confidence(info["w_s"], info["lift"]),
                "cohort_lift": round(info["lift"], 4),
                "clusters_detected": valid_clusters,
                "method": "arcface_video_cluster",
                "image": self.get_info(nm).get("image") or "",
                "face": self.get_info(nm).get("face") or "",
            }
            for nm, info in ranked
        ]
