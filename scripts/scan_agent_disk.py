#!/usr/bin/env python3
"""Read-only disk auditor for local AI Agent runtimes, dev caches, and 90/10 project outputs.

Stdlib-only, fast, mount-safe. Never deletes or modifies files.
"""

from __future__ import annotations

import argparse
import collections
import datetime
import json
import os
import platform
import shutil
import subprocess
import sys
import time
from typing import Any

SKIP_HOME_NAMES = {"Library", "OrbStack", "Google Drive", "OneDrive"}
SKIP_DIR_NAMES = {".git", "node_modules", ".venv", "venv", "__pycache__"}

AGENT_DIR_CANDIDATES = [
    ".codex",
    ".gemini",
    ".claude",
    ".pi",
    ".cursor",
    ".windsurf",
    ".qoder",
    ".qoder-cn",
    ".kimi",
    ".grok",
    ".openclaw",
    ".hapi",
    ".tutti",
]

APP_SUPPORT_KEYWORDS = (
    "claude",
    "codex",
    "cursor",
    "antigravity",
    "windsurf",
    "kimi",
    "qoder",
)

DEV_CACHE_PATHS = [
    ("uv cache", ".cache/uv"),
    ("npm cache", ".npm"),
    ("pnpm store", ".pnpm-store"),
    ("playwright cache (macOS)", "Library/Caches/ms-playwright"),
    ("playwright cache (Linux)", ".cache/ms-playwright"),
    ("huggingface cache", ".cache/huggingface"),
    ("whisper cache", ".cache/whisper-cpp"),
    ("CoreSimulator Devices", "Library/Developer/CoreSimulator/Devices"),
    ("Xcode DerivedData", "Library/Developer/Xcode/DerivedData"),
    ("Trash", ".Trash"),
]

FINAL_EXTS = {".mp4", ".mov", ".mkv", ".dmg", ".exe", ".pptx", ".pdf", ".glb", ".zip"}
FRAME_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tiff"}
INTERMEDIATE_DIR_HINTS = {
    "playwright",
    "qa",
    "raw",
    "rushes",
    "sources",
    "edit",
    "frames",
    "captures",
    "logs",
    ".build",
    "mac-candidate",
    "previous",
    "tmp",
}
PROTECTED_MEMORY_NAMES = {"memory", "MEMORY.md", "CLAUDE.md"}


def gb(num_bytes: int) -> float:
    return round(num_bytes / (1024**3), 2)


def mb(num_bytes: int) -> float:
    return round(num_bytes / (1024**2), 1)


def entry_size_bytes(st: os.stat_result) -> int:
    blocks = getattr(st, "st_blocks", None)
    if blocks is not None and blocks > 0:
        return blocks * 512
    return st.st_size


def dir_stats(
    root: str,
    *,
    same_dev: bool = True,
    cutoff_ts: float | None = None,
    exclude_dir_names: set[str] | None = None,
    exclude_file_names: set[str] | None = None,
) -> dict[str, Any]:
    """Compute disk usage, file count, latest mtime, and optional aged-file bytes."""
    total = 0
    aged = 0
    files = 0
    latest = 0.0
    try:
        root_dev = os.lstat(root).st_dev
    except OSError:
        return {"bytes": 0, "aged_bytes": 0, "files": 0, "latest_mtime": 0.0}

    stack = [root]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for de in it:
                    try:
                        st = de.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if de.is_symlink():
                        continue
                    if de.is_dir(follow_symlinks=False):
                        if same_dev and st.st_dev != root_dev:
                            continue
                        if exclude_dir_names and de.name in exclude_dir_names:
                            continue
                        stack.append(de.path)
                    else:
                        sz = entry_size_bytes(st)
                        total += sz
                        files += 1
                        if st.st_mtime > latest:
                            latest = st.st_mtime
                        if cutoff_ts is not None and st.st_mtime < cutoff_ts:
                            if not (exclude_file_names and de.name in exclude_file_names):
                                aged += sz
        except OSError:
            continue
    return {"bytes": total, "aged_bytes": aged, "files": files, "latest_mtime": latest}


def fmt_date(ts: float) -> str:
    if not ts:
        return "-"
    return datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d")


def get_running_processes() -> list[str]:
    try:
        out = subprocess.check_output(
            ["ps", "-eo", "command"], stderr=subprocess.DEVNULL, timeout=5
        ).decode(errors="replace")
        return out.splitlines()
    except Exception:
        return []


