# Why the CP-SAT bound is weak, and a time-indexed relaxation that is not

**Status: 2026-12-01, measurements in progress.** Tags: [M] measured, [P] proved (solver's word, or a stated
argument checked by a script), [C] conjectured. Every bound here is for the emitted ops of one instance (an
emission), never for the problem.

## Answer so far

- **Both sides are weak, the bound more.** On the open models (no greedy ALAP cap, no declared symmetry rows)
  CP-SAT's bound stops one cycle above the capacity floor (r3b64: 47, floor 46; r4b64: 66, floor 65) and does not
  move between deterministic time 5 and 60 [M]. A time-indexed LP of the same ops gives 53 and 71 [M], so CP-SAT
  leaves 6 and 5 cycles of provable bound on the table. Incumbents (55, 76) sit 2 and 5 above the LP bound.
- **The time-indexed relaxation is the strongest bound we have at every size.** r2b16 28 (= critical path,
  greedy optimal), r3b64 53, r4b64 71, r6b64 127, and at 16 rounds on W2's all64 graph **887** against W2's
  joint row 885, static rows 881 and the 883 target [M, GLOP]. It couples all engines per cycle with the
  encodings as fractional alternatives and lanes split; scratch is not in it (rows exist, see below).
- **Even the clean time-indexed integer program is not closed by CP-SAT at r4b64**: incumbent 75, bound 71
  (= its LP) at deterministic time 120 [M]. A stronger root does not by itself prove optima; the remaining gap
  must be closed by search, or by a still stronger relaxation.
- **Model gap found and fixed (uncompiled): the makespan rows never charged a select's multiply_add** to the
  VALU or pooled (60-lane) rows. `df3d7652` charges it on the multiply-add path, puts ALU-derived constants in
  the pooled row, and adds literal rows for STORE and the pooled row. Z3: MR1-MR3 UNSAT with the new terms,
  new negative check MR4 SAT [P, sampled graphs].

## Benchmark set

`~/.cache/anthropic-perf-eval/frontier/cpsat-bench/` (README there, sha256 in `SHA256SUMS`; exporter
[`scripts/research/cpsat_bench_export.sh`](../../scripts/research/cpsat_bench_export.sh)). Emission for the
reduced shapes: values-only graded, merge-hash-stages, mirrored index, cached-select bits, path bits; hint = the
shaped greedy (policy-only bounds, split-shift hint); objective makespan. `open.pb` = `--cpsat-greedy-alap-slack
none --cpsat-symmetry-rows none` (no H restriction from the cap or the unproved declared rows); `restricted.pb` =
production defaults. The exported models still contain the old `capacity_load` row and floor that #297 corrects
(they can over-count N-way ConstChoices); none of the bounds below come from those rows.

## Gap table

| Instance | ops | floor | static rows | time-indexed LP | TI integer (inc / bound) | CP-SAT open: bound | CP-SAT open: incumbent | greedy | best known |
|---|---:|---:|---:|---:|---|---:|---:|---:|---:|
| r2b16 | 105 | 10 | 28 | 28 | 28 / 28 | 28 (OPTIMAL) | 28 | 28 | **28, optimal** |
| r3b64 | 431 | 46 | 49 | 53 | 54 / 53 | 47 | 55 | 57 | 55 |
| r4b64 | 627 | 65 | 68 | 71 | 75 / 71 | 66 | 76 | 80 | 76 |
| r6b64 | 1,018 | 100 | 127 | 127 | | 127 (prod, cpsat-search) | 133 | 133 | 133 |
| r16 all64 (W2) | 12,890 | | 881 | **887** | | | | 953 | 953 |

CP-SAT: 4 workers, interleaved, deterministic time 5, 20, 60 (same bound at all three; incumbent r4b64 80, 78,
76). TI integer: deterministic time 120, 4 workers, horizon = greedy. all64: exact cycles for the first and last
24 cycles, one bucket for the middle (12 cycles: 886; the bound can only rise with more exact cycles).

Reading the two failure modes: at r3b64 the incumbent 55 is within 2 of the LP bound and within 1 of the
relaxation's own best schedule; the gap is almost all bound (47). At r4b64 both are weak: bound 66 against 71,
incumbent 76 against a relaxation schedule of 75.

