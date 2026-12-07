# Materialize literal vectors in spare scalar ports

Both 881-cycle tapes can remove the tick-2 C5 broadcast without moving a consumer. Seven literal writes issue on LOAD and one issues on FLOW. The FLOW write reads scratch word 17, which is proved zero on both headers at the chosen tick even though other ticks write that word. Both input tapes write every physical scratch word at least once, so a globally unwritten zero operand is unavailable. [Earlier literal-lane study](https://github.com/jmalicki/anthropic-perf-eval/pull/369)

The opt-in `constant_splat_calendar --mode literal-ports` uses the physical def-use trace and paired-header constant facts. It leaves unobserved lanes unmaterialized, reclaims the ports of dead pure setup, and matches observed lanes to spare issue positions inside each destination’s own write window. A FLOW write can read any proved common literal whose definition stays in the tape, using a compensated immediate. A candidate keeps the original charged issue rows and completes paired-header symbolic memory verification before emission.

| Source | Result instruction digest | FLOW write | LOAD writes | Arithmetic lanes saved | Executed cycles |
| --- | --- | --- | --- | ---: | ---: |
| [Constant-issue 881](881-constant-issue/kernel.json.gz) | `15b698cbfa7a81f6ce5f9d26ab98e577af47cac46a928048b02ec9be4b138b6e` | 6 | 11, 98, 106, 132 ×2, 133 ×2 | 8 | 881 |
| [Early-header packed 881](https://github.com/jmalicki/anthropic-perf-eval/pull/469) | `490003c5b9a06c36f0c9ca9dd3e2f152fe778cf93a695a5a2d46b060c8eb40fb` | 12 | 19, 98, 106, 132 ×2, 133 ×2 | 8 | 881 |

The source instruction digests are `b7a87c948961d47829f6904c09d2f95417409a5ce4c93fc16314921af721996e` and `dbb19d418e9c48e12b6397844bbc703a595187b55f8cf63711cb07d9cdf7fee3`. Both results pass strict frozen grading and the seven- and eight-word protected frames at seeds 123 and 9241. They use the original counts of scalar ALU and STORE, one fewer VALU slot, seven more LOAD issue slots and one more FLOW issue slot. The reserve-policy 883 control at digest `4e516339101725ec6fa7b4a3c2cc04078d66dafed8fa561fd97e6b31813f612b` has seven admissible scalar positions for its C5 splat and produces no replacement in this mode.

The constant-issue result still needs 881 cycles on its fixed physical graph, including when eligible VALUs may use eight synchronous ALUs. At horizon 880, the original constant-issue price requires 52,581 priced units for 52,572 capacity. The deficit falls from 11 to 9. A second published price independently requires 52,609 units for 52,600 capacity. Both prices are inconclusive on the packed result. Each check uses the actual scratch and memory dependencies under both headers. [First price](881-constant-issue/target-880.json) · [Second price](mixed-port-881/target-880-after-exchange.json)

## Reproduce

```bash
uv run python -m scripts.research.constant_splat_calendar \
    docs/research/881-constant-issue/kernel.json.gz \
    --mode literal-ports --out /tmp/native-881-literal-ports.json \
    --report /tmp/native-881-literal-ports-report.json
scripts/check_upstream.sh --strict --kernel /tmp/native-881-literal-ports.json
uv run python -m scripts.research.retiming_price_certificate \
    /tmp/native-881-literal-ports.json docs/research/881-constant-issue/target-880.json
```

Supply the reconstructed early-header packed tape as the source to reproduce the second row.
