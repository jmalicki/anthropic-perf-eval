---
name: use-pr-gate
description: Check the merge gate of a pull request in one command - exact head SHA, draft/ready, base main, required CI jobs on that head (deep jobs really ran when labelled deep-ci), clean merge onto current origin/main, do-not-merge markers, unmerged dependencies, squash vs merge commit for reformat PRs, and whether the head is a pure rebase of the reviewed head - with a one-line GATE PASS / FAIL / WAIT verdict; wait for CI to settle; merge only with an independent reviewer's verdict for the head. Use instead of gh pr checks polling, hand-run merge-tree and range-diff, or inline merge one-liners. It does not review.
---

# PR merge gate

**Module:** `scripts/pr_gate.py`. Run it from any checkout of the repo (it fetches `refs/remotes/pr/N` and `origin/main`; the working tree is not touched).

## How to run

```bash
uv run python scripts/pr_gate.py 326                              # the gate, at most ~10 lines
uv run python scripts/pr_gate.py 326 --reviewed-head 0883f242      # + pure rebase of the reviewed head, or files changed beyond it
uv run python scripts/pr_gate.py 326 --wait                        # block until CI settles (run_in_background), print once
uv run python scripts/pr_gate.py 326 --merge --reviewer-verdict-for <sha>   # merge after PASS
```

Exit status: 0 PASS, 1 FAIL (or merge refused), 3 WAIT. `--wait` polls every `--interval` seconds (never below 60) for at most `--timeout` minutes.

## What it checks

| Line | Check |
|---|---|
| `#N head <sha> (<branch>) DRAFT/ready, base B, state` | base must be `main` (a stacked PR waits for its base); state must be open |
| `CI ...` | Lint, Rust tests, Python tests: the latest run of each on the exact head SHA. With the `deep-ci` label, the two deep jobs must be SUCCESS and have run for at least 2 minutes (a skipped or repeated result fails). A failed job names its failed step |
| `merge clean / CONFLICTS onto origin/main <sha>` | `git merge-tree --write-tree` of the fetched PR head onto current origin/main; conflicting files listed |
| `markers ... deps ... land as ...` | do-not-merge / DNM / WIP in title, body or labels; "depends on / stacked on / after #N" PRs must be merged; PRs that touch `.format-pending` or `.git-blame-ignore-revs` (or say reformat) must land as a merge commit, others squash |
| `reviewed X = head` / `pure rebase of reviewed X` / `changed since reviewed X: files` | with `--reviewed-head`: range-diff of the reviewed commits against the head's; if not identical, the files whose patch differs (line numbers ignored, so main's changes brought in by a rebase are not listed) |
| `GATE PASS (mechanics only...)` / `GATE FAIL: reasons` / `GATE WAIT: pending` | the verdict |

## Merging

`--merge` runs only after PASS and only with `--reviewer-verdict-for SHA`: the head the independent reviewer gave SAFE TO MERGE. Pass the full current head SHA. A new head requires an updated independent verdict. The gate pins its GitHub operations to `github.com/jmalicki/anthropic-perf-eval` and checks the checkout's fetch origin. It runs `gh pr ready` if draft, then `gh pr merge N --squash|--merge --match-head-commit <head>`, and prints `MERGED #N <head> -> <merge commit>`. It never passes `--delete-branch` or `--admin`.

The script never reviews. A PASS says the mechanics hold. It does not say the change is correct, and it cannot replace the independent reviewer.