## The time-indexed relaxation

[`scripts/research/time_indexed_bound.py`](../../scripts/research/time_indexed_bound.py) (docstrings give the
full statement). Ops are unit tasks with encodings (alternatives), each a map engine -> slots: a shiftable
vector op `{valu:1}` or `{alu:8}` (lanes in any cycles), a SelectChoice `{flow:1}` or `{valu:1}` (its multiply_add;
the shared subtract not charged), a ConstChoice each listed encoding (`load`, `add_imm` on FLOW, ALU-derived),
an eliminable vbroadcast `{valu:1}` or nothing. `x[o,a,t]` = fraction of op o issued at t in encoding a,
`Y[o,t]` = fraction issued by t; edge `p -> c` (latency l): `Y[c,t] <= Y[p,t-l]`; per engine and cycle
`sum slots * x <= cap` (VALU 6, ALU 12, LOAD 2, STORE 2, FLOW 1, separately: stronger than the pooled 60).
H is feasible only if every op completes inside `[head, H-1-tail]`.

**Validity** [P by argument, checked]: every schedule of the CP-SAT model maps to a feasible point at its
makespan. The one non-obvious case is a shifted op whose lanes are split over cycles: lane i of a consumer waits
only for lane i of its producer, so the fraction of the consumer's lanes issued by t is at most the fraction of
the producer's lanes issued by t - 1. Latencies are the minimum over encodings (1, or 0 out of an eliminable
vbroadcast); the multiply-add path's latency 2 is relaxed to 1. `schedule_point_violations` checks the edge rows
on each instance's own schedule (0 violations on all five instances and on all64). The LP is GLOP floating
point; an exact certificate is the integer form solved by CP-SAT (`--integer`), whose INFEASIBLE is the solver's
word.

**Bucketed form** (`--fine K --mid B`): single cycles for the first and last K cycles, buckets of B cycles in the
middle; inside a bucket the issue order is relaxed (`Y[c,k] <= Y[p, bucket(e_k - l)]`), capacity `cap * B`. Still
valid; makes 16 rounds tractable (all64 with K = 24 and one middle bucket: 201k variables, 7 to 10 minutes per
horizon single-threaded). On r3b64, K = 10, B = 8 gives the same 53 as the exact LP.

**Scratch rows** (`--scratch-budget W`): at every bucket end e, `sum_v words(v) * L[v,e] <= W` with
`L[v,e] >= Y[def(v),e] - Y[r,e]` for each reader r (a value whose producer has started by e and one of whose
readers has not finished occupies its words at e). Valid for the same reason; not binding on r3b64 at 1,535
[M]. 16-round scratch run pending.

## Diagnosis

Where the LP's bound comes from (r4b64, elastic LP at H = 70): pooled arithmetic is saturated from cycle 5 to
65; flow carries the selects for 32 middle cycles; loads fill the first 10 cycles. The infeasibility at 70 is 1.2
cycles of VALU work between cycles 20 and 35. So 71 = arithmetic floor (65) + ramp-up and drain that the
precedence structure forces, which only a per-cycle model sees [M].

Why CP-SAT does not see it: its LP has one aggregate energy row per cumulative (the capacity floor), and its
precedences live on integer start variables, whose LP relaxation only constrains averages. The head/tail makespan
rows add fixed windows; the time-indexed LP adds every window and couples them through disaggregated precedences
(docs/research/cpsat_9_15_internals.md section 3.2 predicted this; this is the first measurement).

## What to change in the model (ranked)

1. **Certified lower bound as a model row** (cheap, immediate): compute the time-indexed bound L for the emitted
   op graph and pass `makespan >= L` (CpsatTuning field `makespan_lower_bound`, with the certificate: the integer
   relaxation's INFEASIBLE at L - 1 from CP-SAT, or LP duals verified in exact arithmetic as
   `solver/dag_windows/verify.py` does). Effect on search: measured below.
