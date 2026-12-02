#!/usr/bin/env python3
"""The merge gate for one pull request, checked mechanically, in at most ~10 lines.

    scripts/pr_gate.py N [--reviewed-head SHA] [--wait] [--merge --reviewer-verdict-for SHA]

It checks, on the PR's exact head commit:
  * head SHA, draft or ready, base branch (must be `main`: stacked PRs wait for their base);
  * CI per required job on that SHA (Lint, Rust tests, Python tests; the latest run of each
    name). With the `deep-ci` label the deep jobs must have run (not skipped, at least
    DEEP_MIN_SECONDS long) and passed. A failed job names its failed step;
  * a clean merge onto current origin/main (`git fetch origin '+pull/N/head:refs/remotes/pr/N'`,
    then `git merge-tree --write-tree`), else the conflicting files;
  * do-not-merge markers in the title, body or labels, and PRs the body says it depends on
    ("depends on #N", "stacked on #N", "after #N") that are not merged;
  * whether it must land as a merge commit rather than a squash: PRs that touch
    `.format-pending` or `.git-blame-ignore-revs`, or whose title says reformat, because the
    reformat commit's SHA is what `.git-blame-ignore-revs` lists;
  * with --reviewed-head SHA: whether the commits since that head are a pure rebase (every
    commit identical under `git range-diff`) or which files changed beyond the reviewed diff
    (per-file patch compared with line numbers ignored, so changes that come from main via a
    rebase are not listed).

The last line is the verdict: `GATE PASS`, `GATE FAIL: <reasons>` or `GATE WAIT: <pending>`
(exit status 0, 1, 3).

THIS SCRIPT DOES NOT REVIEW. It checks the mechanics of the gate only. Whether the change is
correct comes from an independent reviewer agent (not the author, not the shepherd), and no
output of this script replaces that verdict.

--wait     block until no required check is pending (polls every --interval seconds, at least
           60), then print the verdict once. Meant for `run_in_background`.
--merge    merge, only if the gate passes and --reviewer-verdict-for names the reviewer's
           SAFE TO MERGE head: it must equal the current head. Runs
           `gh pr ready` (if draft) and `gh pr merge N --squash|--merge --match-head-commit
           <head>`; never --delete-branch, never --admin. Prints `MERGED #N <head> -> <merge commit>`.

Run from any checkout of the repository (git refs are fetched into it; the working tree is
not touched). `--repo-dir` names another checkout.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime

HOST = "github.com"
REPO = "jmalicki/anthropic-perf-eval"
GH_REPO = f"{HOST}/{REPO}"
ORIGIN_URLS = {f"https://{GH_REPO}", f"ssh://git@{GH_REPO}", f"git@{HOST}:{REPO}"}

REQUIRED = {
    "Lint": "Lint (ruff, ty, format)",
    "Rust": "Rust tests (scheduler_rs)",
    "Python": "Python tests, proofs, kernel builds",
}
DEEP = {"Rust deep": "Rust tests, deep (scheduler_rs)", "Python deep": "Python tests, deep"}
DEEP_LABEL = "deep-ci"
DEEP_MIN_SECONDS = 120
CI_APP = "github-actions"
PR_FIELDS = "number,title,body,isDraft,baseRefName,headRefName,headRefOid,labels,state,files"
MARKER_RE = re.compile(r"do[\s_-]*not[\s_-]*merge|don'?t[\s_-]*merge|\bDNM\b|\bWIP\b", re.IGNORECASE)
MARKER_LABELS = {"do-not-merge", "do not merge", "wip", "blocked"}
DEPENDS_RE = re.compile(r"(?:depends on|stacked on|on top of|after|requires)\s+#(\d+)", re.IGNORECASE)
MERGE_COMMIT_FILES = {".format-pending", ".git-blame-ignore-revs"}
REFORMAT_RE = re.compile(r"\breformat", re.IGNORECASE)
NOT_A_REVIEW = "mechanics only: the review verdict must come from an independent reviewer"


class Shell:
    """Runs git and gh in the repository directory. Tests replace it with recorded output."""

    def __init__(self, cwd: str):
        self.cwd = cwd

    def run(self, cmd: list[str]) -> tuple[int, str]:
        p = subprocess.run(cmd, cwd=self.cwd, capture_output=True, text=True)
        return p.returncode, p.stdout if p.returncode == 0 else p.stdout + p.stderr

    def pr_command(self, operation: str, number: int, *args: str) -> list[str]:
        return ["gh", "pr", operation, str(number), "--repo", GH_REPO, *args]

    def api(self, endpoint: str):
        return self.json(["gh", "api", f"repos/{REPO}/{endpoint}", "--hostname", HOST, "--method", "GET"])

    def json(self, cmd: list[str]):
        code, out = self.run(cmd)
        if code != 0:
            raise RuntimeError(f"{' '.join(cmd[:4])}...: {out.strip()[:200]}")
        return json.loads(out)


def _seconds(start: str | None, end: str | None) -> float | None:
    if not start or not end:
        return None
    started = datetime.fromisoformat(start.replace("Z", "+00:00"))
    completed = datetime.fromisoformat(end.replace("Z", "+00:00"))
    return (completed - started).total_seconds()


def _dur(seconds: float | None) -> str:
    if seconds is None:
        return ""
    return f" {int(seconds) // 60}m" if seconds >= 60 else f" {int(seconds)}s"


def latest_runs(check_runs: list[dict]) -> dict[str, dict]:
    """The latest GitHub Actions check run per name (re-runs get a larger id)."""
    out: dict[str, dict] = {}
    for c in check_runs:
        if (c.get("app") or {}).get("slug") != CI_APP:
            continue
        if c["name"] not in out or c["id"] > out[c["name"]]["id"]:
            out[c["name"]] = c
    return out


@dataclass
class CiResult:
    line: str
    failed: list[tuple[str, int]] = field(default_factory=list)  # (short name, job id)
    pending: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


def evaluate_ci(check_runs: list[dict], deep: bool) -> CiResult:
    runs = latest_runs(check_runs)
    res = CiResult(line="")
    parts = []
    wanted = dict(REQUIRED, **(DEEP if deep else {}))
    for short, name in wanted.items():
        c = runs.get(name)
        if c is None:
            res.pending.append(f"{short} (not started)")
            parts.append(f"{short} --")
            continue
        if c["status"] != "completed":
            res.pending.append(short)
            parts.append(f"{short} {c['status']}")
            continue
        secs = _seconds(c.get("started_at"), c.get("completed_at"))
        concl = (c.get("conclusion") or "").lower()
        parts.append(f"{short} {concl.upper()}{_dur(secs)}")
        if concl != "success":
            res.failed.append((short, c["id"]))
        elif short in DEEP and (secs is None or secs < DEEP_MIN_SECONDS):
            res.problems.append(f"{short} passed in {int(secs or 0)}s: did not really run")
    if not deep:
        parts.append("deep: not labelled")
    res.line = "CI   " + " | ".join(parts)
    return res


def failed_step(sh: Shell, job_id: int) -> str:
    try:
        job = sh.api(f"actions/jobs/{job_id}")
    except (RuntimeError, ValueError):
        return "?"
    steps = [s["name"] for s in job.get("steps", []) if (s.get("conclusion") or "") == "failure"]
    return steps[0] if steps else "?"


def markers(title: str, body: str, labels: list[str]) -> list[str]:
    found = []
    for where, text in (("title", title), ("body", body)):
        m = MARKER_RE.search(text or "")
        if m:
            found.append(f"{where}: {m.group(0)!r}")
    found += [f"label {lb!r}" for lb in labels if lb.lower() in MARKER_LABELS]
    return found


def needs_merge_commit(title: str, files: list[str]) -> bool:
    return bool(REFORMAT_RE.search(title or "")) or any(f in MERGE_COMMIT_FILES for f in files)


def dependencies(body: str, number: int) -> list[int]:
    return sorted({int(n) for n in DEPENDS_RE.findall(body or "") if int(n) != number})


def _normalised_patch(text: str) -> list[str]:
    """A file's patch without index lines and hunk line numbers (so rebases compare equal)."""
    out = []
    for line in text.splitlines():
        if line.startswith("index "):
            continue
        if line.startswith("@@"):
            out.append("@@" + line.split("@@")[-1] if line.count("@@") >= 2 else "@@")
            continue
        out.append(line)
    return out


