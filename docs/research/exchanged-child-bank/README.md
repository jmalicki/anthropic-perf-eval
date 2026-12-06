# Exchanging child and descendant bank destinations

The native packet-grandchild-bank transform can reload children and descendants from different eight-word windows while sharing a destination selector. For a selected child site, give the child the descendant's sink as its home and the descendant's home as its sink. A true child bit then writes to the child home; a false bit writes to the descendant home. At the descendant, swap the default and first-bit override payload within each pair. The same address vector now routes the override on false. The second bit still selects its target and gates the combined write. Both full-width reloads and all covering-restore checks remain charged.

The option `packet_child_exchanged_bank_sites` selects a subset of the already matched `packet_child_shared_bank_sites`. Remaining sites retain the configured same-home or dedicated policy. The transform checks both leases through the descendant in the exchanged case. The test compares physical-address SSA operands across both consumers and checks opposite polarity and distinct reload addresses.

## Matched canonical SSA controls

An eight-round, height-seven program with 256 inputs supplies two matched child/descendant pairs. Every arm runs the native transform, scheduler, allocator and machine lowerer. The temporal reference checker proves all 256 Values and the frame outside Indices equal between the private and exchanged programs on both header ABIs.

| Placement | Machine cycles | Arithmetic lanes | LOAD | STORE | FLOW | Peak scratch |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Same home and sink | 955 | 36,097 | 1,056 | 220 | 284 | 1,265 |
| Dedicated child home | 963 | 36,106 | 1,055 | 220 | 287 | 1,265 |
| Exchanged home and sink | 963 | 36,097 | 1,056 | 220 | 284 | 1,265 |

On the full 889-cycle two-child source, exchange and same-home both use 53,070 arithmetic lanes, 1,661 LOAD, 1,119 STORE and 858 FLOW. Exchange takes 890 cycles and raises peak scratch from 1,483 to 1,507. Both schedules pass dataflow and reference replay.

On the 888-cycle private-child source, exchanging all 12 selected sites reduces unplaced SSA from 13,207 to 13,185 operations. The savings are 12 vector selects, nine scalar additions and one constant choice. Reusing the backing adds 19,200 WAW, 9,024 WAR and 768 RAW edges, all from round six to round seven. The dedicated source has zero direct memory edges between these rounds. The all-exchanged greedy schedule attempts 3,563 live words against its 1,535-word budget and cannot allocate a 14-word group. Exchanging just group 6 or 17 while leaving the other eleven private also fails allocation. These are failures of the tested schedules. The full unplaced temporal checker proves 160 of 256 output words on each ABI and leaves the 96 affected lanes unresolved. The cheaper address calculation has no measured cycle win in these controls.

## Reproduce

Use a Python extension built from this checkout. From the repository root, set `PYTHONPATH=.` and give each command a new output directory. Run each native build in a project build slot. The driver records original source counts even when final allocation fails.

```sh
study=docs/research/exchanged-child-bank/compare.py
python "$study" reduced private "$OUT/private"
python "$study" reduced exchange "$OUT/exchange"
python -m verification.ssa_equivalence "$OUT/private/result.ssa.json" "$OUT/exchange/result.ssa.json" --values-only --temporal-memory --samples 8
python "$study" 889 shared "$OUT/shared889"
python "$study" 889 exchange "$OUT/exchanged889"
python "$study" 888 private "$OUT/private888"
python "$study" 888 exchange "$OUT/exchanged888"
python "$study" 888 private "$OUT/one888" --exchange-group 6
```

### Which memory edges affect the fixed graph?

Run `python docs/research/exchanged-child-bank/edge_witness.py /path/to/unplaced-exchange.json` on the full exchanged export. All 32 round-seven reloads have eight unconditional same-region scalar stores at their own base register plus offsets zero through seven. Their final words come entirely from round seven, including conditional overwrites. The checker independently removes direct ordering rows when two retained memory edges enforce at least the same latency. It locks both witness edges and rechecks every certificate after all removals.

| Round-six to round-seven rows | Original | Redundant rows certified simultaneously |
| --- | ---: | ---: |
| Read after write | 768 | 768 |
| Write after read | 9,024 | 8,992 |
| Write after write | 19,200 | 9,640 |

These deletions preserve every timing inequality on this fixed graph. The remaining rows may have longer witnesses. The result explains why reducing edge count alone cannot recover the full placement. The child reload still observes its home before later stores can use that address as a discard destination.
