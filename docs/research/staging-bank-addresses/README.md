# Reusing live registers for staging-bank addresses

The 864- and 865-cycle reference programs assemble a vector of carried addresses
using eight scalar stores and one vector reload. A fast implementation depends
on the cost of producing those eight store addresses. A bank can have a short
lifetime and still interfere with other temporary data. The
[reference study](https://github.com/jmalicki/anthropic-perf-eval/pull/762)
traces the actual store payloads and consumers in each program.

The native dual16 tape has one eight-word bank for which every store pointer is
the result of a private FLOW add-immediate. The research pass follows memory
definitions to a vector reload, finds its eight scalar stores and looks for
live address registers for another contiguous location. It adjusts any private
immediates still needed and replays each candidate. It compares memory
addresses at every non-relocated access, checks simultaneous stores, and
requires equal final memory terms and written-address sets under both headers.
The proof uses the standard initial memory layout, including zeroed indices.
Surviving instructions keep their original bundle positions. A position left empty costs zero executed cycles on the frozen machine.

On the archived 887-cycle tape, moving words 54–61 to 72–79 on the seven-word
ABI retires two of eight FLOW add-immediates. The extended ABI moves both banks
one word higher. Fourteen candidates failed verification before this one
passed. None of the other engine counts change. Those two free slots can pay
for a separate pair of shifted-view broadcasts at the same 887 cycles.
[Composition and machine replays](https://github.com/jmalicki/anthropic-perf-eval/pull/764)

The search currently considers one scalar-store bank at a time and requires
private add-immediate address producers. Placement in a compiler would let a
record or temporary carry this choice before physical allocation. The proof
and the cost measurement here establish a case for that choice.

## Reproduce

Run from the repository root with the project Python environment.

```sh
PYTHONPATH=. python -m scripts.research.rename_staging_bank \
  docs/research/interleaved-pooled-retiming/dual16-887.json.gz \
  --output /tmp/dual16-relocated.json
PYTHONPATH=. python -m pytest -q tests/test_rename_staging_bank.py
```

[Recorded result](dual16.json)
