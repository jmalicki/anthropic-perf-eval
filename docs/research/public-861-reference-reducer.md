# Executable reference slices of public 861

The reducer accepts the instruction archive as an external input and verifies
its pinned instruction digest. It runs the frozen donor and checks the full
graded Values vector on each seed. It then emits a reduced instruction stream,
its boundary, and a word-level dependency graph for each execution.

| Selection | Frozen donor PCs | Observations | Retained slots across seeds 0–23 |
| --- | --- | --- | ---: |
| `d5-d6-group0` | 84–92 | Eight D6 hash-input words, the eight PC91 following-owner memory words, and the committed frame of the selected route stores | 17 |
| `d5-d6-group1-tail` | 97–99 | Eight D6 hash-input words | 2–4 |

The group 0 preset keeps the selector, the twelve route stores from the
[#198 coverage study](public-861-child-slice.md), the PC91 reload and successor
store, and the PC92 XOR. A load that supplies part of the successor's payload
is also inside this cut. Across the 24 cases the live-ins are 70 physical
scratch words and eight memory words, including the address table and flags
already computed at entry. The PC91 load reads the pre-bundle bank. The PC91
store produces the next bank versions, eight of which are exported as the
following-owner observation.

The group 1 preset changes the lane group and boundary. Its PC98 reload and
PC99 XOR survive in all 24 cases. The zero, one, or two earlier retained
stores depend on which addresses supplied the reload. Both presets compare
the eight observed scratch outputs with the corresponding lane group's
reference `val xor node_val` at round six. The depth labels describe the
selected semantic boundary. The warm live-ins determine which setup work is
included in each physical cut.

The [two-group D5→D7 replay](public-861-owner-replay.md) extends this cut to
the later successor reads and checks a shared logical output frame.

## Reproduce

Use the [archive procedure](public-kernels/README.md) to supply the tape.
Generate both artifacts and replay them with no tape argument.

```sh
tape=/path/to/861.kernel.json
uv run python -m scripts.research.public_reference_reducer reduce "$tape" \
  --preset d5-d6-group0 --output /tmp/861-group0.json \
  --seeds $(seq 0 23)
uv run python -m scripts.research.public_reference_reducer reduce "$tape" \
  --group 1 --depths 5 6 --pcs 97 99 \
  --observe hash-input:scratch:162:8 --reference-mix hash-input \
  --output /tmp/861-group1.json --seeds $(seq 0 23)
uv run python -m scripts.research.public_reference_reducer replay /tmp/861-group0.json
uv run python -m scripts.research.public_reference_reducer replay /tmp/861-group1.json
```

A custom selection names the lane group, benchmark round interval, physical
entry and exit PCs, and one or more observations. The cut starts before the
first execution of the entry PC and ends after the first subsequent execution
of the exit PC, including a single bundle when the PCs are equal. A scratch
or memory observer uses `NAME:SPACE:ADDRESS:WIDTH` and reads the named words
at exit. A store observer uses `NAME:store:PC:SLOT` and reads at exit from
the addresses touched by that store in this case. A repeated
`--preserve-store PC:SLOT` also roots those store instructions and observes
the union of their footprints at exit as `store-frame`. If a PC can execute
more than once inside the cut, use an unambiguous store locator within a
narrower cut. Optional `--reference-mix NAME` checks the named eight-word
observation against the selected group's frozen pre-hash XOR at the ending
round. Custom observers use explicit physical locations.

## Artifact and evidence

- `cases[].kernel.instrs` uses frozen ISA bundles. The guarded replay runner
  restores declared live-ins, executes the reduced bundles with the frozen
  machine, and checks the recorded control path, retained memory addresses,
  and live-out values.
- `cases[].dag.ops` gives the dynamic step ordinal, original PC, engine,
  zero-based slot, and read and write versions of every retained slot.
  Reads identify the last writer that committed before the bundle.
  Vectors are kept as complete slots, with each physical word tracked in
  provenance. For selects both scratch operands are tracked.
- `cases[].dag.edges` gives inter-bundle RAW and physical WAW edges at
  latency 1, WAR edges at latency 0, and dependencies on executed transfers
  at latency 1. Word edges identify their scratch or memory space and
  address. `dag.resources` gives capacity per engine per issue cycle.
- `cases[].dag.issue_constraints` records intra-bundle hazards separately
  so the graph remains acyclic even when two slots both read the other's
  pre-bundle destination. A WAR constraint means the reader issues before
  or with the writer. A WAW with `ordered_if_coissued` means writes
  committed in one bundle must preserve the original slot order. A physical
  rescheduler should enforce both edge sets, engine capacities, and the
  case's footprints.
- `cases[].dag.boundary` contains concrete live-in and live-out words with
  source provenance. An input's writer can precede the cut, and a null
  writer denotes untouched initial state. The frame specifies the concrete
  memory outputs observed for that case.
- Each case is evidence from one seeded frozen execution. Extraction checks
  each retained operation's entering operand values against that donor
  before checking the live-outs. A matching dependency across seeds still
  has sampled scope. The guarded runner checks the supplied execution and
  establishes no cross-input equivalence or universal alias rule.

Run the synthetic old-value, branch and write-order regressions with
`uv run pytest -q tests/test_public_reference_reducer.py`.
