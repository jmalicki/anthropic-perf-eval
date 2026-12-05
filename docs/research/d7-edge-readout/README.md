# Reading a compact D7 table at the end of a 512-word slab

The 883-cycle source reads 128 three-word D7 records ordered left child, right child, root. Reserving the first 128 slab words for D5 leaves exactly 384 words for D7. Ordering each new record as root, left, right permits an eight-word VLOAD at slab offset `123 + 3i`. The first read starts at 123, and the last covers 504 through 511. The scalar XOR consumes lane 5, and the D8 vector select consumes lanes 6 and 7.

Each source group loads two banks of four records. In one bank, record destinations begin two words apart. Reversing both the four LOAD assignments and the corresponding four XOR assignments within their existing slots lets the XOR read its root before a later load overwrites it. Children stay available for the original D8 select date. The pointer and other XOR input are checked against their original scratch word versions at the moved issue times.

Simply shifting every VLOAD destination six words lower would clobber unrelated live data. Over all 32 groups it changes six demanded VALU reads, 24 ALU reads and five STORE reads. Group 29 accounts for 12 mismatches, group 30 for 12 and group 31 for 11. Three examples appear in the scratch receipt. Relocating the two banks of just those three groups to scratch words 1400–1483 resolves every mismatch. This changes six FLOW operands in addition to the 256 LOAD and 256 ALU slots. Per-engine occupancy at every cycle remains identical.

The static check starts from all memory accesses and follows scratch definitions for each demanded output lane, including both arms of every select. It checks each demanded read’s producing instruction and lane, all LOAD pointer versions and simultaneous writes on the full assembled calendar. For the rewritten D7 load it assumes the producer supplies the original three field values at the new record location and the pointer expression uses the new base. Those two obligations belong to the producer and address-generation stages.

The reduced physical test executes all 128 possible VLOAD windows and a four-record reversed bank with 16 child-predicate combinations. The full-machine interface test presents the compact 512-word memory view and corresponding pointer to each of the 256 D7 VLOADs, then executes the ordinary machine load. Both header layouts passed with seeds 123 and 9241 in 883 cycles. This test exercises the readout in isolation. An end-to-end tape must build the compact slab and deliver its addresses using actual issue slots.

From the repository root, use the directory containing the digest-pinned `native.kernel.json` and `native.ssa.json` exports.

```sh
PYTHONPATH=. python docs/research/d7-edge-readout/audit.py "$source_dir"
PYTHONPATH=. python docs/research/d7-edge-readout/machine.py "$source_dir"
```

For composition, `readout_patch(tape, ssa)` returns 518 original-slot replacements keyed by cycle, engine and index. `apply_readout(target, patch)` checks each original slot before changing an independent copy. Apply before deleting or rearranging slots in those bundles.
