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

Run joint_r5.py with the same source archive and import paths as joint_d9.py. Eight completed tapes in joint_r5.jsonl include digest, resource counts, scratch recoloring, full protected-memory proof on the two supported headers and 64 whole-Machine reference comparisons across four seeds. check_joint_r5.py exercises the positive case and five mutations to the physical reaching versions, palette arithmetic and late digit scale.
