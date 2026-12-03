# CP-SAT on the tail: can the solver repair the greedy's staircase?

**Question (W2).** Two op graphs have window floors below our best kernel. One is R15-16 +
R4-8 without vector constants, with a floor of 889 (our best is 892, floor 890). Yet the greedy
schedules them at 931–932.

W2 identified an ordering problem:
- Earlier groups' R14 loads take LOAD slots from the last groups' deep gathers in cycles
  ~700–880.
- Group 31 starts R13+ 37 cycles late.
- The kernel ends in a staircase tail with ~1,700 idle lanes.

Can the existing windowed CP-SAT (`scripts/window_optimality_probe.py`,
`CPSAT_WINDOW_PROBE`, `scheduler_rs/src/cpsat_scheduler/window.rs`) re-optimise the region
from ~cycle 700 to the end, with everything before pinned, and close part of the gap?

## The problem as the window machinery poses it

**The window.** It is one window `[a, T)` from `a ≈ 700` to the end of the schedule.
- The probe spec is `window_sizes: [T − a]`, `cycle_range: [a, a + 1]`,
  `sweep: false`, `rolling: true`.
- The rolling pass then solves exactly that one window. It re-checks an improved schedule on
  the full, unreduced model with every op pinned, and hands it to the generator, which
  lowers and validates it. With `rolling: false` an improvement would only be reported.
- The window reaches the end, so it has no "after" block: the objective is the window's
  own end, which is the makespan.
- A rolling sequence of smaller windows (W = 50) cannot repair a lag that needs ops moved
  across more than one window, so the single window is the primary run, with rolling as a
  fallback when it is too slow.

**The warm start.** The probe's reference is the greedy that feeds CP-SAT. The run uses `--cpsat-greedy-bounds policy-only`. The all-fixed check solves the model
with every op pinned to that warm start to verify it is feasible. The table below records
the separate greedy-only comparison.

**Size.**
- On the 892, `[700, 892)` holds 2,654 ops; `[650, 892)` holds 3,382 and `[600, 892)`
  holds 4,131.
- The reduced W = 50 model at 16 rounds had about 1,585 ops, 14.5k variables and about 4.1k
  after presolve.
- So the tail window is about 1.7–2.6 times that size. It is solvable as one window with a
  deterministic budget of tens of units.

**The 931 arm** (`CP+FOLD+HR+PI+R15-16+R4-8`; best point `stagger8/justify10`, 931; window
floor 889). This is its `plan/justify10` point (934):
- `[700, 934)` holds 2,750 ops.
- Groups 28–31 finish at 894–924, against the 892's 880–882.
- Their R13+ work starts at 844–886, against 828–849: group 31 is about 37 cycles late.
- 1,836 arithmetic lanes are idle in the last 60 bundles.
- For groups 20 and up, R13+ starts at cycle 710 or later. The lag and its cause, the earlier
  groups' R14 loads in cycles ~700–880, are therefore inside a window starting at 700.

**The 892's own tail.**
- Groups finish in an even staircase: last ops at cycles 815–882 for groups 20–31, with
  R13+ starting 707–849.
- Only 116 arithmetic lanes are idle in the last 60 bundles.
- The 892's tail has little to give against its 890 floor. The 931 schedule's tail
  (~1,700 idle lanes) is where a gain could be.

## The model's restrictions, classified

"Dominated" means the restriction excludes no schedule that is shorter than the reference.
"Heuristic" means it can exclude a shorter schedule.

| Restriction | Class | For this run |
|---|---|---|
| Ops with a slot before `a` are pinned | heuristic: it fixes the window's start | Choose `a` before the lag starts. If group 31's lag is created before 700 (its R13 starts late), a window at 700 cannot undo it. Try 700, then 650 or 600 |
| Inside ops stay in `[a, T)` | heuristic in principle: they cannot move into free slots before `a` | Small: the slots before `a` are mostly full, and lowering `a` widens it |
| After block moves rigidly by `delta` | heuristic | Absent: the window reaches the end |
| ALAP capped at greedy cycle + 15 (`greedy_alap_slack`) | **heuristic**. Repairing a ~40-cycle lag means delaying earlier groups' R14 loads by more than 15 cycles, which this forbids | **Lift it:** `--cpsat-greedy-alap-slack none` |
| Declared symmetry rows (`sym_ord`/`sym_lex`, default `declared`) | **heuristic**: not a proven symmetry (BUGS.md) | `--cpsat-symmetry-rows none` (or `checked`: proved isomorphic groups only) |
| ASAP/ALAP energetic tightening | dominated (Z3 `RB*` proofs) once its symmetry part is off, which happens automatically without declared rows | keep |
| Horizon: greedy makespan + 20, raised to the critical path | dominated (it only cuts schedules longer than the reference) | keep |
| Reduced model (`restrict_to_window`) | meant to be exact, but disagreed with the full model on a path-bit kernel (BUGS.md) | Run reduced; re-check any gain with `--no-prune` |
| Encodings (VALU shift, SelectChoice, ConstChoice) | free inside the window: the full choice | `encodings: ["free"]` |
| Scratch: the words cumulative of 1,536 words over the whole schedule | a relaxation: a per-point fit does not guarantee an address layout exists | Addresses are re-assigned after the solve; a failed assignment is reported, never accepted |
| Op graph (emission) | fixed by design | – |
| Lane model (`free`) | exact | – |
| Budget, interleaved search, max-LP workers left out | search settings, not restrictions on the space | deterministic time set explicitly |

