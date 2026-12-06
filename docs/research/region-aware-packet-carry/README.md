# Affine carries across packet storage regions

A packet at runtime base `S` with local offset `oₛ` and stride `w` supplies the pointer `p = S + oₛ + w·r` for ordinal `r`. After `k` levels the new ordinal is `2ᵏ·r + (2ᵏ−1) − q`, where the left-branch digit `q` increases when traversal moves toward the earlier rows. The destination has base `T`, local offset `oₜ` and stride `v`. Use multiplier `m` with `m·w = 2ᵏ·v` modulo 2³². Cancel the even part of `w` against the numerator and invert its remaining odd part. The emitted pointer is

```text
m·p + T + oₜ + v·(2ᵏ−1) − m·(S+oₛ) − v·q
```

The computation keeps addition and multiplication in the machine word ring. The identity also applies when the two runtime bases coincide. The native emitter gets each base from the table's storage region. Admission for a new Tree-resident carry requires an ordinary two-level table with a linear stride and a single origin. The existing overlap, extent, observer and memory-contract checks still govern its writes.

## Full native input

The complete graded height-10, batch-256, 16-round input keeps its ordinary R7 and R9 carries and changes the D7 table from Indices+120 to Tree+119. Both alternatives come from the same ordinary build plan and lower through the production compiler.

| D7 storage | Cycles | LOAD | FLOW | VALU | ALU | STORE |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Indices+120 | 883 | 1,655 | 861 | 5,273 | 10,471 | 95 |
| Tree+119 | 884 | 1,707 | 860 | 5,278 | 10,450 | 95 |

The Tree placement preserves the header, changes 384 Tree and 120 Indices words, and produces all reference Values. Both saved kernels declare the graded memory contract, which permits those Tree writes. The native dataflow verifier passes both compilations. For four seeds on both ABIs, every physical R5, R7 and R9 VLOAD address in each compilation matches the independent reference traversal and the corresponding storage geometry.

The guard-only control illustrates the bug. It keeps using the Index pointer for the new R7 target while the table writer uses the Tree pointer. Its first R7 gather is already 2,047 words too high on both ABIs. The subsequent carry assumes a Tree origin and therefore adds `2,863,311,532 × 2,047 mod 2³² = 2,863,314,260` to its pointer at the same suffix. Wrong R7 payloads can additionally change the suffix. The first R9 VLOADs fault on both ABIs. The production change updates the base as well as admitting linear resident tables.

The Z3 controls prove the identity for 124 divisible stride-pair and level combinations, with strides from one to eight and two or three levels, with symbolic word bases, offsets, row and suffix. Smaller native tests cover Tree-to-Indices and Indices-to-Tree carries with a subsequent raw window, including rejection under a frame-preserving contract.

```sh
study=docs/research/region-aware-packet-carry
PYTHONPATH="$NATIVE:." python "$study/measure.py" "$OUT"
python "$study/prove.py"
PYTHONPATH="$NATIVE:." python -m pytest -q tests/test_tree_resident_records.py
```
