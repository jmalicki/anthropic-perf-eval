"""Compact read-only handoff for this project. Python 3.10+, no build required.

python3 scripts/project_snapshot.py --live
python3 scripts/project_snapshot.py --live --json > /tmp/ape-before.json
python3 scripts/project_snapshot.py --live --since /tmp/ape-before.json

Offline uses cached Git refs. --live reads GitHub and origin without fetching.
JSON contains local paths. No result authorizes removal of a worktree.
"""

import argparse
import collections
import gzip
import hashlib
import json
import re
import subprocess
from pathlib import Path

REPO = "jmalicki/anthropic-perf-eval"
CACHE = {".venv", ".pytest_cache", ".ruff_cache", "__pycache__", ".mypy_cache", ".hypothesis"}
LIMIT = 1000


def run(*args, cwd=None):
    return subprocess.check_output(args, cwd=cwd).decode(errors="surrogateescape")


def git(*args, cwd=None):
    return run("git", "--no-optional-locks", *args, cwd=cwd)


def remote(live):
    if not live:
        lines = git("for-each-ref", "--format=%(objectname) %(refname:strip=3)", "refs/remotes/origin").splitlines()
        return {b: h for h, b in map(str.split, lines) if b != "HEAD"}, []
    url = git("remote", "get-url", "origin").strip().removesuffix(".git")
    if url not in {f"git@github.com:{REPO}", f"https://github.com/{REPO}", f"ssh://git@github.com/{REPO}"}:
        raise SystemExit("Unexpected origin. Check the selected repository before querying GitHub.")
    refs = git("ls-remote", "--heads", "origin").splitlines()
    fields = "number,state,headRefName,headRefOid,isDraft,isCrossRepository,title,baseRefName"
    prs = json.loads(
        run(
            "gh",
            "pr",
            "list",
            "--repo",
            "github.com/" + REPO,
            "--state",
            "all",
            "--limit",
            str(LIMIT),
            "--json",
            fields,
        )
    )
    return {b.removeprefix("refs/heads/"): h for h, b in map(str.split, refs)}, prs


def coverage(refs):
    tips = sorted(set(refs.values()))
    if not tips:
        raise SystemExit("No origin branches found.")
    check = subprocess.check_output(
        ["git", "cat-file", "--batch-check=%(objecttype)"], input="".join(h + "\n" for h in tips).encode()
    ).splitlines()
    known = [h for h, kind in zip(tips, check) if kind == b"commit"]
    complete = len(known) == len(tips) and git("rev-parse", "--is-shallow-repository").strip() == "false"
    return set(git("rev-list", *known).splitlines()) if known else set(), complete


def inspect_files(path):
    # Keep build/: several experiments put irreplaceable reports under it.
    raw = git("-c", "status.renames=false", "status", "--porcelain=v1", "-z", "--ignored", "-unormal", cwd=path)
    changes, ignored = [], []
    for item in raw.split("\0"):
        if not item:
            continue
        name = item[3:]
        if item[:2] == "!!":
            if set(Path(name).parts) & CACHE or name.startswith(
                ("scheduler_rs/target/", ".claude/worktrees/_shared_cargo_target/")
            ):
                continue
            ignored.append(name)
        else:
            changes.append(item)
    return sorted(changes), sorted(ignored)


def worktrees(refs, prs):
    reachable, complete = coverage(refs)
    common = Path(git("rev-parse", "--path-format=absolute", "--git-common-dir").strip()).resolve()
    result: dict[str, dict] = {}
    for entry in git("worktree", "list", "--porcelain", "-z").split("\0\0"):
        if not entry:
            continue
        data = {s.partition(" ")[0]: s.partition(" ")[2] for s in entry.split("\0")}
        path, head = data["worktree"], data.get("HEAD")
        if not head:
            result[path] = {"state": "no HEAD"}
            continue
        branch = data.get("branch", "").removeprefix("refs/heads/")
        row = result[path] = {
            "head": head,
            "branch": branch,
            "locked": data.get("locked"),
            "date": git("show", "-s", "--format=%cs", head).strip(),
            "origin_tip": refs.get(branch),
            "reachable": True if head in reachable else False if complete else None,
        }
        row["prs"] = {
            str(pr["number"]): [pr["state"], pr["headRefOid"] == head]
            for pr in prs
            if pr["headRefOid"] == head or (branch and not pr["isCrossRepository"] and pr["headRefName"] == branch)
        }
        if not branch:
            row["holders"] = git(
                "for-each-ref", "--format=%(refname:short)", "--contains", head, "refs/heads", "refs/tags"
            ).splitlines()[:3]
        if not Path(path).is_dir():
            row["state"] = "missing"
            continue
        actual = git("rev-parse", "--path-format=absolute", "--git-common-dir", cwd=path).strip()
        if Path(actual).resolve() != common or Path(git("rev-parse", "--show-toplevel", cwd=path).strip()) != Path(
            path
        ):
            row["state"] = "wrong checkout"
            continue
        row["changes"], row["ignored"] = inspect_files(path)
        row["state"] = "dirty" if row["changes"] else "clean"
    return result


