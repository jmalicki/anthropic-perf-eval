# One stored D7 anchor per D5 record

The four-word D5 rows in Tree [31, 159) now store left, right, root,
and the D7 anchor P00. D7 keeps the aligned row shape unused, root,
left, right. The anchor is `slab+16*r+8`. Exactly 32 original slab
store-address definitions already produce those values. Each is retained
as a single physical token used by both the D5 payload and the D7 setup
store. There are no new pointer-formation instructions or inserted
prefix bundles.

The native four-word D5 arithmetic still adds its original setup cost
of 11 ALU and two VALU issues. The three D3 packs, sixteen D5 packs and
two Tree[159,175) bank packs restore from their actual original loads.
A measured producer body contains 10,482 ALU, 5,275 VALU, 1,655 LOAD,
136 STORE, and 861 FLOW issues. This includes the two bank restores but
the bank consumer itself must be composed separately.

The original 883-bundle calendar fits the producer. Scratch recoloring
from virtual 1,576 words produced a 1,341-word producer tape with
SHA-256 `b8be6c37f52d6fc09c07c31407880f8a687dade6be1ce9007e2e0d2f568c9c82`
and 146,709 checked scratch read lanes. Prologue trials use seeds 0, 67,
123, and 9241 under each unmodified ABI Machine. They validate all 32
endogenous D5 anchors, all 128 D7 payload triples and the 88 actual D3
and D5 gathers per sample through the last original input read at tick
103.

```sh
python -m scripts.research.native_d5_one_anchor PATH_TO_ARCHIVE
```
