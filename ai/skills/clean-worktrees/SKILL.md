---
name: clean-worktrees
description: Reclaim macOS disk space by removing T3 and Claude Git worktrees once they expire, and explicitly requested T3 recovery backups. Use for recurring agent-worktree cleanup, not general system cache removal.
---

# Clean Worktrees

Use [scripts/clean_worktrees.py](scripts/clean_worktrees.py) with Python 3.12+. It inventories the known agent roots and Git registrations once, shares OS activity scans for five seconds, and processes work continuously with eight workers. It creates a small private report instead of recovery copies.

## Run

Resolve the script relative to this skill's real directory; it may be installed through a symlink.

```bash
python3 <skill-directory>/scripts/clean_worktrees.py
```

This is read-only. When the user requests cleanup, use `--apply` directly; another approval is unnecessary. A request to diagnose storage or create this skill alone does not authorize deletion.

```bash
python3 <skill-directory>/scripts/clean_worktrees.py --apply
python3 <skill-directory>/scripts/clean_worktrees.py --apply --only all
python3 <skill-directory>/scripts/clean_worktrees.py --apply --only recovery
```

The default covers T3 and Claude worktrees. Include recovery only when requested: those backups may be the only copy of old local changes. `--repo /absolute/primary/repository` narrows worktree cleanup and locates repositories outside `~/dev`. Repeat it for multiple repositories. Recovery selection is independent of `--repo`.

## Retention

A worktree is either kept untouched or removed whole, including uncommitted changes, ignored files, and local databases. Branches are never deleted; the report records each removed worktree's `head`, `branch`, and `discardedChanges`.

- Keep anything a running, pinned, or snoozed T3 thread, an open (unsettled, unarchived) root thread, a running Claude session, a process, a launch agent, or cron references. Subagent and delegated threads follow their root thread's state. Never stop applications to make a worktree eligible.
- Remove a worktree referenced by T3 threads `--settled-days` (default 3) after the latest activity, settle, or archive across all of its threads.
- Remove a worktree no T3 thread references, such as an orphan whose Git registration is gone or a Claude worktree, after `--idle-days` (default 7) without changes to its Git HEAD, index, or files outside dependency directories.
- Keep standalone repositories, locked worktrees, and worktrees registered to a different primary repository.
- If activity inspection or the T3 schema fails, stop and report the error rather than dropping checks.

`--min-age-hours` (default one hour) protects recent recovery backups. `--workers` accepts 1–16; increasing it cannot avoid the cost of unlinking millions of files.

## Report

The command prints its private temporary `clean-worktrees-*/report.json` path and saves each completed result. On Ctrl-C it stops starting mutations and waits for in-flight work. Report removed worktrees, how many discarded changes, retained reasons, and the measured net change in available bytes. On APFS, concurrent writes and shared blocks mean this is not an exact sum attributable to deleted folders. Do not add overlapping `du` totals.

Discovery covers `~/.t3/worktrees`, repositories up to two levels below `~/dev`, their registered Claude worktrees, and explicit `--repo` roots. State this scope when reporting completion; use explicit repositories to extend it. A recurring cleanup does not need a whole-home scan.
