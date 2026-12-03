# Finding resource conflicts across cycles

A fast way to explain a failed scheduling neighborhood is to look for mandatory
instructions that must all issue in the same few cycles. On the full 884 graph,
a proposed 883-cycle neighborhood survived every single-cycle overload check.
It still required 13 VALU instructions in 12 slots at cycles 654–655, 26 ALU
instructions in 24 slots at cycles 665–666, and three FLOW instructions in two
slots at cycles 653–654. Each count independently proves this neighborhood infeasible.

## What the checker proves

For each forced cumulative constraint, the checker takes intervals forced
present whose duration is one and whose demand is at least one. It uses an upper
bound on capacity, so the result holds even for variable capacities. Each
interval can issue only between its earliest and latest tick, inclusive. Those
bounds come from both endpoints and the unit duration. A window of width (w)
on an engine of capacity (c) can accommodate at most (cw) such issues.
Counting more mandatory intervals contained in the window supplies a certificate.
The output lists their original interval indices. Domain holes, unforced
presences and excess demand can only make the real schedule harder.

The checker schedules the relaxed jobs by earliest deadline on each available
slot. For independent unit jobs with contiguous windows, an exchange argument
makes this exact: at the first slot where a feasible schedule uses a different
available job, the earliest-deadline job can move there. The displaced job can
use that job's later slot because it was already available and its deadline is
at least as late. After a missed deadline, the checker counts all jobs due by
then, sweeping backward through their release times until demand exceeds
capacity. The returned window can be checked directly from the domains. The
sweep uses space linear in the number of jobs and skips idle gaps. A pass of
this independent-engine relaxation leaves joint feasibility to CP-SAT.

## Results on full native neighborhoods

All four inputs use the native [four-start benchmark](https://github.com/jmalicki/anthropic-perf-eval/pull/382).
They retain the original engine capacities, fixed incumbent issue modes, and a
subset of the additional track precedences. The two methods choose different
sets of orders to release. Their release counts need not be nested.

| Starting schedule → target | Order constraints released | First capacity-window witness per engine, inclusive ticks | CP-SAT decision and deterministic units |
| --- | ---: | --- | --- |
| 922 → 921 | 17 | VALU 25/24 at 788–791, ALU 40/36 at 787–789 | INFEASIBLE, 0 |
| 922 → 921 | 13 | None | INFEASIBLE, 0.032556359 |
| 884 → 883 | 19 | VALU 13/12 at 654–655, ALU 26/24 at 665–666, FLOW 3/2 at 653–654 | INFEASIBLE, 0.00000017 |
| 884 → 883 | 640 | None | INFEASIBLE, 0.00000044 |

To obtain the 17- and 19-edge neighborhoods we took a cut through the longest
timing paths, restored released order edges whose own tasks collided, and
recomputed a cut until no one-cycle overload remained. In the other two arms
we kept prior releases and also removed order edges that supported the earliest
or latest start of a conflicting operation. We repeated this for overfull
windows until the independent-engine check passed. CP-SAT still refuted both
neighborhoods. This experiment supplies witnesses for investigating presolve.
It produced no faster schedule or unrestricted lower bound.

The CP-SAT runs used version 9.15.6755, one interleaved worker, seed 1, and the
original objective. The first and third used a four-unit deterministic limit.
The other two used six units. All four terminated with a proof. The 886-cycle
native control remains a feasible witness for the unrestricted 921 decision.

## Reproduction

The [case data](native-capacity-window-cases.json) records the exact released
order rows relative to the end of the source proto, both SHA-256 digests, and
the solver outcomes. Generate the original 922 and 884 hints at native compiler
commit `188b1f3e` using the export instructions in PR #382. From a checkout
with its order and temporal tools at commit `7d96070e`, the following rebuilds
all four target protos. Set `MODEL_DIR` to the directory holding the two input
exports and `CASES` to the path to the case data.

```python
import hashlib
import json
import os
from pathlib import Path

from ortools.sat import cp_model_pb2

from scripts.research.issue_order_repair import issue_order_neighborhood
from scripts.research.temporal_domain_closure import close_temporal_domains

directory = Path(os.environ["MODEL_DIR"])
for case in json.loads(Path(os.environ["CASES"]).read_text()):
    passes = 0 if case["start"] == 922 else 10
    raw = (directory / f"justify-{passes}.pb").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == case["input_sha256"]
    original = cp_model_pb2.CpModelProto.FromString(raw)
    model = cp_model_pb2.CpModelProto.FromString(raw)
    first_order = len(model.constraints)
    stats = issue_order_neighborhood(model)
    for engine in stats["engines"].values():
        row = engine["row"]
        model.constraints[row].CopyFrom(original.constraints[row])
    for offset in case["released_order_rows"]:
        model.constraints[first_order + offset].ClearField("linear")
    close_temporal_domains(model, makespan_limit=case["horizon"])
    target = model.SerializeToString()
    assert hashlib.sha256(target).hexdigest() == case["target_sha256"]
    (directory / f"{case['target_sha256']}.pb").write_bytes(target)
```

Run `python -m scripts.research.issue_capacity_windows TARGET.pb` to print
the certificates. To reproduce the solver decision, run
`python scripts/research/cpsat_plain.py TARGET.pb --workers 1 --seed 1 --dtime 6`
under the solver slot, using `--dtime 4` for the 17- and 19-edge cases.
