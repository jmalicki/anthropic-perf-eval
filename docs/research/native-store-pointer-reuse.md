# Reproducing the affine-repair parent from the native reserve tape

The fixed-calendar store-pointer pass discovers 30 redundant scalar additions on the native reserve tape. Its output reproduces the complete address-sharing stage of the 882 lineage. Existing unit-FMA lowering and guarded scratch allocation then reproduce the published 883-cycle parent, including its slot order and physical addresses. Both stages preserve the full-size shape of 16 rounds, 256 inputs, and tree height 10. [Native reserve plan](native-reserve-shift.md) · [Physical parent and target issue seed](882-affine-flow/README.md)

For each store address, the pass locates the reaching register version and intersects the equal register words at that issue tick under the two temporal memory models. It may delete a scalar addition if all readers of its result are store-address operands and every such use has an earlier surviving producer of an equal word. A store that also consumes the register as data blocks deletion. Visiting producers in issue order ensures a deleted producer cannot supply a later substitution. Each retained instruction keeps its original cycle and engine. The final tape must pass the complete memory and write-footprint comparison under both header layouts.

By default a prior scalar addition supplies each reused address. The broader option permits any earlier producer. That option found one additional word in the vector load of the kernel header and removed one more scalar addition. Both outputs passed strict frozen grading and the frozen memory-frame check at 883 cycles.

| Stage | Removed from reserve at this stage | Compact instruction SHA-256 |
|---|---:|---|
| Reserve input | — | `4e516339101725ec6fa7b4a3c2cc04078d66dafed8fa561fd97e6b31813f612b` |
| Earlier equal addition | 30 ALU | `f23cb9f6f636bd9d3f19a5e67624124f3fa73f45634d727da46ba65c001769e2` |
| Earlier equal producer, alternate run | 31 ALU | `297cc30a86c02fe3cb889115987a036b1ece29fc53c896e2c01f39cd6c057a62` |
| Unit-FMA rewriting on 30-ADD tape | 32 FMAs lowered, one LOAD and one broadcast retired | `4e5ee7907cbeabd6328778ab336f5e4b856760b47dcac2535158b336dccf7e55` |
| Guarded allocation | 145,999 reaching word reads verified | `1ecc068a227f3d6e4dc9fc49246b15abfbe5680a77eb84906642d7bac2eb5752` |

The guarded object matches every field of the archived physical parent. The known 882 target seed indexes that exact ordering. The 31-add alternative has a different slot list.

## Replay

Start from a generated or saved native reserve tape. Use the repository build-slot workflow. The pointer-sharing command requires a fresh output path. Add `--any-producer` for the second candidate.

```sh
uv run python -m scripts.research.reuse_store_pointers reserve-883.kernel.json --out /tmp/shared-883.json
uv run python -m scripts.research.calendar_unit_fma /tmp/shared-883.json --out /tmp/shared-unit-883.json
uv run python -m scripts.research.retiming_scratch /tmp/shared-unit-883.json \
  --reuse-gap 4 --repack-one --window 0 180 --out /tmp/guarded-883.json
```

The reconstructed object can be supplied directly to the [plan-free startup selector](https://github.com/jmalicki/anthropic-perf-eval/pull/443) with the saved 882-cycle neighborhood seed. That selector and this native predecessor are independently reviewable.
