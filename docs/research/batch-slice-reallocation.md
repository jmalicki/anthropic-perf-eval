# Scratch reallocation for batch slices

A slice of a public tape inherits the full-width program's scratch addresses. Reuse of
those addresses creates ordering edges that may disappear when the slice uses fresh
addresses. The batch-slice research driver can measure this alternative alongside the
original-order and inherited-address schedules.

The reallocation starts from the slice's producer-to-reader and memory dependencies.
It keeps vector operands contiguous and restores ordering between versions of a word
that must share an address. Vector operands that mix initial zero words with produced
words pin those produced words to their original addresses. The allocator places
blocks in order of first write and can run out of contiguous scratch.

The driver replays the fresh program on the same 128 seeds as the inherited-address
program. A failed allocation or replay is recorded in the `reallocated` field as an
error. The slice itself comes from a sampled dependency closure, and the replay
checks the first 32 final values on the frozen layout when run with `--groups 4`.
The `--reallocate` report shows all three schedules side by side.

Reproduce from a checkout with the locally reconstructed [public tapes](public-kernels/README.md).

```sh
uv run python -m scripts.research.public_batch_slice artifacts/public-kernels/880.kernel.json \
  --groups 4 --reallocate
```

## Four groups at height 10 and 16 rounds

All inherited-address schedules and the completed fresh schedule replayed on 128
inputs. The numbers are executed cycles for the first 32 lanes, measured at
`f4c2df54`.

| Public tape | Original bundle order | Inherited scratch, rescheduled | Fresh scratch, rescheduled |
|---|---:|---:|---:|
| 880 | 467 | 290 | 262 |
| 864 | 461 | 315 | Allocation refused a 13-word block at cycle 0 |
| 865 | 506 | 355 | Allocation refused a 7-word block at cycle 0 |

The 880 fresh schedule issued the same operations and reduced the slice's
executed length by 28 cycles. The 864 and 865 rows record the limits of this
allocator on those slices.

## Fixed-instruction CP-SAT control

The fixed-address control runs CP-SAT on the same lifted graph as height-priority greedy.
Its only decisions are issue cycles. The engine, opcode and physical operands of every
slot are checked after scheduling. The original, greedy and CP-SAT calendars each
replayed on frozen input seeds 10000 through 10127. The slice uses a separate set of
inputs to trace which operations to keep.

| Public tape and slice | Original | Greedy | CP-SAT incumbent | Fixed graph lower bound | Status | Deterministic time used |
|---|---:|---:|---:|---:|---|---:|
| 880, first 32 items | 467 | 290 | 290 | 281 | FEASIBLE | 10.47639 |
| 864, first 8 items | 265 | 227 | 227 | 227 | OPTIMAL | 1.67431 |

Both runs used one worker and a target of 10 deterministic units. The 880 solve
returned after 10.47639 units with a verified 290-cycle incumbent.
A verified compiler calendar below 281 cycles would establish a timing win against
every schedule in that fixed graph. The bound still allows faster schedules with new
scratch addresses, as the 262-cycle reallocation above demonstrates. The 864 result
proves a 227-cycle minimum only for its kept instructions, addresses and dependence
graph. The original tape slices remain sampled.

```sh
uv run python -m scripts.research.public_batch_slice artifacts/public-kernels/880.kernel.json \
  --groups 4 --cpsat-deterministic-time 10 --cpsat-workers 1
uv run python -m scripts.research.public_batch_slice artifacts/public-kernels/864.kernel.json \
  --groups 1 --cpsat-deterministic-time 10 --cpsat-workers 1
```


The end-to-end `slice/h10-b32-r16/generic-vs-880` rung at `029a1579` used the same
public fixed control. The generic compiler returned a feasible 388-cycle calendar
with its own graph bound of 225 after 10.8187 deterministic units. It passed
symbolic dataflow and native simulation on both header layouts. This observed
calendar trails the public calendar by 98 cycles. The ladder reports
`NOT PROVED` because the bounds leave the two optima unresolved.

```sh
uv run python -m scripts.reduced_ladder   --rung slice/h10-b32-r16/generic-vs-880 --native-cpsat 10 --native-cpsat-workers 1
```
