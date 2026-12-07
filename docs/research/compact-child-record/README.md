# Supplying D8 child values in a D7 record

The compact-record compiler emits a complete **885-cycle** tape with the last R6 child still routed directly through scratch. The reference is the 886-cycle direct arm of [canonical child routing](../register-child-routing/). Both use the ordinary emitter, the same height-10, 256-element, 16-round plan and its deterministic greedy scheduler. The existing 883 compact-record plan already uses these tables. The comparison here tests whether the faster banked program can switch representations while retaining its R6 implementation.

| Emitted arm | Cycles | Arithmetic lanes | LOAD | FLOW | STORE |
|---|---:|---:|---:|---:|---:|
| Canonical banked, direct R6 group 31 | 886 | 52,851 | 1,671 | 851 | 1,279 |
| Compact ordinary assembled readouts | 897 | 53,496 | 1,654 | 780 | 95 |
| Compact strided readouts, direct R6 group 31, full R5 bias at eight sites | 885 | 52,737 | 1,656 | 850 | 95 |

Each compact D7 record contains the current node and its two children. All 256 R8 gather VLOADs disappear. The banked R7 previously loaded 32 vectors containing eight independently selected nodes each. Compact R7 instead makes 256 record visits. The native tables take 24, 96 and 384 words for D3, D5 and D7 in the contiguous input lease. Retaining all seven fields of the old D5 layout beside these separate D3/D7 tables would take 632 words before padding, beyond the 512-word lease. Reducing D5 to its parent and two children makes the three tables fit at 504 words.

The following counts come from the SSA source info, before scalar/vector issue selection. Setup includes all operations without a source round. Visit rows cover the tree-access phase only.

| Source footprint | Banked | Compact direct |
|---|---:|---:|
| Setup VLOAD / VSTORE | 65 / 63 | 97 / 95 |
| Setup ALU operations | 345 | 664 |
| R7 VLOAD / STORE | 32 / 1,024 | 256 / 0 |
| R8 VLOAD / FLOW | 256 / 32 | 0 / 64 |
| R9 VLOAD / VALU / ALU / FLOW | 256 / 32 / 256 / 0 | 256 / 102 / 262 / 32 |

The R9 continuation still generates raw tree addresses using WindowFlow. The direct compact arm spends 70 extra source VALU operations at R9 and 32 extra FLOW operations there. Its complete physical tape saves 114 arithmetic lanes, 15 LOAD, one FLOW and 1,184 STORE relative to the banked 886. The options change together, so the cycle difference measures the complete layouts. At 860 cycles even aggregate arithmetic capacity falls 1,137 lanes short on the paid tape.

The production change admits only scratch lane routing alongside leased Values. That implementation consumes the already loaded operands, emits scalar selects, and takes no temporary-memory window. The bank-writing implementations remain excluded by the same lease check. The selected site is verified against its R6/group-31 source tag.

## Reproduction

Build the CP-SAT-enabled native extension at this head and put its directory and the checkout root on PYTHONPATH. From the checkout run:

```sh
python docs/research/compact-child-record/build.py /tmp/compact-assembled
python docs/research/compact-child-record/build.py /tmp/compact-paid --direct
python -m pytest -q tests/test_packet_records.py -k leased_packet_scratch
```

Each output includes the SSA, physical kernel and a receipt. The driver verifies the protected frame, checks emitted dataflow against the source SSA on both benchmark headers with zero initial indices, and runs the benchmark reference comparison for seeds 123 and 9241 on both layouts. A separate temporal comparison of the banked and compact SSAs with two random samples per ABI and a zero-node SMT budget found no sample disagreement. Normalization alone proved 0 of 256 output words on each header. The schedules are feasible incumbents.