def review_delta(sh: Shell, reviewed: str, head: str) -> tuple[str, bool]:
    """(one line, pure) describing head against the reviewed head; pure = reviewed change unchanged."""
    if not re.fullmatch(r"[a-fA-F0-9]{7,40}", reviewed):
        return "reviewed head must be a commit SHA", False
    code, full = sh.run(["git", "rev-parse", "--verify", "--quiet", f"{reviewed}^{{commit}}"])
    if code != 0:
        sh.run(["git", "fetch", "-q", "origin", reviewed])
        code, full = sh.run(["git", "rev-parse", "--verify", "--quiet", f"{reviewed}^{{commit}}"])
        if code != 0:
            return f"reviewed {reviewed[:8]}: commit not found (fetch failed)", False
    reviewed = full.strip()
    if reviewed == head:
        return f"reviewed {reviewed[:8]} = head", True
    _, mb_old = sh.run(["git", "merge-base", "origin/main", reviewed])
    _, mb_new = sh.run(["git", "merge-base", "origin/main", head])
    mb_old, mb_new = mb_old.strip(), mb_new.strip()
    code, rd = sh.run(["git", "range-diff", "--no-color", f"{mb_old}..{reviewed}", f"{mb_new}..{head}"])
    rows = [r for r in rd.splitlines() if re.match(r"^\s*(\d+|-):\s+\S+\s+[=!<>]", r)]
    if code == 0 and rows and all(re.match(r"^\s*\d+:\s+\S+\s+=", r) for r in rows):
        return f"pure rebase of reviewed {reviewed[:8]} ({len(rows)} commit(s) identical)", True
    _, old_files = sh.run(["git", "diff", "--name-only", mb_old, reviewed])
    _, new_files = sh.run(["git", "diff", "--name-only", mb_new, head])
    changed = []
    for f in sorted(set(old_files.split()) | set(new_files.split())):
        _, a = sh.run(["git", "diff", mb_old, reviewed, "--", f])
        _, b = sh.run(["git", "diff", mb_new, head, "--", f])
        if _normalised_patch(a) != _normalised_patch(b):
            _, stat = sh.run(["git", "diff", "--numstat", reviewed, head, "--", f])
            nums = stat.split()[:2]
            changed.append(f"{f} (+{nums[0]}/-{nums[1]})" if len(nums) == 2 else f)
    if not changed:
        return f"since reviewed {reviewed[:8]}: same per-file changes, commits differ (squash/split)", True
    shown = ", ".join(changed[:6]) + (f", +{len(changed) - 6} more" if len(changed) > 6 else "")
    return f"changed since reviewed {reviewed[:8]}: {shown}", False


