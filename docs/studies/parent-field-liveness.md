# Terminal packet and parent hash-state placement

In the graded 895 schedule, all 256 round-14 node XORs already read their parent directly from field 0 of a VLOAD. Each writes a scalar lane of the contiguous vector consumed by the hash. The two other live fields, 1 and 2, each have a single later scalar XOR reader. The analysis checks these physical uses against the SSA definitions, including all vector aliases.

For all 32 groups, each of the sixteen child reads depends transitively on all eight packet loads in the exported dependency graph. In the fixed schedule the earliest such read occurs at least ten bundles after the last load. Consider an earlier packet starting at scratch word *a*. A later eight-word write at *b* must preserve words *a + 1* and *a + 2*. This requires *b ≥ a + 3* or *b ≤ a − 7*. If the parent is still live, the latter bound becomes *b ≤ a − 8*. Consequently the eight parent words cannot themselves form a contiguous vector. This argument applies to this dependency graph and field order.

With the original bundle assignments, CP-SAT minimizes an isolated packet frame under those disjunctions. Serialized writes to dead tails permit the 29-word lower bound on all 32 groups. Requiring disjoint destinations for loads issued in the same bundle gives 33 words for sixteen groups and 34 for sixteen. The materializer uses that stricter form. It finds disjoint, contiguous temporary reservations for 25 groups. An independent attempt to write each XOR output directly over its old hash-state input passes full-calendar verification for 8 groups. Seven accept both forms together. The study checks each group's replacements separately and also checks each proposed combination.

The optional selector chooses the incumbent for execution time. Minimizing the distinct scratch words touched by one cohort's packet writes, incoming state and XOR results selects the cohort whose loads issue in bundles 538–542 and whose last child read occurs at 570. The selected tape changes operands in 33 existing instructions, reducing that cohort's distinct words from 80 to 41. Both original and alternative execute in 895 cycles. The local footprint measures a subset of operand addresses over time. It does not establish a reduction in whole-program peak live scratch. Integrating these alternatives across cohorts requires simultaneous physical reservation and ordered overwrite checks.

## Reproduction

Use the graded kernel and paired schedule from the archived 895 address-choice witness. Their SHA-256 digests are `44c955eca6bc894580834b9df1a7bedc2d1615772e908f86e0a3bb052f6ffb23` and `fce038573bfec9b82705babd42e80711b374167608e3097f7bed659fdca941d1`.

```sh
python -m scripts.research.parent_field_liveness graded.kernel.json graded.ssa.json \
    --objective footprint --report placement.json --out placed.kernel.json --compare-memory-seeds 8
sh scripts/check_upstream.sh --strict --kernel placed.kernel.json
python -m pytest -q tests/test_parent_field_liveness.py
```

A scratch-word version replay checks every old instruction operand and each vector's contiguity before accepting new homes. All reads within a bundle observe its incoming state. Original and transformed tapes keep the same opcodes, slot order, memory effects at corresponding instructions, and control. The eight-seed differential compares the complete memory image and elapsed cycles under both supported machine headers. The transformed tape also passes the frozen strict suite.
