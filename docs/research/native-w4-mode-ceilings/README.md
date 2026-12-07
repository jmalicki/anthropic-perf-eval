# Single-mode four-tick vector ceilings

No one of the native model's three ternary constant-site arms forces an extra lost vector slot in the first four ticks. Each of the nine single-arm conditions admits a checked projection assignment with 14 compulsory vector starts, the same as the all-mode upper bound. Therefore these single-site conditions supply no positive early-loss term for coupling to the terminal vector-loss budget. This is a statement about the startup projection: its witnesses do not establish any complete H882 schedule.

The source-bound builder discovers and checks the original exact-one rows at sites 28, 50 and 2167, verifies that their three choices each issue once at the same source clock on LOAD, FLOW or ALU respectively, and fixes only the selected arm. Every other source encoding and shift mode remains open. It maximizes compulsory VALU starts in the four-tick threshold relaxation from the [joint startup frontier](../native-w4-service-frontier/README.md), retaining its source choices, guarded precedence implications, per-engine capacities and previously proved weighted startup bounds. The native model SHA-256 is `2ba06456f1b1cc7217983e36f183c998bd617aa3e7bc210967681ce3330603a7`.

All nine arms returned OPTIMAL with upper bound 14 and a 14-start projection witness. Each used one worker, seed zero, linearization level two, a two-deterministic-unit budget and a 300-second wall-clock backstop. The consumed deterministic work was:

| Source site | LOAD | FLOW | ALU |
| --- | ---: | ---: | ---: |
| 28 | 0.438196 | 0.623577 | 0.427608 |
| 50 | 0.231602 | 0.257659 | 0.197532 |
| 2167 | 0.671389 | 0.126798 | 0.221131 |

The [receipt](receipt.json) includes each solver status, upper bound, branch counts, complete projected assignment and calendar. Independent [replay](replay.py) rebuilt each conditional model and checked every assignment and calendar, including the selected source arm.

## Observed joint patterns

The nine checked witnesses realize seven distinct triples of modes, ordered by sites 28, 50 and 2167. The independently checked 14-vector witness from the earlier frontier adds one more. These eight triples all admit 14 vector starts in the startup projection:

```text
(ALU, ALU, ALU)    (ALU, ALU, FLOW)   (ALU, ALU, LOAD)
(ALU, FLOW, ALU)   (FLOW, ALU, ALU)   (FLOW, LOAD, ALU)
(FLOW, LOAD, LOAD) (LOAD, ALU, ALU)
```

The source's complete 883 hint uses `(FLOW, LOAD, LOAD)`; the earlier frontier witness uses the same three modes and reaches 14. That source hint itself is a full 883 schedule, while the 14-start witness is only a startup projection. The [coverage receipt](coverage.json) enumerates the other 19 triples not observed in these initial witnesses. A [subsequent K=5 projection replay](k5-witnesses.md) covers all 27 triples at each of V₄ = 12, 13 and 14; it does not establish full native schedule feasibility. The coverage checker validates each witness and verifies the incumbent's three mode bits directly against the original hint.

## Reproduce

From the project root with OR-Tools installed, run the solve under shared solver slot S. Output must be a fresh non-existing directory whose parent exists; a 300-second wall-clock interruption is incomplete at its consumed deterministic time.

```sh
run=$(mktemp -d "${TMPDIR:-/tmp}/w4-modes.XXXXXX")
uv run python scripts/build_slot.py run --slot S --who w4-mode-ceilings --purpose 'Single-arm startup vector ceilings' --minutes 20 -- \
  uv run python docs/research/native-w4-mode-ceilings/study.py \
  docs/research/native-proof-strength/native-control.pb.gz "$run/solve" --budget 2
uv run python docs/research/native-w4-mode-ceilings/replay.py \
  docs/research/native-proof-strength/native-control.pb.gz docs/research/native-w4-mode-ceilings/receipt.json
uv run python docs/research/native-w4-mode-ceilings/coverage.py \
  docs/research/native-proof-strength/native-control.pb.gz docs/research/native-w4-mode-ceilings/receipt.json \
  docs/research/native-w4-service-frontier/frontier-receipt.json
uv run python -m pytest -q tests/test_native_w4_mode_ceilings.py
```

The replay checks recorded assignments, not the optimality proof itself. Rerun the bounded solves to reproduce their solver conclusions.
