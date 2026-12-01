# A third lookup key in one public 861 dispatch body

The 861 kernel already splits depth 3 of round 14 between two lookup schemes. Groups 0–27 read a node from field 2 of an indexed packet. Groups 28–31 select a cached scratch operand through the program counter. The two-key case at the first dispatch already issues the packet method's XOR for item 86 alongside two code-selected XORs. A three-key case can specialize **that existing XOR slot**. The fully materialized alternative executes in **864 cycles** under strict frozen grading, compared with the original 861.

The reusable choice is to retain the packet method or extend an existing specialized body with a finite data key. The checker requires finite base targets and key values, collision-free address spans for every Cartesian combination, available cached fields, a proof of the old physical load's live fields, and enough space for the case copies and their common continuation. The current adapter recognizes one pinned source site. Its CP-SAT selection retains the baseline when optimizing the exhibited schedules. Requesting an expanded witness chooses a collision-free encoded table, minimizing extra loads and then physical code extent within the supplied cap. The included code-extent caps are study inputs.

## Executed witness

At PC 772 the source VLOADs a packet through scratch 494. A forward finite-word analysis, including `x & mask` and `x | mask` with few variable bits, derives eight possible base addresses. Equality tracking identifies a cached scratch copy for each of the first three fields of all eight records. It joins possible store destinations conservatively, discarding an equality when an unknown write might break it. The reaching-use scan follows all statically certified body alternatives. Only fields 0, 1 and 2 are read before being overwritten. The later VSELECT reads field 2 as a physical operand as well as the child fields. The adapter restores all three so its proof does not depend on dead output lanes of that consumer.

The emitted case address is `original_target + scale * packet_address`. The original target has a proved 64-member domain. The allocator requires three consecutive free bundle positions per combination and checks all 512 combinations, including combinations an actual input might never produce. The new case selects the cached node operand at the existing first-bundle XOR, recovers the three physical record fields, and retains the original second-bundle jump to the next stage. The eight scratch words temporarily used by the target computation occupy the deleted VLOAD destination. Every live word is restored from the selected cache before its next use. Absolute target addresses and all later original instructions retain their meaning. The last fall-through becomes a halt in its free FLOW slot.

| Declared max code extent | Scale | Additive code positions occupied by 512 recovery/body triples | Total static extent | Dynamic arithmetic change | Dynamic LOAD change | Frozen cycles |
|---:|---:|---:|---:|---:|---:|---:|
| 750,000 | 256, already in scratch | 1,536 | 712,153 | +11 lanes | −1 | 864 |
| 120,000 | 23, loaded in freed issue slot | 1,536 | 118,003 | +11 lanes | 0 | 864 |

The 11 arithmetic lanes are one vector FMA and three scalar copies. Both layouts add three executed bundles for target generation, dispatch and field recovery under the retained instruction placements. Both passed strict frozen grading. Eight additional seeds per layout produced identical entire final memory to the unmodified 861 program. No performance gain follows from adding this third key alone.

## Scope of the opportunity

Removing only the original control target operands and their now-unused scratch producers would release 24 scalar ANDs, one vector AND, two vector FMAs, and 17 FLOW VSELECTs. That is **48 arithmetic lanes**, even if new jump operands were free. All 32 scalar startup definitions of the four lane-varying target-base vectors also serve ordinary consumers. An arithmetic reduction cannot be charged for them solely by relocating the case tables. Holding the original 44 first-cycle and 60 final-cycle unused arithmetic slots fixed, 859 still needs 63 retired lanes. The ideal target-only deletion would therefore leave 15 to find elsewhere.

The packet portion is larger. Grant the 28 packet groups every live field at no cost, then drop their 224 source VLOADs and the scratch producers used exclusively by those loads. This removes 157 scalar arithmetic instructions, 28 vector instructions and 44 FLOW slots, totaling **381 arithmetic lanes**. This is a gross credit for a specific replacement boundary. A real alternative must pay for target computation, selected node operands, every child field, live scratch, the returning control path and any extra code/data placement. The third-key witness demonstrates the omitted child-field charge in one group. The gross credit and target-only ideal are separate counterfactuals.

```sh
python -m scripts.research.trace_public_861_layer_mix artifacts/public-kernels/861.kernel.json
python -m scripts.research.dispatch_cone_audit artifacts/public-kernels/861.kernel.json
python -m scripts.research.extend_public_dispatch artifacts/public-kernels/861.kernel.json \
  --code-cap 120000 --out /tmp/third-key.kernel.json --compare-memory-seeds 8
scripts/check_upstream.sh --strict --kernel /tmp/third-key.kernel.json
```
