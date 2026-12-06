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

Run the symbolic checker and tests without a solver lease. Run the optional
resource model under the shared S lease:

```sh
python scripts/research/shifted_overlay.py --verify-only
python -m pytest -q tests/test_shifted_overlay.py
python scripts/build_slot.py run --slot S --who shifted-overlay-floors --minutes 3 \
  --purpose 'Prove two-owner shifted overlay resource floors' -- \
  python scripts/research/shifted_overlay.py --budget 1
```
