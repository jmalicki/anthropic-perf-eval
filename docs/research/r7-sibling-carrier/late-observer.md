# Sink the R7 offset into the late observer

The dual16 native tape consumes each R7 pointer in eight VLOADs and
one R9 address addition. The addition supplies eight R9 VLOADs and
one R10 FMA. Each R10 pointer supplies eight VLOADs with no further
scratch arithmetic observer. All 512 R9/R10 VLOADs demand lane 7.
Eight complete source replays check the R9 palette leaves and
predicates, the R10 scale of two and its ABI-dependent bias.

The [earlier sibling carrier](README.md) put the exact R7 pointer in
a D7 payload word. The new arms keep the original D7 producer
payloads, read both low siblings at their existing aligned high
anchor, and select only the root and children. They keep the anchor
and low bit separate through R7.

## Address and window identities

Let `H` be the selected high anchor and `s` the R6 low bit. The
original R7 pointer is `H - 4*s`. It reads the node and children at
offsets 5–7. Both triples fit in a VLOAD at `H`.
For the next two mirrored path bits `h` and `l`, the actual R9
palette is `D = -1536 - 2*h - l`.

- **Late FMA** adds the native palette to `H` and applies the
  `-4*s` FMA immediately before the R9 load.
- **Late palette** chooses between `-1537` and `-1536` using `l`,
  then folds `-2*h` and `-4*s` into the bias before adding `H`.
- **Late window** loads at `Q = H + D`, using lane 3 for `s=1`
  and lane 7 for `s=0`. It never forms the original P9. It folds
  `-8*s` into the R10 bias selected by `s` and the R9 hash's low
  decision, then passes the exact P10 to the final load.

The checker compares coefficients and intercepts modulo 2³² across
all eight R9 bit assignments with symbolic `H`, and then across
both ABI tree bases and both terminal decisions. When the R10 base
does not depend on `s`, the two possible R10 payload words lie eight
positions apart. One eight-word contiguous load spans at most seven
positions. The R9 lane selection therefore cannot simply be repeated
at R10.

## Paid comparison

The cut uses source-captured D5 records and D7 producer payloads from
the same ABI and seed. Every arm issues the D5 loads, produces both
child and root values, runs the R7, R8 and R9 hashes, and issues the
R9 and R10 loads. Replay checks the internal R9 address or shifted
window base, the exact R10 address, and complete expected memory.
Hash inputs at entry are independent fixture values. There are eight
complete physical replays for each arm.

| Arm | Status | Cycles / bound | ALU | VALU | LOAD | STORE | FLOW | Pooled arithmetic |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Original address | OPTIMAL | 70 / 70 | 66 | 66 | 51 | 10 | 24 | 594 |
| Late FMA | FEASIBLE | 75 / 71 | 90 | 66 | 51 | 10 | 32 | 618 |
| Late palette | OPTIMAL | 76 / 76 | 90 | 66 | 50 | 10 | 30 | 618 |
| Late window | FEASIBLE | 81 / 71 | 93 | 66 | 51 | 10 | 42 | 621 |
| Open, late FMA | FEASIBLE | 79 / 13 | 90 | 66 | 51 | 10 | 32 | 618 |
| Open with original hint | FEASIBLE | 70 / 13 | 66 | 66 | 51 | 10 | 24 | 594 |

Each solve uses one worker, seed zero and 0.4 requested deterministic
units. The hinted open solve uses the original arm's instruction
dates, which cost 0.145623 deterministic units in the forced control.
The minimum of the four forced bounds is 70. The original 70-cycle
witness proves the minimum over the four offered shapes. The unhinted open solve returns a late FMA calendar worse than the
forced original witness. Both open solves retain their reported
FEASIBLE status.

All late arms pay 24 scalar operations for the three sibling-select
lanes per item. The first two add 24 pooled arithmetic lanes and
the terminal-window version adds 27. They add eight, six and 18 FLOW
issues, respectively. The full dual16 tape already consumes all 860
FLOW issues available at 860 cycles. A different carrier would need
to share or retire existing root/child selection work to make sinking
the offset pay. These counts concern the implemented shapes.

## Reproduce

Use the ordered native dual16 tape from the [producer study](README.md).

```sh
PYTHONPATH=. python -m scripts.build_slot run --slot S --who r7-late-observer \
  --purpose 'Compare guarded late affine observers' --minutes 2 -- \
  python -O docs/research/r7-sibling-carrier/late_observer.py "$DUAL16"
```

[Recorded result](late-observer-receipt.json)
