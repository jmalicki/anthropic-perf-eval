# What existing stores buy on the 887-cycle program

The compiler already spends 1,216 scalar STORE issues routing tree values through memory. The remaining 63 stores are vector stores for setup and output. In 2,432 physical single-instruction deletion tests (1,216 stores on each ABI), deleting the selected store changed exactly one final output value. A cheaper transport has to supply the value that write carried. [Witnesses and rerun instructions below](#reproduction) · [887 source and proof](../parallel-mux-service/README.md)

## Comparison with the public 861

The public executable issues 1,434 stores. Its D6 child and R7 pointer routes together execute 384 vector stores and 768 scalar stores. A branch bit shifts the vector destination by one word. A later bit controls a second write, and scalar stores repair odd positions. A vector reload returns the selected children or complete next pointers. An independent check proved the arriving source field at all 512 reload words on the frozen tape. The native 887 runs a different full-size experiment. Its 1,216 scalar bank stores deliver children and grandchildren as data. The counts alone give no credit toward computing a pointer. [Public engine counts](../public-reference-calendars.md) · [Exact public store and reload proof](https://github.com/jmalicki/anthropic-perf-eval/pull/821)

The opt-in native paired-store lowering has run on ordinary packet fixtures. The original and forced forms took 379 and 393 cycles on a raw-tree target, and 627 and 629 on an anchored-packet target. On an independent eight-query workload CP-SAT compared 33 admissible paired-store placements. It proved 22 cycles using arithmetic or register selection, depending on the input. Forcing four paired-wide homes took 35–36. A separate full-benchmark calculation shows why a joint test matters. Keeping the 883 program’s existing gathers and adding both reloads per group gives a LOAD floor of 867 cycles. The reference also avoids 32 later gathers. [Native paired stores](https://github.com/jmalicki/anthropic-perf-eval/pull/823) · [Matched reduced choices](https://github.com/jmalicki/anthropic-perf-eval/pull/825) · [Full-program reload deadlines](https://github.com/jmalicki/anthropic-perf-eval/pull/828)

## The observed values

On the full height-ten, 256-item input, twelve R6 VLOADs collect 96 selected children from two possible stores per lane. Thirty-two R7 VLOADs collect 256 selected grandchildren from four possible stores per lane. The abstract interpreter tracks arbitrary input data, zero starting indices, both header layouts, pre-bundle reads and the order of writes within each bundle. It proves that every one of the 1,216 stores can reach only its designated reload lane. No other memory read, including VLOAD padding, can observe it, and no write survives in final memory. Of the 1,216 scalar stores, 352 always write one address and 864 choose between two.

On each header, 30 deterministic input seeds exercised all 1,216 writers as the last store of a value different from the value it overwrote. For each writer we reran the entire physical machine on that witness after dropping just the store. Every run changed one final Values word. Separately, the static checker verifies all four combinations of each R7 lane's two predicates and both combinations for R6. Thus a replacement for an R7 group can retire 32 stores and one reload when it supplies the same eight selected words from the four physical source fields and two actual predicate versions in each lane. [Observer and deletion counts](observers.json) · [Selector checker](ports.py)

## Paying to retire writes

The first four rows differ only in the number of banked R7 groups. They retain the same twelve R6 child banks. The zero-bank endpoint also removes those twelve child banks. The register form assembles four eight-word columns and selects the demanded payload. A separate single-worker CP-SAT retiming keeps the emitted instruction forms and allocated scratch, and combines the physical alias obligations of both headers. The independent checker rebuilds each compulsory interval and compares the returned tape to the already replayed source.

| R7 groups using the bank | Physical cycles / fixed optimum | Arithmetic lanes | STORE | LOAD | FLOW | Peak scratch words |
|---:|---:|---:|---:|---:|---:|---:|
| 32 | 887 / 887 | 52,859 | 1,279 | 1,671 | 844 | 1,448 |
| 29 | 888 / 888 | 52,955 | 1,183 | 1,668 | 844 | 1,463 |
| 25 | 890 / 890 | 53,083 | 1,055 | 1,664 | 844 | 1,413 |
| 23 | 891 / 891 | 53,147 | 991 | 1,662 | 844 | 1,385 |
| 0 | 904 / 904 | 53,926 | 63 | 1,620 | 844 | 1,284 |

Each of the 3-, 7- and 9-group changes freed one STORE per additional arithmetic lane, plus one reload per group. All four new fixed retimings closed at zero branches with two deterministic units requested per arm. The baseline's previously published eight-unit run uses the identical tape. No open native implementation-selection optimum follows from these fixed-instruction results. [Native replay, certified windows and deterministic work](compiled.json)

## Can those STORE slots fund a four-pointer route?

We repeated the [pointer-input proof](../parallel-mux-service/pointer-inputs.md) on each actual compiled tape. It grants all 64 shallow readouts for free, preserves the actual R3 packet address and both R5 and R9 pairs of branch bits, and leaves all other issued work in place. It also grants the new pointer fields and their delivery for free. The 860-cycle interior interval can issue 51,480 arithmetic lanes.

| R7 banks kept | Surviving arithmetic in the interior | Relaxed lower bound | Minimum R5 changes with R9 free | Minimum total address changes | STORE slots available at 860 |
|---:|---:|---:|---:|---:|---:|
| 32 | 51,280 | 857 | 22 | 39 | 441 |
| 29 | 51,376 | 859 | 28 | 51 | 537 |
| 25 | 51,504 | 861 | Infeasible | Infeasible | 665 |
| 23 | 51,568 | 862 | Infeasible | Infeasible | 729 |
| 0 | 52,347 | 875 | Infeasible | Infeasible | 1,657 |

Dropping three banks buys 96 STORE slots, but raises the minimum required R5 changes from 22 to 28. At 24 additional stores per transformed R5 group, those groups alone cost 672 stores against the new 537 available. Dropping seven banks makes the arithmetic test fail even when every replacement costs zero. These exclusions cover the measured register-copy tapes and the specified pointer inputs. A different payload transport can change the arithmetic and FLOW requirements.

To price such a transport, we ran a separate idealized replacement on the 887 source. We removed only stores whose observers are supplied by the replacement. Each new R7 output word depends on its actual four data versions and two predicate versions. The checker verifies those requirements through memory, then drops memory-order edges from the timing relaxation. Giving seven R7 groups this zero-issue service leaves 51,280 interior lanes and 665 free STORE slots, while preserving the lower bound of 39 required R5/R9 changes. This leaves room to spend FLOW on a payload route. Its implementation, placement and scratch costs still have to be paid. [Checked group and engine receipts](joint.json)

## A physical alternative that trades FLOW for STORE

A separate compiler change places 16 scalar select results directly in two contiguous register groups. One vector select then delivers all eight payloads. Compared with the 32-store route, each transformed group frees all 32 STOREs and the bank reload, adds 14 net FLOW issues, and adds zero arithmetic lanes. We checked the joint arithmetic certificate on each resulting source.

| Groups changed | Physical cycles | Arithmetic lanes | Actual FLOW / STORE | Retained FLOW / STORE after free R5, R9 and shallow results | Joint lower bound |
|---:|---:|---:|---:|---:|---:|
| 1 (group 14) | 887 | 52,859 | 858 / 1,247 | 569 / 1,247 | 857 |
| 1 (first selected group) | 891 | 52,859 | 858 / 1,247 | 569 / 1,247 | 857 |
| 3 | 953 | 52,859 | 886 / 1,183 | 597 / 1,183 | 857 |
| 7 | 966 | 52,859 | 942 / 1,055 | 653 / 1,055 | 857 |

Group 14 released 32 STOREs and one LOAD while retaining the initial 887-cycle makespan. With seven groups changed, 942 FLOW issues exclude 860 for that complete physical instruction set. Under the joint address and shallow grants, 653 FLOW issues survive, leaving **207** for the replacement computations. Its 665 available STORE slots and the 39-group arithmetic requirement are charged on the same source. A combined choice model can use this comparison to price fewer stores, earlier register selects and the downstream producers together. [Compiler change and replay](https://github.com/jmalicki/anthropic-perf-eval/pull/886) · [Full artifacts and joint counts](flow.json)

## Charging the hash input

The 857-cycle lower bound above grants the shallow node XORs as well as their lookup words. The public 861 executes 4,096 incoming node XOR lanes. We tested the narrower grant that retains the 512 scalar XORs in the 64 shallow groups while still providing each selected node word and both sets of downstream pointer fields for free. At 860 cycles, the interval after the first tick and before the last has capacity for 51,480 arithmetic lanes. [Public arithmetic trace](../public-hash-traces.md)

| R7 data routes supplied for free | With original R3 row at R5, interior work / floor | With R3 row dependency removed, interior work / floor |
|---:|---:|---:|
| 0, 3, 7 or 9 | 51,792 / 866 | 51,476 / 860 |
| All 32 | 51,757 / 865 | 51,441 / 860 |

With the original R3 row dependency, even supplying all 32 R7 data routes leaves 277 arithmetic lanes over capacity. When R5 is also granted access to the earlier row without computing its packet address, the zero- through nine-group cases leave just four lanes spare. They require changing all 64 R5/R9 address groups under this relaxation. An executable replacement would have to pay for providing the row, delivering the new fields and scheduling the memory traffic. The bounds apply to these choices on the pinned 887 program. [Existing R3 address](paid-root.json) · [Earlier row granted](paid-root-free-cursor.json) · [Compiler experiment with an earlier rank](https://github.com/jmalicki/anthropic-perf-eval/pull/882)

## Reproduction

Use the compiler extension at `ae79f39fc32f9b5822d0f84e465d6028797af898` from [the mux change](https://github.com/jmalicki/anthropic-perf-eval/pull/875) with the repository Python and a fresh output directory. Native build/replay and Python OR-Tools run in separate processes. Run CP commands in the repository solver slot.

```sh
d=docs/research/store-routing-887
PYTHONPATH="$NATIVE:." python "$d/compile.py" "$OUT" 32 29 25 23 0
PYTHONPATH=. python "$d/observers.py" "$OUT/32" "$OUT/observers.json" --delete
PYTHONPATH=. python "$d/joint.py" "$OUT/32" "$OUT/joint.json"
PYTHONPATH=. python "$d/joint.py" "$OUT/32" "$OUT/paid-root.json" --keep-root-xors
PYTHONPATH=. python "$d/joint.py" "$OUT/32" "$OUT/paid-root-free-cursor.json" --keep-root-xors --free-r3-cursor
for k in 29 25 23 0; do
  PYTHONPATH=. python docs/research/parallel-mux-service/pointer_inputs.py "$OUT/$k" "$OUT/$k/bound.json"
  PYTHONPATH=. python -m scripts.reschedule_kernel "$OUT/$k/kernel.json" --both-headers --workers 1 \
    --hint original --cpsat-deterministic-time 2 --cpsat-mandatory-window-floor --seeds 0 \
    --save-kernel "$OUT/$k/retimed.json" --json "$OUT/$k/fixed.json" -q
done
PYTHONPATH=. python "$d/check.py" "$OUT" "$OUT/compiled.json"
```

For the scalar-select comparison, regenerate each native program at the linked compiler revision, rerun `pointer_inputs.py PROGRAM FRONTIER --inventory`, then pass each `--pair PROGRAM FRONTIER` to `flow.py`. The compiler receipt, kernel, SSA and independent frontier must identify the same files and instruction sequence.
