# Reduced root-to-leaf public child-bank kernels

The [861 child slice](public-861-child-slice.md) supplies the write order,
predicate-dependent addresses and read-before-overwrite structure for the
banked D5→D6 path. This experiment builds those effects into two complete
small machine programs from raw tree, zero initial indices and arbitrary
input values. It derives physical bank and sink addresses for each
workload and reads the ABI bases from memory. It needs no portion of the
donor instruction tape.

| Height / batch / rounds | Whole kernel | Executed cycles | ALU | VALU | LOAD | STORE | FLOW |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 6 / 8 / 7 | Normal native, wrapped | 139 | 45 | 163 | 48 | 1 | 21 |
| 6 / 8 / 7 | Matched scratch | 175 | 47 | 180 | 79 | 3 | 3 |
| 6 / 8 / 7 | Matched bank | 180 | 31 | 180 | 80 | 15 | 2 |
| 7 / 16 / 8 | Normal native, wrapped | 184 | 64 | 325 | 90 | 2 | 29 |
| 7 / 16 / 8 | Matched scratch | 375 | 94 | 389 | 153 | 6 | 6 |
| 7 / 16 / 8 | Matched bank | 383 | 62 | 389 | 155 | 30 | 4 |

Each matched program performs every traversal round, including the input
capture, full hashes, child pair loads, owner writes and final index and
value stores. The rebuilt D5 parent describes a real contiguous pair of
D6 children for each lane. The scratch form assembles two child vectors
and selects between them. The bank form writes the selected children into
eight contiguous memory words and reloads them into the XOR. In the same
bundle as that old-state reload, a following owner stores the selected D6
indices. Both forms reload the following owner and use the result for
leaf wrap in height 6 or for the D7 index step in height 7.

All input values are loaded before the first bank write. The 15-word bank
lease may straddle the index and values arrays at batch 8. The last word
is available as a single false sink in that geometry. The two writes that
could use it in one bundle are serialized. At batch 16, four distinct
false sinks fit in consumed values. Pending final outputs remain in
scratch between groups, so the next group may reuse the same lease.
The final index and value stores cover the lease and sinks. The tree and
headers are outside the write footprint. Packet vector loads can cross
the tree tail into the input buffers at height 6. The first two payload
lanes remain inside the tree and other lanes carry no live child data.

The bank registration checks all 256 parity masks on each header layout.
Machine replay checks the entire memory, including indices, against the
reference for four seeds on both layouts. The native wrapped row uses a
normal build from root with the same full exit check. The matched kernels
use a conservative serial group lowering to isolate the route changes.
The normal compiler schedules the larger dataflow and has no obligation
to retain the experimental covering-store/observer pair.

The bank saves 16 scalar ALU and one FLOW per group while adding one LOAD
and 12 STORE. In the unpinned model the two typed frame-to-frame providers
tie at a 40-cycle pooled count bound for batch 8. Scratch wins with a
77-cycle bound at batch 16. Both pinned routes run to completion, and
the bank adds 5 and 8 executed cycles under the respective matched
placement. The pooled bounds omit dependency timing and cannot predict
that placement difference.

With the normal native extension built for the optional native control:

```sh
uv run python -m scripts.research.reduced_public_bank --out /tmp/reduced-public-bank
uv run python -m scripts.research.reduced_public_bank --native --out /tmp/reduced-public-bank
uv run pytest -q tests/test_reduced_public_bank.py tests/test_public_861_child_slice.py
```

The two commands use separate processes for the native and Python solver
libraries. The matched kernels and reference replay run without the native
extension.
