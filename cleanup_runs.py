#!/usr/bin/env python3
"""Clean up completed GitHub Actions runs, logs, artifacts, and caches.

NEVER deletes any active/running/queued workflow run or the current run.
"""
from __future__ import annotations

import argparse
import os
import sys
import requests

ACTIVE_STATUSES = {"in_progress", "queued", "waiting", "requested", "pending"}


def cleanup_github_storage(
    repo: str,
    token: str,
    current_run_id: str | None = None,
    dry_run: bool = False,
) -> dict:
    """Delete completed workflow runs, their logs, artifacts, and caches while preserving running runs."""
    if not repo or "/" not in repo:
        return {"ok": False, "error": f"Invalid repo: {repo!r}"}
    if not token:
        return {"ok": False, "error": "Missing GITHUB_TOKEN / token"}

    cur_id = str(current_run_id or os.getenv("GITHUB_RUN_ID") or "").strip()
    s = requests.Session()
    s.headers.update(
        {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
    )

    stats = {
        "ok": True,
        "repo": repo,
        "active_runs_skipped": 0,
        "artifacts_deleted": 0,
        "logs_deleted": 0,
        "runs_deleted": 0,
        "caches_deleted": 0,
    }

    # 1. Collect all workflow runs across pages
    all_runs: list[dict] = []
    page = 1
    while True:
        r = s.get(
            f"https://api.github.com/repos/{repo}/actions/runs",
            params={"per_page": 100, "page": page},
            timeout=20,
        )
        r.raise_for_status()
        batch = r.json().get("workflow_runs") or []
        if not batch:
            break
        all_runs.extend(batch)
        if len(batch) < 100 or page >= 20:
            break
        page += 1

    active_run_ids: set[int] = set()
    completed_runs: list[dict] = []
    for run in all_runs:
        rid = run.get("id")
        status = (run.get("status") or "").lower()
        if status in ACTIVE_STATUSES or status != "completed" or (cur_id and str(rid) == cur_id):
            if rid is not None:
                active_run_ids.add(int(rid))
            stats["active_runs_skipped"] += 1
        else:
            completed_runs.append(run)

    # 2. Delete all artifacts not tied to an active run
    page = 1
    while True:
        r = s.get(
            f"https://api.github.com/repos/{repo}/actions/artifacts",
            params={"per_page": 100, "page": page},
            timeout=20,
        )
        if r.status_code != 200:
            break
        arts = r.json().get("artifacts") or []
        if not arts:
            break
        for art in arts:
            art_id = art.get("id")
            wf_run = art.get("workflow_run") or {}
            wf_run_id = wf_run.get("id")
            if wf_run_id is not None and int(wf_run_id) in active_run_ids:
                continue
            if dry_run:
                print(f"[dry-run] Would delete artifact #{art_id} ({art.get('name')})")
                stats["artifacts_deleted"] += 1
            else:
                dr = s.delete(f"https://api.github.com/repos/{repo}/actions/artifacts/{art_id}", timeout=20)
                if dr.status_code in (204, 200):
                    stats["artifacts_deleted"] += 1
        if len(arts) < 100 or page >= 20:
            break
        page += 1

    # 3. Delete logs and completed workflow runs (both success and failed/cancelled)
    for run in completed_runs:
        rid = run["id"]
        if dry_run:
            print(f"[dry-run] Would delete logs + run #{rid} ({run.get('name')} / {run.get('conclusion')})")
            stats["logs_deleted"] += 1
            stats["runs_deleted"] += 1
            continue
        # Delete logs first
        lr = s.delete(f"https://api.github.com/repos/{repo}/actions/runs/{rid}/logs", timeout=20)
        if lr.status_code in (204, 200):
            stats["logs_deleted"] += 1
        # Delete run record
        dr = s.delete(f"https://api.github.com/repos/{repo}/actions/runs/{rid}", timeout=20)
        if dr.status_code in (204, 200):
            stats["runs_deleted"] += 1

    # 4. Delete all Actions caches to empty storage completely
    page = 1
    while True:
        r = s.get(
            f"https://api.github.com/repos/{repo}/actions/caches",
            params={"per_page": 100, "page": page},
            timeout=20,
        )
        if r.status_code != 200:
            break
        caches = r.json().get("actions_caches") or []
        if not caches:
            break
        for cache in caches:
            cid = cache.get("id")
            if dry_run:
                print(f"[dry-run] Would delete cache #{cid} ({cache.get('key')})")
                stats["caches_deleted"] += 1
            else:
                dr = s.delete(f"https://api.github.com/repos/{repo}/actions/caches/{cid}", timeout=20)
                if dr.status_code in (204, 200):
                    stats["caches_deleted"] += 1
        if len(caches) < 100 or page >= 20:
            break
        page += 1

    print(
        f"[cleanup] Repo={repo} | Active runs skipped={stats['active_runs_skipped']} | "
        f"Artifacts deleted={stats['artifacts_deleted']} | Logs deleted={stats['logs_deleted']} | "
        f"Completed runs deleted={stats['runs_deleted']} | Caches deleted={stats['caches_deleted']}",
        flush=True,
    )
    return stats


def main() -> int:
    parser = argparse.ArgumentParser(description="Clean up completed GitHub Actions runs, logs, artifacts, and caches.")
    parser.add_argument(
        "--repo",
        default=os.getenv("GITHUB_REPOSITORY", "dokkarrr/githubautoadult"),
        help="GitHub repo in owner/name format",
    )
    parser.add_argument(
        "--token",
        default=os.getenv("GITHUB_TOKEN") or os.getenv("GH_TOKEN") or "",
        help="GitHub token with actions:write permission",
    )
    parser.add_argument("--dry-run", action="store_true", help="Preview what would be deleted without deleting")
    args = parser.parse_args()

    res = cleanup_github_storage(repo=args.repo, token=args.token, dry_run=args.dry_run)
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
