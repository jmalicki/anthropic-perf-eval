# Complete start hints for joint dispatch scheduling

The four-group child-pair study presents the scheduler with three competing
lookup graphs and 80 compulsory LOAD issues. The aggregate resource windows
already give the open model a 63-cycle lower bound. Its original start hint
supplies the selector bits for the lowest-floor implementation, leaving all
issue clocks for the solver to find. [Original fixed and open controls](../dispatch-child-pairs/README.md)

The optional start passes the forced solution's finish, selected arm clocks
and shared clocks into the open CP-SAT model. It checks deadlines, precedence,
and engine capacity across the active and shared issues, and assigns a hint of
zero to the free clocks of inactive arms. This supplies every model variable
while preserving all three alternatives and the original model constraints.
The scheduler regression starts with a four-cycle donor and still chooses a
different, two-cycle arm.

The driver chooses the donor by the static resource floor and requests a
quarter of the total deterministic limit for its fixed solve. It subtracts the
donor's actual deterministic usage from the remaining open limit. Both
the cold and hinted models have the same three options and resource windows.
Every produced schedule goes through all-path verification and physical
replay of its chosen instruction graph.

## Matched controls

The four-group cold run finds 65 and then 64 cycles while holding the
63-cycle lower bound. The complete start supplies a 63-cycle incumbent
at the root, and the original resource bound closes the proof without
branching. The donor run takes 0.092001 deterministic units and the hinted
open run takes 0.001597, for 0.093597 in total. The cold run consumes
2.025390 units against its 2.0 request.

| Workload | Cold cycles / bound | Hinted cycles / bound | Cold deterministic units | Donor plus hinted units |
| --- | ---: | ---: | ---: | ---: |
| Four groups, 80 shared LOADs | 64 / 63 | 63 / 63 | 2.025390 | 0.093597 |
| One group, 20 shared LOADs | 23 / 23 | 23 / 23 | 0.003285 | 0.008317 |

In the one-group control the shared resource floor is 22 and the hint
supplies 23. CP-SAT still has to prove infeasibility at 22. The selected
gather arm wins in both open runs. Counting the donor makes the one-group
strategy cost more deterministic time. These data support keeping the
complete start optional.

Both ABI layouts produced the same outcomes with OR-Tools 9.15.6755.
The run checked all paths and recorded 48 physical replays across 12
solver rows, with seeds 0 and 67 through both local and frozen machines.
[Solver receipts and replay checks](receipt.jsonl)

## Reproduce

Produce `lookup-proof.json` using the canonical SSA procedure in the original
study, then run this command from the repository root.

```sh
PYTHONPATH=. python -m scripts.build_slot run --slot S --who dispatch-start \
  --purpose matched-lookup-controls --minutes 5 -- \
  python docs/research/dispatch-choice-start/compare.py \
  --lookup-proof lookup-proof.json --budget 2
```
