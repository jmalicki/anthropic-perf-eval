# Replacing an existing native record lease

The ordinary `packet-records` refine provider can move a dense parent table and its four-child table inside their current lease. It discovers the writer cohort and the complete typed pointer-use chain in the input compiler graph. The existing layout remains a Stage 1 choice. On the fast full input the existing layout wins both the pooled count ranking and physical placement.

| Full ordinary input | Cycles | ALU | VALU | LOAD | STORE | FLOW | ALU + 8 VALU |
|---|---:|---:|---:|---:|---:|---:|---:|
| Existing lease and address choices | 883 | 10,471 | 5,273 | 1,655 | 95 | 861 | 52,655 |
| Dense lease, changed cursor edges released | 896 | 10,652 | 5,351 | 1,652 | 95 | 746 | 53,460 |
| Relative lease, successor reindexed | 901 | 10,707 | 5,379 | 1,654 | 95 | 779 | 53,739 |

The two measured alternatives release the same stale address forms and the same two carry prefixes. Both preserve the later carry. Against that control, the relative layout costs 279 arithmetic lanes, 33 FLOW issues, two LOAD issues and five cycles. The complete program retains 63 setup and 32 output STOREs. All three run on the unmodified machine under two headers and two seeds with full output and protected-memory comparison. The pool-count selector proves 878 as the minimum of its two abstract cover scores. Actual physical placement uses the existing native scheduler. The final schedule optimum remains open.

## Source contract

The gate requires compiler-owned dense records, a retained mirrored index and values-only output. It identifies complete eight-lane gathers, using the ordered scalar operands of each read. It follows vector and scalar uses into the next gather cursor and refuses exposed observers of a changed address. On the fast plan there are 192 gather cursors. The original carries each reach all 32 groups at the next level. The relocated middle table uses the parent cursor directly. Its successor recovers its old address from its original group’s preceding mirrored index update. The checker verifies the source register, negative width multiplier, and the original header base plus ordinal bias on each of those 32 FMAs. The later carry and standalone revisit survive re-emission.

The first two tables own exactly 15 full STORE packs. The source proof resolves every setup STORE from the indices header base, including scalar lanes of the coalesced header read, and each output STORE from the values base. It independently traces the 504 payload words to their symbolic raw tree words and XOR literals. Comparing the actual SSA payloads checks a bijection over the relocated 120 words and equality at the original positions of the other 384 words. The existing structural replay checks the memory frame and ordering on the materialized program.

A direct linear carry out of the new middle table cannot recover the old successor pointer from the new pointer and two later digits alone. Fix those later digits and one of the two older digits. Flipping the other older digit changes the parent-relative address by 24 words in magnitude, while the successor moves by 12 words. A fixed modular multiplier would require 24a congruent to plus or minus 12 modulo 2^32. The greatest common divisor of 24 and 2^32 is eight, which does not divide 12. The measured successor therefore reuses the maintained logical index. This argument applies to that one-multiplier carry contract.

## Reproduction

With the project native extension and Python dependencies installed, run from the repository root.

```sh
PYTHONPATH=. python docs/research/leased-record-replacement/study.py
python -m pytest -q tests/test_leased_record_replacement.py
```

The driver uses the tracked ordinary 883 plan, derives its overrides through the production provider, ranks both covers at a 0.1 deterministic-unit cap, and explicitly materializes the matched dense control and relative alternative. The receipt contains the per-header measurements and solver effort.
