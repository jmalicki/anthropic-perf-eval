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

## Optional correlated runtime issue objective

Supply `paths=PathEnvelope(...)` to opt into executed-path accounting. Each
`Scenario` describes one reachable path under a declared runtime domain and, if
necessary, compile-time provider guards. The adapter supplies the executed
work per provider for that path. Missing charges mean that provider has no
work on that path. A `SetupCharge` is owed once if any of its path-specific
users is selected. If it has no user list, it follows the globally activated
setup literal. Scenario background is explicit and independent of the static
problem background.

The model constrains a single issue-count objective by each active scenario's
resource use. A complete guarded envelope must cover every legal provider
cover. The solver audits that condition without adding exclusions to the
selection problem. If the audit times out, the reported coverage remains
unresolved. Mutually exclusive work does not accumulate across scenarios.
A diamond whose two stages share one bit can have only paths `(0,1)` and
`(1,0)` even though each stage alone allows both arms. In a synthetic
regression with flow demand `(1,4)` or `(4,1)`, the correlated cover costs
five slots on either path. Static independent maxima cost eight, reversing
the ordering against a six-slot straight-line cover.

The adapter owns reachability, effect contracts, key/target proofs and loop
bounds. Supply only proved reachable scenarios, and mark uncertain targets
or loops in the incomplete envelope. A nonempty incomplete envelope gives
a lower bound only from the proved subset. An empty incomplete envelope
returns `UNKNOWN` and the baseline. The solver reports the modeled path IDs,
path completeness and the unresolved reasons. For each selected cover the
result also lists the applicable modeled paths. A cover with no modeled path
has no measured or certified whole-path cost. Count-optimal covers remain
proposals and leave higher-count timed schedules open. Tests also verify that
omitting the envelope retains the straight-line objective and behavior.

```sh
uv run pytest -q tests/test_stage1_providers.py
```
