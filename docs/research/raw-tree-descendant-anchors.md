# Raw tree grandchild anchors and direct scalar readout

A depth-D packet can now supply the actual heap pointer for its depth-(D+2) descendants. On the mixed-record compiler recipe, the eight-round full-batch schedule falls from 497 to **481 cycles**. On the sampled one-group D7–D9 instruction cone, the two-half-anchor variant runs in **17 cycles**, below both the matched native control's optimum of 19 and the straight-line public 864 tape's optimum of 23. These are different arms and comparison boundaries.

## Donor and native address dataflow

The pinned public 864 uses one address FMA at D5 and one at D7. The latter uses a four-way digit, a scale and an anchor loaded from the D5 record. Its D7 VLOAD feeds both D7 and D8, and its pointer also feeds the subtract at D9. For lane zero on frozen seed 123 the D7 pointer is 102 from `0 × 4 + 102`. Its VLOAD gives the D7 node at word 104 and D8 at word 102. The following D9 window starts at `1032 − 102` and supplies the node at word 933. On the 883 native control, the corresponding D7 and D8 payloads come from words 2485 and 2484. Its D9 window needs a separate address FMA and gives the same word 933. These values come from the actual tapes and word-level reaching versions. [Donor address provenance tracer](../../scripts/research/trace_packet_address_fmas.py)

In the mixed-record comparison, D3 already supplies D5 half anchors. Previously D7 reconstructed a normal gather from the native index. The new D5 anchor targets the ordinary, header-relative D7 tree address. A record for parent ordinal r stores the pointer `forest_p + (2^(D+2) − 1) + 4r + child`. A single anchor stores child 3. The two mirrored branch bits select the digit to subtract. Two half anchors instead store children 1 and 3, and four anchors store each child address. An individual group can use the regular deep-pointer recurrence through D8, D9 and D10 after this lookup. A windowed gather pays the subtraction of its window lane where needed. This choice uses ordinary D8 gathers, whereas the 864 already carries its D8 payload in a packet.

With `direct_words`, the emitted scalar SUB reads each original VLOAD field and the corresponding digit lane, then writes its own lane of the assembled pointer. The transposed arm charges eight scalar copies before the vector SUB. Eliminating them saves **256 arithmetic lanes** at every measured batch-256 shape, with identical LOAD, STORE and FLOW counts against that arm. The source records actual virtual-register ownership, including reversed packet load order. For overlapped child readouts, a group saves the field immediately before the next VLOAD can overwrite it.

## Full-machine native controls

All shapes use height 10, batch 256, the same half-anchor D3 record and the same greedy recipe. The continuation arms at lengths 9, 10 and 16 enable the ordinary windowed deep-pointer carry from D7 through at most D10. At length 8 the last hash uses the D7 node. Each generated arm passed machine-to-SSA dataflow verification, both-header value and protected-frame checks on seeds 1, 7, 123 and 9241, and the hardware scratch budget.

| Rounds | Native control | Single anchor, transposed | Single anchor, direct | Arithmetic lanes, control → direct | LOAD / FLOW / STORE, control → direct |
| ---: | ---: | ---: | ---: | ---: | --- |
| 8 | 497 | 485 | **481** | 29,362 → 28,373 | 869 / 243 / 49 → 880 / 327 / 53 |
| 9 | 574 | 579 | 579 | 32,963 → 32,240 | 1,125 / 275 / 49 → 1,136 / 359 / 53 |
| 10 | 702 | 707 | 707 | 36,547 → 35,824 | 1,381 / 307 / 49 → 1,392 / 391 / 53 |
| 16 | 969 | 974 | 974 | 56,515 → 55,792 | 1,893 / 499 / 49 → 1,904 / 583 / 53 |

The full continuation variant trades 723 arithmetic lanes for 11 LOAD, 84 FLOW and four STORE issues. The mixed-record recipe's original non-carry control runs at 970. On that recipe the transposed single and direct single arms both run at 976, with 57,584 and 57,328 arithmetic lanes. The 974-cycle direct carry arm passed the strict upstream suite and the frozen protected-frame check. The native 883 recipe still reproduces its checked digest and strict frozen score. The reduced result does not improve the full native-derived 881 score.

## Composing the existing overlapping child readout

The `--overlap` experiment preserves the native overlapping VLOAD/child selector at D4, D6 or both. The D4 arm places the two D3 child fields in adjacent ports 0 and 1. At D6, the source compiler saves the D5 anchor early for groups using the overlapped readout. No extra packet fields or copies of tree payloads are introduced.

