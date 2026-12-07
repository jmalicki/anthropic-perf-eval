# Optional native FLOW pair bound

`--cpsat-flow-pair-bound` enables a structural makespan lower bound in the native whole-kernel scheduler. The default is off. The option uses the pure makespan objective selected by `--cpsat-objective makespan`. The Python builder accepts `cpsat_flow_pair_bound=True`, which sets the Rust `CpsatTuning.flow_pair_bound` field.

The scheduler inspects the model after precedence compaction and before export and solve. It locates an unguarded, unit-capacity FLOW cumulative and distinct unit intervals with complemented Boolean presences. It recognizes unconditional mode-dependent differences, exact aliases to the corresponding FLOW selectors, and nonnegative difference paths to makespan. It groups pairs by the common release and lags and greedily chooses disjoint clocks and selectors. Unsupported structure or an unreachable tail leaves the source constraints in place.

For a group of `n` pairs, let `A` be the common release and `l`, `k`, and `T` the two mode-dependent minimum lags and the ordinary tail lag. The two modes of each pair contribute to a lower bound on makespan. Complementary FLOW activity contributes to a resource-capacity lower bound across the shared integer window. Summing the two consequences cancels the mode terms.

```text
(n + 1) M ≥ n(A + l + k + T) + 2n + A + k + T − 1
```

The scheduler rounds up the right-hand side divided by `n + 1` and appends one unconditional `flow_pair_makespan_lower_bound` row when it improves the extracted difference-path floor. The row uses the original makespan variable. The graph uses original model indices, coefficients, guards and domains. All original scheduling choices remain available. The separate `--cpsat-select-precedence-pairs` option exposes pairwise lag implications and can be used independently. [Source-structural prototype and proof](discover-flow-pairs/README.md) · [Select-precedence option](select-precedence-pairs.md)

## Native export checks

The focused regression runs the compiler's normal export and scheduling path. It compares the appended row against the independently discovered source proof and checks that removing that row recovers the original proto. Z3 checks the selected source constraints, their original domains, and the capacity-one exclusion for the selected optional intervals against a makespan below the candidate bound.

- On the three-round batch-32 model, the native row exposes the 54-cycle lower bound from the four-pair certificate.
- On the five-round batch-32 control, the recovered pair floor lies below the ordinary difference-path floor, so both exported protos are equal.
- On the one-round control, the source lacks a usable pair certificate and both exported protos are equal.

The uncompressed three- and five-round control exports match the archived source protos byte for byte. With one worker, seed zero, and one deterministic unit, the native three-round baseline reports a 53-cycle lower bound and a 63-cycle schedule. With the added source proof it reports a 54-cycle lower bound and a 64-cycle schedule. The backend also checked the regenerated augmented proto byte for byte and replayed all 2,753 values of the archived 54-cycle assignment. Exact dataflow, reference output, and four sampled frame checks passed for its lowered kernel.

The check concerns the bound and the exported model. The matched [original study](cpsat-lab-three-round-core/README.md) shows variation in deterministic proof effort between seeds for this kind of added row.
