# Controls for narrowed carried windows

This companion compares a source tape with a translated tape produced by the
`narrow_origins.py --export` driver. It validates the exported original
against the pinned kernel and the translated tape by SHA-256. The whole-tape
alternatives differ at 512 VLOAD-to-scalar-LOAD issues and three immediates;
they retain their own fixed exterior and equal original bundle counts.

The fixed-address census tracks all physical scratch reads and writes with
simultaneous-read-before-write semantics. Live-before word sets match on all
883 ticks. The union of live-before, live-after and written words has the same
whole-program peak, 1036, but its total decreases from 770030 to 768475
word-ticks. In ticks [760,825), its peak falls from 802 to 798 and total from
44850 to 44612. These observations do not prove a reduced allocator budget.

The existing deterministic greedy scratch repacker independently verifies
each recolored tape's reaching scratch definitions. With a 1124-word limit it
places the original at 1124 words and the narrowed tape at 1118. At 1118 it
places the narrowed tape; the original greedy attempt fails. That failure is
not an infeasibility proof. The placed tapes all replay full memory against the
original and reference outputs on both ABIs and four seeds, at 883 cycles.

A regional CP-SAT comparison covers source ticks [760,825), with 1353 issues
per arm, including 80 changed loads. Each whole-program arm retains its own
fixed prefix and suffix; changed or tainted memory addresses are conservatively
unknown for aliasing. Under one worker, seed zero and a two-unit deterministic
budget per arm, original and narrowed both prove optimal at 65 ticks; open
also proves 65 and selects original. The emitted full tapes replay at 883
cycles on both ABIs and four seeds. This is a fixed-exterior result, not a
free native compiler optimum. [Full receipt](receipt.json).

The regional graph and exact two-ABI source footprint depend on the boundary
study at [#743](https://github.com/jmalicki/anthropic-perf-eval/pull/743),
commit `487b856b`. The companion authenticates the helper source and input
kernel/tape hashes. Set `STUDY` to that checkout, `SSA` and `KERNEL` to the
matching ordinary compiler archive, and `EXPORT` to a new directory. The first
command is supplied by the narrowed-window source study. Run the second command
under the shared S lease because `--solve` invokes CP-SAT.

```sh
python docs/research/ssa-gather-fields/narrow_origins.py "$SSA" "$KERNEL" --export "$EXPORT"
PYTHONPATH=. python scripts/research/narrow_window_controls.py --study-root "$STUDY" \
  --kernel "$KERNEL" --original "$EXPORT/original.json" --trial "$EXPORT/all.json" \
  --out NEW_RECEIPT.json --solve
```

Omit `--solve` for the repacking, physical replay, source-graph and incumbent
checks alone. A failed output path is never overwritten.