@dataclass
class Report:
    lines: list[str]
    verdict: str  # PASS, FAIL, WAIT
    reasons: list[str]
    head: str
    draft: bool
    merge_commit: bool
    rebase_pure: bool | None
    pr_snapshot: dict

    def text(self) -> str:
        last = "GATE PASS" if self.verdict == "PASS" else f"GATE {self.verdict}: " + "; ".join(self.reasons)
        if self.verdict == "PASS":
            last += f" ({NOT_A_REVIEW})"
        return "\n".join(self.lines + [last])


def gate(sh: Shell, number: int, reviewed_head: str | None = None) -> Report:
    code, origin = sh.run(["git", "remote", "get-url", "origin"])
    if code != 0 or origin.strip().removesuffix(".git") not in ORIGIN_URLS:
        raise RuntimeError(f"origin must fetch from {GH_REPO}")
    pr = sh.json(sh.pr_command("view", number, "--json", PR_FIELDS))
    head = pr["headRefOid"]
    labels = [lb["name"] for lb in pr.get("labels", [])]
    files = [f["path"] for f in pr.get("files", [])]
    fail: list[str] = []
    wait: list[str] = []
    lines = [
        f"#{number} head {head[:8]} ({pr['headRefName']}) {'DRAFT' if pr['isDraft'] else 'ready'}, "
        f"base {pr['baseRefName']}, {pr['state'].lower()}"
    ]
    if pr["state"] != "OPEN":
        fail.append(f"PR is {pr['state'].lower()}")
    if pr["baseRefName"] != "main":
        fail.append(f"base is {pr['baseRefName']}, not main (stacked: wait for the base PR)")

    runs = sh.api(f"commits/{head}/check-runs?per_page=100")
    ci = evaluate_ci(runs.get("check_runs", []), deep=DEEP_LABEL in labels)
    lines.append(ci.line)
    for short, job in ci.failed:
        fail.append(f"CI {short} failed at step {failed_step(sh, job)!r}")
    fail += ci.problems
    wait += ci.pending

    fetch_code, fetch_out = sh.run(
        ["git", "fetch", "-q", "origin", "+refs/heads/main:refs/remotes/origin/main",
         f"+refs/pull/{number}/head:refs/remotes/pr/{number}"]
    )  # fmt: skip
    if fetch_code != 0:
        fail.append(f"git fetch failed: {fetch_out.strip()[:120]}")
    else:
        _, fetched = sh.run(["git", "rev-parse", f"refs/remotes/pr/{number}"])
        _, main = sh.run(["git", "rev-parse", "origin/main"])
        if fetched.strip() != head:
            wait.append(f"head moved during the check ({fetched.strip()[:8]})")
        else:
            main = main.strip()
            code, out = sh.run(["git", "merge-tree", "--write-tree", "--name-only", main, head])
            if code == 0:
                lines.append(f"merge clean onto origin/main {main[:8]}")
            else:
                conflicted = [x for x in out.split("\n\n")[0].splitlines()[1:] if x.strip()]
                lines.append(f"merge CONFLICTS onto origin/main {main[:8]}: {', '.join(conflicted[:6]) or '?'}")
                fail.append("does not merge cleanly onto main (rebase)")

    found = markers(pr.get("title", ""), pr.get("body", ""), labels)
    if found:
        fail.append("do-not-merge marker (" + ", ".join(found) + ")")
    deps = dependencies(pr.get("body", ""), number)
    dep_state = []
    for d in deps:
        try:
            st = sh.json(sh.pr_command("view", d, "--json", "state"))["state"]
        except (RuntimeError, ValueError, KeyError):
            st = "UNKNOWN"
        dep_state.append(f"#{d} {st.lower()}")
        if st != "MERGED":
            fail.append(f"depends on #{d} ({st.lower()})")
    merge_commit = needs_merge_commit(pr.get("title", ""), files)
    lines.append(
        f"markers {'; '.join(found) or 'none'} | deps {', '.join(dep_state) or 'none'} | "
        f"land as {'MERGE COMMIT (reformat: blame-ignore SHA)' if merge_commit else 'squash'}"
    )

    pure = None
    if reviewed_head:
        line, pure = review_delta(sh, reviewed_head, head)
        lines.append(line)
    verdict = "FAIL" if fail else ("WAIT" if wait else "PASS")
    return Report(lines, verdict, fail or wait, head, pr["isDraft"], merge_commit, pure, pr)


