# CP-SAT on the tail: can the solver repair the greedy's staircase?

**Question (W2).** Two op graphs have window floors below our best kernel. One is R15-16 +
R4-8 without vector constants, with a floor of 889 (our best is 892, floor 890). Yet the greedy
schedules them at 931–932.

W2's diagnosis is ordering, not volume:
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

**The warm start.** The probe's reference is the greedy that feeds CP-SAT. With the default
`--cpsat-greedy-bounds full`, that greedy is a different schedule from `--use-greedy`'s
(longer at 16 rounds). To probe the 931 schedule itself, run with
`--cpsat-greedy-bounds policy-only`. The all-fixed check, which solves the model with every
op pinned, then has to report the reference makespan. That proves the warm start is a
solution of the model.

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
CP-SAT on and the window spec set. Run it from W2's worktree:

```sh
cd ~/src/ape-wt/w2-int2 && .venv/bin/python PATH/scripts/research/tail_window_probe.py \
  --options artifacts/integration/r16/CP+FOLD+HR+PI+R15-16+R4-8/options.json \
  --set greedy_stagger_cycles=8 --start 700 --deterministic-time 60 --out /tmp/tail931
# the 892 itself:
cd ~/src/ape-wt/w2-int2 && .venv/bin/python PATH/scripts/research/tail_window_probe.py \
  --options ~/.cache/anthropic-perf-eval/frontier/892/options.json --start 700 \
  --deterministic-time 60 --out /tmp/tail892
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

## Results

(Pending a build slot.)
