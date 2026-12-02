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
This experiment leaves the reduced ladder's reference schedules as recorded.

Reproduce from a checkout with the locally reconstructed [public tapes](public-kernels/README.md).

```sh
uv run python -m scripts.research.public_batch_slice artifacts/public-kernels/880.kernel.json \
  --groups 4 --reallocate
```
