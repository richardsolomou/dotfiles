---
name: clean-worktrees
description: Reclaim macOS disk space from agent Git worktrees and T3 scratch workspaces by removing expired ones and making identical files across a repository's worktrees share APFS blocks, plus explicitly requested T3 recovery backups. Use for recurring worktree cleanup or when agent worktrees are filling the disk, not for general system cache removal.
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
python3 <skill-directory>/scripts/clean_worktrees.py --apply --only dedupe --repo /absolute/primary/repository
python3 <skill-directory>/scripts/clean_worktrees.py --apply --only all
python3 <skill-directory>/scripts/clean_worktrees.py --apply --only recovery
```

The default removes expired worktrees, then dedupes. `--only dedupe` skips removal and activity checks. Include recovery only when requested: those backups may be the only copy of old local changes. `--repo /absolute/primary/repository` narrows both steps and locates repositories outside `~/dev`. Repeat it for multiple repositories. Recovery selection is independent of `--repo`.

## Retention

A worktree is either kept untouched or removed whole, including uncommitted changes, ignored files, and local databases. Branches are never deleted; the report records each removed worktree's `head`, `branch`, and `discardedChanges`.

- Keep anything a running, pinned, or snoozed T3 thread, an open (unsettled, unarchived) root thread, a running Claude session, a process, a launch agent, or cron references. Subagent and delegated threads follow their root thread's state. The script ignores its own child processes. Never stop applications to make a worktree eligible.
- Remove a worktree referenced by T3 threads `--settled-days` (default 3) after the latest activity, settle, or archive across all of its threads.
- Remove a worktree no T3 thread references, such as an orphan whose Git registration is gone, a Claude worktree, or a linked worktree an agent registered elsewhere under home, after `--idle-days` (default 7) without changes to its Git HEAD, index, or files outside dependency directories.
- Treat each `~/.t3/scratch` workspace like a worktree under the same two rules, even when it is itself a repository.
- Keep other standalone repositories, locked worktrees, and worktrees registered to a different primary repository.
- If activity inspection or the T3 schema fails, stop and report the error rather than dropping checks.

`--min-age-hours` (default one hour) protects recent recovery backups. `--workers` accepts 1–16; increasing it cannot avoid the cost of unlinking millions of files.

## Dedupe

Git and Git LFS write a full copy of every file into each worktree, so a repository with many worktrees holds the same content many times. The dedupe step groups tracked files of at least 64 KiB and the repository's LFS objects by SHA-256 across all of its worktrees, then replaces each copy with an APFS clone of one source, preferring the LFS object. Content, mode, and modification time stay the same; it skips hard links and files that change while being cloned. `~/.cache/clean-worktrees/clones.json` records cloned files, so later runs hash only new or changed ones. The first run on a large repository reads every file.

For a repository whose worktrees arrive faster than the nightly run, such as one with gigabytes in LFS, add this to its `.git/hooks/post-checkout` (shared by all its worktrees) so each new worktree is deduped once it is checked out:

```sh
case "$1" in 0000000000000000000000000000000000000000)
  common=$(git rev-parse --path-format=absolute --git-common-dir)
  nohup python3 "$HOME/.claude/skills/clean-worktrees/scripts/clean_worktrees.py" --apply --only dedupe --repo "$(dirname "$common")" >/dev/null 2>&1 &
esac
```

## Diagnosing disk use

`du` counts APFS clones in full, so it overstates worktrees whose dependencies pnpm or uv cloned from a store. Measure reclaimed space with available bytes (`df`, or the report's `netFreeBytes`), and expect concurrent agent writes to blur it. When space keeps falling, check in this order: worktrees registered outside the agent roots (`git worktree list` in each large repository), LFS-heavy repositories, swap (`sysctl vm.swapusage`, which grows with many agent processes), and project caches such as `~/.cache/<project>`. A project cache without eviction is that project's bug; fix it there rather than in this skill.

## Report

The command prints its private temporary `clean-worktrees-*/report.json` path and saves each completed result. On Ctrl-C it stops starting mutations and waits for in-flight work. Report removed worktrees, how many discarded changes, retained reasons, bytes cloned per repository, and the measured net change in available bytes. Do not add overlapping `du` totals.

Discovery covers `~/.t3/worktrees`, `~/.t3/scratch` (only without `--repo`), repositories up to two levels below `~/dev`, every worktree those repositories have registered under home, and explicit `--repo` roots. State this scope when reporting completion; use explicit repositories to extend it. A recurring cleanup does not need a whole-home scan.