| Readout depths, eight rounds | Matched control | Raw anchor | Arithmetic lanes, control → raw | FLOW, control → raw |
| --- | ---: | ---: | ---: | ---: |
| D4 | 489 | 473 | 28,850 → 27,861 | 275 → 351 |
| D6 | 489 | 476 | 28,850 → 28,117 | 275 → 359 |
| D4 and D6 | 481 | **468** | 28,338 → 27,605 | 307 → 383 |

All six machine programs passed the same dataflow and protected-frame checks. For the D4+D6 matched control, 2,843 fixed VALU issues require at least 474 cycles on six VALU slots. The 468-cycle candidate therefore beats every fixed-instruction retiming of the matched control by at least six cycles. Its own 2,767 fixed VALU issues require at least 462 cycles. Reproduce the last comparison by appending `--overlap 4 6` to both eight-round calls.

With the same D4+D6 overlap and a continuing heap pointer, the raw arm runs in 583 cycles at nine rounds against a 574-cycle control. At 16 rounds it runs in 978 against 969. It saves 467 arithmetic lanes (55,491 to 55,024), adds 19 LOAD issues (1,893 to 1,912), 76 FLOW (563 to 639) and four STORE (49 to 53). D4-only also takes 978 against 969. The native defaults retain their existing lookup policy.

## Full-batch fixed-instruction controls

At H10/B256/R8 with D4 and D6 overlap enabled, CP-SAT proved the two original native tapes optimal at **481 and 468 cycles**, respectively. Both runs preserved all instructions, their scratch allocation, and the original engine for each instruction. They used one worker, seed zero, and a budget of two deterministic units. The proofs consumed 0.023718 and 0.050110 units. Both returned schedules passed instruction identity, dependency and replay checks. The independent greedy schedules took 497 and 483 cycles. The 13-cycle native improvement therefore persists after optimizing both fixed tapes. [Machine-readable controls](raw-tree-anchor-fixed-controls.json)

## Fixed-instruction donor comparison

The existing deep-cone reducer traces the first eight items on frozen seeds 123 and 9241, retains both select arms, closes accidental physical register dependencies, and checks every retained write against the corresponding full run after rescheduling. CP-SAT uses one worker and two deterministic units per fixed graph. The boundary supplies each tape's actual incoming packet and scratch words. The two full tapes' memory layouts differ. Setup and work outside the selected cone are represented in the whole-machine table above. [Reducer and execution checks](../../scripts/research/deep_cone_rung.py)

| Full 16-round source | D5–D7 bound / checked schedule | D7–D9 bound / checked schedule |
| --- | ---: | ---: |
| Public 864 | 16 / 16 | 23 / 23 |
| Native control, no carry | 18 / 18 | 19 / 19 |
| Single raw anchor, no carry | 20 / 20 | 16 / 21 |
| Direct raw anchor, no carry | 24 / 24 | 13 / **17** |
| Half raw anchors, no carry | 21 / 21 | 10 / **17** |
| Native control, with carry | 24 / 24 | 18 / 18 |
| Single raw anchor, with carry | 26 / 26 | 23 / 23 |
| Direct raw anchor, with carry | 26 / 26 | 13 / 18 |

The D5–D7 comparison exposes the cost of making the pointer available. Both the half-anchor and the direct single-anchor arms reach 17 at D7–D9 with the normal index recurrence after D7. Their optima remain unresolved. For the direct arm, D5–D7 closed in 0.207389 deterministic units and the D7–D9 solve consumed 2.463200 units against its requested budget of two. The carry variant's full accounting includes its later address producers.

## Reproduction

Use distinct output directories for each arm so the exports remain available. For an eight-round direct arm and its control, run the native measurement below with and without `--raw-tree direct`. For longer rows select `--rounds 9`, `10` or `16` and append `--carry`. The transposed arm uses `--raw-tree single`. The first `--variants half` always specifies the shared D3 layout. The public tape is available using the [repository archive procedure](public-kernels/README.md).

```sh
python -m scripts.build_slot run --slot any-build --who raw-anchor-native --minutes 2 --purpose 'build and check D7 direct readout' -- python -m scripts.research.record_anchor_trials --out /tmp/raw-direct-r8 --variants half --raw-tree direct --rounds 8
python -m scripts.build_slot run --slot S --who raw-anchor-fixed --minutes 2 --purpose 'retime the fixed donor cone' -- python -m scripts.research.deep_cone_rung /path/to/864.kernel.json --cycles 864 --window 7-9 --groups 1 --deterministic-time 2
```
