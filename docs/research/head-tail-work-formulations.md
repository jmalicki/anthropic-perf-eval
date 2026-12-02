# Paying for head/tail bounds in CP-SAT

The same native 884 model can enter search within two deterministic units and retain its 880-cycle lower bound. The existing static formulation spends that budget in presolve. We tested two expressions of the bound on the exact graph and 884 hint from [the matched native study](https://github.com/jmalicki/anthropic-perf-eval/pull/370).

| Formulation | Consumed deterministic time | First incumbent at | Feasible cycles | CP-SAT lower bound | Response branches |
| --- | ---: | ---: | ---: | ---: | ---: |
| No additional head/tail constraints | 2.016866 | 1.381764 | 884 | 878 | 8,234 |
| Static head/tail constraints | 2.052161 | — | — | — | 0 |
| Static constraints with shared Boolean sums | 2.032442 | 1.620288 | 884 | 880 | 8,230 |
| Single constant head/tail floor | 2.098529 | 1.334486 | 884 | 880 | 8,234 |

Every row uses the same two-unit budget, one interleaved worker, seed 1 and OR-Tools 9.15.6755. CP-SAT can finish a unit of internal work after its budget expires. The three feasible responses returned the exact original hint. Branch counts record entry into search. None of these trials shortened the schedule.

## What changes in the model

The native option `--cpsat-makespan-rows floor` emits the strongest constant bound already computed by the static mode. It counts compulsory work between static precedence heads and tails, taking the minimum across permitted encodings. For this graph that is one constraint, `makespan >= 880`. The 56 additional inequalities in the full static formulation can propagate consequences of individual encoding decisions later during search. Floor mode provides a way to measure what that extra propagation costs and what it buys.

The experimental protobuf transformation keeps all 56 inequalities. Boolean variables whose coefficients match across every one of those rows can share a count. For each selected class it defines `count = sum(members)` and uses that count in the original inequalities. Every original assignment has exactly one extension to the count variables. Replacing each count by its definition recovers each original coefficient, bound and enforcement literal. All other uses of the Boolean variables stay in place. A member's hint contributes to a count hint only when every member has a supplied value.

On the full graph, 4,108 Boolean variables fell into 16 classes large enough to save coefficients. The 56 work rows originally had 124,544 coefficients. Counting the new defining equalities too, the factored system has 4,572. Expanding the definitions exactly reconstructed the original model's changed constraints, and all 376,412 original constraints were accounted for. A reduced regression checks every feasible and infeasible assignment, including a guarded row and partial hints.

## Reproduction

Use the procedure in [PR 370](https://github.com/jmalicki/anthropic-perf-eval/pull/370) to produce the normalized `none.pb` and `static.pb` models from native head `188b1f3e`. The normalized static SHA-256 is `84c16069832efd2e34dfc0c8e56b6665492ff102740574e724b9f8911061b3a9`. In that export the static constraints follow all original constraints, so the matched floor control is the no-row model with its single static-floor row appended.

```python
from pathlib import Path
from ortools.sat import cp_model_pb2

base = cp_model_pb2.CpModelProto.FromString(Path("none.pb").read_bytes())
static = cp_model_pb2.CpModelProto.FromString(Path("static.pb").read_bytes())
floor, = (c for c in static.constraints if c.name == "makespan_ge_static_headtail")
base.constraints.add().CopyFrom(floor)
Path("floor.pb").write_bytes(base.SerializeToString())
```

```sh
python -m scripts.research.factor_static_work static.pb --out factored.pb
python scripts/research/cpsat_plain.py factored.pb --preset prod --seed 1 --workers 1 --dtime 2 --report factored.json
python scripts/research/cpsat_plain.py floor.pb --preset prod --seed 1 --workers 1 --dtime 2 --report floor.json
```

The expected SHA-256 digests are `855972f49cbca2f869a3305ef6c1a447899fcd34c5e2d23434d459ad39d12899` for the factored model and `826d7fb3391ffce664caf07a1d816400e69adcfae68d43c902b889d905e583c7` for the floor control.
