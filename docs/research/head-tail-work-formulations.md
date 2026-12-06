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

## Sparse capacity floor for fixed tapes

The Python fixed-tape scheduler uses the same head and tail definitions on its
condensed issue graph. A zero-lag strongly connected component gives every
member the same issue window. Each member still consumes its own slots. A
threshold of `t` counts work that cannot issue before cycle `t`, and a tail
threshold of `q` counts work that needs at least `q` later cycles. For either
threshold, work `w` on a resource of capacity `c` gives
`makespan >= threshold + ceil(w / c)`. Separate sparse histograms and suffix
sums evaluate these windows without a two-dimensional grid. Space is linear in
the number of operations and the sort is over distinct observed thresholds.

Fixed LOAD, STORE, FLOW, ALU and VALU slots retain their ordinary capacities.
With optional shifts, write `V` for all vector issues in a window and `S` for
its fixed scalar issues. Either form of a vector issue consumes eight
arithmetic lanes, so `8V + S <= 60k` in a window of `k` cycles. Every shifted
vector occupies all eight ALU lanes together. A twelve-slot ALU therefore
allows at most one shifted vector per cycle, which also gives `V <= 7k`.
The separate fixed VALU and ALU rows still apply. Equivalently, the window
needs at least `max(0, V - 6k)` shifts and can fit at most
`min(k, floor((12k - S) / 8))`. These rows allow every encoding in the solver.
They relax precedence and co-issue within each counted window, so the bound
can be weaker than the schedule optimum.

The scheduler uses the strongest window and critical path to set the
makespan domain. CP-SAT still reports the result status. The original
critical-path domain is available through `--no-cpsat-capacity-floor`.
The batch ladder can retain the computed window bound even when CP-SAT
does not return a final bound.

### Two fixed 884-cycle tapes

The original tape is the [graded 884 plan](../studies/stage1-graded-884-plan.json).
The smaller late-sharing tape appends `late-pure-cse` to that plan's
transforms. Both original calendars replay at 884 with the strict frozen
grader. Lifting all their issued operations with only scratch dependencies
gives a bound of 884 in each case. Both witnesses count mandatory FLOW
instructions, so allowing VALU shifts preserves the bound.

| Tape | Kept operations | Scratch edges | FLOW work | Minimum later cycles | Bound |
|---|---:|---:|---:|---:|---:|
| Original 884 | 18,360 | 116,718 | 703 | 181 | 884 |
| Late-sharing 884 | 18,320 | 125,703 | 711 | 173 | 884 |

The original instruction-list SHA-256 is
`03078db45b7f5412c0a939a90b565c7569274ed76017c6640ab56b09c34c875c`.
The late-sharing digest is
`ad4e2161b2a8d5bcfb9ec754ea5dae370cd82422ab3fcef24265abd02b44aebc`.

A matched CP-SAT solve of all 18,320 late-sharing operations used the original
884-cycle hint, scratch dependencies, optional VALU shifts, one worker, seed 0
and a target of four deterministic units. The CP-SAT calendars are results
on the scratch relaxation. The original tape provides the executable 884-cycle
witness with memory dependencies.

| Domain | Initial lower bound | Solver result | Reported lower bound | Deterministic time used |
|---|---:|---|---:|---:|
| Critical path | 874 | OPTIMAL 884 | 884 | 0.029477823 |
| Critical path and capacity | 884 | OPTIMAL 884 | 884 | 0.029478762 |

The sparse floor tightens the input domain by ten cycles. CP-SAT already
proves the relaxed model at essentially the same deterministic cost.

The same experiment with conservative original memory order used 3,324
memory edges and 129,024 combined edges. Both domains again returned
`OPTIMAL 884` at exactly 0.028014669 deterministic units. This control uses
program order at potentially conflicting memory operations and forgoes
symbolic alias relaxation. Use `public_batch_slice.conservative_graph(code)`
in place of the scratch-only graph for this second comparison.

To reproduce the scratch relaxation, decode the frozen JSON's `instrs` with
`scripts.research.scratch_order_cut.decode(code, split_binary=False)`, use
`kernel_lift.scratch_edges` to build its `Graph` with no memory edges, and
pass `[op.cycle for op in graph.ops]` to `reschedule_kernel.cpsat`. Use
`valu_shift=True`, `workers=1`, a deterministic budget of `4` and a
wall backstop of `420` seconds for both arms. Switch only
`use_capacity_floor`. This proof concerns schedules of the kept instructions
and scratch dependencies. It gives no lower bound for different compiler
emissions or scratch allocations.

### A common dependency through alternative implementations

When every implementation reads a value, the value has a successor even if
each implementation uses a different instruction. Dropping all guarded edges
loses that fact. For each implementation, take the largest guaranteed lag
over its applicable edges. An implementation without an applicable edge
contributes zero. The minimum of these lags holds for every implementation.
Take the maximum with the mandatory-edge lags. Apply this rule in topological
order for issue clocks and in reverse for remaining cycles. If the union of
the compatible edges is cyclic, the compiler uses the earlier one-directional
projections. Conditionally live producers contribute no compulsory work.

On the narrowed full 883-cycle program, CP-SAT had 124 Boolean select/FMA
choices, 64 gather choices and its usual instruction encodings. The original
arithmetic window proved 879 cycles with one mandatory cycle before the work.
Retaining the dependency through the choices proves 880 cycles with one
mandatory cycle on each side. The compiler counts 52,629 compulsory ALU-equivalent lanes at 60 lanes per
interior cycle. At 879 cycles there are only 52,620 slots. At 860 the deficit
in this window is 1,149 lanes. A transformation can retire work or move it
outside the window by changing a dependency. The weaker individual resource
floor is 869.
The two exported models have 75,148 variables and 352,845 constraints. Clearing
only the lower endpoint of the projected makespan row gives byte-identical
models, including their complete hints. The normalized protobuf SHA-256 is
`2c77b6caec399eb1bf7d43e4526f5489a1205ac183730bb7d15918fde00a2f61`.
The original model returned the replayed 883-cycle schedule at a budget of 12
deterministic units. A bound on this family leaves other SSA rewrites open.

The native regression `projected_joins_match_or_relax_every_selected_dag`
checks 256 dependency graphs and all four combinations of two binary choices.
`python verification/makespan_rows.py` checks the local inference in Z3 and
exhibits a counterexample when the maximum across implementations is used.
