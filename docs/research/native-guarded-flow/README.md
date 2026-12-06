# Guaranteed FLOW service for native implementation choices

`--cpsat-guarded-flow-service` adds redundant makespan inequalities for
native exactly-one implementation groups. It uses FLOW intervals already
built by the scheduler. The option is off by default.

For each arm, the bound starts with that arm's selector true and the
other selectors in the same group false. It follows active presence
implications. Only a unit FLOW interval whose presence follows from
these facts contributes work. Each active linear difference or maximum
row can establish an issue release or a distance to the makespan. The
rule counts a cohort that shares a release lower bound and a tail lower
bound, keeping the strongest resource window. With (n) compulsory
unit intervals and capacity (c), the inclusive issue window gives

```text
makespan >= release + tail + floor((n - 1) / c)
```

Each window row carries its own implementation literal. An unconditional
row uses the minimum only when every implementation in that exact
partition has a bound. The pass visits a bounded prefix of 32 arms
without splitting a group, and skips window and subprogram solves.
Unresolved alternatives in other groups remain unknown. Issue hints,
kernel sites and physical schedule dates play no role.

The [native child-only control](../native-child-staging/README.md)
has original and compact arms with real FLOW address setup. The same
native solver now proves the following per-arm windows.

| Address uses | Arm | Guaranteed FLOW jobs | Release | Tail | Makespan floor |
| --- | --- | ---: | ---: | ---: | ---: |
| Private | Original | 34 | 2 | 3 | 38 |
| Private | Compact | 32 | 2 | 3 | 36 |
| Original addresses retained | Original | 42 | 2 | 2 | 45 |
| Original addresses retained | Compact | 47 | 2 | 2 | 50 |

The whole-kernel open runs use one worker and a requested budget of
one deterministic unit. Removing the two guarded rows and the common
lower bound makes each enabled model identical to its baseline export.

| Address uses | Original cycles / bound | With service rows | Status with rows | Original deterministic time | With rows |
| --- | ---: | ---: | --- | ---: | ---: |
| Private | 36 / 34 | 36 / 36 | OPTIMAL | 1.000047 | 0.741119 |
| Original addresses retained | 45 / 44 | 45 / 45 | OPTIMAL | 1.004453 | 0.008174 |

The private case still selects compact staging. The retained-address
case still selects the original staging. Each enabled tape allocates
scratch, lowers, and physically replays both seeds on each ABI against
the original child and frame expectations. [Matched model and solver receipt](receipt.json)

Run the matched native fixture tests serially to obtain both baselines and
both guarded models in one export directory. In the generated sequence,
models 000 and 001 enable the rule. Models 004 and 007 are their open
baselines. The other four exports are the fixed layout controls.

```sh
CPSAT_EXPORT_MODEL_DIR="$OUT" ./scripts/test.sh rust-shallow child_staging -- --test-threads=1 --nocapture
```
