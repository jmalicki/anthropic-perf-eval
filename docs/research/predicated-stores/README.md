# Choosing how to implement a lane-wise conditional

When two SSA outputs use the same predicate, a vector select can compute an address that serves both. Each lane conditionally writes a field to its output bank or to a private sink. An ordered sequence of writes selects among several fields. This moves pressure between the scalar, control and memory engines. The cost depends on the surrounding program.

The [planner](../../../scripts/research/predicate_store_routing.py) takes field truth tables and the number of predicates available at each output. It enumerates Boolean address functions in increasing order of the number of vector selects. Within that count it minimizes the number of scalar writes. An early output can use only predicates available at its use. This search covers one or two Boolean predicates, constant bank and sink addresses and ordered overwrite sequences. Its optimality claim applies to that grammar. It does not include the cost of scheduling, laying out memory or restoring live backing.

For example, the first output selects a left or right child. The second selects one of four distinct fields using that same predicate and a later predicate. Four distinct values require at least four writes per lane in an overwrite implementation. Reusing the same mask twice would make the earlier write unobservable, so the last three writes require distinct nonconstant masks. Three vector selects suffice, and the first output shares one of them. A table with repeated fields can use fewer writes. The compiler's existing four-field packet transformation also shares an address selector. This study makes the selection rule explicit and tests when the compiler should choose it.

## Independent workload

Eight records each supply a left and right value and four later fields. The second predicate depends on the chosen value and a separate input. In the busy case the same records also feed three independent chains of 18 arithmetic operations whose results contribute to the output. Scalar selects and a register transpose followed by vector selects are both available to the original arm. The forced arm routes writes to memory, and the open arm can choose any of the three. The memory arm saves and restores both the bank and the sink. The complete memory image is compared with the reference computation on the local and frozen machines for three seeds.

| Mixing rounds | Original, rescheduled | Forced memory | All choices | Choice proven optimal |
| --- | ---: | ---: | ---: | --- |
| 0 | 15 | 38 | 15 | Register transpose |
| 18 | 44 | 43 | 43 | Routed writes |

All six entries are proved optima within their instruction alternatives, dependencies and physical scratch bindings. The single-worker budget was 16 deterministic units per arm, shared across horizons, with seed 0 on OR-Tools 9.15.6755. No benchmark instructions or reference schedule enter the planner.

## Diagnosing the proof

At horizon 42 on the busy forced arm, the cumulative Boolean encoding proved infeasibility in 2.8432 deterministic units. It found the 43-cycle witness in a further 2.1536. The interval encoding at the same fixed horizon, without a feasible hint for either model, returned UNKNOWN after 16.1443 units with a requested budget of 16. Both models had identical static domains, resource capacities and precedences. The separate interval optimization run found 43 cycles and retained a bound of 42. The encoding choice affected the proof on this instance. The experiment does not isolate which internal solver propagator accounts for the difference.

The [receipt](results.json) includes every arm, tape digests and consumed deterministic work. Run these commands from the repository root in an environment with OR-Tools installed.

```sh
PYTHONPATH=. python docs/research/predicated-stores/compare.py --mixing 0 --budget 16
PYTHONPATH=. python docs/research/predicated-stores/compare.py --mixing 18 --budget 16
PYTHONPATH=. python docs/research/predicated-stores/compare.py --mixing 18 --budget 16 --encoding interval
PYTHONPATH=. python docs/research/predicated-stores/compare.py --mixing 18 --budget 16 --interval-decision 42
python -m pytest tests/test_predicate_store_routing.py
```

## Full compiler question

This example isolates the trade between registering fields and routing writes. The full compiler also has to pay for producing the records, binding physical scratch and ordering potentially overlapping accesses. A reduction in arithmetic demand is evidence to examine one of those costs next. The reduced proof supplies no bound on the optimum of the full compiler's program choices.
