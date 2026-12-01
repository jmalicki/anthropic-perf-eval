# The public 861 kernel's packed control dispatch

The public [rosadeImar 861 builder at `7703d8d1`](https://github.com/rosadeImar/paradigm-puzzles/blob/7703d8d1c4c0645dea778203f453005e1c654f11/take-home/perf_takehome.py) stores its program as compressed literal data. Decoding that literal, without executing the builder, gives 61,904 code positions, of which 2,877 are occupied. The source SHA-256 is `743b3588e9f5c3f1a173c412e163654ddb601452bc0c685a80e3f45f5fdd3230`; the normalized instruction-list SHA-256 is `e25422b9281428cbde21b50e12606a9d672e9c34ecf706ed186b18c98572b4d4`. Empty positions are meaningful target padding; removing them changes control flow. No third-party builder or instruction data is included here.

## What executes

On frozen simulator seeds 0, 1 and 2, the program follows the actual PC, produces correct final values and executes 861 nonempty bundles each time. Each observed run reaches its first indirect jump at PC 772, executes 16 indirect jumps in total, then one direct jump to the shared suffix at PC 61848. The 16 selected bodies each occupy two bundles. The first jump and 32 body bundles therefore take 33 counted cycles, with the last body bundle itself jumping to the suffix. Different seeds take different targets but these runs have identical engine and opcode counts. This is observed validation on three generated inputs, not a proof over all inputs.

The static code has 16 families of 64 two-bundle alternatives, including the final family that returns to the suffix. Each alternative in every family has 12 ALU, six VALU, two LOAD and two STORE slots in **each** bundle. The first family also has a useful `vselect` in its first bundle; its second bundle carries the next indirect jump. Across each family's 64 alternatives exactly six slots vary: two scalar XOR slots in the first bundle and four STORE-engine slots, two in each bundle. The nine sampled paths each issue 56 scalar STOREs and eight VSTOREs at the variable positions. Each varying slot has eight possible instruction forms. For the first family the varying source operands partition into two sets of three, with eight source signatures per set and every one of the 8 × 8 signature combinations present. The other occupied slots are identical within that family. This makes source selection implicit in the code target; it does not establish how many instructions any particular alternative compiler can remove. [R15 store and reload trace](two-region-stage1-dispatch.md)

The first target comes from scratch word 800, lane 1 of the VALU `multiply_add` writing vector 799 at PC 769. The three vector operands derive from earlier select trees; the target is a computed absolute bundle index, not a read from a code-address lookup table in memory. The next scratch target words are 802, 801, 804, 799, 803, 805, 806, 1, 3, 2, 5, 0, 4, 6 and 7. One core has one shared PC: this is a sequence of scalar dispatches over lane-specific targets, not simultaneous per-lane control. Each case includes substantial independent work and the next dispatch coissues with it.

For any execution that reaches this chain and whose 16 computed targets each land in their respective 64-case families, the chain has the stated 33-cycle length. This observation does **not** prove that all 64 cases are reachable, that every possible input generates valid targets, that the 861 is optimal, or that grafting the sequence onto another schedule is correct. A constructive integration must prove target generation and relocation, preserve all live scratch and memory values across the changed control flow, account for code/data address spaces and per-path resource constraints, and replay the actual path on the frozen machine.

For a Stage 1 alternative that commits to this particular control skeleton, a conditional row is `T >= H + 33 + Q`, where `H` and `Q` are sound per-path lower bounds on counted bundles executed strictly before the entry jump and after the final rejoin jump, respectively. The row is valid only when that alternative preserves all 16 mandatory two-bundle stages and valid targets. It cannot be applied unchanged to a different control graph or to independently minimized prefixes and suffixes that do not hold on the same path. The three observed executions have `H = 772` and `Q = 56`, giving 861; these observed values are not general lower bounds on another schedule.

A readable earlier predecessor with a two-stream 64-way, lane-chained case construction appears in [Sakauma's 913 builder](https://github.com/Sakauma/my_original_performance_takehome/blob/c5c8d3e3f360/perf_takehome.py#L861-L923). It is a separate implementation; its details are not evidence that the 861 builder uses the same source algorithm.

## Reproduce

Obtain the pinned public builder at the link above as `SOURCE`. The decoder checks its digest and reads only an AST literal; it does not execute source code. Run from this repository in its Python environment:

```sh
python -m scripts.research.decode_public_dispatch "$SOURCE" /tmp/public861.kernel.json
python -m scripts.research.analyze_public_dispatch /tmp/public861.kernel.json
python -m scripts.research.trace_public_dispatch /tmp/public861.kernel.json
python -m scripts.research.slice_public_dispatch /tmp/public861.kernel.json
```

The static analysis checks the 16 families' full slot capacities and six varying positions, and checks the first family's 8 × 8 signature product. The trace script runs the frozen simulator with pauses and debug disabled, checks final values against `reference_kernel2`, reports dynamic engine counts and the actual jump path for seeds 0–2. The slice tool prints a bounded reaching-definition tree for the pre-dispatch target words. These tools operate on this pinned layout; they are inspection tools, not a general CFG equivalence checker.
