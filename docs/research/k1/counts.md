# Can Stage 1 prove useful implementation counts beyond the static floor?

**Yes for shift counts. We found no consistent reduction in time to prove optimality.** This recheck uses the default floor from [#952](https://github.com/jmalicki/anthropic-perf-eval/pull/952) at `58ff88cff`. The [original experiment](README.md) used a disabled floor. The default already reaches 34, 71, 127 and 1,087 on the four shaped exports. Both arms retain it. The count experiment runs separately, with no compiler, solver or default changes.

[Count proofs by family](counts.csv) · [Search, root and negation probes](count-solves.csv) · [Stage 1](../../../scripts/research/reduction_counts.py) · [Proof lemmas](../../../verification/resource_window.py) · [Tests](../../../tests/test_reduction_counts.py)

All four shaped default exports matched the earlier explicit-floor exports byte for byte. Removing the single floor row reproduced each disabled-floor export. All 11 historical window receipts replayed against the corresponding sources. The 18 matched shaped searches, six root probes and nine negation probes reproduced their earlier model hashes, solver outcomes, branches and conflicts.

## What transfers

At four rounds and M ≤ 71, **91 to 94 of 280** shift decisions must be true. At most 11 of the 32 select bits can be true. The source model ties true select bits to arithmetic implementations. The result leaves every individual bit free in the root diagnostic. The first column below shows the count range after projecting source linear constraints and charging only jobs whose domains are inside [0,T). The second includes family windows and separation. Both are outer bounds. No claim is made that either endpoint is attainable in the scheduler.

| Source and target | Initial shift range | Refined shift range | All Stage 1 solver effort |
|---|---:|---:|---:|
| Shaped 2×64 ≤34 | 20–48 | 39–43 | 0.000284395 |
| Shaped 4×64 ≤71 | 75–98 | 91–94 | 0.0002944184 |
| Shaped 6×64 ≤127 | 0–182 | 3–180 | 0.000062518 |
| Shaped 16×256 ≤1087 | 1131–1615 | 1143–1611 | 0.000083229 |
| Archived 883 ≤881 | 891–916 | 902–914 | 0.000007573 |
| Archived 883 ≤882 | 885–918 | 896–916 | 0.000063013 |

The full graphs ran **count models only**. For the shaped 16-round input, 5,311 free resource guards include shared setup bits. The largest count model had 29 integer variables, 23 rows and no search branches. Finding its windows, traversing 48,670 unit jobs, rebuilding partitions, verifying the source hint and importing the protobuf cost CPU and memory outside solver deterministic time. A small deterministic counter does not establish end-to-end speed.

The archived ≤881 relaxation still admits counts, even though [stronger graph-specific work](../native-proof-strength/README.md) rules out that target. The 882 upper endpoint of 25 arithmetic selects is also weaker than the [priced service result](../native-proof-strength/priced-service.md) in combination with its other bounds. Treat these as controls on what the relaxation misses. On the shaped originals without the static floor, targets 33 and 70 were refuted in 0.00000257 units each. Both duplicate existing Rust bounds.

## Method and guarantee

1. Use the [K1 source checks and interval extractor](README.md). Verify a complete feasible hint and a single unscaled makespan objective. Close unconditional difference constraints at M ≤ T. A hint supplies a potential for shortest paths and never fixes an implementation. Charge an interval only on its actual engine, with its signed guard, constant nonnegative demand and contained start hull. Optional setup clocks may extend beyond T when inactive. No blanket deadline is imposed on them.
2. Classify resource guards by signed change in total demand across engines. For example, a shift replaces one vector slot with eight scalar issues. Choose the three largest families, with deterministic ties. This picks count objectives only. The source column indices and an example variable name identify each family in the receipts. No variable name or instruction ID enters selection.
3. For an unconditional linear upper side, substitute the minimum over its domain for each term outside the guard set. Similarly project the negation of a lower side. Dropping holes is a relaxation. Include the K1 [0,T) resource rows. A negative literal contributes a constant minus its positive bit. Shared producers are counted by actual interval membership.
4. For each endpoint, group bits by **all signed coefficients in every retained row and the objective**. A group of n bits becomes one integer in [0,n]. Every original bit vector maps to these counts. Each integer value expands to that many ones with identical projected activities, including the objective. Only the projection has this equivalence. No symmetry assumption reaches Stage 2.
5. Optimize the count with stock CP-SAT, one worker, seed zero and zero gaps. After the first optimum add family time spans per engine. At each refinement expand the optimum deterministically by choosing the first members. Use [CP-SAT Lab's earliest-deadline check](../../../packages/cpsat_lab/cpsat_lab/issue_bounds.py) on active unit-demand jobs forward and backward. A missed deadline proposes a window. Recompute its inequality over **all** supported jobs, including inactive alternatives and weighted demands. Repartition from the original columns. This bounded separation avoids enumerating all pairs of clock dates. A candidate that passes may still violate precedence, scratch or other constraints.
6. Stop after eight refinements, no new rows, or the 0.05 deterministic limit per endpoint. Only OPTIMAL gives an endpoint. FEASIBLE or UNKNOWN gives no new exclusion. Earlier exact bounds remain valid. An INFEASIBLE relaxation or independently proved lower count exceeding the upper count certifies M ≥ T+1. Only that floor transfers to the uncapped source. Otherwise the two arms are the original model with M ≤ T and the same model plus proved count ranges. Both remove a hint above T. Neither imports the closed clock domains. Every assignment satisfying the target survives.
7. The checker reconstructs from original bytes and reruns stock CP-SAT, comparing models and the receipt, with effort rounded to twelve significant digits for serialization. This trusts the solver's exact statuses. It is not an independently checkable CP-SAT proof trace. Z3 checks the local column and box arithmetic. Negative and exhaustive fixtures include unequal window columns, signed guards and independently feasible endpoint relaxations with contradictory optima.

In OR-Tools 9.15 the [cumulative LP energy cut registration](https://github.com/google/or-tools/blob/v9.15/ortools/sat/linear_relaxation.cc#L1595-L1626) checks for variable duration, demand or capacity. Fixed unit jobs with optional presence alone do not activate it. The separate [overload propagator](https://github.com/google/or-tools/blob/v9.15/ortools/sat/cumulative_energy.cc) can prune individual activities. Recheck the need for explicit budgets if the upstream behavior changes. We used stock 9.15.6755 throughout.

## What stock CP-SAT already proves

For each nontrivial endpoint, append its integer negation to the **baseline** at the same cutoff. Retain the makespan objective and use one worker, seed zero, linearization level two, zero gaps and 0.5 deterministic units per probe. Both constant endpoints at two rounds and the select endpoint at four rounds were refuted without branching. All six shift probes remained UNKNOWN after 3,725 to 8,662 branches. The count model proves those six implications cheaply. The probes ask about a restricted assignment set and do not measure a whole-schedule speedup.

## Matched detailed solves

Both arms used the same source, target, hint policy, one worker, linearization level two, zero gaps, seeds 0/1/2 and one requested deterministic unit **total**. The count arm debits all six Stage 1 endpoint searches first. Replay checks are diagnostics outside the search budget. The solver can slightly overrun a requested limit. Full counters and actual consumption are in [the CSV](count-solves.csv).

All 18 shaped runs returned UNKNOWN. Neither arm found a witness or excluded its target. No time to a common goal or simulator cycles can be reported for these runs. One extra presolved row survived at two and four rounds. Independent root probes used seed zero and up to one unit with feasible solutions retained. Root lower bounds were 34, 71 and 127 in both arms. Reported bit counts and marginal clock domains agreed.

| Rounds | Presolved variables | Presolved rows, base → counts | Median branches | Median conflicts | Peak worker MiB |
|---|---:|---:|---:|---:|---:|
| 2 | 1882 | 7201 → 7202 | 21570 → 23202 | 634 → 735 | 170 → 169 |
| 4 | 4823 | 16315 → 16316 | 7731 → 5337 | 294 → 265 | 389 → 389 |
| 6 | 7439 | 26651 → 26651 | 6534 → 6540 | 521 → 520 | 399 → 398 |

Fewer branches in a censored run need not mean less work. For a completed control we regenerated the sorted 3×16 graph with the default floor and no greedy issue cap. At M ≤ 53 all six runs proved 53 with identical per-seed branches and conflicts. Median deterministic effort to proof was **0.306884 versus 0.306959** including Stage 1. Each solution replayed against all 1,488 coordinates of the fresh source and passed symbolic, reference and sampled frame checks. Each executed in **53 simulator cycles** under graded execution.

The previous archived control used narrower clock domains and two pause bundles. It measured 55 simulator cycles for 53 scheduled ticks. The difference comes from the execution contract. All three stored [floor-decision assignments](../native-proof-strength/floor-decision-search.md) at 53 and 79 ticks satisfied the new capped models and their count budgets. The first 79-tick assignment has nine shifts and the second has fourteen. Neither supplied a hint to the count solver.

## Time to prove an optimum from a greedy start

The floor-target runs above never finished. To measure time to proof, we let both arms optimize from the same **verified greedy start** at a limit of **24 deterministic units** per run. Both retain the default floor, the original greedy hint and the makespan objective. The only common cutoff is M ≤ U, where U is the verified hint's makespan. Since the hint is feasible, this preserves every optimum. The transferred count rows preserve every assignment under that cutoff. We did not use any known optimum to choose a cutoff.

Each instance uses height four, 31 nodes, the default emission, one Python OR-Tools 9.15.6755 worker, linearization level two and zero gaps. The first sweep used seeds 0, 1 and 2. We added seeds 3, 4 and 5 for 4×24 after seeing a change in seed zero. The [per-run CSV](optima.csv) includes source and arm digests, presolve counts, deterministic effort, branches, conflicts and worker RSS. The count arm debits all Stage 1 solver effort against the 24 units. Each optimized vector was also checked against the other arm and replayed on the unmodified source, with symbolic verification, reference values and four sampled frame checks.

| Instance | Greedy U | Proved ticks and simulator cycles | Added rows | Median deterministic units, base → counts |
|---|---:|---:|---:|---:|
| 2×32 | 44 | 35 | 2 | 0.296671 → 0.297268 |
| 3×16 | 63 | 53 | 1 | 0.127743 → 0.127750 |
| 3×24 | 68 | 54 | 1 | 0.461592 → 0.462110 |
| 4×16 | 88 | 73 | 0 | 0.618212 → 0.618212 |
| 4×24 | 96 | 74 | 1 | 4.246138 → 4.233186 |

All 36 runs reached OPTIMAL. **Only one of 18 pairs changed the branch or conflict counts.** At 4×24 seed zero, K1 reduced total deterministic work by 15.5%, from 5.423206 to 4.581356. Each other pair took slightly more work with K1, including the three additional seeds. The small drop in the 4×24 median reflects the change in seed zero's rank. The paired results provide no repeatable speedup.

**Cost and scope.** This offline projection adds no variables to the scheduler. The first four instances used 6–14 tiny Stage 1 solves and transferred zero to two count rows. At 4×24 the 247 resource guards needed at most 17 count variables and 16 rows per solve. The twelve Stage 1 solves used 0.00004732 deterministic units in total. The only transferred row allowed 136 of the 179 eligible operations to shift. The projected upper bound tightens to 102 at M ≤ 73, measured separately. The proof for that stronger row requires its cutoff. A future experiment could activate it conditionally during the proof once the solver has a 74-tick incumbent.

**Recommendation.** Keep count projection experimental. Its clearest use is answering conditional count queries about shifts. Global counts leave many ways to distribute the same work. Before adding more rows to the detailed solver, test smaller groups whose implementation choices compete for the same local time windows.

## Reproduction

Use the [K1 export recipe](README.md#reproduction) **omitting** `--debug-ablation disable-makespan-floor` for shaped 2, 4, 6 and 16. Keep the debug flag only for the two historical sub-floor controls at 33 and 70. Decompress `docs/research/native-proof-strength/native-control.pb.gz` for the archived 883 graph. For the 3×16 and 5×32 controls, generate fresh exports using the sorted and native [#952 replay recipes](../native-proof-strength/floor_decision_replay.py) with one worker and a pure makespan objective. All source hashes are in the CSV.

Run these commands under solver slot S with a fresh output directory. Replace the target, seed and source for each case. The counts command accepts `--refinements 0` for the initial relaxation only. A lifted proof emits `lifted.pb` in place of `counts.pb`.

```bash
d=build/counts-4
for flag in '' --check; do
  .venv/bin/python -m scripts.research.reduction_counts model.pb --target 71 --out "$d" $flag
done
remaining=$(.venv/bin/python -c 'import json,sys; print(1-json.load(open(sys.argv[1]))["deterministic_time"])' "$d/receipt.json")
for seed in 0 1 2; do
  for arm in base counts; do
    budget=1
    if [ "$arm" = counts ]; then budget=$remaining; fi
    .venv/bin/python -m scripts.research.reduction_solve "$d/$arm.pb" \
      --linearization-level 2 --seed "$seed" --goal 71 --budget "$budget" --output "$d/$arm.$seed.json"
  done
done
```

For root diagnostics use `--root --seed 0 --budget 1` on each arm. For each count row [L,H] over n bits, append the side [0,L−1] or [H+1,n] alone to base.pb if nonempty, and run the negation probe above. No full-size detailed solve is needed.

For the completed control export the sorted 3×16 graph with the command below, setting `CPSAT_EXPORT_ONLY=1` and `CPSAT_EXPORT_MODEL` to a fresh path. Use T = 53. For each replay copy that unmodified export to model.pb and the solution vector to solution.json in a fresh replay directory, unset the export variables and set `CPSAT_REPLAY_DIR` to that directory. Use a build slot for both export and replay.

```bash
.venv/bin/python generate_ssa_kernel.py --forest-height 4 --batch-size 16 --rounds 3 \
  --cpsat-lane-model sorted --cpsat-random-seed 0 --cpsat-workers 1 \
  --cpsat-deterministic-time 1 --cpsat-objective makespan --validate
```

For the time-to-optimality sweep, export each table instance with `generate_ssa_kernel.py --forest-height 4 --n-nodes 31 --rounds R --batch-size B --cpsat-workers 1 --cpsat-objective makespan --force-zero-gap --cpsat-deterministic-time 24`. Use the same export and replay procedure above without any emission flags. Pass the verified greedy makespan U from the table to `reduction_counts --target`, replace the one-unit total with 24 in both arms including the subtraction for Stage 1, omit `--goal` and include seeds 3–5 for 4×24. Read time to OPTIMAL from the response deterministic time and add the debited Stage 1 cost for counts. To check the separate 4×24 bound at 73, run the count step alone with `--target 73` on its original source. The solver does not use this extra query in the matched runs.
