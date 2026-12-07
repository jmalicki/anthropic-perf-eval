# Repricing the late two-digit pointer

The final-pointer counterfactual grants an address that already embodies two decisions. The sibling read and four-field palette still need the late predicate. The following experiment rewrites the actual dual16-887 canonical DAG, recomputes all live terms and timing windows, and preserves the R9 addition that consumes each pointer. It discovers each eight-lane pointer issue on the source tape. The first 16 groups in this comparison have a high FMA, the remaining 16 already select between two loaded anchors.

| First high-FMA groups exchanged | Free final address | Sibling pack | Sibling with free high anchor | Four-field palette |
|---|---:|---:|---:|---:|
| 9 | 51,353 | 51,497 | 51,425 | 51,425 |
| 14 | 51,233 | 51,457 | 51,345 | 51,345 |
| 16 | 51,185 | 51,441 | 51,313 | 51,313 |
| All 32 groups | 50,929 | 51,313 | 51,185 | 51,185 |

Each entry is mandatory arithmetic lane work in ticks [3,859) at 860, with capacity 51,360. The original requires 51,569. Nine groups pass only when the final address is free. With both controls present and new fields immediately available, the four-field palette removes 16 mandatory arithmetic terms in each high-FMA group. At 13 such groups the window still exceeds capacity by one lane. Fourteen groups pass with 15 lanes of slack. These are abstract lane counts with free field transport.

**Sibling pack.** The aligned high-selected pointer is the first address of an eight-word block holding two whole sibling records. The 64 blocks cover slab words 0…511. The three live lanes of each old read are reproduced by selecting between the two roots and the two pairs of children. The checker also sends the original pointer to R9 by selecting between the pack base and base minus four, granting the latter value for free in the even row's padding word. Low mask extraction stays live. The combined arithmetic/FLOW inequality still excludes 860 at 27 groups by 20 and reaches equality at all 32. The earlier estimate of 27 groups described removal of the low FMA alone. It cannot be applied to a rewrite that kills both the pointer and its predicate.

**Four-field palette.** Each item supplies P00, P01, P10 and P11. The high bit selects both pairs; the low bit chooses the final pointer. The source P00 survives and the source P10 survives wherever the tape already provides it. Missing fields are supplied as distinct free inputs. All existing R8 data uses and the downstream R9 address computation remain present. The structural verifier requires each original low-digit pointer to have exactly eight load-lane uses and one addition use.

## Pricing the tested bank algorithms

The 887-cycle control has 860 FLOW, 1,715 LOAD and 541 STORE issues. The table gives recurring deltas per group when materializing four pointer fields through a restored memory bank. The separate route leaves native D6 child selection in place. The shared route uses the high-bit bank predicate for D6 and R7, as in the physically replayed aligned seven-field scatter. The two additional predicates implement low and high-and-low overwrites. All STORE counts include defaults and overrides. Both forms retain the low predicate.

| Source group and new routing | FLOW | LOAD | STORE | Removed FMA lanes |
|---|---:|---:|---:|---:|
| Missing high anchor, separate | +3 | 0 | +24 | 16 |
| Missing high anchor, shared | +1 | +1 | +40 | 16 |
| Existing dual anchor, separate | +2 | −1 | +16 | 8 |
| Existing dual anchor, shared | 0 | 0 | +32 | 8 |

Enumerating both routing decisions across each cohort, while holding other issues fixed and requiring at least 209 net saved arithmetic lanes, gives a minimum 868 FLOW with free setup. One attaining mix uses 6 shared missing-high groups, 1 separate dual group and 14 shared dual groups. It saves 216 FMA lanes at 1,720 LOAD and 1,245 STORE. Treating the 64 unshared midpoint pointer definitions as 64 scalar operations, as in the aligned physical producer, gives 880 FLOW if all 64 use the ALU. Allowing those scalar adds on either port gives 878 FLOW at 1,720 LOAD and 1,349 STORE (63 scalar arithmetic and one FLOW immediate). Scratch copies, new bank address preparation, data placement and ordering can add work. This count screen is separate from the recomputed canonical windows.

The existing five-field D5 addresses supply a further obstruction. Their 32 width-eight reads expose only **181 distinct words**. A raw seven-field source needs 224 distinct words, since the 96 arbitrary unmasked-or-uniformly-masked tree fields are independent and the 128 scalar pointers refer to distinct row addresses. A different field permutation within the old reads cannot realize this direct palette for every input. A wider re-layout or extra data reads are required. The separately verified seven-field producer uses a different region geometry.

Run `PYTHONPATH=. python docs/research/packet-recoding-proof/late_pointer.py` from the repository root to reconstruct the measurements. These are relaxations and operation-count tests. No new whole-machine tape is claimed.