def pins(base):
    # Read committed objects without importing or executing checkout code.
    names = git("ls-tree", "-r", "--name-only", base, "tests").splitlines()
    pins = {}
    for name in names:
        if re.fullmatch(r"tests/test_\d+_pin\.py", name):
            for key, digest in re.findall(
                r'^([A-Z0-9_]+) = "([a-f0-9]{64})"$', git("show", base + ":" + name), re.MULTILINE
            ):
                pins[name + "/" + key] = digest
    # Cross-check the archived tape against its pin, without claiming simulator validation.
    for path in git("ls-tree", "-r", "--name-only", base, "docs/research").splitlines():
        m = re.fullmatch(r"docs/research/packed-pooled-(\d+)/kernel.json.gz", path)
        if m and f"tests/test_{m[1]}_pin.py/KERNEL_{m[1]}" in pins:
            raw = subprocess.check_output(["git", "show", base + ":" + path])
            kernel = json.loads(gzip.decompress(raw))
            instrs = kernel["instrs"] if isinstance(kernel, dict) else kernel
            digest = hashlib.sha256(json.dumps(instrs, separators=(",", ":")).encode()).hexdigest()
            if digest != pins[f"tests/test_{m[1]}_pin.py/KERNEL_{m[1]}"]:
                raise SystemExit(f"Instruction digest mismatch: {path}")
    return pins


def snapshot(live):
    refs, prs = remote(live)
    base = git("rev-parse", "--verify", "refs/remotes/origin/main^{commit}").strip()
    return {
        "source": "live" if live else "cached",
        "main": base,
        "origin_main": refs.get("main"),
        "main_subject": git("show", "-s", "--format=%s", base).strip(),
        "divergence": git("rev-list", "--left-right", "--count", "HEAD..." + base).split(),
        "pins": pins(base),
        "open": {str(p["number"]): p for p in prs if p["state"] == "OPEN"},
        "pr_limit_hit": len(prs) == LIMIT,
        "worktrees": worktrees(refs, prs),
    }


def report(data, old, verbose):
    a, b = data["divergence"]
    print(f"origin/main {data['main'][:10]} {data['main_subject']} | HEAD +{a} -{b} | {data['source']}")
    if data["main"] != data["origin_main"]:
        print("Remote main differs from local origin/main. Fetch before relying on local pins or divergence.")
    if data["pr_limit_hit"]:
        print(f"PR history truncated at {LIMIT}. Missing matches are inconclusive.")
    if data["source"] == "cached":
        print("Cached refs may be stale. PRs not queried.")
    if old.get("pins") != data["pins"]:
        print("Recorded digests:", " ".join(k.split("/")[-1] + "=" + v[:10] for k, v in data["pins"].items()))
    for key, pr in data["open"].items():
        if old.get("open", {}).get(key) != pr:
            print(f"#{key}", "draft" if pr["isDraft"] else "open", pr["headRefOid"][:9], pr["title"])
    for key in sorted(old.get("open", {}).keys() - data["open"].keys()):
        print(f"#{key} no longer listed as open")
    trees = data["worktrees"]
    print(
        len(trees),
        "worktrees",
        dict(collections.Counter(t["state"] for t in trees.values())),
        "| ignored paths outside caches",
        sum(bool(t.get("ignored")) for t in trees.values()),
        "| unreachable",
        sum(t.get("reachable") is False for t in trees.values()),
        "| unknown",
        sum(t.get("reachable") is None for t in trees.values()),
    )
    for path, row in trees.items():
        prior = old.get("worktrees", {}).get(path, {})
        if old and prior == row:
            continue
        if not verbose and not old and (row.get("branch") or row.get("holders") or row["state"] == "missing"):
            continue
        print(
            path,
            row["state"],
            row.get("branch") or "detached",
            row.get("head", "")[:10],
            row.get("date", ""),
            "locked" if row.get("locked") is not None else "",
            "reachable",
            row.get("reachable"),
            "ignored",
            len(row.get("ignored", [])),
            "PR(state,exact)",
            row.get("prs", {}),
        )
        if prior:
            print("  changed fields", sorted(k for k in prior.keys() | row.keys() if prior.get(k) != row.get(k)))
            for field in ("changes", "ignored"):
                diff = sorted(set(prior.get(field, [])) ^ set(row.get(field, [])))
                if diff:
                    print(" ", field, len(diff), "changed entries", diff[:4])
    for path in sorted(old.get("worktrees", {}).keys() - trees.keys()):
        print("No longer registered", path)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--live", action="store_true", help="read live origin branches and PRs in every state")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--json", action="store_true", help="full machine-readable snapshot including file names")
    mode.add_argument("--since", type=Path, help="show metadata and path-list changes from a previous JSON snapshot")
    mode.add_argument("--all", action="store_true", help="list every worktree")
    args = parser.parse_args()
    old = json.loads(args.since.read_text()) if args.since else {}
    if old and old["source"] != ("live" if args.live else "cached"):
        parser.error("compare snapshots taken with the same --live setting")
    data = snapshot(args.live)
    if args.json:
        print(json.dumps(data, indent=2, sort_keys=True))
    else:
        report(data, old, args.all)


if __name__ == "__main__":
    main()
