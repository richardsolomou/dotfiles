import importlib.util
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "clean_worktrees", Path(__file__).with_name("clean_worktrees.py")
)
clean = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = clean
spec.loader.exec_module(clean)


def git(repo, *args):
    return subprocess.check_output(
        ["git", "-C", str(repo), *args], stderr=subprocess.PIPE
    )


def fixture(root):
    repo = root / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "user.email", "test@example.invalid")
    git(repo, "config", "user.name", "Test")
    (repo / ".gitignore").write_text("node_modules/\n.env\n.flox/\n")
    (repo / "source").write_text("keep\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "initial")
    path = root / ".t3/worktrees/project/test"
    path.parent.mkdir(parents=True)
    git(repo, "worktree", "add", "-qb", "test", str(path))
    return repo, path, clean.Candidate(path, repo, path.parent, False)


class Fake:
    def __init__(self, reason=None, young=None):
        self.reason = reason
        self.young = young

    def __call__(self, path):
        return self.reason(path) if callable(self.reason) else self.reason

    def expired(self, path):
        return self.young


def run_case(change, expected, apply=True, protected=None):
    protected = protected or Fake()
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        repo, path, candidate = fixture(root)
        change(repo, path)
        row = clean.process(candidate, protected, apply)
        assert row["outcome"] == expected, row
        return row


def test_young_worktree_untouched():
    with tempfile.TemporaryDirectory() as temp:
        _repo, path, candidate = fixture(Path(temp).resolve())
        row = clean.process(candidate, Fake(young="too recent"), True)
        assert (row["outcome"], path.exists()) == ("kept", True), row


def test_expired_dirty_worktree_removed_and_branch_retained():
    with tempfile.TemporaryDirectory() as temp:
        repo, path, candidate = fixture(Path(temp).resolve())
        head = git(path, "rev-parse", "HEAD")
        (path / "source").write_text("unique")
        (path / ".env").write_text("private")
        row = clean.process(candidate, Fake(), True)
        assert (row["outcome"], row["discardedChanges"]) == ("removed", True), row
        assert git(repo, "rev-parse", "test") == head
        assert b"test" not in git(repo, "worktree", "list")


def test_dry_run_preserves_worktree():
    run_case(lambda repo, path: None, "would-remove", apply=False)


def test_clean_worktree_removed_and_branch_retained():
    with tempfile.TemporaryDirectory() as temp:
        repo, path, candidate = fixture(Path(temp).resolve())
        head = git(path, "rev-parse", "HEAD")
        clean.process(candidate, Fake(), True)
        assert not path.exists()
        assert git(repo, "rev-parse", "test") == head


def test_active_worktree_retained():
    run_case(lambda repo, path: None, "kept", protected=Fake("active process"))


def test_activity_rechecked_before_mutation():
    calls = []

    def protected(path):
        calls.append(path)
        return "newly active" if len(calls) > 1 else None

    run_case(lambda repo, path: None, "kept", protected=Fake(protected))


def test_locked_worktree_retained():
    run_case(lambda repo, path: git(repo, "worktree", "lock", str(path)), "kept")


def test_primary_repo_retained():
    with tempfile.TemporaryDirectory() as temp:
        repo, _path, candidate = fixture(Path(temp).resolve())
        candidate = clean.Candidate(repo, repo, repo.parent, False)
        row = clean.process(candidate, Fake(), True)
        assert row["outcome"] == "kept", row
        assert (repo / "source").exists()


def test_discovery_distinguishes_containers_and_standalone_repos():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        _repo, path, _candidate = fixture(root)
        standalone = root / ".t3/worktrees/standalone"
        standalone.mkdir()
        git(standalone, "init", "-q")
        (standalone / "nested").mkdir()
        candidates, _ = clean.discover(root, [])
        assert {c.path for c in candidates} == {path, standalone}


def test_discovery_includes_registered_worktrees_outside_agent_roots():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        repo, _path, _candidate = fixture(root)
        lane = root / "dev/lanes/lane"
        lane.parent.mkdir(parents=True)
        git(repo, "worktree", "add", "-qb", "lane", str(lane))
        candidates, _ = clean.discover(root, [repo])
        assert lane in {c.path for c in candidates}


def macos_only(test):
    # The dedupe step clones through APFS clonefile, which only macOS provides.
    def run():
        if sys.platform == "darwin":
            test()

    return run


def dedupe_fixture(root):
    repo, path, _candidate = fixture(root)
    (repo / "big").write_bytes(os.urandom(clean.MIN_CLONE_BYTES))
    git(repo, "add", "big")
    git(repo, "commit", "-qm", "big")
    git(
        path,
        "merge",
        "-q",
        "--ff-only",
        "master" if b"master" in git(repo, "branch") else "main",
    )
    return repo, path


@macos_only
def test_dedupe_shares_identical_tracked_files_and_keeps_status_clean():
    with tempfile.TemporaryDirectory() as temp:
        repo, path = dedupe_fixture(Path(temp).resolve())
        before = (path / "big").read_bytes()
        state = {}
        result = clean.dedupe(repo, state, True, 2)
        assert (
            result["files"],
            (path / "big").read_bytes(),
            git(path, "status", "--porcelain"),
        ) == (1, before, b"")


@macos_only
def test_dedupe_skips_files_already_cloned():
    with tempfile.TemporaryDirectory() as temp:
        repo, _path = dedupe_fixture(Path(temp).resolve())
        state = {}
        clean.dedupe(repo, state, True, 2)
        assert clean.dedupe(repo, state, True, 2)["files"] == 0


@macos_only
def test_dedupe_does_not_rehash_unchanged_unique_files():
    with tempfile.TemporaryDirectory() as temp:
        repo, path = dedupe_fixture(Path(temp).resolve())
        (path / "big").write_bytes(os.urandom(clean.MIN_CLONE_BYTES))
        state = {}
        clean.dedupe(repo, state, True, 2)
        hashed = []
        original = clean.digest
        clean.digest = lambda file: hashed.append(file) or original(file)
        try:
            clean.dedupe(repo, state, True, 2)
        finally:
            clean.digest = original
        assert hashed == []


@macos_only
def test_dedupe_leaves_differing_copies_alone():
    with tempfile.TemporaryDirectory() as temp:
        repo, path = dedupe_fixture(Path(temp).resolve())
        changed = os.urandom(clean.MIN_CLONE_BYTES)
        (path / "big").write_bytes(changed)
        clean.dedupe(repo, {}, True, 2)
        assert (path / "big").read_bytes() == changed


@macos_only
def test_dedupe_prefers_lfs_object_as_source():
    import hashlib

    with tempfile.TemporaryDirectory() as temp:
        repo, _path = dedupe_fixture(Path(temp).resolve())
        content = (repo / "big").read_bytes()
        oid = hashlib.sha256(content).hexdigest()
        store = repo / ".git/lfs/objects" / oid[:2] / oid[2:4]
        store.mkdir(parents=True)
        (store / oid).write_bytes(content)
        assert clean.dedupe(repo, {}, True, 2)["files"] == 2


def test_recovery_opt_in_does_not_follow_symlinks():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        outside = root / "outside"
        outside.mkdir()
        recovery = root / ".t3/recovery"
        recovery.mkdir(parents=True)
        link = recovery / "backup"
        link.symlink_to(outside, target_is_directory=True)
        row = clean.recover(link, lambda path: None, True, 0)
        assert row["outcome"] == "kept", row
        assert outside.exists()


def test_missing_t3_schema_fails_closed():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        (root / ".t3/userdata").mkdir(parents=True)
        (root / ".t3/userdata/statev2.sqlite").touch()
        try:
            clean.t3_paths(root)
        except sqlite3.Error:
            return
        raise AssertionError("unknown T3 state must stop cleanup")


def test_path_boundary_does_not_protect_sibling():
    assert not clean.inside("/work/tree-other/file", Path("/work/tree"))


def state_fixture(root):
    db = root / ".t3/userdata/statev2.sqlite"
    db.parent.mkdir(parents=True)
    connection = sqlite3.connect(db)
    connection.executescript("""
        CREATE TABLE orchestration_v2_projection_threads(thread_id,payload_json);
        CREATE TABLE projection_threads(thread_id,worktree_path,archived_at,deleted_at,settled_override,pinned_at,snoozed_until,settled_at,updated_at);
        CREATE TABLE orchestration_v2_projection_runs(thread_id,status);
        CREATE TABLE orchestration_v2_projection_runtime_requests(thread_id,status);
        CREATE TABLE projection_projects(workspace_root,deleted_at);
        CREATE TABLE orchestration_v2_thread_launch_workflows(worktree_path,status);
        CREATE TABLE scheduled_tasks(enabled);
    """)
    return connection


def test_t3_shared_path_protected_if_any_thread_is_open():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        with state_fixture(root) as connection:
            for name, archived in (("done", "2026-01-01T00:00:00Z"), ("open", None)):
                # Historical payloads omit pinnedAt when no pin is set.
                payload = {
                    "id": name,
                    "worktreePath": "/shared",
                    "archivedAt": archived,
                    "deletedAt": None,
                    "settledOverride": None,
                    "snoozedUntil": None,
                }
                connection.execute(
                    "INSERT INTO orchestration_v2_projection_threads VALUES (?,?)",
                    (name, json.dumps(payload)),
                )
        protected, _ = clean.t3_paths(root)
        assert "/shared" in protected


def insert_thread(connection, name, path, root=None, **fields):
    payload = {
        "id": name,
        "worktreePath": path,
        "archivedAt": None,
        "deletedAt": None,
        "settledOverride": None,
        "snoozedUntil": None,
        "updatedAt": "2026-01-01T00:00:00.000Z",
        **fields,
    }
    if root:
        payload["lineage"] = {"rootThreadId": root}
    connection.execute(
        "INSERT INTO orchestration_v2_projection_threads VALUES (?,?)",
        (name, json.dumps(payload)),
    )


def test_enabled_schedule_does_not_stop_automation():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        with state_fixture(root) as connection:
            connection.execute("INSERT INTO scheduled_tasks VALUES (1)")
        assert clean.t3_paths(root) == (set(), {})


def test_unsettled_subagent_of_settled_root_released():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        with state_fixture(root) as connection:
            insert_thread(connection, "root", "/a", settledOverride="settled")
            insert_thread(connection, "child", "/b", root="root")
        protected, _ = clean.t3_paths(root)
        assert "/b" not in protected


def test_subagent_of_open_root_protected():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        with state_fixture(root) as connection:
            insert_thread(connection, "root", "/a")
            insert_thread(connection, "child", "/b", root="root")
        protected, _ = clean.t3_paths(root)
        assert "/b" in protected


def test_release_time_is_latest_thread_activity():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        with state_fixture(root) as connection:
            insert_thread(
                connection,
                "root",
                "/a",
                settledOverride="settled",
                settledAt="2026-01-05T00:00:00Z",
            )
        _, released = clean.t3_paths(root)
        assert released["/a"] == clean.timestamp("2026-01-05T00:00:00Z")


def activity_with(root, threads):
    activity = clean.Activity(root, 3 * 86400, 7 * 86400)
    activity.threads = threads
    return activity


def test_recently_closed_thread_keeps_worktree():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        activity = activity_with(root, {str(root / "w"): time.time() - 86400})
        assert activity.expired(root / "w")


def test_long_closed_thread_expires_worktree():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        activity = activity_with(root, {str(root / "w"): time.time() - 4 * 86400})
        assert activity.expired(root / "w") is None


def old_tree(root):
    (root / "node_modules").mkdir(parents=True)
    (root / "source").write_text("x")
    past = time.time() - 30 * 86400
    for item in (root / "source", root / "node_modules", root):
        os.utime(item, (past, past))


def test_threadless_recent_source_keeps_worktree():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        old_tree(root)
        (root / "source").touch()
        assert activity_with(root, {}).expired(root)


def test_threadless_dependency_change_does_not_keep_worktree():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        old_tree(root)
        (root / "node_modules/new").write_text("generated")
        assert activity_with(root, {}).expired(root) is None


def test_expired_orphaned_worktree_removed():
    with tempfile.TemporaryDirectory() as temp:
        _repo, path, candidate = fixture(Path(temp).resolve())
        (path / ".git").write_text("gitdir: /nonexistent/worktree\n")
        candidate = clean.Candidate(path, None, path.parent, False)
        row = clean.process(candidate, Fake(), True)
        assert row["outcome"] == "removed", row
        assert not path.exists()


def test_expired_standalone_repo_retained():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        path = root / ".t3/worktrees/standalone"
        path.mkdir(parents=True)
        git(path, "init", "-q")
        candidate = clean.Candidate(path, None, path.parent, False)
        row = clean.process(candidate, Fake(), True)
        assert row["outcome"] == "kept", row


def test_expired_scratch_repository_removed():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        path = root / ".t3/scratch/2026-01-01-task"
        path.mkdir(parents=True)
        git(path, "init", "-q")
        candidate = clean.Candidate(path, None, path.parent, False, True)
        row = clean.process(candidate, Fake(), True)
        assert (row["outcome"], path.exists()) == ("removed", False), row


def test_discovery_includes_scratch_workspaces():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        path = root / ".t3/scratch/2026-01-01-task"
        path.mkdir(parents=True)
        candidates, _ = clean.discover(root, [])
        assert [c.scratch for c in candidates if c.path == path] == [True]


def test_expired_locked_worktree_retained():
    def change(repo, path):
        git(repo, "worktree", "lock", str(path))

    run_case(change, "kept", protected=Fake())


def test_expired_active_worktree_retained():
    run_case(lambda repo, path: None, "kept", protected=Fake("busy"))


def test_process_service_and_project_paths_protected():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        workspace = root / "workspace"
        workspace.mkdir()
        activity = clean.Activity(root, 0, 0)
        activity.checked = time.monotonic()
        for paths, references in (
            ({str(workspace / "file")}, ""),
            (set(), str(workspace / "bin/service")),
        ):
            activity.paths, activity.references = paths, references
            assert activity(workspace)


def test_own_child_processes_do_not_protect_paths():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        child = subprocess.Popen(["sleep", "30"], cwd=root)
        try:
            paths, _ = clean.process_paths(root)
        finally:
            child.kill()
        assert str(root) not in paths


def test_own_child_command_lines_do_not_protect_paths():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        child = subprocess.Popen(["sh", "-c", "sleep 30; :", str(root)])
        try:
            _, references = clean.process_paths(root)
        finally:
            child.kill()
        assert str(root) not in references


def test_cancelled_run_does_not_start_mutation():
    clean.STOP.set()
    try:
        run_case(lambda repo, path: None, "kept")
    finally:
        clean.STOP.clear()


def test_recovery_backup_removed_when_explicitly_selected():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        backup = root / ".t3/recovery/old"
        backup.mkdir(parents=True)
        (backup / "data").write_text("backup")
        row = clean.recover(backup, lambda path: None, True, 0)
        assert row["outcome"] == "removed-backup", row
        assert not backup.exists()


if __name__ == "__main__":
    for name in sorted(n for n in globals() if n.startswith("test_")):
        globals()[name]()
        print(name, "OK")
