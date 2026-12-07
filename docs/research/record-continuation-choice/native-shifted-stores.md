# Strictly ordered paired anchor stores in the native compiler

An ordinary packet record can opt in with the record option `anchor_banks`, four leading `per_descendant` fields and a bank user list. Each listed group reloads its selected continuation from a three-block Values lease. Other groups keep the existing vector selects and the same record layout. Both the raw Tree gather and anchored packet lookup consume the resulting vector. The supplied bank offset is relative to Values and its final output stores restore the temporary words.

The native record keeps ordinary child order `[LL, LR, RL, RR]`. For each even bank lane, the second path bit chooses home or home minus one. The first VSTORE reads the packet from field 0, and the second reads a view from field 2 and goes to a separate eight-word sink when the first view is already the right field pair. Odd scalar stores repair every home after the wide stores. The second view is a real VLOAD from the packet address plus two. The compiler charges its read window and scratch allocation and checks that both packet views fit in Indices. It also checks the full Values lease, including all possible sinks, against other memory observers. No stage or bank address uses an absolute fixture index.

The memory effects include the entire physical VSTORE ranges. In particular, a conditional wide store covers both possible live-bank starts and the sink in its effect. Positive WAW latencies order adjacent pairs and a RAW edge makes the reload see the committed bank. Tests use two groups that reuse one bank and check the strictly increasing wide-store clocks, the outgoing reload, and the unchanged ordinary SSA shape of a third group.

| Fixture and arm | Bundle positions | Charged cycles | ALU | VALU | LOAD | FLOW | STORE | Peak live words |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Raw Tree target, ordinary | 379 | 373 | 999 | 1,386 | 357 | 108 | 20 | 863 |
| Raw Tree target, paired | 393 | 387 | 936 | 1,390 | 373 | 118 | 68 | 951 |
| Anchored packet target, ordinary | 627 | 621 | 1,954 | 2,502 | 603 | 185 | 42 | 1,289 |
| Anchored packet target, paired | 629 | 623 | 1,867 | 2,509 | 619 | 195 | 90 | 1,282 |

These are matched native greedy builds with two routed groups. Each tape contains six empty bundles that the simulators skip. The paired builds add four VLOADs for the source views, one bank reload, eight VSTOREs and sixteen scalar STOREs per routed group. Bank setup, padding reads and shared live scratch stay in the whole-program counts. The paired forms use fewer scalar ALU operations and take longer on both fixtures. The entry point keeps the store route opt-in, and selection is explicit per group.

Both fixtures compare full graded memory against the reference on frozen7 and local8 with branch-covering inputs and check the emitted tape against its SSA. A short Indices lease is rejected before lowering. Reproduce using the project's native extension and `pytest -q tests/test_paired_anchor_stores.py`. [Physical geometry that motivated the route](https://github.com/jmalicki/anthropic-perf-eval/pull/821)
