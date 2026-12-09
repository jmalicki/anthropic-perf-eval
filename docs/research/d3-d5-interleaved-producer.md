# Interleaved native D3 and D5 producer

The producer stages D3 children and roots and four-field D5 records
in one Tree page. Each D3 record contains left, right, and root. Each
D5 record contains left, right, root, and the high-high D7 anchor P00.
The D7 row remains unused, root, left, and right. All 32 P00 fields
share native D7 store-address definitions.

For native chronological left-is-one bits, the logical D3 row is
`7-(4*h0+2*h1+h2)` and its logical D5 child is
`4*parent+3-(2*h3+h4)`. Let T be the Tree pointer plus seven.
The selected physical starts are

```text
P3 = T + 64 + 4*h0 + (24 if h1 else 16)*(2-h2)
P5 = P3 + (40 if h3 else -40)*(2-h4)
```

These orientations let a consumer produce signed `-2+h` by ORing the
unmasked hash word with `0xfffffffe`, then negate the multiplier
constants. The producer preserves the original native arithmetic
sites for that consumer to replace.

The four D3 packs start at Tree-relative 87, 95, 103, and 119 and
finish staging by tick 32. The sixteen D5 packs start at 7, 15, 23,
39, 47, 55, 63, 79, 127, 135, 143, 159, 167, 175, 183, and 199 and
finish by tick 65. No pack mixes D3 and D5 fields. Separate eight-word
banks use original Tree packs 31 and 71. All 22 packs are backed by
exact existing raw VLOADs and scheduled to restore at ticks 739–863.

The producer stays at 883 bundles with 10,471 ALU, 5,273 VALU, 1,655
LOAD, 138 STORE, and 861 FLOW. The STORE total includes stage stores,
bank/frame restoration, and original final outputs. No new pointer
formation or preamble bundles are needed.

The physical producer recolors from 1,508 to 1,339 scratch words and
checks 146,703 reaching scratch reads. Its canonical recolored digest
is `c8dffcf0dd72ec77c97eeeefe48c79373a73243bcd90123ccadb0cb69c0ba150`.
On both ABI Machines with seeds 0, 67, 123, and 9241, its prologue
matches all eight staged D3 rows, 32 D5 rows, and 128 D7 rows against
the original masked payloads before use. Those prologue checks verify
the producer fields. Complete execution uses the interleaved consumer.

```sh
python -m scripts.research.native_d3_d5_interleaved PATH_TO_ARCHIVE
```
