# Compact D3, D5, and D7 staging

The pinned 883-bundle h10/b256/r16 native tape stages 504 words in the
Indices and Values slab. The compact placement stages the same masked payloads
plus 32 D7 anchors. Relocating the eight D3 records into Tree releases their
24 slab words, and eight additional slab words were already unused.

| Table | Original slab words | Compact words | Producer stores |
| --- | --- | --- | ---: |
| D3 | [0, 24) | Tree [7, 31) | 3 |
| D5 | [24, 120) | Slab [0, 128) | 16 |
| D7 | [120, 504) | Slab [128, 512) | 48 |

Original D7 payload lane order is left, right, root. The compact layout emits
root, left, right and uses an eight-word load beginning five words before
each D7 row. The first load starts inside the end of the D5 allocation, and
the last load ends exactly at the slab boundary. Both headers admit every
possible eight-word footprint. Backward scratch-word demand from all store
operands and memory addresses found no observable padding lanes, including
the 21 packets with physical reads of an upper lane.

The staging audit joins all 504 baseline payload lanes to their individual SSA
XOR definitions, retains their issue ticks, and assigns 67 direct VSTOREs.
All existing input and output data accesses retain their issue ticks. D3
setup stores issue at ticks 30–31, after the last original raw access at tick
25 and before the first D3 packet at tick 38. D3 remains staged through the
last R14 packet at tick 859. The original three raw Tree loads are retained
in scratch. The patch schedules three VSTOREs at ticks 860–862 for
restoration, with no new restoration load or unmask. The token audit checks
their source lanes and address operands.

The last input Values VLOAD and the new slab VSTORE to [504, 512) must share
tick 103 in this calendar. The simulator reads the bundle's initial memory
before committing its stores. Requiring a full tick between the input read
and this overwrite makes the window empty since the first R7 load is tick
104. Seed 67 on both native ABIs reaches the last row at that tick. Every
remapped R7 footprint ends its lifetime
before the first final Values store, at ticks 769 and 770 respectively.

The audited issue patch removes 63 stage stores and introduces 67 stage plus
three restoration stores. The packed producer payload homes use at most
scratch word 1106. Twenty-four kept raw words, four address words, and 43
anchor/intermediate homes occupy [1302, 1373). No copy or unmask instructions
are issued for the staged words. The initial anchor arithmetic issues 43 ALU
operations in previously empty native slots.

The optional direct D5 arm keeps each D5 FMA/selector site. It replaces its
parent multiplier with 16 / 3 in wrapping 32-bit arithmetic, adjusts the four
shared selector biases, and changes the 24 final single-bit folds from a
stride of 3 to 4. This arm adds nine setup ALU issues and one VALU in native
slack, uses scratch [1373, 1389), and adds zero recurrent issues. Its
independent address audit feeds the original logical load values to both
address streams and checks the set of possible start addresses for each R3, R5, and R14 load
on both ABI headers.

Run the study with the directory containing the pinned `native.kernel.json`
and `native.ssa.json` exports.

```sh
python -m scripts.research.native_d3_tree_compact PATH_TO_ARCHIVE
python -m scripts.research.native_d3_tree_compact PATH_TO_ARCHIVE --direct-d5
```

`build_producer(code, report)` applies the checked staging and restoration
patches, the D3/R14 address route, and the optional direct D5 route. The
remaining D7 consumer reordering and downstream address compensation are
separate from this producer study. Use the emitted patches as inputs to that
integration. In a producer-only replay with seed 123, the first unconverted
consumer leaves the valid address range at tick 71 in the default arm and
tick 104 in the direct D5 arm on each ABI. Both runs end before the scheduled
restore, so end-to-end execution and frame restoration require the consumer
patches.
