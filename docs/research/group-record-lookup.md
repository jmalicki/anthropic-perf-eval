# Mixed record lookups at the same tree depth

`refine --provider-family record-groups --provider-budget N` can select
native access, mirrored record lookup, or anchored record lookup for each
vector group. The two record lookups share the same physical index-backed
tables. A typed setup provider is present when any group uses either table.
The all-native cover has no table setup. The compiler requires a source
record for each anchored consumer group and rejects masks that refer to
unavailable groups. An ordinary plan stores the selected `users` and
`anchor_users` masks and can replay them with zero planning budget.

The count model estimates group work from the actual unscheduled graphs of
the native and two homogeneous lookup emissions. These estimates rank
proposals. Shared constants and other work can change in the mixed graph.
The count objective leaves whole-kernel timing unresolved, along with any
unvisited count ties or higher-count covers. Every offered cover is compiled
and replayed. The verified incumbent supplies the simulator upper bound and
remains eligible throughout.

The record alternatives need their index lease. On a seed that already uses
that memory, `refine` opens a parallel unleased graph and keeps the exact
original plan. The [trace](../studies/stage1-mixed-record-trace.json) lists the removed graph options and pending seed
address choices. The new native layout uses a different address constructor,
and the reopened 895 graph has zero matching three-bit address sites for
its 32 original choices.

## Measured controls

On the archived graded 895 seed, the grouped search rebuilt eight proposals
from the new graph and retained the original kernel byte-for-byte. Its best
proposal uses 16 native groups, 13 mirrored groups and three anchored groups
at the same record depths. The grouped model used 133 variables, 264
constraints and zero intervals. The count optimum of 961 left ties open when
the eight-proposal budget ended.

| Graded shape, 16 rounds and 256 items | Simulator cycles | Peak scratch words |
|---|---:|---:|
| Original archived plan | 895 | 1,533 |
| Reopened graph, no record users | 1,035 | 1,297 |
| Best whole-depth cover on reopened graph | 965 | — |
| Mixed cover with the same 16 users, all mirrored | 976 | 1,441 |
| Mixed cover with 13 mirrored and three anchored users | 972 | 1,345 |

The matched three-group lookup change reduces the measured cycles by four
and scratch by 96 words. The 965 whole-depth cover remains faster in this
parallel record family. On the separate 1,011-cycle `path_flow90` seed,
the best eight-budget grouped cover ran in 999 cycles. The whole-depth
cover reproduced at 966 cycles on that seed.

The selected mixed covers passed symbolic machine replay and complete
concrete frame checks outside indices on both headers. The 136-item mixed
shape also passed ordered SSA equivalence against its all-native control
on both headers. Its emitted graph contains 16 setup VSTOREs, exactly one
initialization of the two shared tables, with ordinary accesses for the
other groups.

```sh
out=$(mktemp -d)
uv run python -m scripts.emission_structure refine \
  --budget 0 --provider-family record-groups --provider-budget 8 \
  --seed-plan docs/emission_plans/path_flow90.json --execution-contract graded \
  --out "$out/plan.json" --save-kernel "$out/kernel.json" --trace "$out/trace.json"
uv run pytest -q -m deep tests/test_group_record_choices.py
```

Use the [exact graded 895 seed](../studies/stage1-graded-address-895-plan.json)
in the same command to reproduce the eight checked overlays. Use the
[saved 972 plan](../studies/stage1-mixed-record-972-plan.json) with
`--budget 0` and no provider budget to replay the mixed kernel directly.
The trace records both kernel digests. Running the existing `address`
provider family from the exact 895 seed keeps the live packet producer,
checks a 900-cycle alternative, and retains 895.
