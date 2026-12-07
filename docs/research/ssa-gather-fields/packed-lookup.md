# Packed lookup eligibility in ordinary native SSA

The ordinary 883 source already produces the exact 24 words that the
[paired dispatch fragment](../native-dispatch/README.md) would need as
resident inputs. The [shared-anchor study](../r14-anchor-carrier/README.md)
identified the R14 address formula. This check also follows its table
writers and field consumers, and discovers a second visit that uses the
same table.

| Full SSA export | Address-vector gather groups | Finite three-bit candidates | Table and consumer proofs per ABI |
| --- | ---: | ---: | ---: |
| Ordinary reserve | 192 | 64 | 64 |
| Address CSE reserve | 192 | 64 | 64 |
| Ordinary reserve with first staged lane zeroed | 192 | 64 | 0 |

The positive results comprise 32 R3 and 32 R14 groups with eight VLOADs
each. For every group, the eight independent Boolean assignments in
lexicographic order select physical rows 7 through 0. Each row has the
fields `[left, right, node]`, with original tree-relative source words
`[2*n+1, 2*n+2, n]` for `n=7..14`, each XORed with `0xb559d609`.
The three original VSTOREs (SSA operations 151, 161 and 171 in the ordinary
reserve export) fill Indices[0..24) at ticks 30, 31 and 31. R3 packet reads
span ticks 38–697, and R14 reads span ticks 255–859. Both ABIs use the same
relative layout despite Tree and Indices moving by one absolute word.

Field 2 reaches one root-mixing XOR per item. Fields 0 and 1 reach the
same lane of a demanded packet select, with the true arm selecting field 0.
Its output reaches one child-mixing XOR for the next round. The other five
lanes of each VLOAD have no consuming SSA lanes. Each full eight-word load is
in bounds. The temporal interpreter checks all 760 fixed store word events
per ABI and the audit checks the stored versions at each read, including
read-before-write timing in the placed source.

The detector reuses the affine gather discovery and temporal memory
verifier. It takes complete canonical SSA and a supported image layout,
requires exactly three Boolean keys, enumerates their eight address arms
with shared base provenance, and validates the current table word versions
against immutable tree atoms. It resolves scalar aliases, assembled
vectors and the selected lanes of the demanded packet opcode when tracing
consumers. The round, group and phase annotations are report fields.
The changed-payload control replaces one stored scalar with its XOR with
itself without changing the writer address, key graph or field consumers.
It fails all 64 table checks on both image layouts. This establishes the
need for a content check even when the key geometry survives.

## Native lowering boundary

The discovered descriptor supplies three key vectors, the key-to-row map,
the producer versions for a contiguous 24-word table, and 24 selected
field destinations per group. A paired-dispatch lowering can bind that
descriptor to three VLOADs of Indices offsets 0, 8 and 16, reverse the row
index when indexing the resident case operands, and write the same root and
child ports. Retaining the original memory table and the original selected
fields in scratch also leaves ordinary gather groups on either visit intact.

Three resident table loads per independently loaded table copy would
consume three LOAD slots and require 24 scratch words while the table
is resident. The existing fragment also pays for key formation, target
generation, copies and executed transfers. A compiler variant still needs
an allocator-aware definition of the table lifetime, executable case PC
materialization and guarded issue/scratch constraints across all paths
through the shared suffix. Neither the 64 graph matches nor the original
write/read timing establish that the new live ranges or transfers fit.
The audit covers this triple grammar and both supported ABI layouts. It
does not select compiler implementations or estimate a speedup.

## Reproduce

Use the ordinary and address-CSE source exports described in
[Native Boolean select FMA offers](../native-boolean-select-fma.md).
The archived ordinary export records compiler commit
`65d011daf608f212c56a82b8a91d2007d0f586e5` and retains the 883 hint
after 12 requested deterministic units. The address-CSE export was built
from `f348870801cfe68c7b177bbe9cbbd739f822d529`, adds `address-cse`
and uses four requested units with the Boolean select FMA offers enabled. Export the scheduler JSON with the compiler's
`--output-json` path, alongside the native kernel. The audit pins input
bytes before parsing and fails with a digest error for a different export.

```sh
SSA_SHA=84b67184f2f5983588e585be863c43c7d9969cec7283f91088943a5c341cf43b
CSE_SHA=7ea0748269b83e09745b962eba090fb8b3bd35bff957b26d6ee26f90561074c8
CHECK=docs/research/ssa-gather-fields/packed_lookup.py
PYTHONPATH=. python -O "$CHECK" "$SSA" --sha256 "$SSA_SHA"
PYTHONPATH=. python -O "$CHECK" "$ADDRESS_CSE_SSA" --sha256 "$CSE_SHA"
PYTHONPATH=. python -O "$CHECK" "$SSA" --sha256 "$SSA_SHA" --changed-payload
```