def check_fileprovider_paths(home: str) -> list[str]:
    """Detect macOS iCloud/FileProvider-backed user directories (need /usr/bin/trash)."""
    if platform.system() != "Darwin":
        return []
    found: list[str] = []
    for name in ("Documents", "Desktop"):
        p = os.path.join(home, name)
        if not os.path.isdir(p):
            continue
        try:
            out = subprocess.check_output(
                ["xattr", "-p", "com.apple.file-provider-domain-id", p],
                stderr=subprocess.DEVNULL,
                timeout=3,
            ).decode(errors="replace").strip()
            if out:
                found.append(p)
        except Exception:
            continue
    return found


TEMP_SYSTEM_PREFIXES = (
    "com.apple.",
    "com.openai.",
    "playwright_chromiumdev_profile-",
)


def git_dirty_count(repo_dir: str) -> int | None:
    if not os.path.exists(os.path.join(repo_dir, ".git")):
        return None
    try:
        out = subprocess.check_output(
            ["git", "-C", repo_dir, "status", "--porcelain"],
            stderr=subprocess.DEVNULL,
            timeout=10,
        ).decode(errors="replace")
        return len([ln for ln in out.splitlines() if ln.strip()])
    except Exception:
        return None


def inspect_worktrees_dir(wt_root: str, proc_blob: str) -> list[dict[str, Any]]:
    """Split a worktrees/ container into active (RED), dirty (YELLOW), and clean (GREEN)."""
    active_bytes, active_names = 0, []
    dirty_bytes, dirty_names = 0, []
    clean_bytes, clean_names = 0, []
    for entry in sorted(os.listdir(wt_root)):
        wp = os.path.join(wt_root, entry)
        if not os.path.isdir(wp) or os.path.islink(wp):
            continue
        sz = dir_stats(wp)["bytes"]
        if wp.lower() in proc_blob or f"worktrees/{entry.lower()}" in proc_blob:
            active_bytes += sz
            active_names.append(entry)
            continue
        # Check inner git worktree (either wp itself or direct child dir)
        dirty: int | None = git_dirty_count(wp)
        if dirty is None:
            try:
                for sub in os.listdir(wp):
                    sp = os.path.join(wp, sub)
                    if os.path.isdir(sp) and os.path.exists(os.path.join(sp, ".git")):
                        dirty = git_dirty_count(sp)
                        break
            except OSError:
                pass
        if dirty == 0:
            clean_bytes += sz
            clean_names.append(entry)
        else:
            dirty_bytes += sz
            dirty_names.append(entry)

    out: list[dict[str, Any]] = []
    if clean_bytes > 0:
        out.append(
            {
                "tier": "green",
                "kind": "clean_worktrees",
                "path": wt_root,
                "bytes": clean_bytes,
                "gb": gb(clean_bytes),
                "note": f"{len(clean_names)} clean worktrees (dirty=0, run git worktree prune after delete): {', '.join(clean_names[:5])}",
            }
        )
    if dirty_bytes > 0:
        out.append(
            {
                "tier": "yellow",
                "kind": "dirty_worktrees",
                "path": wt_root,
                "bytes": dirty_bytes,
                "gb": gb(dirty_bytes),
                "note": f"{len(dirty_names)} worktrees with uncommitted changes: {', '.join(dirty_names[:5])}",
            }
        )
    if active_bytes > 0:
        out.append(
            {
                "tier": "red",
                "kind": "active_worktrees",
                "path": wt_root,
                "bytes": active_bytes,
                "gb": gb(active_bytes),
                "note": f"{len(active_names)} active in running processes: {', '.join(active_names[:5])}",
            }
        )
    return out


def scan_temp_dirs(
    min_bytes: int, procs: list[str], tmp_roots: list[str] | None = None
) -> list[dict[str, Any]]:
    """Scan user-owned temp dirs under /private/tmp (or /tmp) and $TMPDIR for large agent/QA dumps."""
    if tmp_roots is None:
        raw_roots = ["/tmp", os.environ.get("TMPDIR", "")]
        seen: set[str] = set()
        tmp_roots = []
        for r in raw_roots:
            if not r or not os.path.isdir(r):
                continue
            rp = os.path.realpath(r)
            if rp not in seen:
                seen.add(rp)
                tmp_roots.append(rp)

    proc_blob = "\n".join(procs).lower()
    uid = os.getuid() if hasattr(os, "getuid") else None
    findings: list[dict[str, Any]] = []
    for root in tmp_roots:
        if not os.path.isdir(root):
            continue
        try:
            entries = sorted(os.listdir(root))
        except OSError:
            continue
        for entry in entries:
            if entry.startswith(".") or entry.startswith(TEMP_SYSTEM_PREFIXES):
                continue
            ep = os.path.join(root, entry)
            try:
                st = os.lstat(ep)
            except OSError:
                continue
            if os.path.islink(ep) or not os.path.isdir(ep):
                continue
            if uid is not None and st.st_uid != uid:
                continue
            dst = dir_stats(ep)
            if dst["bytes"] < min_bytes:
                continue
            is_active = ep.lower() in proc_blob or entry.lower() in proc_blob
            findings.append(
                {
                    "label": f"temp/{entry}",
                    "path": ep,
                    "bytes": dst["bytes"],
                    "gb": gb(dst["bytes"]),
                    "latest": fmt_date(dst["latest_mtime"]),
                    "tier": "red" if is_active else "green",
                    "note": "referenced by active process" if is_active else f"stale temp dir (last touched {fmt_date(dst['latest_mtime'])})",
                }
            )
    findings.sort(key=lambda x: x["bytes"], reverse=True)
    return findings


