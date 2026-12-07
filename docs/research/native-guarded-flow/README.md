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

## Construction work and fallback

The pass prepares one shared view of the in-memory CP-SAT model. It
normalizes the source constraints once, reuses the unconditional graph,
and checks only relevant clauses, conditional differences, and FLOW
intervals for each arm. It counts source rows, expression terms,
presence checks, graph work, and window checks. These are deterministic
counts of inspected records, independent of solver deterministic time.
The limit is 4,000,000 work units per model. If analysis exhausts it, the
scheduler appends no resource rows and retains the original model.

The pinned native reserve export has 72,396 variables, 348,333 rows,
and 124 two-arm groups. The initial implementation could inspect
33,439,968 source rows across the 32-arm prefix even before repeated
presence propagation or graph work. The revised pass inspects 348,333
source rows once and reaches its cap at 3,999,998 work units without
returning any partitions. The small private and retained-address
controls use 26,392 and 26,692 work units respectively and retain the
same exact model bytes and solving receipts as before this change.

A matched export through `build_kernel_with_args` on the full reserve
plan reached 3,999,999 work units after one pass over its 348,334
source rows. The enabled and original models were byte-identical.
The export-only control starts no solver.
[Construction work and model identity receipt](construction-audit.json)

```sh
PYTHONPATH=. python docs/research/native-guarded-flow/export_audit.py "$SSA" "$OUT"
```

The optional ignored audit consumes a native export and performs no
solve. Set `MODEL` to the [native Boolean FMA reserve export](../native-boolean-select-fma.md)
whose SHA-256 begins `befbf793`.

```sh
NATIVE_FLOW_AUDIT_MODEL="$MODEL" ./scripts/test.sh rust-shallow audit_guarded_flow_export -- --ignored --nocapture
```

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
