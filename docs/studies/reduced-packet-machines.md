# Packet child readout on reduced machines

A complete reduced kernel runs from the root to a leaf, including all hash rounds, tree preparation, output stores and restoration. The standard issue widths are ALU 12, VALU 6, LOAD 2, STORE 2 and FLOW 1. The narrow machine has widths 6, 3, 1, 1 and 1 respectively. Both have eight vector lanes, 1,536 scratch words, one-cycle dependencies and end-of-bundle writes. The emitter reschedules instructions to the requested widths and verifies the limits on every physical bundle before executing either machine simulator.

Each cell reports packed cycles followed by half-select cycles. Four seeds (1, 7, 123, 9241), both official memory-layout variants, both forms and all shapes passed full final-memory comparison with the independent reference. These are achieved schedule lengths for the supplied emitter.

| Tree height | Batch 8, standard | Batch 8, narrow | Batch 16, standard | Batch 16, narrow |
| ---: | ---: | ---: | ---: | ---: |
| 2 | 77 / 77 | 107 / 106 | 87 / 88 | 138 / 136 |
| 3 | 109 / 109 | 152 / 151 | 123 / 124 | 195 / 193 |
| 4 | 156 / 156 | 222 / 221 | 174 / 175 | 277 / 275 |
| 5 | 233 / 233 | 339 / 338 | 255 / 256 | 406 / 404 |
| 6 | 370 / 370 | 552 / 551 | 396 / 397 | 631 / 629 |

For height 4 the two final rounds are the depth 3 parent and depth 4 child. Standard tree and input arrays enter the kernel, with all indices initially at the root, as in the upstream generators. The kernel reads its pointers from the header. It constructs a record for each parent in the tree's bottom two layers, saving the original words in scratch. The child-first form writes left, right and parent. The packed form writes parent, left and right. The packet VLOAD may read five extra words into the provided index array, whose size is at least eight. All groups use the same table; the load addresses may differ between lanes. Before returning, the kernel writes each original tree word back. Completing height plus one rounds resets every index to the root. The whole-memory comparison includes all indices, inputs, header and every tree node. The broader compiler's graded 256-lane timing is a separate measurement.

## Exact readout cost at the common interface

For this local calculation all conditions and incoming values are ready before readout. The previously issued packet loads have put all child fields in their respective bindings. The packed form issues sixteen scalar XORs followed by one full-vector select per group. The half-select form issues two FLOW selects per group followed by four scalar XORs per select.

For G whole groups and scalar capacity A (6 or 12), the packed readout takes exactly ceil(16G/A) + 1 cycles. Every XOR precedes its own group's select. Filling ALU slots in group order lets earlier selects coissue with later groups' XORs and places the last select one cycle after the last XOR. With a single FLOW slot, the half-select readout takes exactly 2G + 1 cycles. The last select needs one later cycle for four XORs, and issuing all selects consecutively leaves enough ALU capacity to execute each select's four XORs on the next cycle.

| Groups | Standard packed / half | Narrow packed / half |
| ---: | ---: | ---: |
| 1 | 3 / 3 | 4 / 3 |
| 2 | 4 / 5 | 7 / 5 |

These lower bounds apply only to the stated readout operations, common readiness and issue capacities. The complete programs use a deterministic phase schedule for setup, hashing and restoration. Release times, intervening operations, wider group coverage or additional forms can change the whole-program comparison. The separate [public 880 capture](shallow-overlap-consumer.md) corroborates the shape of the parent read and half-select operations.

## Reproduction

```sh
python -m scripts.research.reduced_packet_machine --heights 2 3 4 5 6 --batches 8 16 --seeds 1 7 123 9241 --out "$OUT"
python -m pytest -q tests/test_reduced_packet_machine.py
```

The JSON report includes dynamic cycles, per-engine slots, the selected issue capacities, local readout cycles and allocated scratch words. The optional output directory receives a standalone ISA tape for every shape, machine and form.
