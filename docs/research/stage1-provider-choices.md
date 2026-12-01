# Stage 1 selection of typed providers

The compiler can now express a choice as a typed boundary with demanded outputs. A provider owns a tuple of value or effect ports and requires typed input ports. A single literal selects the whole provider, including its multi-output definitions. Consumers of one equivalent value may share a producer. A shared setup cost is charged once if any selected provider requires it. A setup that establishes a semantic value, ordering, or frame obligation also needs explicit provider ports for those obligations.

The core lives in `solver.count_bounds.providers`. It extends the existing Stage 1 count-bound approach to covers whose providers can span sites. It uses the same arithmetic pooling convention as the site model and keeps the count relaxation separate from timed scheduling. Selected providers must cover every demanded port, including declared effects, without duplicate definitions or cycles. Inputs borrowed from the surrounding graph are explicitly marked. One output's last semantic use can be independent of its sibling outputs. Materializers agree on exact `Port(key, kind)` values, which can encode representation, width, and memory-state epoch.

`solve(problem, tie_limit=..., deterministic_time=...)` returns the validated cover baseline, a scoped count objective and bound when available, cover candidates for measurement, and explicit tie status. The result always marks higher-count covers unresolved. A cover above the count optimum can still schedule faster if the optimal count cover packs poorly. Only a certified cycle lower bound strictly above a replayed feasible upper bound may exclude a candidate while preserving ties. The normal refine path supplies proposals and never supplies exclusions. A finite tie budget reports an incomplete frontier when it reaches its limit. A timeout preserves the baseline and the available covers, and never certifies that other covers are impossible. The post-solve validator checks coverage and order independently. Actual effect equivalence, software layout, scratch and dependencies require the producer's witness and native rebuild.

## Straight-line and indirect-flow choices

An indirect jump provider can compete with a straight-line SELECT provider if both expose the same live outputs and ordered memory effects. It must charge runtime code-address creation, dispatch, rejoin, and the executed body along a justified path. A uniform executed footprint for all variants gives a common Work vector. Correlated regions with differing paths require correlated path accounting. Componentwise maxima over different paths are insufficient as a proof of the composed objective. A missing CFG or relocation envelope leaves that part of the frontier unresolved. Stage 1 does not treat an incomplete stage as a compiler exclusion.

The isolated dispatch consumer in [#155](https://github.com/jmalicki/anthropic-perf-eval/pull/155) models a four-way operand decision with three effects. It checks all four cases on the two supported simulators. The same provider interface compares explicit straight-line selects and runtime dispatch under fixed work loads that bind different engines.

## Native refine path

```sh
out=$(mktemp -d)
uv run python -m scripts.emission_structure refine \
  --budget 0 --provider-budget 3 --execution-contract graded \
  --seed-plan docs/studies/stage1-portable-address-902-plan.json \
  --out "$out/winner-plan.json" --save-kernel "$out/winner.kernel.json" \
  --trace "$out/trace.json"
sh scripts/check_upstream.sh --strict --kernel "$out/winner.kernel.json"
```

The opt-in adapter matches native address cones in the current SSA and publishes one demanded address per disjoint cover. The selected provider IDs become native address-form choices. It checks the rebuilt SSA against the selected form definitions and replays values on both layouts before comparing actual cycles. The first measured run opened 32 address sites and got one complete optimum within the projected count envelope, 30 `c` and two `a`. The newly built candidate scored 900 cycles and tied the graded seed. Refine kept the seed. Existing address choices outside the matched covers carry through by default. The count objective excludes outside issue when the rebuild can change it. It remains a ranking input for proposal selection.
