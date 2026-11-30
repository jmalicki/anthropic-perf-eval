# Acceptance harness for the count-bounds slice

`solver/count_bounds/{oracle,acceptance,replay}.py`, tests in `tests/acceptance/`
(`uv run pytest tests/acceptance`; the iso4 cases are `deep`).

For one choice instance the harness solves every assignment of alternatives to sites exactly
(`oracle.exhaustive`), then checks:

- **O**: unrestricted Stage 2 has the oracle's optimum and the same set of optimal assignments.
- **A**: for U from the greedy and from the exact scheduler, every optimal assignment satisfies the
  Stage 1 certificate (ties included).
- **B**: the Stage 2 selection with the certificate folded in is OPTIMAL at the oracle value,
  validates against the original instance, is in the oracle's optimal set, and the reduced model's
  optimal set equals the oracle's.
- **C**: a materialised kernel replays (simulator on both header layouts, two seeds, then
  `verification.kernel_dataflow`).

A producer is `Producer(name, instance, materialise=None, uppers=...)`; register it in
`tests/acceptance/producers.py`.

## What the oracle does not check independently

- It shares the instance format and its reading (`validate.required`), `validate`, and the scratch
  rule (rectangles in time x address under `NoOverlap2D`, lifetime `[write, max(last read, write+1))`)
  with Stage 2. A bug in those is common to both.
- It differs in formulation: time-indexed slots and precedences, no encoding literals or optional
  intervals. It reproduces the study oracle's stored optima on adv_correlated and iso4, a different
  program.
- The Python instance model is not the Rust CP-SAT model. A disagreement between the oracle and a
  forced Rust run is reported with the model features that differ, not as a pass or fail of either.
