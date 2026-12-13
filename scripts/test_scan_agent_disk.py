#!/usr/bin/env python3
"""Unit tests for scan_agent_disk.py using isolated synthetic filesystem fixtures."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, SCRIPT_DIR)
import scan_agent_disk as sad  # noqa: E402


def write_bytes(path: str, size: int, mtime: float | None = None) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(b"\x00" * size)
    if mtime is not None:
        os.utime(path, (mtime, mtime))


class ScanAgentDiskTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="agent-disk-test-")
        self.home = self.tmp.name
        self.old_ts = time.time() - 45 * 86400
        self.new_ts = time.time() - 2 * 86400

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_agy_scratch_and_claude_memory_exclusion(self) -> None:
        # Antigravity: big recent scratch vs tiny transcript
        write_bytes(
            os.path.join(self.home, ".gemini/antigravity/brain/conv-1/scratch/build.bin"),
            3 * 1024 * 1024,
            self.new_ts,
        )
        write_bytes(
            os.path.join(self.home, ".gemini/antigravity/brain/conv-1/report.md"),
            4096,
            self.new_ts,
        )

        # Claude Code: old session jsonl + old MEMORY.md (must be excluded from aged_bytes)
        write_bytes(
            os.path.join(self.home, ".claude/projects/demo/old-session.jsonl"),
            3 * 1024 * 1024,
            self.old_ts,
        )
        write_bytes(
            os.path.join(self.home, ".claude/projects/demo/memory/MEMORY.md"),
            2 * 1024 * 1024,
            self.old_ts,
        )
        write_bytes(
            os.path.join(self.home, ".claude/projects/demo/recent.jsonl"),
            1 * 1024 * 1024,
            self.new_ts,
        )

        report = sad.build_report(
            home=self.home,
            projects_roots=[],
            age_days=30,
            min_mb=1,
            projects_only=False,
            include_external=False,
        )
        by_name = {a["name"]: a for a in report["agents"]}
        self.assertIn(".gemini", by_name)
        gemini_kinds = {s["kind"]: s for s in by_name[".gemini"]["sub_findings"]}
        self.assertIn("scratch", gemini_kinds)
        self.assertEqual(gemini_kinds["scratch"]["tier"], "green")
        self.assertGreaterEqual(gemini_kinds["scratch"]["bytes"], 3 * 1024 * 1024)

        self.assertIn(".claude", by_name)
        claude_aged = by_name[".claude"]["sub_findings"][0]
        self.assertEqual(claude_aged["kind"], "aged_sessions")
        # Must exclude the 2 MB MEMORY.md and the 1 MB recent.jsonl
        self.assertGreaterEqual(claude_aged["bytes"], 3 * 1024 * 1024)
        self.assertLess(claude_aged["bytes"], 4 * 1024 * 1024)
        self.assertIn("1 project memory/", claude_aged["note"])

    def test_codex_hot_sqlite_and_stacked_runtimes(self) -> None:
        write_bytes(os.path.join(self.home, ".codex/thread_history_1.sqlite"), 4 * 1024 * 1024, self.new_ts)
        write_bytes(os.path.join(self.home, ".codex/sessions/2026/05/s1.jsonl"), 2 * 1024 * 1024, self.old_ts)
        write_bytes(os.path.join(self.home, ".codex/artifacts/run1/out.bin"), 2 * 1024 * 1024, self.old_ts)

        # Stacked runtimes (6 versions)
        for i in range(6):
            write_bytes(
                os.path.join(self.home, f".local/share/pi-supervisor/runtimes/v{i}/bin.dat"),
                512 * 1024,
                self.old_ts + i * 86400,
            )

        # Runtime with stacked backups + data/
        write_bytes(os.path.join(self.home, ".sample-app-runtime/data/db.sqlite"), 128 * 1024, self.new_ts)
        for i in range(6):
            write_bytes(
                os.path.join(self.home, f".sample-app-runtime/backups/deploy-{i}/snap.dat"),
                512 * 1024,
                self.old_ts + i * 3600,
            )

        report = sad.build_report(
            home=self.home,
            projects_roots=[],
            age_days=30,
            min_mb=1,
            projects_only=False,
            include_external=False,
        )
        by_name = {a["name"]: a for a in report["agents"]}
        codex_subs = {s["kind"]: s for s in by_name[".codex"]["sub_findings"]}
        self.assertEqual(codex_subs["live_sqlite"]["tier"], "red")
        self.assertEqual(codex_subs["aged_sessions"]["tier"], "yellow")
        self.assertEqual(codex_subs["artifacts_or_backups"]["tier"], "yellow")

        self.assertIn(".local/share/pi-supervisor/runtimes", by_name)
        self.assertEqual(
            by_name[".local/share/pi-supervisor/runtimes"]["sub_findings"][0]["tier"],
            "green",
        )
        self.assertIn(".sample-app-runtime/backups", by_name)
        self.assertIn("data/", by_name[".sample-app-runtime/backups"]["sub_findings"][0]["note"])

    def test_project_90_10_output_and_build_caches(self) -> None:
        src_root = os.path.join(self.home, "src")
        # Repo A: 90/10 video output (120 PNG frames + 1 final mp4) + Rust target
        repo_a = os.path.join(src_root, "demo-game")
        write_bytes(os.path.join(repo_a, "Cargo.toml"), 64)
        write_bytes(os.path.join(repo_a, "target/debug/app.bin"), 3 * 1024 * 1024)
        for i in range(120):
            write_bytes(os.path.join(repo_a, f"output/promo/frames/f{i:04d}.png"), 32 * 1024)
        write_bytes(os.path.join(repo_a, "output/promo/final-film.mp4"), 1500 * 1024)

        # Repo B: pure logs + Unity Library cache
        repo_b = os.path.join(src_root, "unity-proj")
        os.makedirs(os.path.join(repo_b, "Assets"), exist_ok=True)
        os.makedirs(os.path.join(repo_b, "ProjectSettings"), exist_ok=True)
        write_bytes(os.path.join(repo_b, "Library/Artifacts/a.bin"), 3 * 1024 * 1024)
        write_bytes(os.path.join(repo_b, "logs/run.ndjson"), 2 * 1024 * 1024)

        report = sad.build_report(
            home=self.home,
            projects_roots=[src_root],
            age_days=30,
            min_mb=1,
            projects_only=True,
            include_external=False,
        )
        by_kind = {(p["repo"], p["kind"]): p for p in report["projects"]}
        self.assertIn(("demo-game", "rust_target_cache"), by_kind)
        self.assertIn(("demo-game", "90_10_keep_finals"), by_kind)
        p_out = by_kind[("demo-game", "90_10_keep_finals")]
        self.assertEqual(p_out["frame_count"], 120)
        self.assertEqual(p_out["top_finals"][0]["rel_path"], os.path.join("promo", "final-film.mp4"))

        self.assertIn(("unity-proj", "unity_library_cache"), by_kind)
        self.assertIn(("unity-proj", "pure_intermediate"), by_kind)
        self.assertEqual(by_kind[("unity-proj", "pure_intermediate")]["tier"], "green")

    def test_cli_json_and_markdown_output(self) -> None:
        write_bytes(os.path.join(self.home, ".cache/uv/wheel.bin"), 2 * 1024 * 1024)
        cmd = [
            sys.executable,
            os.path.join(SCRIPT_DIR, "scan_agent_disk.py"),
            "--home",
            self.home,
            "--min-mb",
            "1",
            "--no-external",
            "--format",
            "json",
        ]
        raw = subprocess.check_output(cmd).decode()
        data = json.loads(raw)
        self.assertEqual(data["dev_caches"][0]["label"], "uv cache")

        md = sad.render_markdown(data)
        self.assertIn("# Local Agent Disk Audit", md)
        self.assertIn("uv cache", md)

    def test_runtime_cache_not_marked_green(self) -> None:
        write_bytes(os.path.join(self.home, ".cache/codex-runtimes/bin.dat"), 2 * 1024 * 1024)
        write_bytes(os.path.join(self.home, ".cache/temp-iter-20261204/a.bin"), 2 * 1024 * 1024)
        caches = sad.scan_dev_caches(self.home, 1024 * 1024, include_external=False, procs=[])
        by_label = {c["label"]: c for c in caches}
        self.assertEqual(by_label[".cache/codex-runtimes"]["tier"], "yellow")
        self.assertEqual(by_label[".cache/temp-iter-20261204"]["tier"], "green")

    def test_old_candidate_excluded_from_finals_and_no_3_item_truncation(self) -> None:
        src_root = os.path.join(self.home, "src")
        repo = os.path.join(src_root, "multi-film")
        write_bytes(os.path.join(repo, "Cargo.toml"), 64)
        for i in range(110):
            write_bytes(os.path.join(repo, f"output/promo/frames/f{i:04d}.png"), 16 * 1024)
        for name in ("A-ZH.mp4", "A-EN.mp4", "B-ZH.mp4", "B-EN.mp4"):
            write_bytes(os.path.join(repo, f"output/promo/{name}"), 2 * 1024 * 1024)
        write_bytes(os.path.join(repo, "output/old-candidate/Game-0.1.0.dmg"), 3 * 1024 * 1024)

        report = sad.build_report(
            home=self.home,
            projects_roots=[src_root],
            age_days=30,
            min_mb=1,
            projects_only=True,
            include_external=False,
        )
        p_out = [p for p in report["projects"] if p["kind"] == "90_10_keep_finals"][0]
        final_rels = [f["rel_path"] for f in p_out["top_finals"]]
        self.assertNotIn(os.path.join("old-candidate", "Game-0.1.0.dmg"), final_rels)
        self.assertEqual(len(final_rels), 4)
        md = sad.render_markdown(report)
        self.assertIn("B-EN.mp4", md)


if __name__ == "__main__":
    unittest.main()
