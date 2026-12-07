# Reuse existing complementary R5 biases

The slim producer has eight R5 groups with one address FMA and 24 with two. Each folded group selects one of two biases under the high bit, forms parent × scale + bias and then subtracts four times the low bit. The new program selects a complementary bias under the same high bit, chooses between these under the low bit and issues a single FMA.

Both complementary vectors are already live for the first R5 group. On the eight-word header the four vector values are −29, −37, −33 and −41. On the seven-word header they are 2863311506, 2863311498, 2863311502 and 2863311494. The checker independently proves the two −4 relations lane by lane on both headers. It checks the Boolean digits, scale of the low adjustment, issuing instruction and lane of every fold, exact original palette suppliers, exclusive use of the removed intermediate and operand availability at the final FMA. Recoloring extends the original palette versions, with no new broadcast, constant or load.

| Selected groups | Raw cycles | Compacted | ALU | VALU | LOAD | STORE | FLOW | Arithmetic lanes |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Ordinary full source | 883 | 883 | 10471 | 5273 | 1655 | 95 | 861 | 52655 |
| Streamed slim, unchanged address chains | 1222 | 964 | 10477 | 5274 | 1689 | 392 | 845 | 52669 |
| Ten R5, five immediate rebindings | 1242 | 980 | 10482 | 5264 | 1689 | 392 | 860 | 52594 |
| All 24 folded R5 | 1270 | 1012 | 10477 | 5250 | 1689 | 392 | 893 | 52477 |
| Five R5 and five R9, five rebindings | 1244 | 982 | 10482 | 5266 | 1691 | 392 | 860 | 52610 |
| All 24 folded R5 and all 32 R9 | 1336 | 1061 | 10477 | 5220 | 1691 | 392 | 957 | 52237 |

R5 alone removes 192 real arithmetic lanes and consumes 48 additional FLOW issues. Combining the full R5 and R9 transformations gives a paid reduction of 432 lanes. The resulting 52237 lanes exceed the 860-cycle pooled arithmetic capacity by 637, and FLOW exceeds capacity by 97. Even retiring all 512 remaining R7 address lanes at zero replacement cost would leave 125 additional arithmetic lanes to save before instruction placement, scratch and setup effects. The ten-R5 control fits the FLOW count at 860 and saves 75 net arithmetic lanes. Its measured tape takes 980 compacted cycles.

## Reproduction

The ordinary input is the 883-cycle full Boolean-affine offer export from
compiler revision `65d011daf608f212c56a82b8a91d2007d0f586e5`, with native
OR-Tools 9.15.9999, one worker and a 12-unit deterministic-time target. Use
the committed [graded reserve plan](../../studies/stage1-graded-883-plan.json)
and the [pinned compiler invocation](../hash-bit-demand.md#reproduce).
The source CP-SAT bound was 880. Both original export files are required
and checked before rewriting.

| Archive file | SHA-256 |
|---|---|
| `native.ssa.json` | `84b67184f2f5983588e585be863c43c7d9969cec7283f91088943a5c341cf43b` |
| `native.kernel.json` | `d282b6b6b705427dfad2ebf1f29a06e04421fc46de2663552d84b884ebb41213` |

From the repository root, set `ARCHIVE` to the directory containing these
files and run the physical replay. This step uses no solver.

```sh
export PYTHONPATH=.:docs/research/ssa-gather-fields:docs/research/native-lease:docs/research/d7-edge-readout:scripts/research
python docs/research/scatter-packet-consumers/check_joint_r5.py
python docs/research/scatter-packet-consumers/joint_r5.py "$ARCHIVE"
```

The eight receipts in `joint_r5.jsonl` record digests, resource counts,
scratch recoloring, protected-memory proof on both header ABIs and 64
whole-Machine reference comparisons across four seeds. The reduced checker
tests the positive chain and five mutations of the physical reaching
versions, palette arithmetic and late digit scale.
