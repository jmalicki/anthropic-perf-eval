# Shared polynomial readout of terminal packet records

The shallow packet producer already creates the 24 adjusted words of the eight three-field records. The terminal readout can express each field as a multilinear polynomial in the three Boolean path bits. Setup takes finite differences of the existing scalar words and broadcasts the coefficients once for all selected groups. The changes apply only to the terminal revisit. The first packet visit still issues all 256 VLOADs and supplies its original address carries.
The scratch readout uses dense physical row order, including reversed rows. Scattered signed-product and bilinear records keep their memory lookup.

For a coefficient indexed by a subset of path bits, subtracting the coefficient without one of its bits computes the finite difference along that dimension. After taking one difference pass per polynomial bit, the coefficients are the inclusion–exclusion sums of the original field values. On Boolean inputs, summing coefficients whose index is contained in the input reconstructs the original word. All operations are modulo 2³², including each emitted FMA. The two-bit readout evaluates two independent halves and selects between them. The three-bit readout evaluates one polynomial. Both work for arbitrary u32 field values and use the same 24 scalar broadcasts before scheduling.

Compared with [FMA leaves in the binary selector tree](https://github.com/jmalicki/anthropic-perf-eval/pull/827), the two-bit form exchanges six FLOW slots per group for six vector FMAs and needs 12 more scalar differences shared across all groups. The three-bit form exchanges nine FLOW slots per group for nine vector FMAs and needs 24 more shared scalar differences. LOAD and STORE counts are unchanged for the same cohort. The observed whole-program arithmetic increases are exactly the resulting lane charges.

## Full native measurements

All arms compile from the pinned 883 plan with its existing scheduler settings. Both orderings compute the same table. In the oldest-leaf ordering, the oldest path bit drives the leaves and the R13 predicate drives the root. In the newest-leaf ordering, the latest predicate drives the leaves.

| Changed groups | Polynomial bits | Oldest-leaf cycles | Newest-leaf cycles | R14 LOADs retired | FLOW issues | Pooled arithmetic lanes |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Original | | 883 | | 0 | 861 | 52,655 |
| 0–1, FMA leaves | | 930 | | 16 | 871 | 53,035 |
| 0–1 | 2 | 891 | 892 | 16 | 859 | 53,143 |
| 0–1 | 3 | 892 | 893 | 16 | 853 | 53,203 |
| 0–2, FMA leaves | | 935 | | 24 | 876 | 53,123 |
| 0–2 | 2 | 933 | Scratch placement failed | 24 | 858 | 53,279 |
| 0–2 | 3 | 895 | 895 | 24 | 849 | 53,363 |
| 28–31, FMA leaves | | 929 | | 32 | 881 | 53,211 |
| 28–31 | 2 | 896 | 896 | 32 | 857 | 53,415 |
| 28–31 | 3 | 898 | 898 | 32 | 845 | 53,523 |

The oldest-leaf readout issues 18 of its 21 operations per group before the latest predicate is available in the fastest two- and three-group arms. The corresponding four-group arm issues 18, 15, 14 and 6 early operations in its four groups. None issue early in the admitted newest-leaf arms. Oldest-leaf ordering improves the two-group physical result by one cycle and ties the four-group result. All admitted arms pass native dataflow and 16 full-u32 cases per ABI, including all 16 terminal parent/child edges. A separate complete height-4, batch-32, ten-round compiler input checks both degrees, both evaluation orders and both physical row orders on both ABIs.

## Continuation LOAD deadlines

The [native continuation checker](https://github.com/jmalicki/anthropic-perf-eval/pull/828) traces the output and surviving gathers on both layouts at seeds 123 and 9241. It confirms the same 19-tick value chain and 21-tick selector chain for every lane on the fastest two-, three-, and four-group polynomial tapes.

| Fastest cohort | Surviving gathers | Hypothetical dual-bank LOAD floor, value / selector | With four hash literal LOADs, value / selector |
| --- | ---: | ---: | ---: |
| Two groups | 1,520 | 859 / 861 | 861 / 863 |
| Three groups | 1,512 | 855 / 857 | 857 / 859 |
| Four groups | 1,504 | 851 / 853 | 853 / 855 |

The three- and four-group arms fit the 860 FLOW count and the checker's LOAD relaxation with the selector and hash literals charged. They still exceed 51,600 pooled arithmetic lanes even before any other changes for the proposed banks. These measurements leave overall placement of a dual-bank program open.

## Reproduce

Run with the project Python and native release extension. Use task-owned output paths.

```sh
study=docs/research/terminal-packet-polynomial
PYTHONPATH=. python -m scripts.build_slot run --slot any-build --who terminal-polynomial --purpose "replay unswitched and 2/4-group polynomial arms" --minutes 8 -- python "$study/measure.py" --tapes "$OUT"
PYTHONPATH=. python -m scripts.build_slot run --slot any-build --who terminal-polynomial-three --purpose "replay three-group polynomial arms" --minutes 8 -- python "$study/measure.py" --groups 0 1 2 --tapes "$OUT"
PYTHONPATH=. python "$study/continuation.py" --checker docs/research/target860-resource/continuation_capacity.py --tapes "$OUT"
```

[Compiler and continuation receipts](receipt.json) · [Pinned graded plan](../../studies/stage1-graded-883-plan.json)
