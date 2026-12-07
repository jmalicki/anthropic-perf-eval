# Reaching definitions of the public D5 pointer fields

The 861 program forms 128 pointer values during setup. It uses 64 of those exact scratch versions both as D5 record payload and as the address of a D7 staging VSTORE. The other 64 are four words past those bases. Once a lane selects and reloads its D5 field, the same scratch version directly addresses its D7 VLOAD and supplies its later R9 subtraction. This last identity holds for all 256 lanes on both frozen samples.

| Frozen calendar | D5 field offsets | Distinct offered producers | Exact VSTORE base aliases | Bank reload issues | Direct spills supplying the reload |
| --- | --- | ---: | ---: | ---: | --- |
| 861 | 3–6 | 128 | 64 | 32 | 128 scalar, 128 vector issues |
| 864 | 3 | 32 | 32 | 32 | 256 scalar issues |
| 865 | 3 | 32 | 32 | 32 | 256 scalar issues |

Counting all four 861 fields matters. Following only the chosen field finds 108 of the 128 on seed 123. All 128 have reaching computations. They include 100 adds, seven FMA lanes, four FLOW immediates, one VSELECT lane and sixteen other arithmetic lanes. The selected fields reach 32 original setup VSTOREs in Indices or Values. The 864 and 865 fields reach 22 setup VSTOREs entirely within Values. All 32 of their scalar anchor versions also issue a VSTORE, at addresses 6 through 502 in steps of 16. The 864 computes 26 through addition. The 865 uses twelve XORs and only one addition, but all 32 definitions still consume arithmetic. Both alternatives pay the R7 FMA after reloading their anchor. The previous [operand census](../reference-stage-gap/instruction-families.md) lists its other two inputs.

The 861's 64 shared staging writes cover 512 protected words. Every one differs from entry at exit on both samples. The 864 and 865's 32 shared writes cover 256 protected words and every one still differs. Total prefix differences, including other stores, are 518, 518 and 512 respectively. The counts measure memory effects, not an implied price of one restoration per word.

On the competitive native 887 source, D5 fields 3 and 4 already share the two aligned bases of a four-record block. In the 16 groups using a computed high anchor we checked all eight words of each of the 128 physical D5 packet loads. All 32 rows appeared on both seeds under both ABIs. **Zero packets contained a pointer four words to either side of either anchor.** The 861's low-coordinate selection requires a supplier for those missing fields and a way to transport the selection to both readers. The public schedule pays once for each of its 64 unaligned field definitions and reuses the selected pointer. Moving the aligned bases into an ABI-safe common slab, as in [the shared D7 staging study](https://github.com/jmalicki/anthropic-perf-eval/pull/776), solves the aligned staging-address problem. It does not supply those 64 alternatives. These measurements establish neither a lower bound on alternative encodings nor a new native schedule.

## Reproduction

Run from the repository root on Python 3.12. Supply the directory containing the three manifest-pinned public kernels.

```sh
python3 docs/research/reference-pointer-supply/measure.py artifacts/public-kernels
python3 docs/research/reference-pointer-supply/native.py
```

The [donor receipt](receipt.json) includes the three verified ordered-program SHA-256 digests, both seeds, opcodes, version counts and memory regions. The tracing machine checks final Values against the reference. The [native receipt](native.json) pins the 887 tape separately. Its neighborhood check is sampled. Neither command writes raw tapes.
