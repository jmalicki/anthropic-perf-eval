# Choose how native SSA materializes a constant

The fixed-calendar D7 study moved existing scalar address definitions and two setup vector definitions earlier, using the reserved startup zero and one word from the live header read. Its balanced tape shortened from 902 to 897 cycles. Both versions took 889 cycles after the stock pooled placer. The native choice lets the scheduler pay for those forms directly when the input SSA has the required facts. [D7 startup study](https://github.com/jmalicki/anthropic-perf-eval/pull/784)

For an ordinary derived scalar whose exact word is proved, the model retains its original expression and offers either LOAD `const` or FLOW `add_imm` reading the hardware-initialized, allocator-reserved zero. When an adjacent broadcast consumes that scalar and the matching scalar is already available in a live header VLOAD lane, a single group can preserve the scalar and vector as separate outputs. The alternative vector broadcast consumes the header word while the scalar takes its chosen port. A vector expression known to compute the same uniform value can also get its own header-broadcast group.

The entry header facts come from the native builder's problem shape. The first four header words are shared by both supported input layouts. The matcher validates machine operand roles before computing memory facts. It checks that the header load is live, its base is zero, its lane has a unique definition, and no existing store can touch the complete eight-word read. The matcher also proves every selectable literal encoding and tagged supplier before
using nominal constants in the header-address or uniform-word proofs. The native
LOAD remains charged. CP-SAT sees each materialization as a physical issue and models its output scratch lifetime. The pass refuses cuts and overlapping existing alternative groups. It checks the actual shared-subtraction definitions and whole-kernel shift hints. It also rejects replacements that make an effect, independent ordering edge, or conditional selection dependency optional.
The guard also protects descendants reached through ordinary scratch
dependencies, including named ALU literal operands, from those order
constraints or from an explicit release
time. Replacing such a descendant could bypass the ordered ancestor even
when another consumer keeps the ancestor live.

The merged resident-scalar option offers an explicit ALU sum of two live
words for an existing native scalar constant. This option offers the original
derived scalar on LOAD or FLOW and can reuse a header word for the vector output.
Earlier whole-kernel offers retain their priority when options are enabled
together. [Resident scalar constants](../research/resident-scalar-const/README.md)

## Reduced controls

The inputs are arbitrary 48-word images with entry header word 0 fixed to 19. Every arm reads the header, XORs its eight words with the constant vector, and writes the result at the original scalar address 19. Replay checks the complete final memory for three independent payloads per arm. The direct-vector family derives the uniform 19 from vectors of 13 and 6. The paired family derives the scalar 19, broadcasts it and also uses it as the store address.

| Family and mode | Cycles / bound | ALU | VALU | LOAD | FLOW | STORE | Deterministic work |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Paired original | 5 / 5 | 1 | 2 | 3 | 0 | 1 | 0.0000100122 |
| Paired forced FLOW | 4 / 4 | 0 | 2 | 3 | 1 | 1 | 0.0000024708 |
| Paired forced LOAD | 4 / 4 | 0 | 2 | 4 | 0 | 1 | 0.0000029012 |
| Paired open, chose LOAD | 4 / 4 | 0 | 2 | 4 | 0 | 1 | 0.0001870653 |
| Direct vector original | 5 / 5 | 0 | 4 | 4 | 0 | 1 | 0.0000199424 |
| Direct vector forced header | 4 / 4 | 0 | 2 | 4 | 0 | 1 | 0.0000028010 |
| Direct vector open, chose header | 4 / 4 | 0 | 2 | 4 | 0 | 1 | 0.0001537628 |

All seven solves were optimal. They use one worker, seed 0, native OR-Tools 9.15.9999 and a requested budget of 0.25 deterministic units. Presolve starts the paired open arm at a lower bound of 3 and the direct-vector open arm at 4. Both reach the exact bound of 4. The logs expose LP subsolver activity but no separate LP relaxation bound. Existing scalar literal choices remain charged even when their arithmetic consumer retires. These controls leave vector shifting disabled in both arms because an optional vector operation cannot be shifted by the existing alternative-group model.

On the refreshed main base, the ordinary compiler's height-4, batch-16,
three-round control proved 53 scheduled cycles in both arms. Excluding the
two pause instructions, ALU, VALU, LOAD and FLOW changed from 21, 137, 19 and
15 to 19, 136, 21 and 16. Both arms issue two STOREs. The original and open
solves consumed 0.0812168 and 0.0905005 deterministic units against the same
0.25 budget. Both tapes passed the symbolic SSA-to-machine check and reference
and frame replay on both layouts.

On the original study base, the full graded 883 emission plan, with its original VALU shifts enabled and separate Boolean FMA offers disabled, accepts zero constant materialization sites. With export-only enabled, the original and open native protobufs are byte-identical at SHA-256 `2ba06456f1b1cc7217983e36f183c998bd617aa3e7bc210967681ce3330603a7`. The shared physical D7 slab from the startup study is a different producer layout.

The whole-kernel flag is `--cpsat-constant-materialization`. It defaults off. The reduced controls are Rust tests that enter the standard native dependency computation, scheduler, address allocator and lowering passes. Run them under the project solver slot with the local native OR-Tools prefix configured.

```sh
uv run --locked python -m scripts.build_slot run --slot S --who native-constant-materialization \
  --purpose 'Check native constant materialization' --minutes 5 -- \
  cargo test --manifest-path scheduler_rs/Cargo.toml --locked --features cpsat \
  constant_materialization -- --include-ignored --nocapture --test-threads=1
```

The normal entry-point control uses these flags under the same solver slot. Repeat with `--no-cpsat-constant-materialization` and a separate output path for the original arm.

```sh
uv run --locked python generate_ssa_kernel.py --rounds 3 --forest-height 4 --batch-size 16 \
  --no-valu-shift --cpsat-deterministic-time 0.25 --cpsat-time-limit 45 \
  --cpsat-workers 1 --cpsat-random-seed 0 --cpsat-symmetry-rows none \
  --cpsat-objective makespan --cpsat-constant-materialization --output-json "$OUT"
```
