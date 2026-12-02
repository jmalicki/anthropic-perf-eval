---
name: use-build-slot
description: Take a machine-wide build slot (A, B) or the CP-SAT solver slot (S) before any Rust build, generator run, test suite or exported-model solve, by running the command under scripts/build_slot.py, which queues in FIFO order (coordinator priorities first), holds the slot exactly while the command runs and frees it when the command exits or dies. Use instead of asking the coordinator for a slot, and use `status` instead of ps/pgrep/uptime to see who is building.
---

# Build and solver slots

**Module:** `scripts/build_slot.py`. **State:** `~/.cache/anthropic-perf-eval/build-slots/` (lock files, queue, `ledger.jsonl`).

Slots: **A** and **B** for kernel builds and tests (Rust builds, `generate_ssa_kernel.py`, `./scripts/test.sh`, ladder runs), **S** for CP-SAT solves on exported models. At most two builds and one solve machine-wide.

## How to run

Run long commands with `run_in_background`: you are woken when the command exits, with no polling and no messages.

```bash
# from your worktree
uv run python scripts/build_slot.py run --slot any-build --who <name> --purpose "release build + 2r kernel" --minutes 10 -- \
    bash -c './scripts/build_scheduler_rs.sh --release && uv run generate_ssa_kernel.py --rounds 2 --use-greedy --validate -q'
uv run python scripts/build_slot.py run --slot S --who cpsat-search --purpose "r4b64 dtime 100" --minutes 20 -- uv run python solve.py m.pb
uv run python scripts/build_slot.py status        # holders (who, since, expected minutes, purpose, worktree), queue, processes, load
uv run python scripts/build_slot.py queue
uv run python scripts/build_slot.py leave --who <name>          # stop waiting (the waiting run exits 75)
uv run python scripts/build_slot.py prioritise <name> [--level N]   # coordinator only; --level 0 clears
```

`--slot any-build` takes whichever of A and B frees first. Chain several steps as one command (`-- bash -c 'build && run'`) so the slot is not lost between them. A nested `build_slot.py run` can reuse a compatible slot while its enclosing holder is present and the command has inherited the lock descriptor. Chain commands under the outer slot when a launcher closes inherited descriptors. Request a different slot after the outer command finishes.

## Output

One line on stderr when the slot is taken (`A acquired by w2 after 3m12s wait (expect 15m: ...) pid N`) and one on release (`A released by w2 after 14m03s, exit 0`); one `waiting for ...` line if you had to queue. The exit status is the command's (75 if you left the queue, 127 if the command could not start).

`status` prints, per slot, the holder, elapsed/expected minutes (`OVERRUN` past the estimate), start time, pid, worktree and purpose; the queue per slot (`*N` marks a priority); every build, generator, solver or test process by worktree, tagged `under A` or `NO SLOT`; slots that are held with no such process running; and the load average.

## Rules

- Never build, run the generator, a test suite or a solve outside a slot. Without one, run only second-scale Python.
- The coordinator orders the queue with `prioritise`. Workers do not hand slots to each other and do not message to ask for, acknowledge or release a slot.
- The lock decides who holds a slot: a crashed holder frees it automatically. No one needs to check the process list to reclaim it.
- Test slots (`scripts/test_slot.py`, taken by every `./scripts/test.sh` suite) are separate. A suite run inside a build slot takes a test slot too, always after the build slot, so the two cannot deadlock.
