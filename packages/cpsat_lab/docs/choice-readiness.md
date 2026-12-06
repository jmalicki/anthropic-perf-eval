# A shared ready time for alternative producers

Suppose exactly one producer is selected for a delivery, and four customers all need it before starting. A direct formulation guards four precedence constraints for each candidate producer. CP-SAT Lab can extract their common ready time from an existing model. The producer clocks, customer clocks and objective retain their meanings.

```python
from cpsat_lab import factor_choice_readiness

factored, groups = factor_choice_readiness(original_model)
for group in groups:
    print(len(group.guards), len(group.readers), group.saving)
```

The transformation recognizes an unconditional exactly-one row and a complete set of singly guarded clock differences. For every reader there must be one recognized producer and lag per arm. Readers are grouped only when the entire ordered producer/lag signature agrees. Ambiguous and incomplete sets are skipped. The transformation requires a positive saving in active linear constraints. Intervals stay at their original row indices. Vacated linear rows become empty protocol-buffer rows. The returned proto is a private copy. Precomputed symmetry metadata is dropped when a transformation occurs.

For mode `k` with producer time `p[k]` and lag `d[k]`, give the auxiliary the value `ready = p[k] + d[k]`. Each reader then satisfies `read >= ready`. Every original solution extends this way. Conversely, the selected equality and each reader inequality imply every original active row. The auxiliary's domain spans the extremal shifted producer domains. Setting `equality=False` lets the auxiliary be later when all readers permit it and preserves the same projection.

The test enumerates complete original assignments for a dispatch service with a negated choice literal, unequal producer lags and a cumulative resource. The compiler experiment compares both formulations against unchanged source constraints at matched deterministic budgets. The shared time saves rows on the measured compiler model and leaves its measured objective gap unchanged. [Service control](../tests/choice_readiness_cases.py)
