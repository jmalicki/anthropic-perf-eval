# Paired affine coefficients on the native reserve graph

Across the 16-round reserve graph, 512 pairs of vector multiply-adds consume the same eight inputs and feed one XOR per pair. Swapping the two multiply-adds on any subset of lanes preserves the XOR. The overlapping coefficient windows place the first and second branch at alternating lane offsets so that each pair uses two nine-word windows across all of its instances. The constructor solves for the LOAD, FLOW and ALU operations needed to initialize those 18 scratch words by the first reader. [Word identity and initial 895-cycle experiment](affine-constant-views.md)

One of the four coefficients on the 883 reserve graph, the multiplier 33, is computed by a vector multiply-add. The other three have broadcast producers. The matcher now recognizes a provably uniform vector multiply-add as an exclusive producer. Its input producers remain in the program. An exclusive literal feeding a broadcast can retire together with the broadcast. An independently used scalar literal remains available to its other readers.

On the 883 tape this removes one vector multiply-add, three broadcasts and three LOAD literals. It changes the coefficient operands for 1,024 vector multiply-adds. The first use is at tick 7. The 18 constructor words have to be written by then. After removing the old setup, the first seven ticks have three spare LOAD slots and zero free FLOW slots. A scalar constructor therefore needs at least 15 ALU issues on this prefix.

The new graph has 256 demanded packet selects. Each select's original physical binding is verified against the input tape, then its issue clock and operand addresses are translated through the actual constructor placement and scratch permutation. The machine-to-SSA verifier checks the demanded parity against the original SSA values and checks final stored words on both benchmark headers. In a control that swapped the two data operands of a relocated select, the verifier rejected the tape. The source register assignment and graph are preserved for independent replay.

## Solver and machine results

Each constructor used one CP-SAT worker and a limit of two deterministic units. All four minimized the number of scalar ALU writes in the existing prefix and kept the original cycle count. The two full graphs each saved 17 arithmetic lanes, counting a removed vector issue as eight lanes. The nine-round linear graph saved 21 and consumed one additional LOAD and three FLOW slots.

| Compiler export | Cycles before and after | Affine pairs | New LOAD / FLOW / ALU writes | Deterministic units used | Branches | Stage 1 issue bound | Minimizing setup |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| R16 reserve wavefront | 883 | 512 | 3 / 0 / 15 | 0.000402 | 171 | 878 | Both |
| R16 reserve synchronous | 901 | 512 | 3 / 0 / 15 | 0.000507 | 79 | 878 | Both |
| R9 linear synchronous | 530 | 288 | 4 / 3 / 11 | 0.000508 | 250 | 514 | Striped |
| R9 two-hop when full | 504 | 288 | 3 / 0 / 15 | 0.000206 | 48 | 498 | Striped |

Stage 1 compared the uniform and striped constructors with the same unchanged body, using a one-unit deterministic limit. It proved all four issue-count objectives optimal and enumerated every tied setup. The two full graphs still have a pooled issue bound of 878. Whether their saved arithmetic can shorten the executable schedule is open.

Replaying each constructor recipe reproduced the ordered tape exactly. The final-store proof passed on both headers for all four tapes, followed by execution on both layouts at seeds 123 and 9241. The 883-cycle wavefront tape also passed the strict upstream suite. Its ordered instruction SHA-256 is `c717e467d5d8792fe351e223fb28dcb451ceb6a7c4399e63ed21215ccd163e8e`. The [saved constructor](native-affine-wavefront-recipe.json) records the exact writes and input digest for replay with `--use-recipe`.

## Reproduction

Use the matching tape and scheduler export from the [native paired warm starts](https://github.com/jmalicki/anthropic-perf-eval/pull/475). Decompress the wavefront R16 kernel and SSA JSON, then run the fixed-prefix constructor under solver slot S.

```sh
python -m scripts.build_slot run --slot S --who native-affine-windows \
  --minutes 3 --purpose 'Choose native hash coefficient constructors' -- \
  python -m solver.count_bounds.affine_constant_views reserve.kernel.json reserve.ssa.json \
  --compare-covers --write-recipe striped.recipe.json --out striped.kernel.json
```
