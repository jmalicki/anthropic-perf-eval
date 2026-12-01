# Physical packet addresses in the 861 and 895 kernels

Four reference-matched hash FMAs per item and round account for 16,384 scalar lanes in each tape. Beyond these, the public 861 executes 1,040 FMA lanes and native 895 executes 1,808. Following the node operand of each reference-matched XOR to its load and the load's address producer gives the following correspondence.

| Reference operation | Public 861 FMA lanes | Native 895 FMA lanes |
| --- | ---: | ---: |
| First depth-3 packet, also supplies depth 4 | 256 | 256 |
| Depth-5 packet | 256 | 512, including a private intermediate |
| First raw-tree pointer at round 8 | 0 | 256 |
| Raw round-9 gather/step | 0 | 256 |
| Raw round-10 gather/step | 256 | 256 |
| Second depth-3 packet, also supplies terminal children | 224 | 256 |
| Startup/dispatch or remaining early native step | 48 | 16 |

The repeated packet formulas are relative to the header's index pointer I. With ordinary chronological right-child bits b0…b4, the public depth-3 address is I+56+200·b1+(80+40·b0)·(1+b2). Its first visit covers 256 items. On the second visit, 32 items use code-selected scratch, and 224 use these packets. The depth-5 address is the previous physical address minus (24−8·b3)·(1+b4). On frozen seed 1, lane 0 follows the FMA at PC 42 to a depth-3 VLOAD at PC 43, then the FMA at PC 69 to a depth-5 VLOAD at PC 71. The depth-5 node occupies field 2.

The depth-5 descriptor supplies the next lookup address. On the same input, all 256 round-7 and round-8 node values descend from a packet whose address was reloaded from a routing bank. The bank's last writer stored fields 3, 4, 5 or 6 of the depth-5 packet, with counts 68, 62, 60 and 66. Lane 0 takes field 5 from PC 71. PC 103 stores the pointer, PC 116 reloads it, and PC 118 loads the depth-7/8 packet. Native 895 uses those four descriptor fields for independent grandchild node values. Its depth-8 lookup enters ordinary tree memory. The public tape changes all seven header words and 511 tree words on this frozen input. Native frame validation preserves those ranges.

The tracer checks final reference values and uniquely identifies all 4,096 node-XOR operands on each accepted input. It follows the selected data arm of each conditional operation and the exact lane version written to scratch or memory. Its measurements describe executed operands. The table adds source structure for the native private intermediate and splits the public remainder into four startup and two indirect-key vector FMAs.

```sh
python -m scripts.research.trace_packet_address_fmas public861.json --seed 1
python -m scripts.research.trace_packet_address_fmas graded895.kernel.json --seed 1
python -m scripts.research.product_packet_layout
```

## A checkable native layout

With pitch 32, each depth-3 root k reads at I+32k+12. Its three scalar payloads occupy offsets 14, 15 and 16 in the block. The four depth-5 rows begin at offsets 0, 7, 17 and 24. They hold the original seven node values. Each block has one padding word at offset 31. All 40 possible eight-word read windows and all 32 setup stores stay inside the 256-word index array on both headers.

Let h and l be ordinary right bits and c=l−h. A signed factor is −1 for the left half and +1 for the right. Magnitude is 12 when c is zero and 5 otherwise. One physical FMA adds their product to the depth-3 address. The depth-8 continuation uses the identity R5+c=I+32k+8(2h+l). A FLOW VSELECT tests signed c for nonzero. Arithmetic interpolation would require normalizing it first. The checker selects this row subject to its depth-5 FMA target and exhaustively checks its terminal correction and disjoint live fields on both headers. It gives the incumbent no unconditional time improvement.

A direct affine decoder of an independent two-bit product cannot recover the ordinary next raw address. For independent factors s(h) and m(l), a decoder q(R3+s·m)+C would need q·Δs·m0=16, q·s0·Δm=8 and q·Δs·Δm=0 modulo 2^32. The first two identities limit the two-adic valuation of the last product to at most seven, contradicting the third. A consumer must carry a correction, use additional metadata or change its own representation.