def do_merge(sh: Shell, number: int, report: Report, verdict_for: str) -> tuple[int, str]:
    """Merge after a PASS and an independent verdict for the exact head."""
    if report.verdict != "PASS":
        return 1, "NOT MERGED: the gate did not pass"
    if verdict_for != report.head:
        return 1, f"NOT MERGED: reviewer verdict is for {verdict_for[:8]}, head {report.head[:8]}"
    try:
        current = sh.json(sh.pr_command("view", number, "--json", PR_FIELDS))
    except (RuntimeError, ValueError) as e:
        return 1, f"NOT MERGED: could not refresh the PR: {e}"
    if current != report.pr_snapshot:
        return 1, "NOT MERGED: PR metadata changed while checking the gate"
    if report.draft:
        code, out = sh.run(sh.pr_command("ready", number))
        if code != 0:
            return 1, f"NOT MERGED: gh pr ready failed: {out.strip()[:200]}"
    method = "--merge" if report.merge_commit else "--squash"
    code, out = sh.run(sh.pr_command("merge", number, method, "--match-head-commit", report.head))
    if code != 0:
        return 1, f"NOT MERGED: gh pr merge failed: {out.strip()[:200]}"
    st = sh.json(sh.pr_command("view", number, "--json", "state,mergeCommit"))
    merged = (st.get("mergeCommit") or {}).get("oid", "")
    if st.get("state") != "MERGED":
        return 1, f"NOT MERGED: state {st.get('state')} after gh pr merge"
    return 0, f"MERGED #{number} {report.head[:8]} -> {merged[:8]} ({method[2:]})"


EXIT = {"PASS": 0, "FAIL": 1, "WAIT": 3}


def main(argv: list[str], sh: Shell | None = None, sleep=time.sleep) -> int:
    p = argparse.ArgumentParser(
        prog="pr_gate.py",
        description="Mechanical merge gate for one PR. It does not review: " + NOT_A_REVIEW + ".",
    )
    p.add_argument("number", type=int)
    p.add_argument("--reviewed-head", help="head SHA the reviewer saw: is the current head a pure rebase of it?")
    p.add_argument("--wait", action="store_true", help="block until CI settles, then print the verdict once")
    p.add_argument("--interval", type=int, default=60, help="seconds between polls with --wait (minimum 60)")
    p.add_argument("--timeout", type=int, default=180, help="minutes --wait waits at most (then GATE WAIT)")
    p.add_argument("--merge", action="store_true", help="merge if the gate passes (needs --reviewer-verdict-for)")
    p.add_argument("--reviewer-verdict-for", help="head SHA of the independent reviewer's SAFE TO MERGE verdict")
    p.add_argument("--repo-dir", default=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    args = p.parse_args(argv)
    if args.merge and not args.reviewer_verdict_for:
        p.error("--merge needs --reviewer-verdict-for SHA (the head the independent reviewer passed)")
    sh = sh or Shell(args.repo_dir)
    interval = max(60, args.interval)
    deadline = time.time() + args.timeout * 60
    while True:
        try:
            report = gate(sh, args.number, args.reviewed_head)
        except RuntimeError as e:
            print(f"GATE FAIL: {e}")
            return 1
        if not (args.wait and report.verdict == "WAIT" and time.time() < deadline):
            break
        sleep(interval)
    print(report.text())
    if args.merge:
        code, line = do_merge(sh, args.number, report, args.reviewer_verdict_for)
        print(line)
        return code
    return EXIT[report.verdict]


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
