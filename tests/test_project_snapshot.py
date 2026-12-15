"""Exercise the snapshot against local Git objects without contacting a remote."""

import os

import pytest

from scripts.project_snapshot import git, worktrees


@pytest.fixture
def repo(tmp_path, monkeypatch):
    # Never inherit an outer checkout's index or Git directory from a hook.
    for name in list(os.environ):
        if name.startswith("GIT_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    root = tmp_path.resolve() / "repo"
    root.mkdir()
    monkeypatch.chdir(root)
    git("init", "-q", "--template=", "-b", "main")
    git("config", "user.name", "Snapshot Test")
    git("config", "user.email", "snapshot@example.invalid")
    (root / ".gitignore").write_text("build/\n.pytest_cache/\n")
    git("add", ".gitignore")
    git("commit", "-qm", "base")
    base = git("rev-parse", "HEAD").strip()
    git("commit", "-q", "--allow-empty", "-m", "local change")
    return root, base, git("rev-parse", "HEAD").strip()


def test_remote_ancestry_and_local_output_are_independent(repo):
    root, base, tip = repo
    linked = root.parent / "older experiment"
    git("worktree", "add", "-q", "-b", "study", str(linked), base)
    for folder in ("build", ".pytest_cache"):
        (linked / folder).mkdir()
        (linked / folder / "output").write_text("retain")
    (root / "notes.txt").write_text("local")
    git("add", "notes.txt")
    before = git("write-tree")
    rows = worktrees({"renamed": tip}, [])
    assert rows[str(linked)]["reachable"] is True
    assert rows[str(linked)]["origin_tip"] is None
    assert rows[str(linked)]["state"] == "clean"
    assert rows[str(linked)]["ignored"] == ["build/"]
    assert rows[str(root)]["changes"] == ["A  notes.txt"]
    assert git("write-tree") == before
    assert (linked / "build/output").read_text() == "retain"


def test_unknown_remote_history_and_same_name_pr_do_not_establish_coverage(repo):
    root, base, tip = repo
    prs = [
        {"number": 1, "state": "CLOSED", "headRefName": "main", "headRefOid": base, "isCrossRepository": False},
        {"number": 2, "state": "OPEN", "headRefName": "main", "headRefOid": base, "isCrossRepository": True},
        {"number": 3, "state": "MERGED", "headRefName": "previous", "headRefOid": tip, "isCrossRepository": False},
    ]
    row = worktrees({"main": base, "unfetched": "1" * len(tip)}, prs)[str(root)]
    assert row["reachable"] is None
    assert row["prs"] == {"1": ["CLOSED", False], "3": ["MERGED", True]}
    assert worktrees({"main": base}, prs)[str(root)]["reachable"] is False