2. **Select multiply_add in the VALU / pooled rows** (`df3d7652`, needs a build): the existing `static` and
   `bucketed` rows then couple FLOW and arithmetic through the select literals (W2's joint row, inside the model).
3. **Time-indexed coarse stage** (for cpsat-search's staging): a bucketed time-indexed model (exact ends,
   coarse middle) as the coarse stage, replacing the interval model there. Its LP is the strongest bound measured
   and its integer form produces schedules of the relaxation directly (75 at r4b64 vs 76 for the full model).
   Complement, do not replace, the interval model in the fine stage: CP-SAT's scheduling LNS needs intervals.
4. Hybrid per-cycle rows inside the full model for LOAD/FLOW/STORE only (prototype pending).

## Fixed-row models and the certified floor (2026-12-02)

Exports with the #317 row fix (`cpsat-bench/rowfix/`, all 16 hints complete and feasible). 4 workers,
interleaved, makespan domain raised to the certified LP bound (`--lb`):

| Instance | variant | budget | consumed | status | incumbent | bound |
|---|---|---:|---:|---|---:|---:|
| r2b16 | open, open-all | 5 | 0.0 | OPTIMAL | 28 | 28 |
| r3b64 | open | 30 | 30.1 | FEASIBLE | 54 | 53 |
| r3b64 | open-dom / open-rows / open-all | 30 | 30.2-31.0 | FEASIBLE | 55 | 53 |
| r3b64 | open-all | 100 | 101.0 | FEASIBLE | 54 | 53 |
| r4b64 | open-all | 100 | 102.4 | FEASIBLE | 76 | 71 |

cpsat-search's rows (same exports, production portfolio, 4 workers). Sizes (open-dom): r3b64 3,307 variables,
17,785 constraints, 2,506 intervals; r4b64 4,676 / 24,578 / 3,482; r6b64 7,311 / 39,873 / 5,546.

| Instance | variant | budget | best | bound | consumed | dtime of best |
|---|---|---:|---:|---:|---:|---:|
| r3b64 | open | 30 | 56 | 53 | 31.1 | 3.9 |
| r3b64 | open-dom | 30 | 54 | 53 | 30.6 | 24.1 |
| r3b64 | open-dom, no scratch | 30 | 54 | 53 | 30.0 | 24.0 |
| r3b64 | open-dom, encodings fixed | 30 | 55 | 53 | 30.1 | 10.5 |
| r4b64 | open | 100 | 77 | 71 | 101.0 | 65.5 |
| r4b64 | open-dom | 100 | 77 | 71 | 101.2 | 27.1 |
| r4b64 | open-dom, no scratch | 100 | **74** | 71 | 101.3 | 88.0 |
| r4b64 | open-dom, encodings fixed | 100 | 77 | 71 | 100.0 | 49.6 |
| r6b64 | open | 100 | 133 (hint) | 127 | | |

The no-scratch 74 at r4b64 is feasible in the full open-dom model with its primaries fixed
(`scripts/research/fix_solution_check.py`, cpsat-search), so it is a real incumbent: the scratch cumulative costs the
search 3 cycles at budget 100. Makespan = 53 as pure feasibility on r3b64 (30 dtime each: open-dom, open-dom without
scratch, open-all without scratch, open-dom without scratch with VALU+ALU pooled to 60 slots): all UNKNOWN.

The certified floor holds the bound at 53 (r3b64) and 71 (r4b64), but nothing raises it. r3b64 is class B (budget 30
met, gap 53 to 54, no proof). r4b64 is class B (budget 100 met, gap 71 to 74).

## Group aggregation (symmetry-free relaxation)

[`scripts/research/aggregated_ti.py`](../../scripts/research/aggregated_ti.py): the time-indexed relaxation with
one counter per class of corresponding ops (the batch's groups aligned; other ops singletons), lanes of the class
issued by t. Rows `d * Y[K,t] <= e * Y[P,t-l]` (d = fewest P-predecessors of a K member, e = most K-successors of a
P member) are valid for any partition (pair counting, docstring). With isomorphic groups and d = e = 1 the
integer program is exact for the per-op relaxation (first-in first-out relabelling; sorting preserves matched
lower bounds) and has no group symmetry.

| Instance | classes (of ops) | LP | IP at LP bound, 1 worker, dtime 8-10 |
|---|---|---:|---|
| r3b64 | 116 (431) | 53 | min latency: **feasible at 53** (2.6 dtime); FMA latency 2: UNKNOWN |
| r4b64 | 179 (627) | 71 | min latency: UNKNOWN |

With 4 workers and budget 60 (FMA latency 2): r3b64 H=53 UNKNOWN (61.9 consumed); r4b64 H=71 and H=72 UNKNOWN
(62.6, 63.4). Removing the group symmetry is not enough to decide the relaxation either.

So with minimum latencies the relaxation itself reaches 53 at r3b64: proving 54 needs what the relaxation drops
(the multiply-add path's latency 2, scratch, CSE-shared subtracts), not a stronger LP of the same rows. The FMA
latency makes 53 hard for the relaxation too, which points at the select latency as the binding difference.

## Dominance

Candidate (class-wide, argument above; Z3 statement pending): **first-in first-out among isomorphic groups.** Class:
G groups whose dependency graphs are isomorphic with equal encodings and latencies, interacting only through
shared ops and engine capacity, unit tasks, latency independent of the encoding chosen. Claim: some optimal
schedule issues the k-th op of every group in group order (relabel per op by issue order; edges hold because
sorting preserves `a_j >= b_j + l`; resource use unchanged; live words per cycle never increase, since
`#groups with all readers done >= min_r N[r,t]` turns into equality). This licenses ordering rows on EVERY
corresponding op pair (not just one anchor per group, as `--cpsat-symmetry-rows checked` does). It does not yet
cover the full model: encoding-dependent latency (select on the multiply-add path: 2, vselect: 1) and split
lanes of shifted ops break the sorting step, and the groups here differ in their address ops (r3b64: 45 vs 46
ops). Those are the cases to prove or to restrict the rows to.

## Reproduce

```sh
scripts/research/cpsat_bench_export.sh ~/.cache/anthropic-perf-eval/frontier/cpsat-bench   # needs a build
B=~/.cache/anthropic-perf-eval/frontier/cpsat-bench
uv run python -m scripts.research.time_indexed_bound $B/r4b64/greedy.json                 # LP bound 71
uv run python -m scripts.research.time_indexed_bound $B/r4b64/greedy.json --start 71 --integer --dtime 120
uv run python -m scripts.research.cpsat_bound_diagnosis trace $B/r4b64/open.pb --dtime 5,20,60 --workers 4
gzip -dc ~/.cache/anthropic-perf-eval/frontier/stage1/all64.ssa.json.gz > all64.ssa.json
uv run python -m scripts.research.time_indexed_bound all64.ssa.json --no-check --fine 24 --mid 100000 --start 886
uv run python -m verification.makespan_rows
```

## Where the last cycle comes from at 3 rounds (2026-12-02)

cpsat-search's proved optima at r3, open-dom (gsweep): G = 2, 4, 5 groups: 40, 41, 42. The time-indexed LP with
minimum latencies gives 39, 40, 41, one short each time.

The proved r3b16 schedule (40) shows the mechanism. The two groups' depth-2 selects (SSA 157 and 160) are both on
the critical path and become ready at cycle 27. FLOW takes one per cycle (vselects at 27 and 28). The multiply-add
alternative of a select without a precomputed delta takes 2 cycles (sub, then multiply_add; model.rs 5d). So one
group loses a cycle either way. The LP splits each select fractionally between FLOW and the multiply-add at
latency 1 and does not see this. At r3b32 and r3b40 the optima place 3 and 4 vselects on consecutive cycles plus
one multiply-add.

With the multiply-add latency in the relaxation (`time_indexed_bound.py --fma-latency`, valid: the model has
the same latency; every greedy schedule satisfies the rows, 0 violations):

| G | optimum (cpsat-search) | LP, min latency | LP, FMA latency 2 | certificate |
|---:|---:|---:|---:|---|
| 2 | 40 | 39 | **40** | H = 39 infeasible, exact |
| 4 | 41 | 40 | **41** | H = 40 infeasible, exact |
| 5 | 42 | 41 | 41 | |
| 8 | (best 54) | 53 | 53 | |

So one modelling term closes the bound at G = 2 and 4. At G = 5 and 8 one cycle is left that the LP does not see:
the start-up stagger (2 loads per cycle for the groups' values) plus the select contention, an integrality effect
on FLOW (capacity 1) that a fractional relaxation averages away. Next: a disjunctive cut on the FLOW selects of
each depth (k selects ready at r on a unary resource, the alternative 1 cycle slower), stated for the class and
proved with Z3.
