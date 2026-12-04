# Four-tick ALU/VALU service frontier

At a makespan cap of 882 on the [native control model](../native-proof-strength/README.md), the proved four-tick service frontier adds the necessary inequality **S + K ≤ 920**, where `S` is the original number of vector-to-scalar shifts and `K = F + C` counts selected FMA encodings and active shared subtracts. All encoding modes remain open. Together with `S ≥ 905 + K` (also obtained by the [vector ceiling study](https://github.com/jmalicki/anthropic-perf-eval/pull/551)) and the existing `0 ≤ K ≤ 5` proof, this leaves **910 ≤ S ≤ 915 when K = 5**. This rules out the pair `(S, K) = (916, 5)` beyond the simpler weighted endpoint relaxation. None of these necessary conditions produces a complete 882 schedule.

## Joint startup projection

The source protobuf's uncompressed SHA-256 is `2ba06456f1b1cc7217983e36f183c998bd617aa3e7bc210967681ce3330603a7`. The projected threshold model uses original ALU, VALU, LOAD, FLOW and STORE unit issue rows and capacities, guarded and unconditional clock-lag implications, the original Boolean encoding rows, and source-proved earlier compulsory-work caps of 8, 40 and 74 through ticks 1–3. It also applies the proved four-tick compulsory weighted cap `A₄ + 8V₄ ≤ 134`. It relaxes the full schedule, so an upper bound in this model applies to every original schedule; its witnesses are projection assignments, not complete native schedules. `A₄` and `V₄` count only compulsory arithmetic issues under the source's balanced-guard accounting.

For each dominance query `V₄ ≥ v`, CP-SAT maximizes `A₄`; one worker, seed 0, linearization level 2 and a four-deterministic-unit limit were used. The model does not fix S, K, or any encoding mode.

| Minimum V₄ | Maximum A₄ | Status | Deterministic units | Projection witness (A₄,V₄) |
| ---: | ---: | --- | ---: | --- |
| 11 | 42 | OPTIMAL | 0.693473 | (42, 11) |
| 12 | 38 | OPTIMAL | 0.630983 | (38, 12) |
| 13 | 30 | OPTIMAL | 1.036393 | (30, 13) |
| 14 | 22 | OPTIMAL | 0.755372 | (22, 14) |
| 15 | none | INFEASIBLE | 0.323042 | — |

The four feasible projected assignments are archived in the [frontier receipt](frontier-receipt.json) and were independently replayed against rebuilt projection constraints. The `V₄ ≥ 15` proof also means `V₄ ≤ 14`. A timed-out dominance query falls back to the physical ALU capacity rather than an unproved bound.

## Combining the endpoints

A source check verifies the uncapped native arithmetic demand formulas `ALU = 3239 + 8S + T₂` and `VALU = 6177 − S + K`, including all 3,816 shift bits and all 323 K bits. Here `T₂ ≥ 0` is the number of the three ternary constant sites using the ALU arm; dropping it relaxes the ALU requirement. Under H882, the checker places all 256 select issues and 67 shared subtract issues wholly within middle ticks `[4,879)`. It also checks the original three-tick drain certificate: compulsory drain has at most 64 weighted lanes, and no compulsory arithmetic issue can run on the final tick. Thus, writing `Dₐ,Dᵥ` for the two compulsory drain counts,

```text
0 ≤ Dₐ ≤ 24,  0 ≤ Dᵥ ≤ 8,  Dₐ + 8Dᵥ ≤ 64
A₄ + Dₐ ≥ 3239 + 8S − 875×12
V₄ + Dᵥ ≥ 6177 − S + K − 875×6
```

The 875 middle ticks are `[4,879)`. These inequalities enlarge the feasible set: they do not require a joint middle schedule or tie its modes to a particular startup witness. Exhaustive integer enumeration of `0 ≤ K ≤ 5`, `0 ≤ S ≤ floor((7261 + 48 + 24)/8) = 916`, and all nonnegative integer drain allocations under the stated caps uses the dominance bounds above. It gives:

| K | Remaining S in the relaxation |
| ---: | --- |
| 0 | 905–916 |
| 1 | 906–916 |
| 2 | 907–916 |
| 3 | 908–916 |
| 4 | 909–916 |
| 5 | 910–915 |

Thus every remaining pair has `S + K ≤ 920`. Relative to the same drain calculation using only `V₄ ≤ 14` and `A₄ + 8V₄ ≤ 134`, the joint frontier removes only `(916,5)`. An integer relaxation witness for each remaining S,K pair is in the receipt; these are not original-model witnesses. Unit tests independently enumerate the finite drain choices and check the excluded pair.

## Raw K=5 root propagation

A separate root-only probe uses the raw source model with `M ≤ 882` and `K = 5`, keeping all original constraints and removing the objective and hint for the probe. The first arm adds no other row; the second adds the implied full-sum cut `S + K ≤ 920`; the third creates an exactly channeled K-count variable and expresses the same cut using the original named `total_shifted_ops` and that variable. The builder checks the source's exact 3,816-bit definition of `total_shifted_ops` before running. Each arm uses one worker, seed 0, a four-deterministic-unit budget and a 300-second wall backstop.

| Root arm | `total_shifted_ops` domain | All shift-bit domains | Deterministic units |
| --- | --- | --- | ---: |
| Original | [890, 918] | [0, 1] | 2.297518 |
| Full-sum cut | [890, 915] | [0, 1] | 2.370502 |
| Channeled K-count cut | [890, 915] | [0, 1] | 2.297726 |

All three returned `UNKNOWN` at the requested root stop, with 8,242 branches and seven conflicts. The named makespan domain stayed [880, 882], and all 323 individual K-bit domains stayed [0, 1]. The channeled K auxiliary's reported domain remained [0, 323] despite the source-bit equality and imposed `K = 5`. Thus the cut exposes a tighter aggregate shift upper bound, while these reported marginal bit domains do not change. This is neither an optimization run nor a full infeasibility proof. [Full root-domain receipt](root-receipt.json.gz)

## Reproduce

Use the project Python environment and solver slot S; every output directory must be new with an existing parent. The budget is deterministic, with a 300-second wall-clock backstop; a backstop stop is incomplete. The source audit checks the global count formulas, 323 middle issue guards, 64-lane drain and 52,655 compulsory arithmetic lanes. The witness replay checks the reported feasible projection assignments; it does not re-prove the optimization bounds.

```sh
run=$(mktemp -d "${TMPDIR:-/tmp}/native-w4.XXXXXX")
uv run python scripts/build_slot.py run --slot S --who native-w4-frontier --purpose 'Four-tick service dominance bounds' --minutes 20 -- \
  uv run python docs/research/native-w4-service-frontier/study.py \
  docs/research/native-proof-strength/native-control.pb.gz "$run/frontier" --budget 4
uv run python docs/research/native-w4-service-frontier/replay.py \
  docs/research/native-proof-strength/native-control.pb.gz docs/research/native-w4-service-frontier/frontier-receipt.json
uv run python scripts/build_slot.py run --slot S --who native-w4-root --purpose 'K5 root domain comparison' --minutes 15 -- \
  uv run python docs/research/native-w4-service-frontier/root_probe.py \
  docs/research/native-proof-strength/native-control.pb.gz "$run/root" --budget 4
uv run python -m pytest -q tests/test_native_w4_service_frontier.py
```
