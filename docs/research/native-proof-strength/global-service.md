# Two inequalities on the original native objective

The compiler model has 71,133 variables. Two aggregate inequalities over existing variables expose why its 883-cycle incumbent cannot reach 882 through retiming alone. Both hold over the entire original makespan domain, 878 through 12,027. They use `M` for makespan, `S` for the number of vector-to-scalar shifts, and `K` for the number of selected FMA and shared-subtract issues. All 323 optional instruction choices remain available to CP-SAT.

```text
60 M − 8 K ≥ 52,877
 6 M + S − K ≥ 6,197
```

The first row gives a lower bound of 882 cycles. At 882 it permits at most five optional vector issues. The second requires at least `905 + K` shifts at 882. The 883-cycle incumbent uses 904 shifts and has `K = 0`. Other emissions have different workload, latency and capacity constraints. [Original graph and physical tapes](README.md)

## Matched full optimization

| Formulation, one worker at seed zero | Incumbent | Lower bound | Branches | Conflicts | Deterministic time |
| --- | ---: | ---: | ---: | ---: | ---: |
| Original | 883 | 880 | 20,200 | 0 | 16.000393 |
| Original plus the two inequalities | 883 | 882 | 20,096 | 0 | 16.000503 |

The candidate preserves all 71,133 variables and has 345,129 constraints. Removing its last two rows reconstructs the original proto. The original 883 hint passes the complete assignment checker with both rows present. Both solves exhausted the same deterministic budget. The comparison establishes an improved bound on this full compiler export. The last cycle remains unresolved. [Paired solver receipt](global-service-optimization.json)

The feasibility-preserving root probes give the same diagnostic without running optimization search. With the original makespan domain, the two rows raise the reported lower endpoint from 880 to 882. Under the common query `M ≤ 882`, they narrow `M` from [880,882] to [882,882] and `S` from [885,918] to [905,918]. The two full-model root probes under this cap consumed 0.195497 and 0.196496 deterministic units. The four small startup proof runs used a separate 0.214174 deterministic units in total. [Root probes](global-service-domains.json) · [Source proof and deterministic work](global-service-certificate.json)

## Derivation

For any actual makespan, the source requires 52,655 compulsory arithmetic lanes. Before shifting coordinates, the checker verifies that every compulsory arithmetic interval starts at or after tick zero whenever present. The maximum compulsory work in ticks 0–2 is 74 lanes. The last three ticks permit at most 64 compulsory lanes. The intervening `M−6` ticks each offer 60 lanes. Every selected optional vector issue consumes eight additional lanes in that middle. Therefore `52655 + 8K ≤ 74 + 60(M−6) + 64`.

Separately, the original shift equality and vector interval presences give exactly `6177−S` compulsory vector instructions. At most 14 can issue in the first four ticks. At most eight can issue in the last three ticks because each takes eight of the available 64 lanes. Each of the `M−7` intervening ticks has six vector slots. All selected optional vector issues also fall inside this shorter middle. Therefore `6177−S+K ≤ 14 + 6(M−7) + 8`.

The startup computations use the upper endpoint of the source's own makespan domain. Every original schedule satisfies this redundant upper bound. The source-derived projections retain the relevant signed precedences, engine capacities and original encoding constraints. All instruction choices are open. They certify the weighted three-tick maximum and the four-tick vector maximum separately. The arithmetic allows both maxima simultaneously, which is sufficient for upper-bounding available service.

## Why the drain follows the actual makespan

Let `U` be the upper endpoint of the original makespan domain. For any one complete assignment with makespan `M`, assign the arithmetic coordinate `x′ = x + U − M` to each original numeric variable. Then `M′ = U`. Every difference `x ≥ y + d` is preserved; each enforcement literal keeps its truth value from the *original* assignment. The original Boolean guard and the translated numerical coordinate of that Boolean serve different purposes in the checker. The translation applies to a relaxation consisting of difference inequalities, widened coordinate intervals and selected issue resources. Scratch-size equations, Boolean domains and guard truth values retain their original coordinates in the source assignment. Translating all actual issue times by the same amount preserves capacity at each tick.

The checker computes unconditional outer bounds on the translated coordinates, anchors the makespan at `U`, and replays the drain proof there. The negative-coordinate bounds widen by `U − min(M)`. With the source-implied choice lags present, all 864 candidate drain intervals have mandatory store owners. As a cross-check, omitting those lags exposes four additional broadcast candidates. Placing any of them in the drain would require 512 weighted issues in a two-tick interval that supports only 136. Two stores can contribute up to 16 compulsory lanes in total at the earlier owner tick, and two can contribute 48 at the final owner tick. Shifting back gives the bound of 64 in `[M−3,M)` for every original assignment. [Checker](global_service.py)

Absolute release bounds put all 323 optional vector issues at tick four or later. Relative bounds, including the original conditional consumer disjunctions, put each of their starts at or before `M−36`. Thus none can displace the compulsory work counted in either endpoint window. These are integer implications on source variables; the resulting candidate appends two rows to the original proto and changes no variables, objective, or hint.

## Reproduce

Run from the repository root with the project's OR-Tools environment.

```sh
study=docs/research/native-proof-strength
scratch=$(mktemp -d)
export PYTHONPATH=packages/cpsat_lab:.
python -m scripts.build_slot run --slot S --who global-service --minutes 12 \
  --purpose 'compare unrestricted native objectives' -- \
  python "$study/global_service.py" "$study/native-control.pb.gz" --budget 2 \
  --export "$scratch/model.pb" --compare 16 > "$scratch/measurements.jsonl"
python -m scripts.build_slot run --slot S --who global-domain --minutes 5 \
  --purpose 'compare native root domains' -- \
  python "$study/global_profile.py" "$study/native-control.pb.gz" \
  "$scratch/model.pb" "$scratch/measurements.jsonl" --budget 2
python -m pytest -q tests/test_native_global_service.py
```
