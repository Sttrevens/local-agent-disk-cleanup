---
name: local-agent-disk-cleanup
description: Audit and clean disk bloat from local AI coding agents (Codex, Claude Code/Desktop, Antigravity/Gemini, Pi, Cursor) and dev repo outputs. Use when freeing disk space, pruning old Agent caches or stacked runtimes, cleaning project output/captures/build artifacts, or separating render/QA intermediates from final deliverables.
license: MIT
compatibility: Python 3.9+, stdlib only. macOS, Linux, Windows.
---

# local-agent-disk-cleanup

Find what is actually eating disk space on a local-Agent machine, separate regenerable bloat from unique deliverables, and clean it in one pass.

## Five patterns that matter

1. **Agent bloat is usually `scratch/`, `visualizations/`, stacked worktrees/runtimes, `/tmp` QA dumps, or duplicate VM bundles — not old transcripts.** Check `scratch/`, `visualizations/`, clean `worktrees/` (`dirty=0`), `/tmp` & `$TMPDIR` user test dirs, stacked runtimes under `~/.local/share/*`, and desktop `vm_bundles` before touching conversation history.
2. **Project `output/` and `captures/` split roughly 90/10.** Most of the size is untracked PNG/JPG frame sequences, raw screen captures, Playwright profiles, `.ndjson` logs, and superseded candidates; the remaining ~10% often holds the only copy of final `.mp4`, `.dmg`, `.pptx`, or `.glb` deliverables. Keep the finals and drop the intermediates.
3. **Keep memory, live links, and open databases intact.** Exclude `memory/` (`MEMORY.md`, `CLAUDE.md`), active configs, and symlink targets (e.g. `runtime-current`) when pruning by age or version count. Quit the owning client before compacting or removing an active `.sqlite` file.
4. **Skip virtual mounts and use OS trash for FileProvider folders.** Virtual/cloud mounts (`~/OrbStack`, `~/Library/CloudStorage`) stall recursive scans. On macOS, `mv` from iCloud-backed `~/Documents` or `~/Desktop` (`com.apple.file-provider-domain-id`) into `~/.Trash` can hang; use `/usr/bin/trash` for those paths.
5. **Empty existing Trash before moving new items into Trash.** When permanent-deleting Green items (including existing `~/.Trash`) and moving Yellow items to Trash, empty `~/.Trash` first, then move Yellow items into `~/.Trash/cleanup-YYYY-MM-DD/<bucket>/`.

## Workflow

### 1. Run the read-only scanner and present a 3-tier menu

```bash
python3 <skill-dir>/scripts/scan_agent_disk.py --format markdown
```

Useful flags:
- `--projects-only` — scan only repo build caches, `output/`, `captures/`, and `logs/`
- `--projects-root ~/src ~/Projects` — target specific workspace roots
- `--age-days 30` — cutoff for aged sessions (default `30`)
- `--min-mb 200` — reporting threshold in MB (default `200`)
- `--format json` — machine-readable output

Group findings into three tiers (put long tables in a report file and keep chat concise):

- **Green (regenerable / temp)**: Agent `scratch/` dirs, stale `/tmp` & `$TMPDIR` QA dirs, clean non-active `worktrees/` (`dirty=0`, followed by `git worktree prune`), old stacked runtime versions (keeping active symlink/config target + latest 2–3), build caches (`target/`, Unity `Library/`, `.next/`), package/browser caches (`uv`, `npm`, `pnpm`, `ms-playwright`), Docker build cache & stopped containers, pure QA/Playwright/log folders.
- **Yellow (aged / retired / 90-10 prune)**: Sessions older than N days (excluding `memory/` & configs), idle `visualizations/` dumps, dirty `worktrees/` with uncommitted changes, retired tool dirs/old VM bundles, stacked `backups/` (keeping latest 1 + live `data/`), and `output/` video folders stripped down to final deliverables.
- **Red (leave untouched)**: Running daemons, open SQLite DBs, active CI VMs/runners, mixed personal-asset folders (e.g. Downloads archives containing photos/raw footage), and IM app containers (clean WeChat/Feishu inside their app settings).

Ask once which tiers or items to clean and whether each tier should be permanently deleted or moved to Trash.

### 2. Execute in one pass and verify

1. Check live processes and symlink/config targets once before deleting versioned runtimes or build dirs.
2. If emptying existing Trash is included, empty it first; then move Trash-bound items into `~/.Trash/cleanup-YYYY-MM-DD/<bucket>/` (using `/usr/bin/trash` on macOS FileProvider paths).
3. For 90/10 `output/` directories, move/verify the kept deliverables in a temp stage dir first, delete the remaining intermediates, then move the kept files back.
4. Report before/after `df -h` free space, total staged in Trash, and confirm protected items (`MEMORY.md`, kept deliverables, running services) remain intact.
