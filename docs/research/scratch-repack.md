# Fixed-schedule scratch repacking

`scripts.research.scratch_repack` accepts a straight-line VLIW tape and
returns the same issues at the same bundle positions with recolored scratch
operands. It joins definitions used together by physical vector operands,
preserves their relative word offsets, and places the resulting components
against read/write half-tick occupancy. Initial scratch zeros can move where
their new words still have the initial version. Each scalar and vector
load, store, and arithmetic instruction executes with its original inputs.

The verifier traces the original and recolored tapes independently. It
checks opcode, immediates, engine, slot index, and every consumed scratch
definition while rejecting invalid scratch spans, same-bundle write
collisions, or unsupported control flow. The versioned certificate records
canonical input and output tape digests, scratch spans, issue bundles,
checked lanes, and rewritten slots. A placement failure means the greedy
component ordering exhausted the requested budget.

```sh
python -m scripts.research.scratch_repack PATH_TO_TAPE --budget 1536
```

The API also accepts an explicit source scratch extent when a diagnostic
producer uses provisional homes above the machine limit. The output is
verified against the requested hardware budget before it can be used.

On the [archived graded h10/b256/r16 source](target860-resource/native.kernel.json.gz),
scratch span fell from 1,302
to 1,124 words across the same 883 bundles. The certificate checked
146,316 input lanes and rewrote scratch operands in 18,355 issue slots. Both unchanged
simulators produced identical complete memories for seeds 67 and 123
against the original tape. The comparison included all Indices words.

| Canonical tape | SHA-256 |
| --- | --- |
| Original | `cfb6c2e08b918c64122935d0be3497cf0120ec9c7c4595d99d5c83ffa3a8dac5` |
| Repacked | `7bbca882322ce48ca292fae9703c447f41ce9ea4aa286260fe186840154c8d5b` |

A separate six-bundle test uses two vector writes whose spans overlap,
a same-bundle memory read and overwrite, an initial-zero read, and an
offset load. It checks memory against an explicit expected final image.
Negative tests exercise a changed reaching version, modified immediate,
out-of-range scratch, an unplaceable budget, and unsupported control flow.
