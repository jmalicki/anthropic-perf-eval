# Reallocating scratch for checked wide-store views

A demanded packet view supplies two adjacent words to a physical eight-word `VSTORE`. Its proof in [#889](https://github.com/jmalicki/anthropic-perf-eval/pull/889) shows that the other six memory values are overwritten before a load or the final memory can observe them. The scratch allocator can release the versions in those six source cells at their last meaningful readers. The store still reads an in-bounds eight-word scratch span and writes all eight memory words.

The checked retimer binds each view to one exact lowered store in the original tape. The source and relocated programs must pass the closed ordered SSA memory verifier separately for the 7- and 8-word benchmark headers with zero initial Indices and arbitrary Tree and Values words. A finite address check covers the full scratch and memory footprint and rejects programs whose accesses may trap. Memory effects retain their chronological order, with loads seeing pre-bundle state. The relocated tape is replayed against the same SSA before it can be saved.

## Results

The reduced fixture moves a wide store alongside a VLOAD that overwrites two of its ignored source scratch cells. With all eight words live, that load must commit one tick before the store. With the view enabled, the load and the store can coissue. The checks reject an observed padding word, an out-of-range eight-word scratch source, same-tick conflicting stores, duplicate bindings, an incorrect view displacement, and a shifted physical operand that changes the useful pair.

The full control is the eight-bank graded arm from the [compact four-cursor study](https://github.com/jmalicki/anthropic-perf-eval/blob/00bc2604/docs/research/compact-four-cursors/README.md) at commit `00bc2604`. It starts at 1,051 ticks with 64 verified view sites. Both retiming arms use the same chronological memory model and deterministic proposal search without VALU-to-scalar shifting.

| Scratch liveness | Cycles | Checked scratch reads | Peak live words |
|---|---:|---:|---:|
| All eight source words | 1,039 | 147,721 | 1,259 |
| Address and two proved source words at each view | 1,039 | 147,337 | 1,251 |

The reduction from 1,051 to 1,039 ticks is shared by both arms. Narrowing scratch liveness removes 384 word-read obligations and lowers observed peak liveness by eight words. Both generated tapes passed ordered symbolic checking and the graded contract on each header with seeds 3, 7, 123 and 8931. These are feasible heuristic schedules, with arbitrary memory reordering excluded.

## Reproduction

Generate the full source with the built native extension at the linked producer revision by running `python docs/research/compact-four-cursors/full.py bank-mutable 8 "$SOURCE"`. Use the emitted kernel and scheduler JSON or its gzip form. The exact artifact hashes and both result hashes are in [full-control.json](full-control.json).

```sh
python -m pytest -q tests/test_store_view_layout.py tests/test_scratch_version_layout.py
python -m scripts.research.stored_d9_reallocate \
  "$SOURCE/kernel.json" "$SOURCE/ssa.json.gz" "$PROJECTED" --checked-store-views
python -m scripts.research.stored_d9_reallocate \
  "$SOURCE/kernel.json" "$SOURCE/ssa.json.gz" "$FULL_WIDTH" --checked-store-views --keep-store-padding-live
```
