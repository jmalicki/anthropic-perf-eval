# 883 cycles with reserved vector issue slots

The [883 emission plan](../studies/stage1-graded-883-plan.json) applies the existing `reserve` shift policy to the [late-CSE native 884 recipe](late-packet-setup-sharing.md). This is the single scheduling change relative to that control. `reserve` considers proactively placing a shiftable VALU operation on scalar ALU when pending operations that require VALU can fill the remaining vector slots. The same compiler transforms, packet records, registered address forms and greedy group settings feed both runs.

The initial build at `7a285575294a471f9da9031d98119a4e8e4cd4b4` and the clean rebuild at `69d9200db59b757074d561a6d197ea518db81ed9` produced the same instruction digest `4e516339101725ec6fa7b4a3c2cc04078d66dafed8fa561fd97e6b31813f612b`.

| Plan | Cycles | ALU | VALU | Arithmetic lanes | LOAD | FLOW | STORE | Peak scratch words |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Late-CSE control | 884 | 10,431 | 5,278 | 52,655 | 1,656 | 860 | 95 | 1,216 |
| Reserve | 883 | 10,471 | 5,273 | 52,655 | 1,655 | 861 | 95 | 1,224 |

The reserve tape passes symbolic machine dataflow, strict vendored correctness and speed tests, and frame-preserving checks on both the frozen seven-word and local eight-word headers. Both layouts replay at 883 cycles for seeds 123 and 9241. Temporal SSA equivalence against the late-CSE control proves the final values and protected memory on both layouts with zero SMT queries. Arithmetic work remains 995 lanes above the raw issue capacity of an 861-cycle schedule.

The CI pin checks the instruction and saved-kernel digests, resource counts, symbolic machine dataflow, strict frozen grading and both memory frames. To reproduce it locally after installing the project environment, run the release build and pinned test in a build slot.

```sh
uv run python scripts/build_slot.py run --slot any-build --who reserve-pin \
    --purpose 'reproduce the 883 native tape' --minutes 8 -- sh -c '
        ./scripts/build_scheduler_rs.sh --release &&
        uv run pytest -m ci_only tests/test_891_incumbent_pin.py -k 883
    '
```

To retain the tape and SSA dump, build the pinned plan with its own greedy settings and the recorded 32-site address encoding.

```sh
uv run python scripts/build_slot.py run --slot any-build --who reserve-replay \
    --purpose 'export the 883 native tape' --minutes 2 -- \
    uv run python -m scripts.research.greedy_neighbourhood \
    --plan docs/studies/stage1-graded-883-plan.json --control-only \
    --only plan/justify10 --out artifacts/native-883
```
