# Native four-word packet staging

A physical diagnostic stages D5 records in Tree and gives D7 rows a four-word
stride. It preserves the archived graded h10/b256/r16 tape's 883 bundle
positions. Native D3, D5, D7, R9, and R10 computations produce the addresses
used by the machine. Six full replays, seeds 67, 123, and 9241 on frozen7 and
local8, matched the reference throughout the protected frame and output
Values. The grading contract permits the staging writes to Indices.

| Table | Range | Record stride | Setup stores |
| --- | --- | ---: | ---: |
| D3 | Tree [7, 31) | 3 | 3 |
| D5 | Tree [31, 159) | 4 | 16 |
| D7 | Slab [0, 512) | 4 | 64 |

The producer emits the existing masked XOR payloads directly into new
contiguous VSTORE operands. D7 payload order is root, left, right, followed
by an unused word. A D7 VLOAD starts five words before the selected row and
reads that payload in lanes 5–7. The first possible D7 load includes the last
five Tree words as padding. The last possible load is wholly within the
slab. The padding slots carry existing scratch contents because the original
program's backward word-demand audit establishes that these packet lanes are
unobservable.

All 19 original raw Tree VLOAD packs and their original address definitions
are retained. D5 restores use ticks 739–746. The three D3 restores use ticks
860–862. Restoring D5 frees its held scratch for the last three groups of D7
readout, which begin at tick 749 or later. The raw packs occupy scratch
[1302, 1454), the retained Tree pointers [1454, 1473), and the late readout
reuses [1326, 1410). Repacked producer payloads use scratch words at or below
1121. Twenty-four existing slab pointer definitions receive temporary lower
scratch homes so the retimed setup stores can still read them. Neither
restoration nor the padding slots need a new load or unmask.

The last initial Values VLOAD shares tick 103 with the compact VSTORE to
Slab [504, 512). VLIW inputs are read before the bundle's stores commit. Seed
67 reaches the final D7 row on the first R7 tick, 104, on both ABI headers.
All R7 loads finish by tick 769. Output Values stores begin at tick 770.

| Engine | Original | Four-word variant | Change |
| --- | ---: | ---: | ---: |
| ALU | 10,471 | 10,485 | +14 |
| VALU | 5,273 | 5,275 | +2 |
| LOAD | 1,655 | 1,655 | 0 |
| FLOW | 861 | 861 | 0 |
| STORE | 95 | 134 | +39 |

The original 63 table stores become 83 setup stores and 19 raw restores. The
D5 setup adds 11 ALUs and two VALUs in previously idle issue slots. The D7/R9
setup adds four ALUs and removes one. D5 derives its two-level row coordinate
with an unsigned modular multiplier. D7 then uses the original shared
multiply-and-select shape in a four-word coordinate. R9 consumes that
coordinate at scale 1, with adjusted shared biases. R10 consumes R9's
original logical address. The edit count includes no packet-copy issues.

The producer can be inspected independently with the pinned native tape and
SSA export used by the compact staging study.

```sh
python -m scripts.research.native_d3_d5_d7_four_stride PATH_TO_ARCHIVE
```

The package checks existing scratch token lifetimes and slot limits. The
producer output also requires the D7 and successor routing patches before a
standalone machine replay can run to completion. The full fixture is an
archive-specific schedule diagnostic.
