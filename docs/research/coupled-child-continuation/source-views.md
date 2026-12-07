# Demanded scratch views for packet stores

The paired continuation reads two adjacent words per even item from each of its two source views. Its bank schedule overwrites the other six words before any reload can observe them. Set `demanded_views: true` on an existing coupled-child anchor bank to source those two pairs directly from lanes 2–3 and 4–5 of the original packet VLOAD. The option removes eight shifted VLOADs per routed group.

The native scheduler keeps the original packet vector as a RAW operand through each store. The allocator therefore keeps the demand's live scratch lanes in place. Lowering adds the internal view displacement to the physical scratch base and emits a regular eight-word VSTORE. It checks that the entire eight-word scratch read fits both the hardware limit and the configured capacity. The option introduces no additional logical vector definition or overlapping allocation. The existing full-width memory regions, positive WAW dependencies, odd scalar repairs, and final Values restores still apply.

A later even store starts no lower than the preceding even home plus one. It always writes its own home in its first two lanes, so any earlier trailing writes there become dead. The alternate wide store either overwrites that same useful word or writes to the disjoint sink. Odd homes are repaired after the wide stores. Memory replay symbolically replaces the other six words of every issued source view with independent unconstrained words. It checks the actual source addresses, rejects a load that can read any of those words, and verifies that none survives in the final written memory. This covers both known fields of the original packet and scratch words beyond it. Deleting a required odd repair from the real lowered control and its SSA makes this check fail. A source whose physical eighth read exceeds scratch also fails.

The tighter source window is independently checked. A 64-word Indices fixture permits the original eight-word packet loads, but rejects the shifted-load arm for reading beyond the lease. The scratch-view arm compiles and replays on both layouts without expanding the lease. The standalone SSA equivalence checker directs source-view inputs to physical dataflow replay, which models their arbitrary padding.

## Physical A/B

These are ordinary compiler builds with the same packet layout and bank users in each pair. The two small fixtures keep their shared child/continuation bank. The full 16-round fixtures use the separate bank leases from the parent study. Each emitted tape passes physical dataflow and three full-width reference and frame profiles per ABI.

| Case | Routed groups | Shifted-load bundle positions | View bundle positions | Shifted LOAD | View LOAD | View peak scratch |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Raw Tree continuation | 2 | 400 | 386 | 382 | 366 | 862 |
| Anchored packet continuation | 2 | 641 | 628 | 628 | 612 | 1,304 |
| Full shared-alignment layout | 2 | 1,025 | 1,018 | 1,964 | 1,948 | 1,238 |
| Full shared-alignment layout | 8 | 1,155 | 1,142 | 2,024 | 1,961 | 1,199 |
| Full shared-alignment layout | 32 | Scratch allocation fails | 1,149 | — | 2,011 | 1,522 |

In the two small fixtures, both arms have six empty bundles. The raw Tree control charges 394 cycles with shifted loads and 380 with source views. The anchored packet control charges 635 and 622 cycles, respectively. The full tapes have no empty bundles, so their charged cycles equal their bundle counts.

The eight-group arm removes 64 shifted VLOADs and emits one additional unrelated LOAD through scheduling and constant materialization. The 32-group view arm issues 59,669 arithmetic lanes, 489 FLOW and 1,215 STORE. Its shifted-load predecessor attempted 3,778 live scratch words. The unrouted full fallback remains executable at 1,018 cycles. None of these calendars approaches the public 861 on a matched whole-program source.

The exact #828 deadline calculation retains 1,632 other early LOAD issues. Removing the eight shifted loads brings the extra load count back to the two bank reloads per group from that study. Retaining all 32 groups and the same 21-tick suffix gives the corresponding 869-cycle conditional LOAD floor. [Deadline and preserved cohort](https://github.com/jmalicki/anthropic-perf-eval/pull/828)

## Matched deterministic controls

Each solo requested one deterministic unit, one worker, and seed zero. The open portfolio gives two independently lowered native graphs 0.5 deterministic units each. Its members are the register original and the forced source view. The separately measured #887 shifted-load control used the same fixture and solo budget.

| Fixture | Original incumbent / bound | Shifted-load forced | Source-view forced | Open incumbent / portfolio bound |
| --- | ---: | ---: | ---: | ---: |
| Raw Tree | 373 / 202 | 394 / 201 | 380 / 201 | 373 / 201 |
| Anchored packet | 621 / 367 | 635 / 366 | 622 / 366 | 621 / 366 |

The checked receipts record actual consumed deterministic time and SHA-256 digests of the native tapes. Both forced view controls improve over the shifted-load arms. The portfolio retains the register original on this budget.

## Reproduce

Use an extension built from this branch. Give each arm a distinct output directory and use the project solver slot for deterministic commands.

```sh
study=docs/research/coupled-child-continuation/measure.py
PYTHONPATH=".:${PYTHONPATH:-}" python "$study" raw forced "$OUT/shifted"
PYTHONPATH=".:${PYTHONPATH:-}" python "$study" raw forced "$OUT/views" --views
PYTHONPATH=".:${PYTHONPATH:-}" python "$study" full-packets forced "$OUT/full-32" --routed 32 --separate --views
PYTHONPATH=".:${PYTHONPATH:-}" python "$study" raw original "$OUT/raw-original" --views --deterministic 1
PYTHONPATH=".:${PYTHONPATH:-}" python "$study" raw forced "$OUT/raw-forced" --views --deterministic 1
PYTHONPATH=".:${PYTHONPATH:-}" python "$study" raw open "$OUT/raw-open" --views --deterministic 1
```
