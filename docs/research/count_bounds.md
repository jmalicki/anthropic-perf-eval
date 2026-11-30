# Certified count bounds folded into an exact Stage 2

`solver/count_bounds/` is the compiler entry point for the count-interval theorem
([stage1_pareto_frontiers.md](stage1_pareto_frontiers.md), "Count intervals for Stage 2"). It takes a
choice instance (sites, each with alternative encodings that are small op graphs), proves bounds on
which encodings any schedule of cost at most U can use, and builds the exact Stage 2 model with only
those proved restrictions. It is off by default. It changes nothing in the Rust scheduler or the
kernel output.

```bash
uv run python -m solver.count_bounds bounds  solver/count_bounds/instances/iso4.json   # certificate
uv run python -m solver.count_bounds solve   solver/count_bounds/instances/iso4.json   # reduced Stage 2
uv run python -m solver.count_bounds compare solver/count_bounds/instances/iso4.json   # both, all optima
```

From the compiler's own output (a window of a scheduler output JSON):

```bash
uv run generate_ssa_kernel.py --rounds 2 --batch-size 16 --use-greedy --output-json sched.json
uv run python -m solver.count_bounds compare sched.json --window 0:3 --write-instance window.json
```

Ported from the local research branch `study/joint-count-bounds` (3e0c6b5c): the Stage 1 relaxation
(`l2_stage1.py`, site granularity), the exact Stage 2 (`l4_stage2.py`, exact scratch), and the
folding step (`s2_fold.py`). The study took its cutoffs from the oracle's witnessed optimum. Here the
cutoff comes from the instance.

## Pipeline

1. **U.** U is the makespan of a validated feasible schedule of the instance. There are two sources:
   a list-scheduling greedy, or the first solution of the unrestricted exact model.
   `validate.py` checks either schedule independently, rebuilding slots, latencies, deadlines and
   scratch rectangles from the instance. If no schedule validates, there is no U and nothing is
   restricted.
2. **Endpoints.** The pipeline adds `M <= U` to the Stage 1 relaxation. The bound is inclusive, so
   tied optima are kept. It then minimises and maximises every site literal, every cohort count and
   every joint count (one encoding summed over all sites). Each endpoint is one CP-SAT solve with 1
   worker.
3. **Restrictions.** Only an OPTIMAL endpoint counts as proof:
   - `max x[i,e] = 0` excludes e at site i;
   - `min x[i,e] = 1` forces site i to use e;
   - a count endpoint becomes a Stage 2 row only if it is tighter than what the site domains already
     imply.

   FEASIBLE, UNKNOWN and every other status impose nothing (fail open). INFEASIBLE raises an error:
   the validated schedule at U projects into the relaxation, so an infeasible relaxation would mean
   the relaxation is unsound.
4. **Fold.** `fold.py` removes the excluded alternatives and turns single-alternative sites into
   constants. It drops setups and inputs that nothing reads, and raises op releases to their static
   heads (the precedences already imply this). It passes the remaining count rows to the same Stage 2
   builder.

**Soundness (THEOREM, count interval).** Every schedule of cost at most U projects into Stage 1 with
`M <= U`, because Stage 1 drops scratch and keeps only rows that hold for every schedule
(`stage1.py` docstring). So the schedule satisfies every proved endpoint, and the reduced model keeps
every schedule of cost at most U, ties included. In particular, it keeps every optimal encoding
vector. A proof holds only for the instance named by its sha256, at that U, and for these two models.
It is not a bound on any kernel.

## Instances cut from the compiler (`from_ssa.py`, SCOPED)

`--window T0:T1` cuts an instance from the source cycles `[T0, T1)` of a scheduler output JSON:

- **Sites.** Every SSA op issued in the window is a site. The matcher gives choice ops their
  alternatives from the op itself: `select_choice` becomes `vselect` (1 FLOW op) or `fma`
  (`select_fma_vector_ops` VALU ops); `const_choice` becomes `load` (1 LOAD op) or `add_imm`
  (1 FLOW op). Engine counts therefore belong to the encoding literal, not to the op's nominal
  engine. Every other op is a site with a single alternative, shiftable when its opcode can be
  shifted. Reads between window ops are cross-site preds (`site:<id>`, latency 1).
- **Boundary.** Ops before T0 become inputs, ready at their source cycle + 1 - T0. A consumer at or
  after T1 becomes a zero-slot reader whose deadline is that consumer's source cycle - T0, so the
  consumer stays where the source put it.
- **Background.** Every lowered slot of the source that is not a window op, over a local horizon
  that covers every window op and every deadline.
- **Cut check.** The source placement of the window, with first-fit addresses, must pass
  `validate` on the cut instance; otherwise the cut is refused. This is the guard against the
  PPD instance-cut defect, a cut that excludes its own source schedule. With the default
  `--upper source`, U is that placement's local makespan. It never comes from a global number.
- **Containment check.** When the source placement costs at most U, its encoding must satisfy every
  proved endpoint and restriction. A violation is an error (`check_contains`), never a fold.
- **Scope.** The instance models the window, not the kernel:
  - scratch holds only the window's values; values live across the window are not modelled;
  - the ConstChoice ALU-derived alternative is not offered, and a window whose source used one is
    refused;
  - split shifts, eliminated broadcasts, memory edges and non-slot engines are refused;
  - the objective is the window's local makespan, under the later consumers' deadlines.

## Tests (`tests/test_count_bounds.py`)

