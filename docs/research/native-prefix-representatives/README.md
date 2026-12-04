# Compact optimistic startup service

The [exact native service row](../native-proof-strength/prefix_service.py) requires at least 691 compulsory arithmetic lanes in the first 14 ticks at H882, even granting all 64 lanes of store-owned drain credit and ignoring optional middle work. The verified 883 hint has 638 prefix lanes.

A balanced shift group contributes either one eight-lane VALU issue or eight one-lane ALU issues. For each group, the extractor intersects the original proved lower-bound predecessors of all nine potential issue clocks. It accepts an edge only if the source row is unconditional or enforced by the issue's own original presence. In the native model all 241 prefix-eligible groups have the same structural representative. The eight ALU clocks each follow the group's scratch first-write clock unconditionally. The VALU clock equals that clock under the negative shift literal. The checker verifies those source inequalities before selecting the representative.

If any active issue is in the first 14 ticks, its representative is also there. The group's real prefix contribution is therefore bounded above by eight times the representative's early indicator. A group with no certified representative keeps its exact counted events. The compact service uses this upper estimate only on the positive side of the required service floor. It preserves every legal schedule and can admit some clock assignments excluded by exact startup accounting. The existing certified upper bound on the exact three-tick prefix remains unchanged.

| Added to the same unrestricted optimizer | Exact service | Compact service |
| --- | ---: | ---: |
| Variables | 5,177 | 1,080 |
| Rows | 12,523 | 2,160 |
| Prefix accounting at the 883 hint | 638 | 638 |

All 2,169 potentially early guarded intervals in the 241 shift groups are replaced. No group requires fallback. The compact count still falls 53 lanes short of the H882 service requirement on the original startup clocks. Complete replay of the extended original hint verified every constraint at makespan 883. No solve was necessary for that check. [Construction and source-binding receipt](compact-receipt.json)

## Reproduce

Use the original native protobuf and the matching exact service export. The compactor verifies both archive hashes, recovers the archived startup-model hash, and checks the old prefix is used in the guarded service floor with coefficient +1 before relinking it. The source's objective, choices, clock constraints and hints are preserved.

```sh
study=docs/research/native-prefix-representatives
source=docs/research/native-proof-strength/native-control.pb.gz
export PYTHONPATH=packages/cpsat_lab:.
python "$study/check.py"
python "$study/census.py" "$source"
python "$study/compact_service.py" "$source" exact-service.pb --write-model compact-service.pb
python "$study/compare.py" "$source" exact-service.pb --budget 4
```

The small reusable test covers both shift polarities and rejects a predecessor justified only by the opposite arm. The comparison probes shared original clocks, mode choices, drain credit, and three-tick exact work under the same H882 cap. It does not equate the exact P14 count with its optimistic replacement.
