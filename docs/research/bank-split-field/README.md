# Routing payload and successor through the R7 bank

The fixed 887-cycle native benchmark has one payload word per R7 destination. It has neither a neighboring pointer field with safe backing nor an input-range guarantee that would permit sharing the payload word. Its combined export writes 1,024 scalar words at R7. Each group chooses one of four payloads per lane using the R5 and R6 branch bits. Its eight-word reload supplies the R7 hash. The subsequent R8 address separately uses the R5 row address and the R5 and R6 bits to compute an even base, then subtracts the R7 bit. The R7 bit depends on the bank reload through the R7 hash. Storing the finished R8 address alongside the payload on which it depends would create a cycle.

## The existing operands and backing

The audit finds all 32 groups and verifies the four D5 field roles `[6, 4, 5, 3]` in default, first-only, second-only, and both order. All 128 grandchild fields are produced by ordinary scalar XOR with `0xb55a4f09` and staged in 28 VSTOREs that populate the 224-word D5 table. On each ABI, every one of the 2,048 D5 load fields has a legal sampled witness where it differs from the early R8 address, and one where it differs from the two-bit digit. This rules out a free provider among those fields at those sites.

Each of the 32 reloads uses eight consecutive payload homes. Putting a second word at the adjacent address conflicts with another payload for seven of eight lanes in either fixed direction. The audit records 448 conflicts across both adjacency directions per ABI. Relative to the existing seven-word D5 row, one distinct pointer per case adds four words and requires 352 words for the 32 rows if all existing fields remain separately stored. The Indices array has 256 words. A wider record would need different backing or field reuse.

A different representation could carry both full values through one word only with other information. Zero earlier Tree levels and legal initial Values 0 through 649 realize all 128 paths into R7. For each such path the selected R7 Tree word is independent of the preceding hashes and can take any of the (2^{30}) generator-range payload values. The independent pair of payload and exact even R8 base then has (2^{37}) states. The bound applies to recovering both values from that single routed word alone. Retaining the R5 row lets a representation carry just the two new bits instead of the whole address.

## Positive and negative controls

- **Two full words with separate backing.** A physical eight-lane control reads independently supplied adjacent payload and even-address words through wide writes. It verifies the resulting payloads, the actual successor loads and the preserved frame on both ABIs. The granted prepacked input is 256 scratch words including padding. Disjoint home and sink windows reserve 128 disposable memory words per group. The fixed run uses 32 VSTOREs, 16 scalar reloads, three FLOW operations, and eight subsequent tree loads in 31 cycles. The old 8-word unit-pitch layout fails the admission check. Counts exclude materializing the supplied pairs and route inputs.
- **One word with an independently proved narrow producer.** On a typed 30-bit payload, replacing the top two bits of the scalar stage XOR mask adds no per-field setup operation. A mask recovers the low payload and a shift recovers the digit. The missing original sign bit can be absorbed into the additive constant of the first multiply-add by 4097. Four bit-vector queries prove the hash head and digit exact for arbitrary incoming hash state. The physical eight-lane control checks outputs on both ABIs and rejects any producer that exceeds 30 bits. With the same supplied predicate and base registers, the two fixed calendars take 30 and 32 cycles. The packed control keeps 32 STORE and 32 scalar XORs, changes LOAD from 5 to 10, VALU from 6 to 10 including constant broadcasts, and FLOW from 4 to 3. These are executable calendars for the reduced fragment.
- **Full-width negative on the real tape.** Both public image constructors preserve full-width payload words. Sampling from a generator that uses 30 bits does not prove a range for the compiler. The two exact 887-cycle replays differ only at Tree node 236, from 0 to `0x80000000`. They share the same earlier bits, even R8 base, and packed word `0xb55a4f09` under the narrow rewrite. The needed R8 address changes from 474 to 475 on the local ABI and from 473 to 474 on the frozen ABI. The reference final Value on lane zero changes from 3,174,097,844 to 203,766,189 on both ABIs. This supplies a concrete rejection for the ordinary compiler contract.

Paired anchor writes already address the case where explicitly staged fields are available. Reusing a bank address can also transport a digit via geometry, with separate computation and lease costs. The checks here concern the #875 R7 payload and its actual raw successor. [Native paired stores](https://github.com/jmalicki/anthropic-perf-eval/pull/823) · [Paid routing controls](https://github.com/jmalicki/anthropic-perf-eval/pull/825) · [Exchanged bank roles](https://github.com/jmalicki/anthropic-perf-eval/pull/859) · [Address-as-data control](https://github.com/jmalicki/anthropic-perf-eval/pull/870)

## Reproduce

Build the native extension from compiler commit `ae79f39fc32f9b5822d0f84e465d6028797af898` and run its `docs/research/parallel-mux/measure.py "$OUT" --shallow --mux fma`. The auditor checks both artifact hashes before inspecting any fields. [Compiler source and driver](https://github.com/jmalicki/anthropic-perf-eval/tree/ae79f39fc32f9b5822d0f84e465d6028797af898/docs/research/parallel-mux)

| Input | SHA-256 |
| --- | --- |
| `docs/studies/stage1-graded-888-plan.json` | `1427d4601aa2dcbdc7402e5b2015b4fa6ae981a1bbec1887511d9a3f65f2a191` |
| Placed `ssa.json` | `570fc444bdcb4525f70d55f2a1eeab62ce66e75ceae71f0536091045a1afe93a` |
| Physical `kernel.json` | `772aca7cc1426869aa4c49f37277aeca5dcbe6d212abb94c0d0c5dcce2ee589a` |

```sh
PYTHONPATH=. python docs/research/bank-split-field/audit.py "$OUT/ssa.json" --kernel "$OUT/kernel.json"
PYTHONPATH=. python docs/research/bank-split-field/narrow.py
PYTHONPATH=. python docs/research/bank-split-field/wide.py
```

No native encoding change is enabled. The ordinary source fails both the independent-word backing check and the narrow-word input precondition.