For each case, the test proves the unrestricted and the reduced Stage 2 optimal. It then enumerates
every optimal encoding vector of each model with no-goods until the solve is INFEASIBLE, validates
each vector's schedule against the original instance, and asserts that the two sets are equal. Where
an oracle file exists, the unrestricted set must also equal the independent oracle's set (study
branch, `l5_oracle`, a different model). Fail-open tests inject UNKNOWN, FEASIBLE and MODEL_INVALID
endpoints, remove U, run a real near-zero deterministic budget, and time out every endpoint that
mentions one site.

**MEASURED, scoped to these instances**: 1 worker, OR-Tools 9.15, sizes before presolve. The model
sizes are the same for a greedy U and an exact U whenever U is the same.

| Instance | U (source) | Proved | Stage 1 vars / cons | Stage 2 vars | Stage 2 cons | Choice literals | Optional intervals | Optimum | Optimal vectors |
|---|---|---|---|---|---|---|---|---|---|
| synth_open (synthetic) | 2 (greedy) | nothing | 13 / 22 | 23 -> 23 | 38 -> 38 | 4 -> 4 | 8 -> 8 | 2 = 2 | 4 = 4 |
| synth_quota (synthetic) | 4 (greedy, above optimum) | nothing | 15 / 25 | 34 -> 34 | 55 -> 55 | 6 -> 6 | 12 -> 12 | 3 = 3 | 6 = 6 |
| synth_quota | 3 (exact) | f in [1,2], v in [1,2] (cohort) | 15 / 25 | 34 -> 34 | 55 -> 59 | 6 -> 6 | 12 -> 12 | 3 = 3 | 6 = 6 |
| adv_correlated (study oracle instance) | 3 (greedy fails deadlines; exact) | f and v jointly [2,2] (per cohort [0,2]) | 24 / 42 | 61 -> 61 | 104 -> 108 | 8 -> 8 | 24 -> 24 | 3 = 3 (oracle 3) | 6 = 6 (oracle 6) |
| iso4 (address slice) | 43 (greedy and exact) | site 1990 forced to b | 198 / 390 | 344 -> 299 | 927 -> 788 | 12 -> 9 | 110 -> 85 | 43 = 43 (oracle 43) | 27 = 27 (oracle 27) |

From-ssa windows of the 2-round, batch-16 greedy kernel (`generate_ssa_kernel.py --rounds 2
--batch-size 16 --use-greedy`, built in the test). The windows are chosen by the matcher: the
first cycles with ConstChoices, and around the first SelectChoice. Single-alternative sites are
constants on both sides.

| Window (local) | Choice sites | U (source) | Proved | Stage 2 vars | Stage 2 cons | Choice literals | Optional intervals | Optimum | Optimal vectors |
|---|---|---|---|---|---|---|---|---|---|
| [0, 3) | 6 ConstChoices | 4 (source placement) | one site loses `load`; `add_imm` = 3, `load` = 3 | 111 -> 105 | 258 -> 254 | 12 -> 10 | 24 -> 20 | 4 = 4 | 10 = 10 |
| [0, 3) | 6 ConstChoices | 7 (greedy fails; first exact solution) | nothing that shrinks the model; count rows only | 111 -> 111 | 258 -> 262 | 12 -> 12 | 24 -> 24 | 4 = 4 | 10 = 10 |
| [1, 3) | 3 ConstChoices | 3 (source and exact) | one site loses `load`; `add_imm` = 2, `load` = 1 | 90 -> 84 | 221 -> 217 | 6 -> 4 | 12 -> 8 | 3 = 3 | 2 = 2 |
| [26, 30) | 2 SelectChoices | 5 (source and greedy) | nothing | 95 -> 95 | 188 -> 188 | 4 -> 4 | 22 -> 22 | 5 = 5 | 4 = 4 |

These rows come from the test output (`pytest -s`). They hold for that kernel's windows as cut, not
for the kernel.

How to read the table:

- Count rows alone add constraints and remove no variables (synth_quota, adv_correlated). They cut
  the search space (adv_correlated: 16 encoding vectors before, 6 after), but not the model
  size.
- Excluding alternatives shrinks the model (iso4: 45 variables, 3 literals and 25 optional intervals
  fewer).
- On iso4 the greedy U is already the optimum. The load rows of Stage 1 alone prove the restriction
  that the study derived from the oracle's cutoff: after site 1990's address is ready, its eight
  loads at 2 per cycle need 4 cycles, and only b releases them by cycle 39.
- On synth_quota, a greedy U one cycle above the optimum proves nothing. A loose U is still safe; it
  only gives weaker bounds.

Bound derivation took 0.01 to 0.03 s on the synthetic and adv_correlated instances and 0.5 s on iso4
(30 endpoint solves). The iso4 enumeration (about 6 s) is in the deep tier; everything else is in the
shallow tier.

## Scope and exclusions

- The from-ssa windows are window models (see the scope list above). A restriction proved on a
  window is not a restriction on the kernel's choices.
- These are small instances. Nothing here is a claim about the full kernel, about 32-site instances
  or about the 897 schedule.
- `adv_flow4`, `dense2`, `dense4` and `dense32` are not ported. The study found their cuts exclude
  their source schedule (README section 2 on the study branch).
- Production code contains no site IDs, quotas or cutoffs. The iso4 site 1990 appears only as a test
  expectation.
- Not done: per-site domains from cohort-granularity Stage 1 (weaker), pairwise or higher no-goods,
  and interface boxes. Stage 2 here does not model split shifts, memory ordering across the instance
  boundary or header layout (the study's Stage 2 has the same limits).