## The run (needs a build slot)

`scripts/research/tail_window_probe.py` rebuilds one integration-run point through W2's own
builder (`greedy_neighbourhood.build_one`: same plan, options and address encoding) with
CP-SAT on and the window spec set. For the historical experiment, run it from a worktree at `bb443fde` with the options artifacts
from the original integration run. The artifact paths in the example are specific to that run.

```sh
.venv/bin/python /path/to/scripts/research/tail_window_probe.py \
  --options artifacts/integration/r16/CP+FOLD+HR+PI+R15-16+R4-8/options.json \
  --set greedy_stagger_cycles=8 --start 700 --deterministic-time 30 --out /tmp/tail931
# the 892 itself:
.venv/bin/python /path/to/scripts/research/tail_window_probe.py \
  --options ~/.cache/anthropic-perf-eval/frontier/892/options.json --start 700 \
  --deterministic-time 30 --out /tmp/tail892
```

The equivalent generator call, for a kernel that has command-line flags:

```sh
cat > /tmp/tail.json <<'JSON'
{"window_sizes": [WINDOW], "cycle_range": [A, A1], "sweep": false, "rolling": true,
 "deterministic_time": 60, "workers": 2, "output": "/tmp/tail_report.json"}
JSON
CPSAT_WINDOW_PROBE=/tmp/tail.json uv run generate_ssa_kernel.py <the arm's options, without --use-greedy> \
  --cpsat-greedy-bounds policy-only --cpsat-greedy-alap-slack none --cpsat-symmetry-rows none \
  --cpsat-deterministic-time 60 --cpsat-time-limit 3600 --validate --save-kernel /tmp/tail.kernel.json
./scripts/check_upstream.sh --strict --kernel /tmp/tail.kernel.json
```

Here `WINDOW` is `T − a` (any larger value also works), `A` is `a` and `A1` is `a + 1`.

## Results (build slot A, 2026-12-01)

All four runs used the same setup:
- one window `[700, end)` with W = 400 and rolling adoption;
- the reduced model, which kept about 8.9k of 13.2k ops. A large W makes the pruning margin
  large, so a W just past the end would prune more;
- encodings free and no symmetry rows;
- `cpsat_greedy_bounds="policy-only"`;
- a configured deterministic-time budget of 30 with 2 workers. The historical record has no
  consumed deterministic time or stop reason for the individual runs;
- the code W2's 12-entry 891 was built from, `study/integration2` at `bb443fde`.

| Run | Greedy-only | Warm start (CP-SAT pipeline) | Window status | Saved | Lower bound |
|---|---:|---:|---|---:|---:|
| (a) 12-entry 891 recipe, plan settings (stagger 9), cap lifted | 932 | 905 | feasible | 0 | 898 |
| (b) `CP+FOLD+HR+PI+R15-16+R4-8`, stagger 8 (floor 889), cap lifted | 931 | 905 | feasible | 0 | 898 |
| (c) = (a) with the greedy + 15 ALAP cap kept | 932 | 905 | feasible | 0 | 864 |
| (d) 891 recipe at stagger 10 (the 891 point), cap lifted | 891 | 906 | feasible | 0 | 898 |

- Every resulting kernel is PROVED and PASSED. Run (a) also passed strict upstream at 905.
- The reduced window search found no improvement over any of the four CP-SAT warm starts.
  For the uncapped arms, the reported window lower bound of 898 leaves a gap of 7 cycles in
  (a) and (b), and 8 in (d). With the cap kept in (c), the run reported a lower bound of 864
  and the same incumbent as (a). These bounds apply to the tested pinned-prefix window models.
- **The warm start differs from the greedy-only schedule.** The CP-SAT pipeline's warm start
  (`policy-only` greedy with justification) is 905–906 at every point.
  - For (a) and the greedy-only `plan/justify10` build, the scheduler JSON shows the same
    op graph (13,202 ops), and the run options differ only in the CP-SAT ones. The peaks
    are 1,427 and 1,451 words.
  - The warm start takes 905 cycles versus 932 on arm (a), and 906 versus 891 on arm (d).
  - This difference arises before the window search. The runs did not log enough detail
    to test whether scratch pressure blocked greedy-only justification.
- **Handed over:** the collapse question now belongs to the coarse stage and LNS
  (cpsat-search).
