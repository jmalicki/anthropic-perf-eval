# Paying for head/tail bounds in CP-SAT

The same native 884 model can enter search within two deterministic units and retain its 880-cycle lower bound. The existing static formulation spends that budget in presolve. We tested two expressions of the bound on the exact graph and 884 hint from [the matched native study](https://github.com/jmalicki/anthropic-perf-eval/pull/370).

| Formulation | Consumed deterministic time | First incumbent at | Feasible cycles | CP-SAT lower bound | Response branches |
| --- | ---: | ---: | ---: | ---: | ---: |
| No additional head/tail constraints | 2.016866 | 1.381764 | 884 | 878 | 8,234 |
| Static head/tail constraints | 2.052161 | — | — | — | 0 |
| Static constraints with shared Boolean sums | 2.032442 | 1.620288 | 884 | 880 | 8,230 |
| Single constant head/tail floor | 2.098529 | 1.334486 | 884 | 880 | 8,234 |

Every row uses the same two-unit budget, one interleaved worker, seed 1 and OR-Tools 9.15.6755. CP-SAT can finish a unit of internal work after its budget expires. The three feasible responses returned the exact original hint. Branch counts record entry into search. None of these trials shortened the schedule.

At a matched four-unit budget, all four formulations returned the supplied 884 schedule. Dense static, factored static and floor alone each reported the 880 bound. Dense static first published the hint at 2.364688 units, compared with 1.620288 for factored static and 1.334486 for floor alone. The factored form used 31.5% less deterministic time to this checkpoint while preserving every static inequality. The three arms finished at 4.000221, 4.001175 and 4.001080 units, respectively, with 8,505, 8,733 and 8,792 response branches. The no-row control returned bound 878 at 4.001102 units.

Two reduced native graphs check time to a proved optimum. Both used height 3, batch 8, a makespan objective, one interleaved worker, seed 1 and a one-unit deterministic limit. The exported models had identical constraints outside the tested family and identical original hints.

| Rounds | Proved optimum | No rows | Floor alone | Static | Factored static |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 18 | 0.0001941744 | 0.0001941744 | 0.0002919274 | 0.0002919274 |
| 2 | 34 | 0.0103752143 | 0.0103752143 | 0.0113656573 | 0.0113656573 |

All entries are deterministic time to optimality. These smaller instances show the limit of the full-size result. Factoring saved 27 and 59 coefficient entries, respectively, with identical search effort to the dense static formulation.

## Starting from weaker native schedules

We repeated the dense and native factored static comparisons with four genuine
starts on the same full 884 graph. Greedy justification budgets of 0, 1, 3 and
10 produced starts of 922, 886, 885 and 884 cycles, respectively. The no-row
exports agreed once their hints were removed. Each paired model used all
71,148 original hint values in the same order, including seven fixed values.
Factored static added 16 counts with hints computed from their exact sums.
Expanding those counts again recovered every dense constraint.

Each run used OR-Tools 9.15.6755, one interleaved worker, seed 1 and a limit of
four deterministic units. Dense static first published its supplied start at
2.364688 deterministic units in all four runs. Factored static published it
at 1.620288 in all four, using 31.5% less deterministic time to reach that
checkpoint.

| Starting cycles | Dense deterministic time | Factored deterministic time | Dense branches | Factored branches |
| ---: | ---: | ---: | ---: | ---: |
| 922 | 4.000826 | 4.001255 | 8,666 | 8,873 |
| 886 | 4.001188 | 4.001052 | 8,493 | 8,743 |
| 885 | 4.000160 | 4.001086 | 8,528 | 8,786 |
| 884 | 4.000221 | 4.001175 | 8,505 | 8,733 |

Every arm held its original incumbent and an 880-cycle lower bound from
first publication through the cutoff, with zero conflicts. On the 922 start,
factoring reached 207 more branches, 15,431 versus 9,134 LP iterations and
8,224,303 versus 7,981,674 integer propagations.

To reproduce the pairs, export the original no-row graph as in the linked
native study, varying only `greedy_justify` across the four values. Copy
each exported hint into the dense static model, appending any missing fixed
values in variable order. Apply `factor_static_work` to derive its matched
factored model or use the native `factored_static` export with the same
extended hint. Use `cpsat_plain.py --preset prod --seed 1 --workers 1
--dtime 4` on each model. For the 922 start, the dense and factored SHA-256
digests are
`3ddf9dc49c63ffa5cf8d0a627a090210c33b8792881e2f9fe00821d7ab2acc8e`
and `4d55280438375eb878c90c3335d58c70efd1bf33c1a5354b01159c3befaa8507`.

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
