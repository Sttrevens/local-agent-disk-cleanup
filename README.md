# local-agent-disk-cleanup

A skill and zero-dependency Python scanner for reclaiming disk space on machines running local coding agents (Codex, Claude Code/Desktop, Antigravity, Pi, Cursor).

When disk space gets tight on an agent-heavy machine, two common fixes go wrong: deleting old chat logs barely moves the needle, and running `rm -rf output/` destroys the only copy of finished videos, decks, or builds.

This skill splits the problem around five recurring patterns:

1. **Bloat hides in `scratch/`, `visualizations/`, stacked worktrees and runtimes, `/tmp` QA dumps, and duplicate VM bundles.** Clearing temporary `scratch/` folders, stale `/tmp` and `$TMPDIR` runs, clean git worktrees (`dirty=0`), old versioned runtimes under `~/.local/share/*`, and unused desktop `vm_bundles` recovers tens of gigabytes without touching transcripts.
2. **Project `output/` and `captures/` split roughly 90/10.** Untracked folders hold thousands of PNG/JPG render frames, raw captures, Playwright browser caches, `.ndjson` logs, and old candidates right next to final `.mp4`, `.dmg`, `.pptx`, or `.glb` deliverables. Keep the finals and drop the intermediates.
3. **Memory, symlinks, and live databases stay separate.** Age-based session pruning skips `memory/` (`MEMORY.md`, `CLAUDE.md`) and active configs. Runtime pruning keeps the live symlink target plus the latest versions. Open `.sqlite` databases are flagged rather than hot-deleted.
4. **Virtual mounts and FileProvider folders are handled explicitly.** The scanner stays on the local device to avoid stalling on FUSE or cloud mounts, and flags macOS iCloud-backed `~/Documents` and `~/Desktop` folders so moves to Trash use `/usr/bin/trash` instead of hanging on POSIX `mv`.
5. **Trash ordering stays explicit.** When a run empties existing `~/.Trash` and moves another tier into Trash, it empties first and then stages the second tier under `~/.Trash/cleanup-YYYY-MM-DD/`.

## How it works

1. The agent runs `scripts/scan_agent_disk.py` (read-only, Python 3.9+ stdlib only) and presents a three-tier menu:
   - **Green**: regenerable build caches (`target/`, Unity `Library/`, `.next/`), package/browser caches (`uv`, `npm`, `pnpm`, `ms-playwright`), Docker build cache, agent `scratch/`, stale `/tmp` and `$TMPDIR` QA dirs, clean non-active `worktrees/` (`dirty=0`), stacked old runtimes, pure QA/log dumps.
   - **Yellow**: sessions older than N days (excluding `memory/`), idle `visualizations/` dumps, dirty `worktrees/` with uncommitted changes, retired tools or old VM bundles, stacked `backups/` (keeping the latest one plus `data/`), and `output/` folders stripped down to final deliverables.
   - **Red**: running services, open SQLite DBs, active CI VMs, mixed personal folders, and IM app containers.
2. You pick which tiers or items to clean and choose permanent delete or move to Trash per tier. The agent runs one pass and reports before/after `df -h` free space.

## Sample scanner output

```markdown
# Local Agent Disk Audit (2026-12-13 16:00)

- **Volume**: `/Users/demo` — **780.2 / 926.3 GB used (84.2%)**, **146.1 GB free**
- **macOS FileProvider dirs** (use `/usr/bin/trash`, not `mv`): `/Users/demo/Documents`, `/Users/demo/Desktop`

## 1. Local Agent Footprints
| Path | Size (GB) | Latest | Active? | Key Findings |
|---|---:|---|---|---|
| `.codex` | 35.10 | 2026-12-13 | YES | [YELLOW] aged_sessions 10.4 GB; [RED] live_sqlite 7.0 GB |
| `.gemini` | 21.70 | 2026-12-13 | YES | [GREEN] scratch 12.8 GB (safe to delete without touching conversations) |
| `.claude` | 6.10 | 2026-12-12 | no | [YELLOW] aged_sessions 4.5 GB (excluding 14 project memory/ dirs) |
| `.local/share/pi-supervisor/runtimes` | 6.40 | 2026-12-12 | no | [GREEN] stacked_versions 6.4 GB (40 stacked dirs) |

## 3. Project Build Caches & Output/Captures (90/10 Check)
| Repo | Path | Size (GB) | Kind | Tracked | Details |
|---|---|---:|---|---:|---|
| `demo-game` | `src/demo-game/output` | 14.40 | 90_10_keep_finals | 0 | 5120 frames (6.8 GB); finals: `promo/trailer-zh.mp4` (180.4M), `promo/trailer-en.mp4` (197.3M) |
| `desktop-app` | `src/desktop-app/src-tauri/target` | 9.50 | rust_target_cache | - | Rust/Tauri target/ build cache |
```

## Install

Using the skills CLI:

```bash
npx skills add Sttrevens/local-agent-disk-cleanup
```

Or clone directly into your agent's skills directory:

```bash
# Universal (~/.agents/skills)
git clone https://github.com/Sttrevens/local-agent-disk-cleanup ~/.agents/skills/local-agent-disk-cleanup

# Claude Code
git clone https://github.com/Sttrevens/local-agent-disk-cleanup ~/.claude/skills/local-agent-disk-cleanup

# Codex
git clone https://github.com/Sttrevens/local-agent-disk-cleanup ~/.codex/skills/local-agent-disk-cleanup

# Antigravity
git clone https://github.com/Sttrevens/local-agent-disk-cleanup ~/.gemini/config/skills/local-agent-disk-cleanup
```

## Standalone CLI

You can also run the scanner directly without an agent:

```bash
python3 scripts/scan_agent_disk.py --format markdown
python3 scripts/scan_agent_disk.py --projects-only --projects-root ~/src ~/Projects
python3 scripts/scan_agent_disk.py --age-days 30 --min-mb 200 --format json
```

## Tests

```bash
python3 -m unittest discover -s scripts -v
```

## License

MIT
