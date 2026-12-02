"""Tests for scripts/pr_gate.py (the mechanical merge gate).

Mocked `gh` responses use a recorded #315 check list plus crafted failure cases.
`git` runs for real on a throwaway origin + clone in tmp_path, so fetch, merge-tree and
range-diff behave as they do on the shepherd's checkout. No network, no Rust extension.
"""

import copy
import importlib.util
import json
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIX = os.path.join(ROOT, "tests", "fixtures", "pr_gate")

_spec = importlib.util.spec_from_file_location("pr_gate", os.path.join(ROOT, "scripts", "pr_gate.py"))
assert _spec is not None and _spec.loader is not None
pg = importlib.util.module_from_spec(_spec)
sys.modules["pr_gate"] = pg
_spec.loader.exec_module(pg)


def _fixture(name):
    with open(os.path.join(FIX, name)) as f:
        return json.load(f)


def _g(cwd, *args):
    cmd = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false", *args]
    return subprocess.run(cmd, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


class Repo:
    """A bare origin with main and refs/pull/7/head, and a clone the gate runs in."""

    def __init__(self, tmp_path):
        self.origin = tmp_path / "origin.git"
        self.work = tmp_path / "work"
        self.clone = tmp_path / "clone"
        _g(tmp_path, "init", "-q", "--bare", "-b", "main", str(self.origin))
        _g(tmp_path, "init", "-q", "-b", "main", str(self.work))
        _g(self.work, "remote", "add", "origin", str(self.origin))
        self.write("f.txt", "one\ntwo\nthree\n")
        self.write("g.txt", "g\n")
        _g(self.work, "add", ".")
        _g(self.work, "commit", "-q", "-m", "base")
        _g(self.work, "push", "-q", "origin", "main")
        _g(self.work, "checkout", "-q", "-b", "feature")
        self.write("f.txt", "one\nTWO\nthree\n")
        _g(self.work, "commit", "-q", "-am", "feature: change f")
        self.reviewed = self.push_pr()
        _g(tmp_path, "clone", "-q", str(self.origin), str(self.clone))

    def write(self, name, text):
        (self.work / name).write_text(text)

    def push_pr(self):
        _g(self.work, "push", "-q", "-f", "origin", "HEAD:refs/pull/7/head")
        return _g(self.work, "rev-parse", "HEAD")

    def advance_main(self, name, text):
        _g(self.work, "checkout", "-q", "main")
        self.write(name, text)
        _g(self.work, "commit", "-q", "-am", f"main: {name}")
        _g(self.work, "push", "-q", "origin", "main")
        _g(self.work, "checkout", "-q", "feature")


class FakeShell(pg.Shell):
    """Real git in the clone; gh answered from recorded JSON."""

    def __init__(self, cwd, head, runs="check_runs_deep_success.json", labels=("deep-ci",), **pr):
        super().__init__(str(cwd))
        self.pr = _fixture("pr_view_315.json")
        self.pr.update(headRefOid=head, state="OPEN", isDraft=True, title="A change", body="", files=[])
        self.pr["labels"] = [{"name": n} for n in labels]
        self.pr.update(pr)
        self.runs = _fixture(runs)
        self.gh_calls = []
        self.merged = False
        self.dep_states = {}

    def run(self, cmd):
        if cmd == ["git", "remote", "get-url", "origin"]:
            return 0, f"git@{pg.HOST}:{pg.REPO}.git"
        if cmd[0] != "gh":
            return super().run(cmd)
        self.gh_calls.append(cmd)
        if cmd[1] == "pr":
            assert cmd[4:6] == ["--repo", pg.GH_REPO]
        else:
            assert cmd[2].startswith(f"repos/{pg.REPO}/")
            assert cmd[3:] == ["--hostname", pg.HOST, "--method", "GET"]
        if cmd[1:3] == ["pr", "view"] and cmd[-1] == "state,mergeCommit":
            return 0, json.dumps({"state": "MERGED" if self.merged else "OPEN", "mergeCommit": {"oid": "f" * 40}})
        if cmd[1:3] == ["pr", "view"] and cmd[-1] == "state":
            return 0, json.dumps({"state": self.dep_states.get(int(cmd[3]), "OPEN")})
        if cmd[1:3] == ["pr", "view"]:
            return 0, json.dumps(self.pr)
        if cmd[1] == "api" and "/check-runs" in cmd[2]:
            return 0, json.dumps(self.runs)
        if cmd[1] == "api" and "/actions/jobs/" in cmd[2]:
            return 0, json.dumps(_fixture("job_failure.json"))
        if cmd[1:3] == ["pr", "ready"]:
            return 0, ""
        if cmd[1:3] == ["pr", "merge"]:
            self.merged = True
            return 0, ""
        raise AssertionError(f"unexpected gh call {cmd}")


# ---------------------------------------------------------------------------------------------
# Pure checks on recorded data
# ---------------------------------------------------------------------------------------------


def test_ci_all_green_with_deep():
    ci = pg.evaluate_ci(_fixture("check_runs_deep_success.json")["check_runs"], deep=True)
    assert not ci.failed and not ci.pending and not ci.problems
    assert "Rust deep SUCCESS 13m" in ci.line and "Python deep SUCCESS 25m" in ci.line


def test_ci_failure_and_skipped_deep():
    runs = _fixture("check_runs_failure.json")["check_runs"]
    ci = pg.evaluate_ci(runs, deep=False)
    assert [s for s, _ in ci.failed] == ["Lint", "Python"]
    ci = pg.evaluate_ci(runs, deep=True)  # labelled, but the deep jobs were skipped
    assert [s for s, _ in ci.failed] == ["Lint", "Python", "Rust deep", "Python deep"]


def test_ci_deep_too_short_and_pending_and_reruns():
    runs = copy.deepcopy(_fixture("check_runs_deep_success.json")["check_runs"])
    for c in runs:
        if c["name"] == "Python tests, deep":
            c["completed_at"] = c["started_at"]
        if c["name"] == "Rust tests (scheduler_rs)":
            rerun = dict(c, id=c["id"] + 1, status="in_progress", conclusion=None, completed_at=None)
    runs.append(rerun)
    ci = pg.evaluate_ci(runs, deep=True)
    assert ci.pending == ["Rust"]
    assert ci.problems and "did not really run" in ci.problems[0]


def test_markers_merge_commit_and_dependencies():
    assert pg.markers("[do not merge without user review] X", "", [])
    assert pg.markers("X", "WIP: still writing", [])
    assert pg.markers("X", "", ["do-not-merge"])
    assert not pg.markers("Merge shepherd notes", "Reviewed and merged elsewhere", [])
    assert pg.needs_merge_commit("Reformat subset B2", [])
    assert pg.needs_merge_commit("X", [".format-pending", "a.rs"])
    assert not pg.needs_merge_commit("X", ["a.rs"])
    assert pg.dependencies("Depends on #300; stacked on #301. Fixes #5. after #12", 301) == [12, 300]


# ---------------------------------------------------------------------------------------------
# The gate end to end (real git, recorded gh)
# ---------------------------------------------------------------------------------------------


def test_gate_pass(tmp_path):
    repo = Repo(tmp_path)
    report = pg.gate(FakeShell(repo.clone, repo.reviewed), 7, repo.reviewed)
    assert report.verdict == "PASS", report.text()
    text = report.text()
    assert "merge clean onto origin/main" in text and f"reviewed {repo.reviewed[:8]} = head" in text
    assert text.splitlines()[-1].startswith("GATE PASS (mechanics only")
    assert len(text.splitlines()) <= 10


def test_gate_fail_reasons(tmp_path):
    repo = Repo(tmp_path)
    sh = FakeShell(
        repo.clone, repo.reviewed, runs="check_runs_failure.json", labels=(),
        baseRefName="feat/x", title="[do not merge] X", body="Depends on #12",
    )  # fmt: skip
    sh.dep_states = {12: "OPEN"}
    report = pg.gate(sh, 7)
    last = report.text().splitlines()[-1]
    assert report.verdict == "FAIL"
    for part in ("base is feat/x", "CI Lint failed at step", "do-not-merge marker", "depends on #12"):
        assert part in last
    assert "CI Python failed at step 'Z3 proofs'" in last


def test_gate_conflict(tmp_path):
    repo = Repo(tmp_path)
    repo.advance_main("f.txt", "one\n2\nthree\n")
    report = pg.gate(FakeShell(repo.clone, repo.reviewed), 7)
    assert report.verdict == "FAIL"
    assert "merge CONFLICTS onto origin/main" in report.text() and "f.txt" in report.text()


def test_gate_wait_when_ci_pending(tmp_path):
    repo = Repo(tmp_path)
    sh = FakeShell(repo.clone, repo.reviewed)
    for c in sh.runs["check_runs"]:
        if c["name"] == "Python tests, proofs, kernel builds":
            c.update(status="in_progress", conclusion=None, completed_at=None)
    report = pg.gate(sh, 7)
    assert report.verdict == "WAIT" and report.text().endswith("GATE WAIT: Python")


def test_review_delta_pure_rebase_and_changed(tmp_path):
    repo = Repo(tmp_path)
    repo.advance_main("g.txt", "g2\n")
    _g(repo.work, "rebase", "-q", "main")
    rebased = repo.push_pr()
    sh = FakeShell(repo.clone, rebased)
    report = pg.gate(sh, 7, repo.reviewed)
    assert report.verdict == "PASS" and report.rebase_pure
    assert "pure rebase of reviewed" in report.text()
    code, message = pg.do_merge(sh, 7, report, repo.reviewed)
    assert code == 1 and "reviewer verdict is for" in message
    assert not sh.merged
    # A further change beyond the reviewed diff is listed by file.
    repo.write("h.txt", "new\n")
    _g(repo.work, "add", "h.txt")
    _g(repo.work, "commit", "-q", "-m", "more")
    changed = repo.push_pr()
    report = pg.gate(FakeShell(repo.clone, changed), 7, repo.reviewed)
    assert report.rebase_pure is False
    assert "changed since reviewed" in report.text() and "h.txt (+1/-0)" in report.text()
    assert "g.txt" not in report.lines[-1]  # main's change, arrived by rebase, is not listed


def test_merge_guards_and_command(tmp_path, capsys):
    repo = Repo(tmp_path)
    with pytest.raises(SystemExit):
        pg.main(["7", "--merge"], sh=FakeShell(repo.clone, repo.reviewed))
    # A verdict for another commit that is not a pure rebase: refused, nothing merged.
    repo.write("h.txt", "new\n")
    _g(repo.work, "add", "h.txt")
    _g(repo.work, "commit", "-q", "-m", "more")
    head = repo.push_pr()
    sh = FakeShell(repo.clone, head)
    assert pg.main(["7", "--merge", "--reviewer-verdict-for", repo.reviewed], sh=sh) == 1
    assert "NOT MERGED: reviewer verdict is for" in capsys.readouterr().out
    assert not sh.merged
    # The verdict is for the head: ready, then a squash merge pinned to the head.
    sh = FakeShell(repo.clone, head)
    assert pg.main(["7", "--merge", "--reviewer-verdict-for", head], sh=sh) == 0
    assert f"MERGED #7 {head[:8]} -> ffffffff (squash)" in capsys.readouterr().out
    merge = [c for c in sh.gh_calls if c[1:3] == ["pr", "merge"]][0]
    assert merge == ["gh", "pr", "merge", "7", "--repo", pg.GH_REPO, "--squash", "--match-head-commit", head]
    assert ["gh", "pr", "ready", "7", "--repo", pg.GH_REPO] in sh.gh_calls
    # A reformat PR lands as a merge commit.
    sh = FakeShell(repo.clone, head, files=[{"path": ".format-pending"}])
    assert pg.main(["7", "--merge", "--reviewer-verdict-for", head], sh=sh) == 0
    assert [c for c in sh.gh_calls if c[1:3] == ["pr", "merge"]][0][6] == "--merge"


def test_wait_polls_until_settled(tmp_path, capsys):
    repo = Repo(tmp_path)
    sh = FakeShell(repo.clone, repo.reviewed)
    target = [c for c in sh.runs["check_runs"] if c["name"] == "Rust tests (scheduler_rs)"][0]
    saved = dict(target)
    target.update(status="queued", conclusion=None, completed_at=None)
    sleeps = []

    def sleep(seconds):
        sleeps.append(seconds)
        target.update(saved)

    assert pg.main(["7", "--wait", "--interval", "5"], sh=sh, sleep=sleep) == 0
    assert sleeps == [60]  # the interval is never below 60 s
    out = capsys.readouterr().out
    assert out.count("GATE") == 1 and "GATE PASS" in out


def test_wrong_origin_fails_before_github_calls(tmp_path):
    sh = pg.Shell(str(Repo(tmp_path).clone))
    with pytest.raises(RuntimeError, match="origin must fetch"):
        pg.gate(sh, 7)


def test_non_actions_check_cannot_supply_required_ci():
    runs = _fixture("check_runs_deep_success.json")["check_runs"]
    lint = next(run for run in runs if run["name"] == pg.REQUIRED["Lint"])
    lint["app"] = {"slug": "third-party"}
    ci = pg.evaluate_ci(runs, deep=False)
    assert ci.pending == ["Lint (not started)"]


def test_merge_refuses_changed_metadata(tmp_path):
    repo = Repo(tmp_path)
    sh = FakeShell(repo.clone, repo.reviewed)
    report = pg.gate(sh, 7)
    sh.pr["labels"].append({"name": "do-not-merge"})
    code, message = pg.do_merge(sh, 7, report, repo.reviewed)
    assert code == 1 and "metadata changed" in message
    assert not any(call[2] == "ready" for call in sh.gh_calls if call[1] == "pr")
