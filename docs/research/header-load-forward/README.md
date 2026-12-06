# Forwarding scalar header loads from a vector lane

The ordinary graded 883 kernel already gets its Tree and Values pointers from
a VLOAD of the header. It separately reloads the Indices pointer from word 5
because the existing `header-read` transform keeps scalar loads for
store-address-only consumers. This saves scratch when those consumers would
otherwise keep the entire vector live. The existing `memory-forward`
transform covers same-width store-to-load forwarding.

The opt-in `header-load-forward` transform handles this separate case. It
looks for an earlier live decomposed VLOAD of the header and a scalar LOAD
whose operand and memory annotation identify the same word in the common
seven-word prefix. It accepts the immutable reserved zero and explicit
scalar literals with verified Load or AddImm encodings. It leaves computed
address cones and loads with live-out effects or explicit issue floors alone.
It rewires typed scalar readers to the existing lane. No store, barrier, or
externally observable pause can intervene. Branching SSA
requires a separate dominance proof. The regular allocator accounts for
the entire eight-word vector through its last use. Apply the option after
`header-read` when using that transform to create the vector.

## Ordinary 883 compiler pipeline

The duplicate Indices load is op 4 at tick 24. Its immediate producer issues
at tick 18. The header VLOAD is op 2 at tick 0. The seven consumers of the
scalar reload finish by tick 50. A Values-lane store-address read at tick 770
already holds the header vector live on the pinned calendar.

With one worker and two requested deterministic units per arm, native
CP-SAT returned FEASIBLE at 883 with a best bound of 878 in both arms.
The original and forwarded runs consumed 2.100812 and 2.102562 deterministic
units. The original tape reproduced the ordinary pin. The greedy pipeline
produced the same respective tapes.

| Native arm | Cycles | ALU | VALU | LOAD | STORE | FLOW | Peak live words |
|---|---:|---:|---:|---:|---:|---:|---:|
| Original | 883 | 10,471 | 5,273 | 1,655 | 95 | 861 | 1,224 |
| Forwarded | 883 | 10,487 | 5,271 | 1,654 | 95 | 860 | 1,219 |

Both have 52,655 pooled arithmetic lanes. The lowered forwarded program
uses a LOAD constant for 128 at tick 18 instead of FLOW `add_imm` at tick
17. Its first consumer moves to tick 19. Both programs pass native symbolic
dataflow and exact frame and write-footprint replay on both layouts with
seeds 123 and 9241. The forwarded program also passes strict frozen
upstream grading.

The independent fixed-calendar replay verifies the reaching source for all
seven removed scalar reads and the backing header lane. It removes the
constant at tick 18 and reload at tick 24, keeping the other issue times
and bindings. It also executes in 883 cycles and passes the sampled
dual-layout frame and store-footprint checks. It has two fewer LOADs.
This witness uses the original calendar, so its LOAD count differs from
the retimed native result.

## Reduced optimality and pressure controls

On ordinary height 2, batch 8, rounds 2, the original and forwarded
native arms both prove 32 cycles. They consume 0.00524771 and 0.00524408
deterministic units at a matched one-unit budget. The forwarded arm has
one site, and both tapes pass native symbolic dataflow and both ABI
replays. Native forwarding is a compile-time option. Each native arm
has its own SSA and scratch model.

The independent reduced model uses a single solver Bool to choose between
a scalar reload and a directly forwarded vector lane. It constrains engine
issue times and static scratch homes, including the entire vector's live
interval. The tight LOAD fixture has a competing boot literal and two
dependent reads followed by observable stores. The scratch fixture holds a
header lane and an eight-word payload through a store. This requires
two simultaneous eight-word blocks plus the reserved zero word under
forwarding.

| Independent physical model | Original | Forced forwarding | Open |
|---|---:|---:|---:|
| LOAD contention, 32 scratch words | 5 | 4 | 4, forwarded |
| Scratch pressure, 16 words | 4 | Infeasible | 4, original |
| Scratch relaxed, 32 words | 4 | 4 | 4, either |

All feasible cycle counts are proven optimal. The independent model
directly lowers its issue dates and addresses to physical instructions and
replays the entire memory on both layouts with two seeds. It does not
modify the native compiler model. The native Rust fixture independently
measures 10 live words for the original and 17 for forwarding.

## Reproduce

Use the release CP-SAT extension and the repository's build and solver slots.
The full native arm script exports each model on request. The reduced scripts
print numbers and replay their tapes before exiting.

```sh
PYTHONPATH=. python docs/research/header-load-forward/native_arms.py /tmp/header-reduced
PYTHONPATH=. python docs/research/header-load-forward/native_arms.py /tmp/header-full --profile full --export-models
PYTHONPATH=. python docs/research/header-load-forward/reduced_open.py
PYTHONPATH=. python docs/research/header-load-forward/fixed_calendar.py /tmp/header-full/original.kernel.json /tmp/header-fixed.kernel.json
scripts/check_upstream.sh --strict --kernel /tmp/header-full/forced.kernel.json
```

Frozen tape digests are normalized instruction JSON. The full original
digest is `4e516339101725ec6fa7b4a3c2cc04078d66dafed8fa561fd97e6b31813f612b`.
The full forwarded digest is
`28fb28df16b0b238c04e273cd6d004b8c0af60b3c0435f35dd65c6cff18423a5`.
The fixed-calendar digest is
`08e25215c2154785eefbba523e0478e23bca2344e7c82a5c36f52744995d2cef`.
