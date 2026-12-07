# Extracting timing implications from a linear constraint

A scheduling model may express the latency of an edge as a function of an encoding choice. For example, an original row `finish - start - extra >= 1` with Boolean `extra` always requires at least one tick. Choosing `extra = 1` requires two. A diagnostic that records only two-variable rows misses both facts.

`project_bounded_lags(model, clocks=clock_indices)` returns original row and variable indices, a minimum delay, and the signed protobuf literals that must all hold. Each result asserts `after >= before + minimum_delay` under its guards. The indices passed by the caller identify the application’s clocks. The function reads a validated model snapshot and returns deductions in memory. A caller can feed them to a dependency graph, or append them as implied constraints in an experimental copy of the model.

For a row with outer bounds `L <= after - before + R <= U`, combine repeated variable terms first. Let `rmin` and `rmax` be lower and upper bounds on the remaining expression, computed from original variable domains and the given row guards. Every solution that activates the row satisfies

```text
after  >= before + L - rmax     (finite lower bound)
before >= after  + rmin - U     (finite upper bound)
```

With one unfixed residual Boolean the result also gives the tighter delay under the corresponding value, alongside every guard from the original row. If the domain of the linear expression has holes, its outer bounds still imply these inequalities. Correlations among residual variables may allow further deductions. [OR-Tools linear constraints and signed literals](https://github.com/google/or-tools/blob/v9.15/ortools/sat/cp_model.proto)

The projection visits rows with two designated clock terms of opposite unit coefficient and at least one residual term. Pure two-clock rows can be read directly from the source. All minimum delays use Python integers. Consumers emitting them into bounded integer formats must respect that format's range. Adding the derived rows is an experiment whose effect on search can be measured with the [paired proof comparison](proof.md).
