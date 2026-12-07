# Keeping child fields at their original tree addresses

The 885-cycle compact-packet compiler supplies the depth-seven node and both depth-eight children with one record load per item. It XOR-encodes all three fields at setup. A separate 860-cycle resource screen charges 48 width-eight source loads when all 384 words have to be acquired during staging. This study tests how that charge changes if a field may remain in its original tree cell. It physically executes the complete 128-row setup and reads every record on both header layouts. [Full 885 compiler arm](https://github.com/jmalicki/anthropic-perf-eval/pull/893) · [Scope of the 48-load charge](https://github.com/jmalicki/anthropic-perf-eval/pull/892)

For the compiler's field order, left child, right child, parent, a complete table with raw children and XOR-encoded parents can be staged with **45 source VLOADs**. This is the minimum over all row permutations in the tested dense three-word table. The same layout retains 84 original child words and writes 300 words. With all fields XOR-encoded, every permutation needs 48 source VLOADs. The table occupies Tree-relative offsets 127 through 510 inclusive. It uses permission to overwrite that region. A memory contract requiring the original Tree contents at exit would also need a restoration schedule.

| 128-row setup | Resident words | Source VLOAD | Setup XOR VALU | Scalar STORE |
|---|---:|---:|---:|---:|
| Child-first, ordinal, all tagged | 0 | 48 | 48 | 384 |
| Child-first, ordinal, only parent tagged | 0 | 48 | 16 | 384 |
| Child-first, permuted, only parent tagged | 84 | 45 | 16 | 300 |
| Parent-first, permuted, only parent tagged | 86 | 45 | 16 | 298 |
| Parent-first, permuted, all raw | 129 | 43 | 0 | 255 |

These are setup fragments. The raw-child and all-tagged child-first implementations also issue one tree-pointer load, three literal loads and eight FLOW instructions each. Including address generation, they issue 65 and 97 VALU instructions respectively. The complete raw-child fragment uses 768 scratch words. It snapshots every moved source before writing, so overlapping source and destination tables are safe. Its scalar stores provide a simple counted implementation. The 885 compiler has a different setup with vector stores.

## What is proved

For each candidate row and physical home, the linear assignment objective counts raw fields whose source and destination coincide. A tagged field must be acquired and XORed even if it stays at the same address. The checker independently sums each row's best possible match while ignoring collisions and verifies that the selected bijection attains that upper bound on these fixtures.

A second lower bound charges each original word whose required field is tagged or whose original address occurs at the correct port of no home. Starting with the first uncovered compulsory word, mark it and skip the next seven words. Any two marks are too far apart for one VLOAD. In the child-first mixed-domain family this gives 45 marks before choosing any row placement. The constructed layout covers all required sources with 45 loads. All setup inputs begin in memory. Carrying an original source in scratch from an earlier pass would change the count.

Ordinary row order cannot obtain this saving. If a single affine expression in the D7 address supplies the raw D9 base modulo 2³², adjacent homes must have a constant difference in four times their traversal rank. The ranks lie between 0 and 127, so those differences must also agree as ordinary signed integers. A permutation of the full interval with a constant difference is increasing or decreasing ordinal order. Both require 48 reads here.

## Cost at the consumer

A constructive alternative preserves the 45-load result and computes the exit rank without another table. For the child-first layout, let `x = 3*j` be a record's word offset relative to the start of the table. If `r` is the original heap rank, then

```
4*r = (2*x + 256 + 250*(x & 1)) & 508
```

The study replays a five-vector-instruction implementation from normalized offsets and preloaded constants. It checks all 128 ranks and all four depth-nine paths. Obtaining the normalized offset, adding the raw tree base and the two subsequent path decisions are separate operations. With an original live rank, the compiler could retain that representation instead.

The consumer must also account for changing the D8 hash-input representation. Keeping children raw saves 32 vector XORs during setup. Correcting each of the 256 selected children once in packed groups would cost 32 vector XORs during traversal. The three saved source loads and 84 saved scalar writes must cover the remaining pointer, scratch and scheduling costs. The experiment has no whole-kernel score, and its input addresses are deliberately different from the compiled 885 layout.

## Reproduce

```sh
PYTHONPATH=. python docs/research/resident-record-fields/study.py /tmp/resident-record-setup.json
```

The driver exercises eight- and 128-row tables. On both machine models it checks the entire post-setup memory against an independent logical scatter, then issues every consumer VLOAD and inspects the three requested fields. One input uses distinct word IDs and the other uses full-width random tree data. The receipt contains the selected row permutations, capacity witnesses, setup issue counts and exit parameters. [Receipts](setup.json)
