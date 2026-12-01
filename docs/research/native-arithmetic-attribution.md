# Arithmetic lanes in the graded 895 witness

The 895 witness executes 53,270 arithmetic lanes (one per ALU instruction, eight per VALU instruction). The public 861 executes 51,499 on the sampled frozen run: the difference is 1,771. These are work counts, not a cycle bound. The checked [hash trace](public-hash-traces.md) matches 256 lanes of this difference to an extra round of tail C5 restoration and four to recognized branch parity; 1,511 remain without a matched semantic attribution.

`python -m scripts.native_lane_attribution KERNEL.json SCHEDULE.json` joins the complete emitted machine calendar to its scheduler operations, then uses scheduler IDs and the checked `shifted_alu_cycles` reconstruction to recover source SSA provenance. Remaining scalar lanes require a unique cycle, output word and opcode with exact ordered physical operand match. Ambiguous or unmatched instructions are explicitly reported, never guessed. The source-phase labels are compiler metadata; they are not an independent classification of the public implementation. This audit has no unresolved lanes for the archived 895 witness. Kernel file SHA-256 `44c955eca6bc894580834b9df1a7bedc2d1615772e908f86e0a3bb052f6ffb23`; SSA file SHA-256 `fce038573bfec9b82705babd42e80711b374167608e3097f7bed659fdca941d1`. [Rebuild instructions](../research/public-hash-traces.md#reproduce).

| Native SSA phase | Arithmetic lanes |
|---|---:|
| hash | 40,960 |
| xor phase | 3,328 |
| branch | 4,112 |
| tree access | 4,064 |
| input setup | 339 |
| output setup | 256 |
| initialization and selection setup | 203 |
| unclassified | 8 |

The native branch phase is 3,584 AND lanes plus 528 index-step FMA lanes: 16 in round 2 and 256 each in rounds 8 and 9. The checked public operand trace recognizes 3,580 parity carriers at 861 and 3,584 at 864; the four-lane 861 difference is included above. The public equivalent or fusion of the 528 index-step lanes has not been matched, so no saving is assigned to that difference.

Native FMA totals 18,192 lanes: 16,384 in the common hash, 1,280 in tree access and 528 in index steps. Native tree-access FMA lanes occur in rounds 3/5/8/14 as 256/512/256/256. Public 861 executes 17,424 FMA lanes on the sampled run, 768 fewer; common hash FMA accounts for 16,384 in both. This identifies a 768-lane net difference outside the common hash, but does not match those operations one by one.

The native witness has 38 vector broadcasts: 12 hash-state initialization, two initialization constants, seven selection-init tree values, 16 tree-access values (one in round 0, five in round 3, four in round 5, six in round 8), and one branch-select setup. Public 861 executes six on the sampled run, 32 fewer vector instructions or 256 arithmetic lanes. The native hash-state broadcasts include a shared tail constant used by tree access and stores; this provenance does not establish that a particular public broadcast or non-broadcast computation has the same role. The six public origins and the 501 XOR lanes beyond the known 256 tail repairs remain to be matched before assigning a savings mechanism.

Separately, native tree-access phase costs by round are r0 8, r3 556, r5 803, r7 71, r8 1,090, and r9/r10/r14 512 each; other rounds contribute zero. Public packet and dispatch setup spans different source boundaries, so these per-round numbers cannot be subtracted from public setup counts without matched operands and consumers.
