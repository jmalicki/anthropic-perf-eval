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
