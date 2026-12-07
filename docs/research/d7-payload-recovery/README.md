# Recover overwritten tree words from the lookup tables

The proposed Tree−5 placement overwrites five header words and 507 tree words. On the input program that supplies its fields, both ABIs agree on the original tree word and XOR mask in **every demanded data field** of the D3, D5 and D7 tables. Together, those fields carry 500 of the overwritten tree words. Preserving all 507 originals in scratch would duplicate information already available in memory. The public 861 and 864 programs also leave recoverable originals in permuted, XOR-encoded locations. [Reference recovery](../public-861-frozen-frame.md) · [Tree lease](../tree-d7-lease/README.md) · [D3/D5 displacement](https://github.com/jmalicki/anthropic-perf-eval/pull/790)

| Table | Fields | Original tree offsets, inclusive | Encoding |
| --- | ---: | --- | --- |
| D3 | 24 | 7–30 | XOR 0xb55a4f09 |
| D5 | 96 | 31–126 | XOR 0xb55a4f09 |
| D7 | 384 | 127–510 | XOR 0xb55a4f09 |

Tree offsets 0–6 and the five header words still need their own sources. Tree offsets 507–510 are represented but outside the overwritten interval. The proof reads the supplying versions from the full native source, traces all possible D3/D5 gather addresses, and places them at the proposed D3/D5 displacement and D7 base. A physical implementation also needs those copies alive at its recovery dates, conflict-free staging, and a checked final schedule.

## What late recovery costs

Consider the 62 complete, naturally captured eight-word packs starting at Tree+7, +15, …, +495 inside the overwritten interval. For every subset of up to four packs, the checker finds the fewest width-eight reads that cover their source fields. Each needed original has one demanded backing field. Starting at the leftmost uncovered field covers as far right as any legal read that covers that field. The same argument applies after removing the fields already covered. We allow all unaligned in-bounds starts and grant addresses, decoding, ordering and scratch for this read count.

| Complete raw packs recovered | Minimum backing VLOADs | Subsets attaining minimum |
| ---: | ---: | ---: |
| 1 | 2 | 31 |
| 2 | 4 | 505 |
| 3 | 4 | 16 |
| 4 | 6 | 466 |

The three-pack result follows from joint demand. Eight parents and their sixteen children occupy six useful lanes in each of four adjacent staged packets. Reading those four packets recovers all 24 words. This lets a compiler trade long-lived raw versions for short-lived reloads when scratch allocation fails. [Enumeration and provenance](recoverable_fields.py)

## Executable full-benchmark control

The real 902-cycle sparse-splat tape already stages D7 in its disposable slab and restores three protected packs starting at Tree+135, +271 and +279. The control keeps those STOREs and all lookup consumers. It replaces the three restore operands with values decoded from the existing D7 table. No test storage or injected machine input is needed.

| Measured | Result |
| --- | --- |
| Added memory operations | 4 VLOAD, 0 STORE |
| Added address and arithmetic operations | 4 FLOW immediates, 24 scalar XOR |
| Physical cycles | 902 original, 904 recovered |
| Fewer live raw scratch words at source ticks 348, 463, 558 and 700 | 24 at every tick |
| Concrete reference and protected-frame checks | 4 seeds on each of 2 ABIs, plus strict frozen tests |

Every new pointer and VLOAD fits an existing free port on the original calendar. The XORs occupy two inserted bundles before the earliest restore. The study proves the new scratch temporaries use dead registers, including registers whose existing definitions are live across an apparently idle interval. Symbolic execution compares the complete set of written addresses and each final written value on both layouts. Z3 independently proves the XOR cancellation identity used by the symbolic checker. The resulting instruction digest is `d8a4aaf7085d00db54557390f781be14e5e7d8f596e277b47f3eed5b01d38a06`.

The combined Tree−5 placement and the 902-cycle control have different backing addresses. The physical control establishes an available implementation and its cost. Its middle-of-program scratch relief is measured on the original 902-cycle graph; whole-program allocation and timing for Tree−5 remain open. The four new VLOADs also raise the control's total to 1,724, four above the LOAD capacity at 860. [Physical replay](physical_recovery.py)

Run from the project root, using a new output filename for the full tape.

```sh
study=docs/research/d7-payload-recovery
PYTHONPATH=. python "$study/recoverable_fields.py"
PYTHONPATH=. python "$study/physical_recovery.py" --write "$OUT/recovered.json"
sh scripts/check_upstream.sh --strict --kernel "$OUT/recovered.json"
```
