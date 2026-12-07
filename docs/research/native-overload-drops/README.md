# Graded capacity drops for the native 882 decision

The source is the full [native 883 model](../native-proof-strength/README.md), uncompressed SHA-256 `2ba06456f1b1cc7217983e36f183c998bd617aa3e7bc210967681ce3330603a7`. This standalone model adds `makespan <= 882` without changing the makespan variable's original domain. The [advance-542 projection witness](witness.json.gz) comes from `24d77f95`: it satisfies all original rows except the ALU and VALU cumulatives, with 14 ALU and six VALU unit-issue excesses. Its complete original variable assignment is used, not its projection-only auxiliaries.

For each overloaded tick, the builder selects exactly the excess number of active unit issue intervals, 20 total. On these intervals only, their occurrence in the corresponding engine cumulative is replaced with a clone guarded by all original presence literals and `not drop`. A drop bit implies each original presence literal. The original interval constraints, all other resource occurrences, every other source constraint, original clock and encoding domains and all choices remain intact. The objective is the sum of the 20 drop bits. It supplies the complete witness with all 20 bits set as a hint. The selected 20 are a minimum set for this witness because its overloaded ticks are disjoint unit-issue slots; that is not a statement about another schedule.

Every original 882 schedule extends to this model with all drop bits zero; conversely any zero-cost assignment satisfies the original 882 model. Thus a certified positive lower bound for the drop objective would exclude the full native 882 decision. Positive-cost assignments are diagnostic relaxations, not legal original schedules. A zero-cost solution still needs independent source-model validation and native replay before being presented as a physical schedule. No clock or mode is fixed by the formulation.

The auxiliary protobuf SHA-256 is `50aa5e7391664f324745b9c5822db49ecc50838d9ccbe63151e4ccc4b5421604`; the archived witness gzip SHA-256 is `d35a4f322572d777d6f2682466a93c170bb7f895f3f8175d4565fb016eee5219`. With every variable fixed to the supplied hint, CP-SAT independently accepted cost 20 in 0.00000001 deterministic units; the resulting fixed-model bound of 20 is only a witness check, not a lower bound on the unrestricted auxiliary model. [Check receipt](witness-check.json) · [selected intervals](selected.json)

In a separate unrestricted one-worker, seed-0 optimization with an eight-unit deterministic budget, CP-SAT returned `UNKNOWN` at 8.002121 deterministic units, 8,936 branches, seven conflicts, 8,160,745 integer propagations and 22,350 LP iterations. Its reported lower bound was −6; nonnegativity of the Boolean sum gives the stronger trivial bound zero. Before presolve CP-SAT accepted the complete 20-drop hint as feasible, but after presolve it reported an incomplete hint and returned no solver incumbent. The separate fixed-hint check above confirms the cost-20 assignment; it is not a reported incumbent from this optimization. There is no positive lower bound, zero-drop contender, native replay, or conclusion about the original 882 decision. [Optimization receipt](optimization.json)

## Reproduce

From the repository root with Python and OR-Tools 9.15.6755, use the shared solver slot. Each output directory must be new and have an existing parent. Both commands use one worker, seed zero and a 600-second wall-clock backstop; interruption by that backstop leaves a run incomplete at its consumed deterministic time.

```sh
run=$(mktemp -d "${TMPDIR:-/tmp}/native-drops.XXXXXX")
uv run python scripts/build_slot.py run --slot S --who native-drop-check --purpose 'Check complete drop witness' --minutes 10 -- \
  uv run python docs/research/native-overload-drops/study.py \
  docs/research/native-proof-strength/native-control.pb.gz docs/research/native-overload-drops/witness.json.gz \
  "$run/check" --verify --budget 1
uv run python scripts/build_slot.py run --slot S --who native-drop-solve --purpose 'Optimize unrestricted drop objective' --minutes 20 -- \
  uv run python docs/research/native-overload-drops/study.py \
  docs/research/native-proof-strength/native-control.pb.gz docs/research/native-overload-drops/witness.json.gz \
  "$run/solve" --budget 8
python -m pytest -q tests/test_native_overload_drops.py
```

## Explicit served encoding

The optional `--served` formulation keeps 14 mandatory clones with the original `not drop` guard. Each of the six optional clones instead has one new Boolean `served` as its only guard, with the exact equation `served + drop = presence`. For a negative source literal, the right-hand side is `1 - base`. Both new variables are completely hinted; on the checked 20-drop witness, each drop is one and each served is zero. This is equivalent for all assignments, including optional intervals absent in the source. It is a separate representation of the same zero-cost decision, not a restriction on clock or encoding choices. The served model SHA-256 is `de4aa8736ff46dd6423d43dbe56840d9977c2d1dcaa31a1e5c859dd4bbe9c0dc`.

The served model's complete 20-drop hint was independently checked with every variable fixed: CP-SAT accepted it and returned `OPTIMAL` 20 at 0.00000001 deterministic units. This proves feasibility of that hint only; the reported bound 20 belongs to the fixed model. [Served witness receipt](served-witness-check.json)

In the matched unrestricted eight-unit run, the served model returned `FEASIBLE` cost 20 at 8.002112 deterministic units, with observed solver bound −6, 8,936 branches, seven conflicts, 8,160,746 integer propagations and 22,350 LP iterations. It recorded the complete hint as a solver incumbent. The original multi-guard run returned `UNKNOWN` without a solver incumbent at 8.002121 units; its log reported the presolved hint as incomplete, with 70,562 of 70,568 non-fixed variables hinted. Both logs accepted the original complete cost-20 hint before presolve and recorded an initial bound of −6. The served log did not report an incomplete presolved hint. This comparison demonstrates retention of the incumbent in this run; it does not establish the internal cause of the original hint loss. Neither model found a zero-drop schedule or a positive lower bound. [Served optimization receipt](served-optimization.json)

To reproduce the served variant, use fresh output directories and the same commands above with `--served` added to both study invocations. The source model, witness, solver parameters and budgets are the same. `tests/test_native_overload_drops.py` exhaustively checks the served equation for positive and negative presence literals and audits the full source model's cloned intervals and complete hints.
