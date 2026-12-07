# Two D7 anchors with the native D6 half selects

The five-field program preserves the original D6 child selectors. D5 returns left, right, root, P00 and P10. The last two words reuse the exact address definitions of all 64 aligned D7 staging VSTOREs. They differ by eight words. The original high decision selects the anchor and one remaining vector FMA subtracts four times the low bit.

| Full program | ALU | VALU | LOAD | STORE | FLOW | ALU + 8 VALU | Fixed-engine floor | Compacted bundles |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Four fields, #690 | 10464 | 5222 | 1698 | 394 | 848 | 52240 | 872 | 1144 |
| Five fields, use P00 | 10464 | 5221 | 1698 | 413 | 844 | 52232 | 872 | 1146 |
| Conditional STORE, 11 groups | 10531 | 5211 | 1698 | 501 | 856 | 52219 | 878 | 1200 |
| Two reloads, 11 groups | 10464 | 5212 | 1710 | 501 | 855 | 52160 | 872 | 1160 |
| Two reloads, 16 groups | 10464 | 5207 | 1715 | 541 | 860 | 52120 | 872 | 1169 |

Compared with the five-field P00-only control, conditional STORE saves 13 arithmetic lanes. For each of 11 groups it sends eight P00 words directly into a restored bank, then conditionally overwrites them with P10 before one VLOAD. Lanes taking the other branch write a restored sink. Eleven vector FMAs disappear, one shared address broadcast is added, and 67 of 88 P10 captures still require a scalar copy after scratch-version forwarding. The dual-reload variant instead sends P10 to another contiguous bank. A separate vector load supplies the high VSELECT's second operand and eliminates all 67 copies. The 11-group arms use different groups (see the receipt). Swapping their chosen subsets rejected one scratch component in each deterministic allocation, which gives no impossibility result for another allocator.

The 16-group variant consumes 860 FLOW and 1715 of the 1720 LOAD slots available at 860. Even with arithmetic freely distributed over the two engines, it still issues 520 lanes more than 860 × 60. With its measured engine choices, ALU alone requires 872 ticks. These are counting bounds. The tested legal schedules are longer and deterministic list compaction supplies the cycle counts in the table.

## Producer and verification

Adding a fifth contiguous word to the old four-field layout would overwrite 27 existing packet fields. The tested layout uses a different pair of affine coordinates. With chronological native branch bits h0 through h4 (one means left), the tree-relative D3 address is 235 + 5 h0 + (20 if h1=0 else 30)(2−h2), and D5 adds (−120 if h3=0 else 50)(2−h4). The 184 occupied Tree words occupy 29 original eight-word packs. Three other original packs at offsets 7, 47, 71 back the banks and sink. The producer places all 29 staging stores in original cycles 32–65, retains the original raw values through restoration, and shares all 64 anchor definitions with D7 staging. Its 883-bundle intermediate issues 157 STOREs. Full lowering then inserts the selected readout.

Every full arm checks native scratch versions and fits 1536 words. Each raw and compacted tape passes a protected-memory check on both ABIs and whole-machine output comparisons on seeds 1, 67, 123 and 9241 on each ABI, using the benchmark's initially zero indices. The compactor uses no search budget. These physical results establish feasibility for the sampled outputs, plus the stated protected-memory proof.

Run from the repository root with its ordinary Python environment and the pinned native kernel/SSA archive used in the interleaved study. The receipt contains all eight reported rows.

```sh
export PYTHONPATH=.:docs/research/ssa-gather-fields:docs/research/native-lease:docs/research/d7-edge-readout:scripts/research:docs/research/scatter-packet-consumers
for arm in one conditional dual dual16
do
    python docs/research/scatter-packet-consumers/five_fields.py "$ARCHIVE" "$arm"
done
```