def scan_agent_dirs(
    home: str, cutoff_ts: float, min_bytes: int, procs: list[str]
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    proc_blob = "\n".join(procs).lower()

    # 1. Home dot-dirs
    for name in AGENT_DIR_CANDIDATES:
        p = os.path.join(home, name)
        if not os.path.isdir(p) or os.path.islink(p):
            continue
        st = dir_stats(p, cutoff_ts=cutoff_ts)
        if st["bytes"] < min_bytes:
            continue
        item: dict[str, Any] = {
            "name": name,
            "path": p,
            "bytes": st["bytes"],
            "gb": gb(st["bytes"]),
            "latest": fmt_date(st["latest_mtime"]),
            "active_proc": name.lstrip(".") in proc_blob and p.lower() in proc_blob,
            "sub_findings": [],
        }

        # Special structural breakdowns (capability-based, not project-hardcoded)
        if name == ".gemini":
            brain = os.path.join(p, "antigravity", "brain")
            if os.path.isdir(brain):
                scratch_bytes = 0
                scratch_cnt = 0
                for cid in os.listdir(brain):
                    sp = os.path.join(brain, cid, "scratch")
                    if os.path.isdir(sp) and not os.path.islink(sp):
                        scratch_bytes += dir_stats(sp)["bytes"]
                        scratch_cnt += 1
                if scratch_bytes >= min_bytes // 2:
                    item["sub_findings"].append(
                        {
                            "tier": "green",
                            "kind": "scratch",
                            "path": os.path.join(brain, "*", "scratch"),
                            "bytes": scratch_bytes,
                            "gb": gb(scratch_bytes),
                            "note": f"{scratch_cnt} scratch dirs (safe to delete without touching conversations)",
                        }
                    )

        if name == ".claude":
            proj = os.path.join(p, "projects")
            if os.path.isdir(proj):
                pst = dir_stats(
                    proj,
                    cutoff_ts=cutoff_ts,
                    exclude_dir_names={"memory"},
                    exclude_file_names={"MEMORY.md", "CLAUDE.md"},
                )
                mem_count = 0
                for dp, dns, fns in os.walk(proj):
                    if os.path.basename(dp) == "memory" and "MEMORY.md" in fns:
                        mem_count += 1
                if pst["aged_bytes"] >= min_bytes // 2:
                    item["sub_findings"].append(
                        {
                            "tier": "yellow",
                            "kind": "aged_sessions",
                            "path": proj,
                            "bytes": pst["aged_bytes"],
                            "gb": gb(pst["aged_bytes"]),
                            "note": f"files older than cutoff (excluding {mem_count} project memory/ dirs)",
                        }
                    )

        if name == ".codex":
            # Detect aged session months, large hot SQLite DBs, and artifacts/backups
            sess = os.path.join(p, "sessions")
            if os.path.isdir(sess):
                sst = dir_stats(sess, cutoff_ts=cutoff_ts)
                if sst["aged_bytes"] >= min_bytes // 2:
                    item["sub_findings"].append(
                        {
                            "tier": "yellow",
                            "kind": "aged_sessions",
                            "path": sess,
                            "bytes": sst["aged_bytes"],
                            "gb": gb(sst["aged_bytes"]),
                            "note": "session logs older than cutoff",
                        }
                    )
            for fn in os.listdir(p):
                fp = os.path.join(p, fn)
                try:
                    fst = os.lstat(fp)
                except OSError:
                    continue
                if fn.endswith(".sqlite") and entry_size_bytes(fst) >= min_bytes:
                    sz = entry_size_bytes(fst)
                    item["sub_findings"].append(
                        {
                            "tier": "red",
                            "kind": "live_sqlite",
                            "path": fp,
                            "bytes": sz,
                            "gb": gb(sz),
                            "note": "SQLite DB — quit Codex client before compacting/removing",
                        }
                    )
                elif fn in ("artifacts", "archived_sessions", "backups") and os.path.isdir(fp):
                    sz = dir_stats(fp)["bytes"]
                    if sz >= min_bytes // 2:
                        item["sub_findings"].append(
                            {
                                "tier": "yellow",
                                "kind": "artifacts_or_backups",
                                "path": fp,
                                "bytes": sz,
                                "gb": gb(sz),
                                "note": f"codex {fn}",
                            }
                        )
                elif fn == "visualizations" and os.path.isdir(fp):
                    sz = dir_stats(fp)["bytes"]
                    if sz >= min_bytes // 2:
                        is_active = fp.lower() in proc_blob
                        item["sub_findings"].append(
                            {
                                "tier": "red" if is_active else "yellow",
                                "kind": "active_visualizations" if is_active else "visualizations",
                                "path": fp,
                                "bytes": sz,
                                "gb": gb(sz),
                                "note": "active job writing inside visualizations/ — wait until finished"
                                if is_active
                                else "Codex visualization/preview dumps",
                            }
                        )
                elif fn == "worktrees" and os.path.isdir(fp):
                    for wf in inspect_worktrees_dir(fp, proc_blob):
                        if wf["bytes"] >= min_bytes // 2:
                            item["sub_findings"].append(wf)

        if name == ".pi":
            agent_sub = os.path.join(p, "agent")
            if os.path.isdir(agent_sub):
                aged_sum = 0
                for sub in ("sessions", "media-v1", "attachments"):
                    sp = os.path.join(agent_sub, sub)
                    if os.path.isdir(sp):
                        aged_sum += dir_stats(sp, cutoff_ts=cutoff_ts)["aged_bytes"]
                if aged_sum >= min_bytes // 2:
                    item["sub_findings"].append(
                        {
                            "tier": "yellow",
                            "kind": "aged_sessions",
                            "path": agent_sub,
                            "bytes": aged_sum,
                            "gb": gb(aged_sum),
                            "note": "sessions/media/attachments older than cutoff",
                        }
                    )

        results.append(item)

    # 2. Stacked versioned runtimes / backups under ~/.local/share and ~/.<runtime>
    local_share = os.path.join(home, ".local", "share")
    if os.path.isdir(local_share):
        for entry in sorted(os.listdir(local_share)):
            ep = os.path.join(local_share, entry)
            if not os.path.isdir(ep) or os.path.islink(ep):
                continue
            for subname in ("runtimes", "releases", "backups"):
                sp = os.path.join(ep, subname)
                if not os.path.isdir(sp):
                    continue
                children = [
                    os.path.join(sp, c)
                    for c in os.listdir(sp)
                    if os.path.isdir(os.path.join(sp, c))
                ]
                if len(children) >= 5:
                    sz = dir_stats(sp)["bytes"]
                    if sz >= min_bytes:
                        results.append(
                            {
                                "name": f".local/share/{entry}/{subname}",
                                "path": sp,
                                "bytes": sz,
                                "gb": gb(sz),
                                "latest": fmt_date(os.lstat(sp).st_mtime),
                                "active_proc": ep.lower() in proc_blob,
                                "sub_findings": [
                                    {
                                        "tier": "green",
                                        "kind": "stacked_versions",
                                        "path": sp,
                                        "bytes": sz,
                                        "gb": gb(sz),
                                        "note": f"{len(children)} stacked dirs — keep active symlink/config target + latest 2-3",
                                    }
                                ],
                            }
                        )

    # 3. Any ~/*-runtime directories with stacked backups/ alongside small data/
    for entry in sorted(os.listdir(home)):
        if not entry.startswith(".") or not entry.endswith("-runtime"):
            continue
        rp = os.path.join(home, entry)
        bp = os.path.join(rp, "backups")
        if os.path.isdir(bp):
            b_children = [c for c in os.listdir(bp) if os.path.isdir(os.path.join(bp, c))]
            bsz = dir_stats(bp)["bytes"]
            if len(b_children) >= 5 and bsz >= min_bytes:
                dsz = dir_stats(os.path.join(rp, "data"))["bytes"] if os.path.isdir(os.path.join(rp, "data")) else 0
                results.append(
                    {
                        "name": f"{entry}/backups",
                        "path": bp,
                        "bytes": bsz,
                        "gb": gb(bsz),
                        "latest": fmt_date(os.lstat(bp).st_mtime),
                        "active_proc": rp.lower() in proc_blob,
                        "sub_findings": [
                            {
                                "tier": "yellow",
                                "kind": "stacked_backups",
                                "path": bp,
                                "bytes": bsz,
                                "gb": gb(bsz),
                                "note": f"{len(b_children)} backup snapshots (keep latest 1 + intact data/ {mb(dsz)} MB)",
                            }
                        ],
                    }
                )

    # 4. macOS Application Support (Agent desktop apps & VM bundles)
    app_sup = os.path.join(home, "Library", "Application Support")
    if os.path.isdir(app_sup):
        for entry in sorted(os.listdir(app_sup)):
            low = entry.lower()
            if not any(k in low for k in APP_SUPPORT_KEYWORDS):
                continue
            ep = os.path.join(app_sup, entry)
            if not os.path.isdir(ep) or os.path.islink(ep):
                continue
            st = dir_stats(ep)
            if st["bytes"] < min_bytes:
                continue
            subs = []
            vm_dir = os.path.join(ep, "vm_bundles")
            if os.path.isdir(vm_dir):
                vsz = dir_stats(vm_dir)["bytes"]
                if vsz >= min_bytes:
                    subs.append(
                        {
                            "tier": "yellow",
                            "kind": "vm_bundle",
                            "path": vm_dir,
                            "bytes": vsz,
                            "gb": gb(vsz),
                            "note": f"desktop VM bundle (last touched {fmt_date(st['latest_mtime'])})",
                        }
                    )
            results.append(
                {
                    "name": f"AppSupport/{entry}",
                    "path": ep,
                    "bytes": st["bytes"],
                    "gb": gb(st["bytes"]),
                    "latest": fmt_date(st["latest_mtime"]),
                    "active_proc": ep.lower() in proc_blob,
                    "sub_findings": subs,
                }
            )

    results.sort(key=lambda x: x["bytes"], reverse=True)
    return results


def scan_dev_caches(
    home: str, min_bytes: int, include_external: bool, procs: list[str] | None = None
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    proc_blob = "\n".join(procs or []).lower()
    for label, rel in DEV_CACHE_PATHS:
        p = os.path.join(home, rel)
        if not os.path.isdir(p):
            continue
        sz = dir_stats(p)["bytes"]
        if sz >= min_bytes:
            items.append(
                {
                    "label": label,
                    "path": p,
                    "bytes": sz,
                    "gb": gb(sz),
                    "tier": "green" if "huggingface" not in label and "whisper" not in label else "yellow",
                }
            )

    # Large non-standard ephemeral dirs under ~/.cache
    cache_dir = os.path.join(home, ".cache")
    known_cache = {"uv", "huggingface", "whisper-cpp", "ms-playwright", "pip", "cycles"}
    if os.path.isdir(cache_dir):
        for entry in sorted(os.listdir(cache_dir)):
            if entry in known_cache:
                continue
            ep = os.path.join(cache_dir, entry)
            if not os.path.isdir(ep) or os.path.islink(ep):
                continue
            sz = dir_stats(ep)["bytes"]
            if sz >= min_bytes:
                if ep.lower() in proc_blob:
                    tier = "red"
                elif "runtime" in entry.lower():
                    tier = "yellow"
                else:
                    tier = "green"
                items.append(
                    {
                        "label": f".cache/{entry}",
                        "path": ep,
                        "bytes": sz,
                        "gb": gb(sz),
                        "tier": tier,
                    }
                )

    # Docker build cache if daemon is up
    if include_external and shutil.which("docker"):
        try:
            out = subprocess.check_output(
                ["docker", "system", "df", "--format", "{{json .}}"],
                stderr=subprocess.DEVNULL,
                timeout=5,
            ).decode(errors="replace")
            for line in out.splitlines():
                line = line.strip()
                if not line:
                    continue
                rec = json.loads(line)
                if rec.get("Type") in ("Build Cache", "Containers") and rec.get("Size") not in ("0B", ""):
                    items.append(
                        {
                            "label": f"Docker {rec['Type']}",
                            "path": "docker builder/container prune",
                            "bytes": 0,
                            "gb": 0.0,
                            "size_text": f"{rec.get('Size')} (reclaimable: {rec.get('Reclaimable')})",
                            "tier": "green",
                        }
                    )
        except Exception:
            pass

    items.sort(key=lambda x: x["bytes"], reverse=True)
    return items


def is_git_tracked(repo_dir: str, rel_subpath: str) -> int | None:
    if not os.path.isdir(os.path.join(repo_dir, ".git")):
        return None
    try:
        out = subprocess.check_output(
            ["git", "-C", repo_dir, "ls-files", rel_subpath],
            stderr=subprocess.DEVNULL,
            timeout=5,
        ).decode(errors="replace")
        return len([ln for ln in out.splitlines() if ln.strip()])
    except Exception:
        return None


def analyze_output_90_10(root: str) -> dict[str, Any]:
    """Classify a project's output/captures folder into intermediates vs candidate final deliverables."""
    total = 0
    frame_bytes = 0
    frame_count = 0
    log_bytes = 0
    ext_bytes: collections.Counter[str] = collections.Counter()
    finals: list[dict[str, Any]] = []
    latest = 0.0

    for dp, _, fns in os.walk(root):
        rel_dp = os.path.relpath(dp, root)
        parts = set(p.lower() for p in rel_dp.split(os.sep)) if rel_dp != "." else set()
        in_raw_bucket = bool(
            parts & {"raw", "rushes", "sources", "playwright", "qa", "previous", ".build"}
        ) or any(
            tok in p for p in parts for tok in ("candidate", "retired", "draft", "old-")
        )
        for fn in fns:
            fp = os.path.join(dp, fn)
            try:
                st = os.lstat(fp)
            except OSError:
                continue
            if os.path.islink(fp):
                continue
            sz = entry_size_bytes(st)
            total += sz
            if st.st_mtime > latest:
                latest = st.st_mtime
            ext = os.path.splitext(fn)[1].lower()
            ext_bytes[ext] += sz
            if ext in FRAME_EXTS:
                frame_bytes += sz
                frame_count += 1
            elif ext in {".ndjson", ".log"}:
                log_bytes += sz
            elif ext in FINAL_EXTS and sz >= 1024 * 1024 and not in_raw_bucket:
                finals.append({"rel_path": os.path.relpath(fp, root), "bytes": sz, "mb": mb(sz)})

    finals.sort(key=lambda x: x["bytes"], reverse=True)
    # Detect 90/10 pattern: large frame/log/intermediate share alongside compact final deliverables
    reclaimable_hint = frame_bytes + log_bytes
    if frame_count >= 100 and finals:
        classification = "90_10_keep_finals"
    elif not finals and (frame_count >= 50 or log_bytes > total * 0.5 or os.path.basename(root).lower() in INTERMEDIATE_DIR_HINTS):
        classification = "pure_intermediate"
    elif finals:
        classification = "mixed_deliverables"
    else:
        classification = "review_needed"

    return {
        "bytes": total,
        "gb": gb(total),
        "latest": fmt_date(latest),
        "frame_count": frame_count,
        "frame_gb": gb(frame_bytes),
        "log_mb": mb(log_bytes),
        "reclaimable_hint_gb": gb(reclaimable_hint),
        "classification": classification,
        "top_finals": finals[:8],
        "total_finals_count": len(finals),
    }


def discover_repos(roots: list[str], max_depth: int = 3) -> list[str]:
    repos: list[str] = []
    seen: set[str] = set()
    for base in roots:
        if not os.path.isdir(base):
            continue
        base = os.path.abspath(base)
        queue: list[tuple[str, int]] = [(base, 0)]
        while queue:
            cur, depth = queue.pop(0)
            if cur in seen:
                continue
            seen.add(cur)
            has_marker = any(
                os.path.exists(os.path.join(cur, m))
                for m in (".git", "package.json", "Cargo.toml", "ProjectSettings", "pyproject.toml")
            )
            if has_marker and cur != base:
                repos.append(cur)
                continue
            if depth >= max_depth:
                continue
            try:
                for de in os.scandir(cur):
                    if de.is_dir(follow_symlinks=False) and not de.name.startswith(".") and de.name not in SKIP_DIR_NAMES:
                        queue.append((de.path, depth + 1))
            except OSError:
                continue
    return sorted(repos)


def scan_projects(roots: list[str], min_bytes: int) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    for repo in discover_repos(roots):
        repo_name = os.path.basename(repo)

        # 1. Regenerable build caches: Unity Library/, Rust target/, Next.js .next/
        if os.path.isdir(os.path.join(repo, "Assets")) and os.path.isdir(os.path.join(repo, "ProjectSettings")):
            lib = os.path.join(repo, "Library")
            if os.path.isdir(lib):
                sz = dir_stats(lib)["bytes"]
                if sz >= min_bytes:
                    findings.append(
                        {
                            "repo": repo_name,
                            "path": lib,
                            "kind": "unity_library_cache",
                            "tier": "green",
                            "bytes": sz,
                            "gb": gb(sz),
                            "note": "Unity Editor Library/ cache (auto-rebuilds on reopen)",
                        }
                    )

        # Rust/Tauri target/ up to depth 3 inside repo
        for dp, dns, fns in os.walk(repo):
            rel = os.path.relpath(dp, repo)
            depth = 0 if rel == "." else rel.count(os.sep) + 1
            dns[:] = [d for d in dns if d not in SKIP_DIR_NAMES and d != "target"]
            if "Cargo.toml" in fns and os.path.isdir(os.path.join(dp, "target")):
                tp = os.path.join(dp, "target")
                sz = dir_stats(tp)["bytes"]
                if sz >= min_bytes:
                    findings.append(
                        {
                            "repo": repo_name,
                            "path": tp,
                            "kind": "rust_target_cache",
                            "tier": "green",
                            "bytes": sz,
                            "gb": gb(sz),
                            "note": "Rust/Tauri target/ build cache",
                        }
                    )
            if depth >= 3:
                dns[:] = []

        # .git/worktree-archives
        wta = os.path.join(repo, ".git", "worktree-archives")
        if os.path.isdir(wta):
            sz = dir_stats(wta)["bytes"]
            if sz >= min_bytes:
                findings.append(
                    {
                        "repo": repo_name,
                        "path": wta,
                        "kind": "worktree_archives",
                        "tier": "yellow",
                        "bytes": sz,
                        "gb": gb(sz),
                        "note": "archived git worktrees",
                    }
                )

        # 2. Output / captures / recordings / logs / marketing/video
        for rel_sub in ("output", "captures", "recordings", "logs", os.path.join("marketing", "video")):
            sp = os.path.join(repo, rel_sub)
            if not os.path.isdir(sp):
                continue
            info = analyze_output_90_10(sp)
            if info["bytes"] < min_bytes:
                continue
            tracked = is_git_tracked(repo, rel_sub)
            tier = "green" if info["classification"] == "pure_intermediate" and (tracked in (None, 0)) else "yellow"
            findings.append(
                {
                    "repo": repo_name,
                    "path": sp,
                    "kind": info["classification"],
                    "tier": tier,
                    "bytes": info["bytes"],
                    "gb": info["gb"],
                    "latest": info["latest"],
                    "git_tracked_files": tracked,
                    "frame_count": info["frame_count"],
                    "frame_gb": info["frame_gb"],
                    "top_finals": info["top_finals"],
                    "total_finals_count": info["total_finals_count"],
                }
            )

    findings.sort(key=lambda x: x["bytes"], reverse=True)
    return findings


def render_markdown(report: dict[str, Any]) -> str:
    d = report["disk"]
    lines = [
        f"# Local Agent Disk Audit ({report['generated_at']})",
        "",
        f"- **Volume**: `{d['path']}` — **{d['used_gb']} / {d['total_gb']} GB used ({d['used_pct']}%)**, **{d['free_gb']} GB free**",
    ]
    if report["fileprovider_dirs"]:
        lines.append(
            f"- **macOS FileProvider dirs** (use `/usr/bin/trash`, not `mv`): {', '.join(f'`{p}`' for p in report['fileprovider_dirs'])}"
        )
    lines.append("")

    if report["agents"]:
        lines.append("## 1. Local Agent Footprints")
        lines.append("| Path | Size (GB) | Latest | Active? | Key Findings |")
        lines.append("|---|---:|---|---|---|")
        for a in report["agents"]:
            notes = "; ".join(
                f"[{sf['tier'].upper()}] {sf['kind']} {sf['gb']} GB ({sf['note']})"
                for sf in a["sub_findings"]
            ) or "inspect manually"
            lines.append(
                f"| `{a['name']}` | {a['gb']:.2f} | {a['latest']} | {'YES' if a['active_proc'] else 'no'} | {notes} |"
            )
        lines.append("")

    if report["dev_caches"]:
        lines.append("## 2. Dev & Container Caches")
        lines.append("| Cache | Tier | Size | Path |")
        lines.append("|---|---|---:|---|")
        for c in report["dev_caches"]:
            sz_txt = c.get("size_text") or f"{c['gb']:.2f} GB"
            lines.append(f"| {c['label']} | {c['tier'].upper()} | {sz_txt} | `{c['path']}` |")
        lines.append("")

    if report.get("temp_dirs"):
        lines.append("## 2b. System Temp Directories (`/tmp` & `$TMPDIR`)")
        lines.append("| Temp Dir | Tier | Size (GB) | Latest | Path | Note |")
        lines.append("|---|---|---:|---|---|---|")
        for t in report["temp_dirs"]:
            lines.append(
                f"| `{t['label']}` | {t['tier'].upper()} | {t['gb']:.2f} | {t['latest']} | `{t['path']}` | {t['note']} |"
            )
        lines.append("")

    if report["projects"]:
        lines.append("## 3. Project Build Caches & Output/Captures (90/10 Check)")
        lines.append("| Repo | Path | Size (GB) | Kind | Tracked | Details |")
        lines.append("|---|---|---:|---|---:|---|")
        for p in report["projects"]:
            rel_p = os.path.relpath(p["path"], report["home"]) if p["path"].startswith(report["home"]) else p["path"]
            detail_parts = []
            if p.get("note"):
                detail_parts.append(p["note"])
            if p.get("frame_count"):
                detail_parts.append(f"{p['frame_count']} frames ({p['frame_gb']} GB)")
            if p.get("top_finals"):
                shown = p["top_finals"][:6]
                finals_str = ", ".join(f"`{f['rel_path']}` ({f['mb']}M)" for f in shown)
                extra = (p.get("total_finals_count", len(p["top_finals"])) - len(shown))
                if extra > 0:
                    finals_str += f" (+{extra} more)"
                detail_parts.append(f"finals: {finals_str}")
            tracked = "-" if p.get("git_tracked_files") is None else str(p["git_tracked_files"])
            lines.append(
                f"| `{p['repo']}` | `{rel_p}` | {p['gb']:.2f} | {p['kind']} | {tracked} | {'; '.join(detail_parts)} |"
            )
        lines.append("")

    return "\n".join(lines)


def build_report(
    home: str,
    projects_roots: list[str],
    age_days: int,
    min_mb: int,
    projects_only: bool,
    include_external: bool,
    tmp_roots: list[str] | None = None,
) -> dict[str, Any]:
    home = os.path.abspath(os.path.expanduser(home))
    du = shutil.disk_usage(home)
    cutoff_ts = time.time() - age_days * 86400
    min_bytes = min_mb * 1024 * 1024
    procs = get_running_processes() if include_external else []

    agents = [] if projects_only else scan_agent_dirs(home, cutoff_ts, min_bytes, procs)
    dev_caches = [] if projects_only else scan_dev_caches(home, min_bytes, include_external, procs)
    temp_dirs = (
        []
        if projects_only or (not include_external and tmp_roots is None)
        else scan_temp_dirs(min_bytes, procs, tmp_roots=tmp_roots)
    )
    projects = scan_projects(projects_roots, min_bytes)

    return {
        "generated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "home": home,
        "age_days": age_days,
        "min_mb": min_mb,
        "disk": {
            "path": home,
            "total_gb": gb(du.total),
            "used_gb": gb(du.used),
            "free_gb": gb(du.free),
            "used_pct": round(du.used / du.total * 100, 1) if du.total else 0.0,
        },
        "fileprovider_dirs": check_fileprovider_paths(home) if include_external else [],
        "agents": agents,
        "dev_caches": dev_caches,
        "temp_dirs": temp_dirs,
        "projects": projects,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Read-only local Agent disk audit scanner.")
    ap.add_argument("--home", default="~", help="Home directory to inspect (default: ~)")
    ap.add_argument(
        "--projects-root",
        nargs="*",
        default=None,
        help="Workspace roots to scan for repos (default: ~/src ~/Projects ~/Developer ~/Code ~/LocalProjects)",
    )
    ap.add_argument("--age-days", type=int, default=30, help="Age threshold in days for old sessions")
    ap.add_argument("--min-mb", type=int, default=200, help="Minimum size in MB to report")
    ap.add_argument("--projects-only", action="store_true", help="Only scan project build caches & output/captures")
    ap.add_argument("--no-external", action="store_true", help="Skip ps/docker/xattr probes (useful for tests)")
    ap.add_argument("--format", choices=["markdown", "json"], default="markdown")
    args = ap.parse_args(argv)

    home = os.path.abspath(os.path.expanduser(args.home))
    if args.projects_root is None:
        roots = [
            os.path.join(home, d)
            for d in ("src", "Projects", "Developer", "Code", "LocalProjects")
            if os.path.isdir(os.path.join(home, d))
        ]
    else:
        roots = [os.path.abspath(os.path.expanduser(r)) for r in args.projects_root]

    report = build_report(
        home=home,
        projects_roots=roots,
        age_days=args.age_days,
        min_mb=args.min_mb,
        projects_only=args.projects_only,
        include_external=not args.no_external,
    )
    if args.format == "json":
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print(render_markdown(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
