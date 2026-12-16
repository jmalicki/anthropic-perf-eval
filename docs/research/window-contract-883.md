# Windowed CP-SAT contraction of the native 883 (`--window-contract`)

**Result:** 883 → 883. No window found a shorter schedule.
- Two start-up windows are proved locally optimal.
- The first start-up window leaves a gap of up to 4 cycles, and the tail window a gap of up to 1. Neither gap is closed at the agreed budget.

This is PR 5 of the research-passes plan: windowed CP-SAT on the compiler's own schedule, no whole-program solve, a fixed deterministic budget. Measured 2026-12-14 at height 10, batch 256, 16 rounds.

## What runs

`--window-contract` (CP-SAT path, off by default) replaces the whole-program solve. It uses the window machinery of `cpsat_scheduler/window.rs` and works in three steps:
1. **All-fixed check.** Every op is pinned and the full model is solved once, to confirm the warm start is a model solution.
2. **Windows.** The head windows run from cycle 0, then one tail window ending at the makespan. They are chained: each window starts from the schedule the previous ones improved.
   - Inside a window, ops are free, including their encodings: VALU shift, SelectChoice, ConstChoice, split lanes.
   - Ops before the window are pinned.
   - Ops after it move as one block, so the objective is how far that block moves earlier, or the makespan for the tail.
   - Alternative groups are not offered in this mode, the same as for the window probe.
3. **Full-model re-check.** If any window improved, the final schedule is checked once more on the full model with every op pinned, then lowered.

With `--window-contract`, `--window-contract-warm-start PATH` writes per-op cycles, shifted operations and the budget flag, then deliberately exits nonzero. It stops before section checks, CP-SAT, lowering and validation. To check the pinned warm start alone, omit the dump option and use `--window-contract-head 60:0 --window-contract-tail 0`.

Only the final CP-SAT build receives the window settings. Greedy incumbents for `--count-bounds` and `--cpsat-bound-stage`, layout comparisons and emit-only trials run without them. For `--packet-grandchild-cpsat-choice`, use `--packet-grandchild-cpsat-seed-bounded` or select a fixed bank plan. The deferred portfolio schedules several candidates and has no single solve to own the window report or warm-start dump.

The report separates `base_check_solve`, window `entries` and `rolling_check_solves` so each solve has its own deterministic effort and stop reason. Checks use one worker. The final pinned check runs only after an improvement.

## The warm start: the split-shift hint finding

The CP-SAT path's greedy drops split shifts unless `--cpsat-split-shift-hint` is given (CLAUDE.md). On the stage-1 883 plan, with its 30 address forms resolved from a greedy baseline:

| Path | Greedy → justified | Shifted (split) |
| --- | --- | --- |
| greedy-only (`--use-greedy`) | 917 → **883** | 904 (553) |
| CP-SAT path, `--cpsat-greedy-bounds policy-only` | 958 → **901** | 801 (0) |
| CP-SAT path, policy-only and `--cpsat-split-shift-hint` | 917 → **883**, every op at the same cycle | 904 (553) |

So by default the CP-SAT path starts this plan 18 cycles behind the greedy-only kernel. A first measurement had shown 907 cycles and 2 fewer ops. That was an artifact of the harness, not the compiler: the address-encoding resolution in `greedy_neighbourhood` builds its baseline with the arm's own options, so the baseline hit the warm-start stop and carried no address forms.

## Measurements

Runs used the 883 plan, `--cpsat-greedy-bounds policy-only` and `--cpsat-split-shift-hint`, one process at a time, with RSS watched and a 4 GB kill.

**All-fixed check.**
- Model: 12,027 ops, 71,134 variables, 402,583 constraints.
- Optimal at makespan 883 in 1.3–1.4 s.
- Peak RSS 855 MB. The projection from 4 and 6 rounds was about 850 MB.
- With no window improving, the emitted kernel is byte-identical to the native 883 (`4e516339…`): PROVED on both header layouts, PASSED with the frame-preserving contract, and strict upstream at 883.

**Windows** (deterministic time 30, 2 workers, max-LP subsolvers left out, 900 s backstop):

| Window | Status | Saved | Lower bound | Possible saving | Variables / constraints | Deterministic time, stop | Wall |
| --- | --- | ---: | ---: | ---: | --- | --- | ---: |
| head [0, 60) | feasible | 0 | 879 | ≤ 4 | 11,607 / 65,915 | 30.0, budget | 175.9 s |
| head [60, 120) | optimal | 0 | 883 | 0 | 16,378 / 94,357 | 0.52, proved | 2.8 s |
| head [120, 180) | optimal | 0 | 883 | 0 | 17,084 / 95,743 | 0.67, proved | 3.2 s |
| tail [763, 883) | feasible | 0 | 882 | ≤ 1 | 21,384 / 122,909 | 30.09, budget | 184.0 s |

**Memory and time per run.**
- Head windows: peak RSS 929 MB, 190 s for the run.
- Tail window: peak RSS 2.21 GB, 188 s for the run. The estimate had been 1.0–1.3 GB, so the tail model cost about 1.3 GB more than the head windows; it was still under the 4 GB cap.
- The tail run's watcher carried a post-window 2 GB stop rule from the head run. It killed the process after the window had finished, during lowering. **The tail run was incomplete after 30.09 deterministic units.** It produced a window bound but no lowered kernel or replay.

A bound is local to its window: everything outside is pinned, and the encodings outside stay fixed. The gaps cannot be added or applied to the whole graph.

## Reading

- **Windows [60, 180):** proved locally optimal for this program.
- **Start-up window:** has room for up to 4 cycles, which CP-SAT did not find in 30 units.
- **Tail window:** has room for at most 1.

The physical route from 883 to 881 changed the op set (store-pointer reuse, unit-FMA lowering, affine startup, operand sharing) before contracting. A window over the compiler's fixed program cannot make those changes, and this study did not widen the budget or the windows to look further.

## Tests

- Shallow, in `tests/test_window_contract.py`:
  - argument checks;
  - the binding refuses a window spec without CP-SAT;
  - a 2-round contract build (two head windows and a tail window, deterministic time 2, one worker) that is PROVED and PASSED;
  - the warm-start gate: with `--cpsat-greedy-bounds policy-only` and `--cpsat-split-shift-hint`, the CP-SAT warm start equals the greedy-only schedule op for op. No CP-SAT solve runs.
- Rust: `contract_mode_chains_head_and_tail_windows`. The savings add up, and the re-check runs once, only after an improvement.
- Deep: the 883 plan with the contract (zero windows, so only the all-fixed check runs) and the hint emits `4e516339…`. The isolated child also compares all hinted operation cycles to greedy and reports the unhinted makespan.
- Window bounds are not pinned, because a window that ends on a deterministic budget is not reproducible across platforms.
