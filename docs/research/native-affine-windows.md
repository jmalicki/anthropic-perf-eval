# Paired affine coefficients on the native reserve graph

Across the 16-round reserve graph, 512 pairs of vector multiply-adds consume the same eight inputs and feed one XOR per pair. Swapping the two multiply-adds on any subset of lanes preserves the XOR. The overlapping coefficient windows place the first and second branch at alternating lane offsets so that each pair uses two nine-word windows across all of its instances. The constructor solves for the LOAD, FLOW and ALU operations needed to initialize those 18 scratch words by the first reader. [Word identity and initial 895-cycle experiment](affine-constant-views.md)

One of the four coefficients on the 883 reserve graph, the multiplier 33, is computed by a vector multiply-add. The other three have broadcast producers. The matcher now recognizes a provably uniform vector multiply-add as an exclusive producer. Its input producers remain in the program. An exclusive literal feeding a broadcast can retire together with the broadcast. An independently used scalar literal remains available to its other readers.

On the 883 tape this removes one vector multiply-add, three broadcasts and three LOAD literals. It changes the coefficient operands for 1,024 vector multiply-adds. The first use is at tick 7. The 18 constructor words have to be written by then. After removing the old setup, the first seven ticks have three spare LOAD slots and zero free FLOW slots. A scalar constructor therefore needs at least 15 ALU issues on this prefix.

The new graph has 256 demanded packet selects. Each select's original physical binding is verified against the input tape, then its issue clock and operand addresses are translated through the actual constructor placement and scratch permutation. The machine-to-SSA verifier checks the demanded parity against the original SSA values and checks final stored words on both benchmark headers. In a control that swapped the two data operands of a relocated select, the verifier rejected the tape. The source register assignment and graph are preserved for independent replay.

## Reproduction

Use the matching tape and scheduler export from the [native paired warm starts](https://github.com/jmalicki/anthropic-perf-eval/pull/475). Decompress the wavefront R16 kernel and SSA JSON, then run the fixed-prefix constructor under solver slot S.

```sh
python -m scripts.build_slot run --slot S --who native-affine-windows \
  --minutes 3 --purpose 'Choose native hash coefficient constructors' -- \
  python -m solver.count_bounds.affine_constant_views reserve.kernel.json reserve.ssa.json \
  --compare-covers --write-recipe striped.recipe.json --out striped.kernel.json
```
