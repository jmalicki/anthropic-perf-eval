# Certified choice budgets from issue windows

**[Follow-up on the default Rust floor in #952](counts.md)** found narrower shift ranges but no demonstrated scheduling speedup. The floor alone matches or beats both deadline proofs below.

**Original experiment with the floor disabled.** On the two-round, batch-64 export it proves a floor of **34 scheduled ticks** with two incompatible resource budgets. At the same deadline of 33 the original model stayed undecided for three seeds. At four rounds the baseline already proved 68 impossible, and nobody resolved 69. The evidence supports keeping this pass experimental.

At 16 rounds, batch 256, a LOAD window proves **1,087** for the shaped graph with a 1,150-tick source hint and a declared floor of 1,047. This compares against the input domain only. No full-size solve ran. On the archived 883 graph K1 alone did **not** recover the [known 882 bound](../native-proof-strength/README.md). No result here transfers to the packed 880 graph or a different emission.

[History and branch audit](../cpsat-reduction-history.md) · [Structural measurements](census.csv) · [Every solve](solves.csv) · [Negated-row probes](probes.csv)

## What was missing

The emission planner chooses a graph. The coarse scheduler and [earlier two-stage runner](../cpsat-search-diagnosis.md) tried to guide placement. The [count-bound pipeline](../count_bounds.md) can fold certified exclusions into its residual formulation for supported slices. This pass instead reads the **actual native export** before Stage 2 solves it. It leaves all implementation arms and clocks in place. It can return a stronger bound to the original optimization without importing any conditional dates.

- Rust [resource bounds](../../../scheduler_rs/src/cpsat_scheduler/resource_bounds.rs) count cheapest ancestor/descendant work. [Makespan rows](../../../scheduler_rs/src/cpsat_scheduler/makespan_rows.rs) already express global literal loads and static head/tail budgets. The tests in [resource_bounds.py](../../../verification/resource_bounds.py), [makespan_rows.py](../../../verification/makespan_rows.py) and [WR3](../../../verification/window_rows_proof.py) cover related counting rules. In particular a shifted lane can run before its op's issue clock. K1 uses its actual interval, without reimplementing [OpTimes](../../../scheduler_rs/src/cpsat_scheduler/op_times.rs).
- CP-SAT Lab already has [caller-selected covers](../../../packages/cpsat_lab/cpsat_lab/window_cover.py), [exactly-one projections](../../../packages/cpsat_lab/cpsat_lab/choice_windows.py), [weighted work](../../../packages/cpsat_lab/cpsat_lab/weighted_work.py) and [screened movable-endpoint conflicts](../native-proof-strength/optional-windows.md). The unmerged weighted-window prototype at `241b08bb8` takes caller-supplied windows and prices. K1 discovers absolute windows and cancellation weights from the source. It adds no reification variables. Stronger guarded timing paths in earlier work remain useful.
- The [count-bound contract](../count_bounds_interface.md) requires complete alternatives and accurate shared setup. The [Pareto examples](../stage1_pareto_frontiers.md) show why local cost alone cannot remove an encoding. K1 leaves supplier, liveness and encoding constraints intact. A dominated constant substitution could preserve a replacement optimum while losing assignments. It needs a different guarantee.
- **Inactive decisions and L2.** Sorted-pinned lanes already have an inactive convention. Completion is a lower-bounded auxiliary that must cover both issue and lanes. Even with sorted lanes the shifted op's issue may be later than its last lane. Liveness, consumers and the objective can observe slack. We made no endpoint substitutions or new pinning assumptions. [Lane compaction](../../CPSAT_LANE_MODEL.md) reduced rows without an appreciable drop in peak RSS. Worker count was a much larger memory factor in [the prior portfolio study](../../CPSAT_CONFIG_ABLATION.md). Portfolio tuning stays separate.

## Guarantee and implementation

For a **valid** source, the window and joint rows preserve **every feasible assignment** in the domains used for their derivation. No symmetry quotient, dominance substitution or heuristic issue window is involved.

1. For each unconditional cumulative with nonnegative constant capacity and demands, select distinct unit members whose affine start hull lies inside the half-open integer window `[a,b)`. Check the size, actual end expression, resource membership and presence. Charge each mandatory member once and each optional demand times its signed presence. Conservatively omit unsupported members, including conjunctive guards. The extractor works on engine intervals independently, including split lanes, extra select slots, shared setup, constants and eliminable work. It never charges a producer once per reader.
2. Sum the per-tick inequalities. Total selected demand is at most `capacity × (b−a)`. Expand `¬x = 1−x`, collect terms and divide by the positive coefficient gcd, rounding the upper side down. For two resources choose a positive integer ratio that cancels the largest number of opposite terms. Add the weighted inequalities and normalize again. If the minimum over free bits exceeds the bound, or units force opposite values, there is a contradiction. [Z3 lemmas and induction](../../../verification/resource_window.py) cover the arithmetic. Real applicability comes from [the extractor](../../../scripts/research/reduction_windows.py). Tests enumerate assignments on 60 random tiny models and exercise unsupported resource shapes, sparse clocks and signed literals.
3. Sample at most 12 distinct quantile endpoints per side per resource. Also use [earliest-deadline scheduling](../../../packages/cpsat_lab/cpsat_lab/issue_bounds.py) to separate mandatory unit-demand overloads. When even **all** supported alternatives fit independently on their hulls, every contained-domain inequality for that resource is vacuous, including at unsampled endpoints. This says nothing about joint scheduling. Screening removes exact copies, projected stronger same-normal sides and some rows implied by retained ones plus Boolean bounds. Keep at most four rows per resource, consider at most 24 in the cross-resource pass and keep at most eight combinations. Selection is incomplete. Every retained window is rederived. Work per resource for window discovery is bounded by sorting, heap operations and at most 145 linear scans, independent of horizon length.
4. The [export adapter](../../../scripts/research/reduction_stage.py) accepts a unique unscaled makespan objective and a complete checked source hint, allowing omitted fixed values. It reuses [temporal closure](../../../scripts/research/temporal_domain_closure.py) on active unary and difference constraints. The hint supplies a feasible shortest-path potential. It never activates a row. Fixed guards use domains only. Sparse domains are intersected with proved hulls. With target T all four experimental arms explicitly enforce makespan ≤ T and preserve **every assignment meeting T**. If the hint violates T all four omit it. Keep the source separately. A failure of extraction or closure is an error and supplies no bound.
5. Only a checked contradiction allows lifting. Reopen the original bytes and append just `makespan ≥ T+1`. This preserves **every original feasible assignment**. The receipt records the source digest, target, windows, joint weights and output digests. The check command regenerates everything from the original and compares bytes. It uses the same derivation code. It never trusts stored Boolean fixes or a solver timeout.

## Evidence

**Two rounds, T = 33.** In `[6,32)` each of 128 shifts costs eight contained ALU issues. At most `floor(26 × 12 / 8) = 39` may shift. In `[7,32)` there are 72 mandatory VALU issues and the unshifted alternatives of a subset of 120 of those operations. At least `72 + 120 − 25 × 6 = 42` must shift. The two windows can differ because the Boolean terms, rather than their clocks, are shared. Combining them proves the contradiction before solving. All coefficients are discovered from the model.

**16 rounds, T = 1,086.** The 12-by-12 grid alone missed the decisive window. The earliest-deadline witness supplies `[51,1074)`. Its 2,048 mandatory loads exceed `2 × 1,023 = 2,046`. This second proof uses no optional choices. These horizons are explicit experiments near the floor. They were explored after looking at window pressure, never inferred from a winning placement.

### Structural census

All five supported resources on every raw export pass the all-alternatives fit test. Thus **zero** unconditional K1 rows cut the raw Boolean box. Applying the target and closing temporal domains changes that result. The table reports sampled nontrivial rows before screening. None directly duplicated an original linear side. The retained counts are upper estimates of useful additional propagation. All rows are already mathematical consequences.

| Graph | T | Dates tightened | Windows tested | Nontrivial | Screened | Kept + joint | Added terms |
|---|---:|---:|---:|---:|---:|---:|---:|
| 2×64 | 33 | 1,652 | 238 | 103 | 23 | 13 + 1 | 953 |
| 2×64 | 34 | 1,652 | 245 | 84 | 17 | 11 + 8 | 1,150 |
| 2×64 | 52 | 1,652 | 325 | 32 | 1 | 4 + 0 | 526 |
| 4×64 | 68 | 3,518 | 314 | 76 | 7 | 8 + 8 | 2,584 |
| 4×64 | 69 | 3,518 | 321 | 74 | 6 | 8 + 8 | 2,704 |
| 4×64 | 105 | 3,518 | 393 | 33 | 0 | 4 + 0 | 1,086 |
| 6×64 | 156 | 5,500 | 420 | 38 | 0 | 4 + 0 | 1,694 |
| 16×256 | 1,086 | 58,085 | 518 | 45 | 0 | 6 + 0 | 22,156 |
| 16×256 | 1,150 | 58,085 | 517 | 42 | 0 | 4 + 0 | 17,836 |
| Archived 883 | 881 or 882 | 50,512 | 616 | 42 | 34 | 6 + 1 | 20,346 |

Dates include auxiliary variables. Remaining unscreened rows beyond the quota are skipped. On the shaped full export, 37,888 lane clocks account for 49% of 77,766 variables. There are 43,760 optional intervals and 5,055 named free choices (4,736 shift, 256 select, 63 constant). At T = 1,150 closure removes 92,238,337 issue and 343,518,464 lane values. **No individual implementation bit was directly fixed in the noncontradictory cases.** Broadcast elimination was absent from these exports. No separate claim about its impact follows.

### Matched search and proof effort

OR-Tools 9.15.6755, one worker, makespan alone, seeds 0/1/2, one requested deterministic unit per search. Actual consumption is in [solves.csv](solves.csv). No wall-clock cutoff. All arms use the same source and hint policy. Stage 1 invokes no solver, so it consumes zero solver deterministic units. Sorting, temporal closure, candidate scans, validation and protobuf construction cost CPU and memory outside that counter. The full shaped case processed 184,914 distinct temporal edges and 48,670 supported unit issues. Counts above quantify the work and added terms. No end-to-end runtime speedup is inferred.

- **Base** adds only the cap. **Dates** writes back proof-derived domains. **Windows** adds retained individual rows to Dates. **Joint** also adds cross-resource consequences. Where Joint and Windows have identical bytes we solve only Windows. **Lifted** is a separate uncapped comparison against the untouched model.
- **Root** is a separate seed-zero diagnostic with the objective retained and all feasible solutions preserved in presolve. Reported narrowed domains can reflect an incumbent cutoff. They never feed the proof. Search uses ordinary presolve. Row counts include intervals, with blanks where no presolved model survived.
- **Table** shows root lower bound, ordinary presolved variables/constraints, median branches/conflicts, median deterministic effort to prove infeasibility or reach the common goal, and maximum search-worker RSS in MiB including model import. Each search outcome lists the validated simulator cycles in seed order when a witness exists. Scheduled ticks equal simulator cycles on these replays. UNKNOWN means no schedule or exclusion was obtained. It counts as censored effort.

| Case | Arm | Root | Presolved | Branches / conflicts | Det to goal or proof | Outcome | MiB |
|---|---|---:|---:|---:|---:|---|---:|
| 2×64 ≤33 | Base | 32 | 1,884 / 7,227 | 46,698 / 7,371 | — | UNKNOWN ×3 | 170 |
| | Dates | 32 | 1,884 / 7,227 | 46,699 / 7,371 | — | UNKNOWN ×3 | 168 |
| | Windows | infeasible | — | 0 / 0 | 0.0005161 | infeasible ×3 | 116 |
| | Joint | infeasible | — | 0 / 0 | 0 | explicit contradiction | 108 |
| 2×64 ≤34 | Base | 32 | 1,884 / 7,243 | 50,176 / 6,303 | — | UNKNOWN ×3 | 168 |
| | Joint | 33 | 1,885 / 7,261 | 51,979 / 7,731 | — | UNKNOWN ×3 | 169 |
| 4×64 ≤68 | Base | infeasible | — | 0 / 0 | 0.0010273 | infeasible ×3 | 149 |
| | Joint | infeasible | — | 0 / 0 | 0.0010993 | infeasible ×3 | 147 |
| 4×64 ≤69 | Base | 69 | 4,823 / 16,315 | 2,417 / 251 | — | UNKNOWN ×3 | 391 |
| | Joint | 69 | 4,825 / 16,332 | 2,440 / 276 | — | UNKNOWN ×3 | 391 |
| 2×64 ≤52, goal 51 | Base | 32 | 2,186 / 8,212 | 38,491 / 1,206 | 0.006476 | 47 / 51 / 51 | 196 |
| | Windows | 33 | 2,187 / 8,216 | 34,624 / 1,446 | 0.006884 | 46 / 51 / 51 | 197 |
| 4×64 ≤105, goal 104 | Base | 68 | 4,824 / 17,711 | 13,489 / 379 | 0.022353 | 104 / 104 / 104 | 385 |
| | Windows | 69 | 4,825 / 17,714 | 12,892 / 360 | 0.023935 | 104 / 104 / 104 | 385 |
| 2×64 uncapped, goal 51 | Original | 32 | 2,186 / 8,265 | 34,980 / 1,495 | 0.006500 | 51 / 51 / 49 | 195 |
| | Lifted | 34 | 2,186 / 8,265 | 36,707 / 1,619 | 0.006498 | 44 / 51 / 51 | 195 |

The additional lower bound survived removal of the cap. The primal effect changed direction across seeds. There is no consistent search or memory win. The two-round baseline at 33 was unresolved, so a finite proof speedup ratio would be misleading. A zero for Joint is the CP-SAT counter on an explicit false constraint. Stage 1 had already proved the exclusion.

**What propagation already gets.** In separate [per-row probes](probe.py), add the integer negation of one derived row to Base. CP-SAT Lab removes objective and hints, disables probing and symmetry, and stops at root. It refuted 2/14 at 2×64 ≤33, 1/19 at ≤34, 0/4 at ≤52, 3/16 at 4×64 ≤69 and 0/4 at ≤105. All 57 used zero branches. The other 51 were UNKNOWN. A refutation shows that this test can recover the implication. It does not establish that the unmodified root stored the row. These probes are separate diagnostics, never a selection input.

### Does the choice score predict effort?

The [metric](../../../scripts/research/reduction_metrics.py) adds free named implementation bits to the sum of log₂ of exact domain cardinalities for issue, lane, CSE and splat clocks. Each one-hot arm counts separately. It includes inactive clocks and ignores correlations. No arm adds certified permutations, so the separate symmetry adjustment is zero throughout. This experiment cannot calibrate a symmetry weight.

For the 18 goal hits at T = 52 and 105 (Base, Dates, Windows × three seeds × two instances), Spearman correlation with deterministic effort to first improve the hint is **+0.700 pooled** and **−0.416 within each instance**, using average ranks for ties. Size and target change together across instances. The three variants share inputs, and first improvement is a very early event. These descriptive values give little support for ranking reductions by this score.

- Dates reduces the input score from 11,248 to 6,595 and from 27,360 to 17,581. In all six matched comparisons to Base the first-hit times, branch counts and conflicts are identical. The root scores already agree at 6,583 and 17,515 respectively.
- At T = 33 Dates and Windows have the **same** 3,814 input score, yet only Windows finishes the proof in budget. At T = 34 every root retains 168 choice bits, 2,542 issue values and 7,680 lane values. At T = 69 the four-round roots retain 344 bits, 16,064 issue values and 45,824 lane values. Aggregate budgets can improve bounds while leaving marginals unchanged.

**Next experiment.** Separate windows using dates conditional on a member's own presence, especially on the archived 883 source. Require source paths or guarded implications, then compare against the existing endpoint service proof. The six surviving single-resource rows there already cost roughly 20,000 terms with their joint consequence. Gate additional rows on proof utility.

### Reproduction

To reproduce this historical control on [#952](https://github.com/jmalicki/anthropic-perf-eval/pull/952), disable the default floor with the debug flag shown below. Use fresh output directories. Run builds, exports, tests and native replay under `scripts/build_slot.py run --slot any-build`, and exported-model solves and probes under `--slot S`. Build once with `./scripts/build_scheduler_rs.sh --release`. The export-only hook intentionally exits with an error. Require the literal success message and a fresh file. Rounds 2/4/6 use batch 64, round 16 uses 256. For the separate native control decompress `docs/research/native-proof-strength/native-control.pb.gz` to `model.pb`.

```bash
set -eu
mkdir -p build/k1-demo
d=build/k1-demo
args=(--rounds 2 --batch-size 64 --greedy-barriers none --greedy-priority wavefront
      --greedy-split-shift --pressure-inflation-threshold 0.95 --merge-hash-stages
      --index-form mirrored --cached-select bits --cpsat-split-shift-hint
      --cpsat-greedy-bounds policy-only --cpsat-objective makespan --cpsat-workers 1 --debug-ablation disable-makespan-floor)
test ! -e "$d/model.pb"
uv run python scripts/build_slot.py run --slot any-build --who k1 --purpose export --minutes 2 -- \
  env CPSAT_EXPORT_ONLY=1 CPSAT_EXPORT_MODEL="$d/model.pb" .venv/bin/python generate_ssa_kernel.py \
  "${args[@]}" --cpsat-deterministic-time 0.01 > "$d/export.log" 2>&1 || \
  grep -F 'CP-SAT export-only: model written without solving' "$d/export.log"
test -s "$d/model.pb"
for option in '' '--check'; do
  uv run python scripts/build_slot.py run --slot any-build --who k1 --purpose derive --minutes 2 -- \
    .venv/bin/python -m scripts.research.reduction_stage "$d/model.pb" --target 33 --out "$d/2t33" $option
done
uv run python scripts/build_slot.py run --slot S --who k1 --purpose solve --minutes 2 -- \
  .venv/bin/python -m scripts.research.reduction_solve "$d/2t33/lifted.pb" \
  --budget 1 --seed 0 --goal 51 --output "$d/lifted.json"
cp "$d/lifted.solution.json" "$d/solution.json"
uv run python scripts/build_slot.py run --slot any-build --who k1 --purpose replay --minutes 2 -- \
  env CPSAT_REPLAY_DIR="$d" .venv/bin/python generate_ssa_kernel.py "${args[@]}" \
  --cpsat-deterministic-time 1 --validate --output-json "$d/schedule.json" --save-kernel "$d/kernel.json"
```

Use the targets in the census and the arm, seed, goal and budget columns of the solve CSV for the other runs. For root rows pass `--root`. Use the original export for the uncapped control. For probes run `PYTHONPATH=. .venv/bin/python docs/research/k1/probe.py DIRECTORY...` under S on checked directories. Replay always uses the original bytes. Never use the replay's all-fixed solver bound.

All 24 feasible search vectors were replayed against byte-identical original models, lowered and checked with symbolic dataflow, reference values and sampled frame preservation. Root-only diagnostics are excluded. No new full-size executable was generated for the strict upstream harness. With the pass absent, the default two-round batch-64 generator (one worker, one deterministic unit) on clean `ccc62324c` and the experimental checkout produced byte-identical models and 55-cycle kernels. The two shaped smaller exports also match the hashes in #943.
