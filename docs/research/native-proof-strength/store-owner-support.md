# Exact STORE-owner symmetry in the native encoding

All 32 STORE clocks with positive arithmetic credit in the three-tick drain are fixed by every exact variable permutation of the pinned native constraint model. An optimizer that preserves the source rows therefore cannot appeal to a STORE-owner symmetry to retain one representative. Such a restriction would require a separate proof of equivalence.

The checker obtains the 32 owner IDs from the existing H882 drain certificate. It then analyzes the original uncapped model. Each source variable is a vertex. An undirected edge joins two variables if an unguarded linear row has exactly those two variables with nonzero aggregate coefficients. Duplicate edges collapse. Names, hints, time bounds, coefficient signs and magnitudes, and the objective play no part in coloring the graph.

Any variable permutation preserving the source rows also preserves this graph. Starting from a single color, each refinement gives a vertex a color determined by its previous color and the multiset of its neighbors' colors. By induction an automorphism preserves these colors at every round. A color belonging to just one of the 71,133 variables therefore fixes that variable. Membership in the target group of owners is used only to tally the result.

| Round | Owner pairs sharing a color | Owners with a globally unique color |
|---:|---:|---:|
| 0 | 496 | 0 |
| 1 | 465 | 1 |
| 2 | 103 | 4 |
| 3 | 17 | 16 |
| 4 | 1 | 30 |
| 5 | 0 | 32 |

The pinned source supplies 150,522 binary linear rows and 150,522 distinct edges. The checker also reconstructs the support graph after reversing all variable IDs, row order, and affine term order. It compares the remapped edges and every variable's color at every round.

This result concerns exact permutations of the emitted source constraints. A transformed model or a relaxation that omits distinguishing dependencies can have different symmetries. Reproduce the receipt from the repository root with the project's Python environment.

```sh
python docs/research/native-proof-strength/store_owner_support.py docs/research/native-proof-strength/native-control.pb.gz
```
