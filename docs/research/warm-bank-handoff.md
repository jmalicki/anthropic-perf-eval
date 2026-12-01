# Warm D5→D6 bank handoff

Each lane produces `X[i] = H[i] ^ ((H[i] & 1) ? R[i] : L[i])` from the
ready scratch vectors `H`, `L`, and `R`. The ready eight-word vector `Q` becomes
the following owner's memory at `B - 1 + (H[0] & 1)`. Every other word keeps
its entry value. The fragment has no memory live-ins.

The literal compiler uses the same physical scratch ports as the optimized
`bank-handoff` generator. Both programs start from identical
scratch and memory on the frozen `Machine`. Scratch outside the input ports is
randomized. The optimized program materializes its own constant. The expected scratch words come
from the formula above. The [fragment memory contract](fragment-memory-contract.md)
resolves the store window from entry scratch, checks every exit word, and
validates the recorded memory accesses. A regression confirms that changing
a protected word and restoring it before exit still violates the contract.

| Program | Full cycles | Half cycles | ALU/VALU/LOAD/STORE/FLOW issues |
| --- | ---: | ---: | --- |
| Literal baseline | 27 | 27 | 17/0/1/1/9 |
| Optimized bank handoff | 5 | 5 | 10/4/1/1/1 full, 2/5/1/1/1 half |

The public 861 cut from `dc141e59` has different live-ins and frame effects.
It reloads an old bank from memory, constructs part of the following owner's
payload within the cut, and retains the committed effects of earlier route
stores. The table measures the ready-cover ABI.

The replay covers 4,096 paired entries per profile.

```sh
uv run python -m scripts.research.warm_bank_handoff
uv run pytest -q tests/test_warm_bank_handoff.py
```
