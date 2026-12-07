# Shifted vector stores with scalar overlays

This is a bounded symbolic control for the packing opportunity described in
[the pointer-cohort census](https://github.com/jmalicki/anthropic-perf-eval/pull/723).
It is not an implemented compiler pass or a native kernel benchmark. No
reference operation IDs or issue clocks enter this control.

Two owners must each place one of four independent packet words in adjacent
bank cells. Each eight-word source packet has its four candidates in lanes
3–6. For each owner's two predicate bits, a vector store shifts its selected
source lane onto that owner's bank cell. Since both windows contain both bank
cells, whichever vector store occurs last also writes the first owner's cell
with an unrelated word. Therefore two such vector stores alone cannot supply
both results for arbitrary inputs. An ordinary scalar store of the selected
word to the first owner's cell, after both vector stores, restores the correct
last writer. The source checker exhausts all 16 predicate pairs and both
vector-store orders. It represents each packet word and each initial memory
word with a distinct symbol, so equality does not depend on sampled values.

All possibly written words are contained in a 16-word protected extent. The
control snapshots that entire extent in two vector loads, performs the stores,
loads the result vector, and restores both snapshots with two vector stores.
The checker compares the two demanded result words against two independent
scalar selections and checks every restored word. Negative regressions reject a
missing overlay or restoration. This fixed program order establishes the
memory versions in the control; it is not a proof that arbitrary surrounding
SSA accesses may be reordered. An actual transform must use the compiler's
`TemporaryMemory` and complete dependency machinery to prove both-ABI leases,
full vector footprints, and the absence or proper ordering of interfering
accesses. Existing `packet_grandchild_bank` instead writes scalar bank/sink
slots; it does not implement this shifted-store candidate.

The separate snapshot-choice work supplies a guarded-memory scheduling bridge,
but its concrete provider uses fixed-offset save, stage and restore stores.
Its protected-memory legality check requires fixed-offset last-writer and
entry-restoration proofs; that does not prove this variable-target VSTORE.
A production bridge must derive each target from its actual predicate/address
SSA, prove per-arm word versions and both ABI footprints, and retain those
checks after choice resolution. It can then materialize guarded RAW, WAR and
WAW edges. The existing WAW latency requires an overlapping vector store and
its scalar overlay to issue in different bundles unless a separate ordered
same-bundle write mechanism is proved.

## Priced resource floors

The deliberately narrow live-in contract makes the two packet vectors, four
Boolean predicate bits, bank addresses, and the constant three available in
scratch. The control named `original` is a separately constructed scalar
selection implementation, not the stock packet pass: it uses three scalar
FLOW selects per owner and two scalar stores. The packed implementation uses two shifted
vector stores and one scalar overlay; its overlay needs three FLOW selects.
Each shifted address uses four scalar ALU issues: form `2*high`, add `low`,
subtract three from the bank address, and subtract the index. Both versions
pay for two snapshot VLOADs, the result VLOAD and two restoration VSTOREs.
No added VALU issues are assumed under this explicit live-in contract.

| Alternative | ALU | VALU | LOAD | FLOW | STORE |
| --- | ---: | ---: | ---: | ---: | ---: |
| Original | 0 | 0 | 3 | 6 | 4 |
| Packed | 8 | 0 | 3 | 3 | 5 |

The selector optimizes an aggregate resource-capacity lower bound, not a
schedule. It prices every listed issue and uses capacities 12/6/2/1/2 for
ALU/VALU/LOAD/FLOW/STORE. The background counts below are independent,
synthetic compulsory work used to show why the original must stay available.
They are not full-kernel resource measurements.

| Background | Original floor | Packed floor | Open choice floor |
| --- | ---: | ---: | ---: |
| 8 FLOW | 14 | 11 | 11, packed |
| 120 ALU | 10 | 11 | 10, original |

All six CP-SAT runs proved the stated floor at 0.00000001 deterministic
units each, one worker, seed zero, with a configured one-unit budget. The
[receipt](receipt.json) is the captured solver stdout. These are exact optima
of the two-choice resource relaxation; dependencies, allocation, actual
input preparation and physical lowering could raise every floor or change the
best implementation. No savings on the full native or reference program are
claimed.

## Existing full-program STORE-only sensitivity

The [seven-field native replay](https://github.com/jmalicki/anthropic-perf-eval/blob/36b41e68b8ff8ca5224bda71b46e9afc110bc87b/docs/research/temporal-seven-field/README.md)
reports a physical tape with its restoration paid: 10,705 ALU, 5,158 VALU,
1,789 LOAD, 923 FLOW and 1,714 STORE issues. The [copied source receipt](native-seven-field-replay.json)
has SHA-256 `0e0a38ed716b5abb9bd34f49b405bfa9a2d27933c4b786483c0c388c703e5c9c`;
its source blob is `d08dc83228685e575941e79570f9cf42f2652ebe` at that commit.
Granting deletion of 512 STORE issues for free and keeping every other issue
and its engine fixed leaves individual engine floors ALU 893, VALU 860,
LOAD 895, FLOW 923 and STORE 601. Thus the optimistic STORE-only change still
has a 923-cycle resource floor. This sensitivity is conditional on the cited
physical issue counts and fixed engine bindings; it does not bound a rewrite
that also removes or rebinds non-STORE work. We did not rerun that native tape.

## Ordinary and dual16 signed costs

Counting the archived [matched physical tapes](https://github.com/jmalicki/anthropic-perf-eval/tree/0f9ee9d550b7f943cbcd96b16fa382fb22dd3e75/docs/research/interleaved-pooled-retiming)
gives the following issues. These are whole-program differences between two
representations, not the cost of an isolated packing pass.

| Tape | ALU | VALU | LOAD | FLOW | STORE | ALU + 8 VALU |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Ordinary | 10,471 | 5,273 | 1,655 | 861 | 95 | 52,655 |
| Dual16 | 10,496 | 5,203 | 1,715 | 860 | 541 | 52,120 |
| Dual16 minus ordinary | +25 | −70 | +60 | −1 | +446 | −535 |

At a target of 860 cycles, dual16 has room for five additional LOAD issues
and no additional FLOW issues; its pooled arithmetic exceeds capacity by 520
lanes. A feasible mixed storage/rematerialization design based on this tape
must therefore remove at least 520 pooled lanes and add at most five net LOADs
and zero net FLOW issues, unless it also removes existing LOAD or FLOW work.
The arithmetic pool treats an ALU issue as one lane and a VALU issue as eight,
with a maximum of 60 lanes per cycle. These are necessary capacity conditions,
not a schedule or evidence that this packing control meets them. The physical
bindings separately exceed ALU capacity by 176 and VALU capacity by 43.

The [count receipt](ordinary-dual16-counts.json) includes SHA-256 digests of
the decompressed tapes: ordinary
`de116cef306a72aa112c8896b41ece23407c1846ac5f9c71686603310707bc03`, dual16
`8ba50f954b5e9a384568285de24574fad4601a3256cc09bc87e82b3fabd2aac4`.
The counts use the archived tapes; this study did not replay them.

## A measured mixed-storage candidate

The [seven-field study](https://github.com/jmalicki/anthropic-perf-eval/blob/36b41e68b8ff8ca5224bda71b46e9afc110bc87b/docs/research/temporal-seven-field/README.md)
stages four final-pointer fields alongside its three data words and restores
its protected storage. The five-field dual16 table already stages two of
those pointers. Its logical tape precedes physical scratch allocation; the measured
physical tape reconstructs 22 original packs to meet the scratch limit. These
are whole-program counts, including setup and restoration, compared with the
same dual16 physical tape above:

| Representation | ALU | VALU | LOAD | FLOW | STORE | ALU + 8 VALU |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Dual16 physical | 10,496 | 5,203 | 1,715 | 860 | 541 | 52,120 |
| Seven-field logical | 10,529 | 5,158 | 1,729 | 872 | 1,714 | 51,793 |
| Seven-field physical | 10,705 | 5,158 | 1,789 | 923 | 1,714 | 51,969 |

Relative to dual16, the logical design saves 327 pooled arithmetic lanes but
adds 14 LOAD and 12 FLOW issues. It still exceeds 860-cycle capacity by 193
pooled lanes, nine LOADs and 12 FLOW issues, even before physical allocation.
The 22-pack reconstruction adds another 176 ALU, 60 LOAD and 51 FLOW issues;
the physical version exceeds those capacities by 369 pooled lanes, 69 LOADs
and 63 FLOW issues. Avoiding reconstruction alone therefore does not make
the design fit. A concrete next compiler direction is lifetime-aware placement
or selective recomputation of saved words that reduces the reconstruction cost,
paired with independent reductions of the logical design's LOAD, FLOW and
arithmetic deficits. This is a target for a native measurement, not a proved
feasible transformation.

The [logical comparison receipt](dual16-logical-counts.json) counts the
archived logical tape, whose decompressed SHA-256 is
`596db0bda422ece01f24a57fb5c2928cf9948ad5d4d64090ce145deb30531cf7`.
Its 2,329 serialized bundles and 10,611 logical scratch words are not a
physical cycle count or a valid machine scratch allocation. The physical counts
come from the source-bound replay receipt above; this study did not rerun it.

Run the symbolic checker and tests without a solver lease. Set `ORDINARY`,
`DUAL16` and `LOGICAL` to fresh output paths. Run the optional resource model under the
shared S lease:

```sh
python scripts/research/shifted_overlay.py --verify-only
python scripts/research/shifted_overlay.py --verify-only \
  --resource-floor-receipt docs/research/shifted-overlay/native-seven-field-replay.json --free-stores 512
git show 0f9ee9d550b7f943cbcd96b16fa382fb22dd3e75:docs/research/interleaved-pooled-retiming/ordinary-883.json.gz > "$ORDINARY"
git show 0f9ee9d550b7f943cbcd96b16fa382fb22dd3e75:docs/research/interleaved-pooled-retiming/dual16-887.json.gz > "$DUAL16"
python scripts/research/shifted_overlay.py --verify-only \
  --compare-tapes "$ORDINARY" "$DUAL16" --horizon 860
git show 36b41e68b8ff8ca5224bda71b46e9afc110bc87b:docs/research/temporal-seven-field/logical.json.gz > "$LOGICAL"
python scripts/research/shifted_overlay.py --verify-only \
  --compare-logical "$DUAL16" "$LOGICAL" --horizon 860
python -m pytest -q tests/test_shifted_overlay.py
python scripts/build_slot.py run --slot S --who shifted-overlay-floors --minutes 3 \
  --purpose 'Prove two-owner shifted overlay resource floors' -- \
  python scripts/research/shifted_overlay.py --budget 1
```
