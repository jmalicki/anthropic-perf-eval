# An endpoint capacity certificate for the native 884 graph

The native #357 export has a makespan lower bound of **882**. Its complete
884-cycle feasible assignment leaves a gap of two cycles. The certificate
applies to the exported CP-SAT model with its original implementation modes
and all timing variables free. New compiler graphs require their own checks.
The exact export predates #362, whose [incident record](../../BUGS.md)
confirms that the 884-cycle assignment has no active shared subtraction.

The earlier [matched native study (#370)](https://github.com/jmalicki/anthropic-perf-eval/pull/370)
compares the existing [static makespan rows](../../scheduler_rs/src/cpsat_scheduler/makespan_rows.rs) with
the base model. At 4 deterministic units those rows give a bound of 880.
This certificate uses the same physical issue constraints and additional
local precedence at the ends of the schedule.

## Why the floor holds

The exported cumulative rows give 12 scalar ALU issues and six
eight-lane VALU issues per cycle, or 60 lane units. The checker accounts for
52,666 mandatory lane units between cycle 1 and cycle (H-2), inclusive,
where (H) is the makespan. It counts unit-demand unconditional intervals
and complementary alternatives containing either one VALU interval or eight
scalar ALU intervals. Intervals with other guards can be left uncounted.
The checker reads earliest times from variable domains and derives lower
bounds on each interval's distance from makespan from the exported
linear constraints. It checks both polarities when using a guarded
precedence and uses domain minima for additional latency terms.

Three cycles have strictly less available capacity for that work.

- **Cycle 1 has at most 41 lane units.** A 122-variable relaxation retains
  all FLOW, LOAD, STORE, ALU and VALU interval starts eligible at cycles 0
  and 1, original linear, Boolean and max constraints within that scope,
  and original capacity at both ticks. Z3 proves it infeasible to issue
  more than 41 arithmetic lane units at tick 1. Every full schedule
  projects to a feasible assignment of this relaxation.
- **Cycle (H-2) has at most 16 lane units.** The only counted groups whose
  latest issue could reach this cycle each have their own mandatory
  unit-demand store. The model requires the store to follow the end of
  the group and makespan to follow the store. At most two stores can
  therefore account for work at (H-2), with at most eight units per store.
- **Cycle (H-3) has at most 48 lane units.** A store at (H-2) accounts for
  at most eight units from its terminal group. A store at (H-1) accounts
  for at most two units per lane at (H-3). Each of the 64 extra groups
  that can reach this cycle is a parent of one of the 32 terminal groups.
  Each terminal group has two parents. For each lane, a terminal issue
  at (H-3) excludes both parent issues at (H-3). The checker verifies
  this precedence for all parent and terminal vector/scalar modes. Two
  stores in each cycle give (2 \times 8 + 2 \times 16 = 48).

The 52,666 mandatory units already require enough interior cycles for the
three caps to refer to distinct ticks. These caps subtract 75 from the
ordinary interior capacity, so
(52{,}666 \leq 60(H-2)-75), which implies (H \geq 882).
At (H=881) the upper capacity is 52,665.

## Reproduce

Regenerate the normalized `none.pb` and `static.pb` files using the #370
export procedure at native source `188b1f3e3a61e2a34cbcc75e4e3d7890cde085ea`.
The static export adds the existing rows. The checker needs the exported
protobuf and its timing/interval constraints. It works without the
compiler's SSA analysis or a saved Z3 answer. Recorded versions are
OR-Tools 9.15.6755 and Z3 4.15.8.

```sh
python -m scripts.research.cpsat_endpoint_certificate /tmp/native-884/none.pb \
  --startup 41 \
  --sha256 84ccfa096ef9faa35328caea1be6b9198a14e8c4015d8bff2f9b845ae265e671
```

This checker accepts the named unit-duration engine cumulative rows and only
counts physical issue intervals it can classify. It derives the terminal
limits if all counted groups that might reach the last two ticks have the
checked alternative, completion and lane structure. It reports a failed
certificate for unsupported structure or an unproved startup query. A
compiler implementation could fall back to its existing rows in those cases.
The checker uses an explicit fixed vector width of eight, as in this machine's
VALU capacity. As negative controls, the checker rejects a proposed
startup cap of 40 and an export with one required parent-to-terminal lane
constraint removed.

## Matched decision

```sh
python -m scripts.research.cpsat_endpoint_certificate /tmp/native-884/static.pb \
  --startup 41 \
  --sha256 84c16069832efd2e34dfc0c8e56b6665492ff102740574e724b9f8911061b3a9 \
  --compare-horizon 881 --dtime 2
```

Both arms use `makespan <= 881`, one worker, fixed seed 1, interleaving and a
2-unit deterministic budget. Both clear the exact 884-cycle hint because
it exceeds the decision cap. The second arm adds only the certified
`makespan >= 882` row.

| Constraints | Status | Consumed deterministic work | Branches | Conflicts |
|---|---|---:|---:|---:|
| Existing static rows | UNKNOWN | 2.189949797261239 | 0 | 0 |
| Static rows plus endpoint floor | INFEASIBLE at model copy | 0 reported | 0 | 0 |

The solver work in the table excludes certificate construction and checking.
The control spent its budget before branching and returned no feasibility
result. A separate rerun on the same decision protobuf returned UNKNOWN
incomplete at 0.968199279254775 deterministic work. Its floor arm again
proved infeasible at model copy. Zero reported work for the floor arm is the solver's response
counter for a contradiction during initial copy. Neither row measures a
speedup to a new incumbent.
