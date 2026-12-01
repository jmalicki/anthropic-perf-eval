# Hash work in the public 861, 864 and 880 kernels and our graded 895

The 861 and 864 execute the same ten-operation hash core for every lane in all 16 rounds on both frozen-machine inputs tested. They spend the same 768 additional lane XORs restoring the deferred last-stage constant. Their placement on scalar ALU and vector VALU differs. The 880 uses the same head and merged middle, then uses a different combination of last-stage corrections and consumer fusions. These observations establish shared arithmetic on actual executions. They do not establish a minimum hash size or attribute the cycle difference to a single cause. [861 executable](https://github.com/rosadeImar/paradigm-puzzles/blob/7703d8d1c4c0645dea778203f453005e1c654f11/take-home/perf_takehome.py) · [864 research and executable provenance](https://github.com/txdywy/aopt/blob/c375ba9d3c50ac6239ca06c8999c8b574a19aee4/codex/README.md) · [880 executable](https://github.com/Sakauma/my_original_performance_takehome/blob/cb2e0554735ef7d0dfde1a04bc2c12c4bb2ed38d/perf_takehome.py)

## Operand matches

The profiler executes the decoded machine program with the vendored frozen simulator, following its actual PC, including indirect jumps. For each reference lane and round, it computes the candidate operands independently from the initial tree, input values and traversal. It matches the opcode and all input words of dynamic ALU and VALU computations, allowing commutation of XOR and the two multiply operands of FMA. VALU counts are in lanes. The profiler checks its own formula against the vendored reference hash and verifies every final value against the reference traversal. Reported coverage requires that a given lane and round match on **both** seeds 123 and 9241. The engine counts for each high-entropy hash signature below agreed exactly between runs. Operand observations do not prove structural equivalence on untested inputs. [Profiler](../../scripts/public_hash_trace.py)

All three produced each of the following **4,096 times**, once per lane and round. Here `x` is the running value XOR the selected node and arithmetic wraps modulo 2^32.

| Stage | Common observed operations |
|---|---|
| Head, four | `a=4097*x+0x7ed55d16`; `s=a>>19`; `m=a XOR 0xc761c23c`; `b=m XOR s` |
| Merged middle, three | `l=33*b+0xe9f8cc1d`; `t=16896*b+0xaccf6200`; `j=l XOR t` |
| Last affine and shift, two | `e=9*j+0xfd7046c5`; `u=e>>16` |

The tenth operation forms either the lazy word `e XOR u` or the true word `(e XOR C5) XOR u`, with `C5=0xb55a4f09`. In the latter expression, `e XOR C5` costs one additional operation and can run alongside the shift.

| Observed lane operations | 861 | 864 | 880 |
|---|---:|---:|---:|
| Lazy tail XOR `e XOR u` | 3,328 | 3,328 | 4,056 |
| Restore C5 before final XOR, then produce true word | 768 each | 768 each | 32 each |
| Restore C5 after lazy tail XOR | 0 | 0 | 992 |
| Extra `65545*j+C4` FMA for an early mask | 0 | 0 | 16 |
| Incoming true state XOR raw node | 768 | 768 | 1,024 |
| Incoming lazy state XOR C5-adjusted node | 3,328 | 3,328 | 3,062 |

The 861 and 864 produce a true value at the ends of rounds 8, 9 and 15 (zero-based). They consume raw nodes at rounds 0, 9 and 10. Each executes exactly **41,728 hash lane operations** including C5 corrections and **4,096 incoming node XORs**. The 861 assigns 5,512 hash lanes to scalar ALU and 36,216 to VALU. The 864 assigns 5,432 and 36,296, respectively. For the input node XORs the scalar/vector splits are 2,624/1,472 at 861 and 2,840/1,256 at 864. These are movements between execution engines, not reductions in mathematical operations.

The 880 consumes raw nodes at rounds 0, 8, 9 and 10. It spends 1,024 explicit tail C5 corrections, or 256 more scalar-lane operations than the 861 and 864. It forms eight fewer self-contained tail words. For group 23 of round 14, its source blends the previous `e` into candidate node data before selecting, then XORs with `u`. The early masked FMA is visible on 16 lanes of this round. Ten incoming lane XORs at round 15 do not match either direct state/node operand pair in the profiler; that count alone does not identify every alternate expression. [880 tail instructions](https://github.com/Sakauma/my_original_performance_takehome/blob/cb2e0554735ef7d0dfde1a04bc2c12c4bb2ed38d/perf_takehome.py#L1360-L1409)

## Our graded 895

Our 895 executes those same nine common operations and the lazy tail XOR on all 4,096 lane-rounds. All four FMAs are real VALU instructions across all programs, for 2,048 native hash FMA slots per kernel. The 895 restores C5 after the tail XOR on all 256 lanes of rounds 7, 8, 9 and 15. It consumes raw nodes on rounds 0, 8, 9 and 10. All 3,584 of its observed traversal parity operations compute the normalized lazy bit with AND. The 861/864 save one full round of C5 corrections by using an adjusted node at depth 8. They pay the same 256 lanes as scalar XORs of the raw depth-8 words with C5, done while building the packet records. Those XORs fall in the remainder row below. The 895, 861, 864 and 865 each execute 1,279 C5 XOR lanes; the 880 executes 1,297 ([hash-tail-fold](hash-tail-fold.md)). [Graded 895 reproducer](../../scripts/verify_address_execution_contracts.py)

| Actual dynamic arithmetic in scalar lanes | 895 | 880 | 864 | 861 |
|---|---:|---:|---:|---:|
| Hash body and C5 repair | 41,984 | 41,976 | 41,728 | 41,728 |
| Recognized node XOR | 4,096 | 4,086 | 4,096 | 4,096 |
| Recognized parity and early producers | 3,584 | 3,600 | 3,584 | 3,580 |
| Remaining ALU/VALU work | 3,606 | 2,668 | 2,257 | 2,095 |
| All ALU lanes + 8 × all VALU slots | **53,270** | **52,330** | **51,665** | **51,499** |
| Actual load slots, separate engine | 1,684 | 1,724 | 1,688 | 1,684 |

Each arithmetic lane is counted once. The profiler rejects overlapping accepted signatures, ambiguous lane counts and seed-dependent placements that would change the per-form lane totals. The 880 parity row includes the 16 extra side-FMA lanes and their 16 mask lanes. The remainder includes unclassified work such as lookup preparation, addresses, broadcasts and other arithmetic. There is no basis here for assigning every remaining lane to address generation. Relative to our 895, the 861 saves **1,771 arithmetic lanes**: 256 from hash corrections, none from the matched node XOR count, four from the matched branch arithmetic, and 1,511 in the remainder. It uses the same total load slots. The separate placement and dependency constraints preclude converting these amounts directly into cycles.

## Branch representation and composition

The 864 forms `lazy | 0xfffffffe` on 768 lanes, all lanes of rounds 2, 4 and 13. The result is the signed offset `-(1+true_bit)` in word arithmetic. Its builder uses this where a signed multiplier is useful. The 861 computes the same form on 736 lanes, including 224 in round 13, where the other 32 use the ordinary lazy bit. It also materializes an ordinary lazy bit on only 252 lanes of round 14 versus all 256 on the 864. The traces establish that these four lanes lack that matched AND operation. Both executables form the true bit on 512 lanes in rounds 8 and 9. [864 builder](https://github.com/txdywy/aopt/blob/c375ba9d3c50ac6239ca06c8999c8b574a19aee4/codex/stride4_family.py#L260-L288)

An address or lookup choice can reuse the common ten-operation core. Credit for merging hash stages belongs to that common core once. For `lazy XOR encoded_node` to equal the required hash input, the selected value must be exactly `node XOR C5`. A packet can store these adjusted candidates, but interpolation deltas must be derived from the adjusted node values. XOR with C5 does not distribute over subtraction. A raw gather instead needs a true-state correction or an equivalent joint expression. The parity choice must account for the constant's odd low bit. True and lazy 0/1 differ, and the signed offset above is neither a normalized bit nor an interchangeable vselect test. In fact both signed values are nonzero.

Moving depth 8 from a raw gather to adjusted records can remove 256 lane corrections, or 32 vector equivalents at this workload. There are 256 distinct depth-8 tree words. If a new materialization XORs all those words once solely for this purpose, it already spends the same 32 vector equivalents, before any added loads, stores or broadcasts. A whole-kernel credit requires measuring the combined memory preparation, node reuse, liveness and resulting address schedule.

## Existing optimality evidence

The 864 author's separately documented middle-stage result excludes every ordering of exactly two MADs and one XOR from a single word and arbitrary preloaded constants for the current four-operation middle. Their three targeted two-instruction searches concern transport, middle-tail and head-XOR; the initial report counted 405 SMT exclusions and one polynomial certificate and described exclusions from its initial grammar. Its repository also records subsequent coverage extensions and explicit unknowns in other families. These are scoped results. The three executables sharing a ten-operation core adds evidence of practice, not an end-to-end minimality proof. [Middle result](https://github.com/txdywy/aopt/blob/c375ba9d3c50ac6239ca06c8999c8b574a19aee4/codex/SUB863_MIDDLE_CROSS_STAGE_20261023.md) · [Three-slice study](https://github.com/txdywy/aopt/blob/c375ba9d3c50ac6239ca06c8999c8b574a19aee4/codex/SUB863_HASH_RESEARCH_20261023.md) · [Research index](https://github.com/txdywy/aopt/blob/c375ba9d3c50ac6239ca06c8999c8b574a19aee4/codex/README.md)

## Reproduce

Run the profiler against the three decoded public kernel JSONs and the reproduced graded kernel, in the order shown. The output includes per-round counts and both engine placements for every observed signature. This uses the standard library and the vendored frozen simulator. The pinned 861, 864 and 880 builder SHA-256 values are respectively `743b3588e9f5c3f1a173c412e163654ddb601452bc0c685a80e3f45f5fdd3230`, `98d0f4ce1ecae152378e31ddae70d52f0ed4cb6ace5b027ce191d4027346a884` and `c955068f8ea8c6180e4c55aea32549137228ec37364d04907370731d0431f710`. [880 source and capture](../REFERENCE_880_KERNEL.md)

```sh
for score in 861 864 880; do
  uv run python -m scripts.public_kernel_archive fetch "$score"
done
uv run python -m scripts.verify_address_execution_contracts --out artifacts/address-contracts
uv run python -m scripts.public_hash_trace \
  artifacts/public-kernels/{861,864,880}.kernel.json \
  artifacts/address-contracts/graded.kernel.json > matches.json
```
