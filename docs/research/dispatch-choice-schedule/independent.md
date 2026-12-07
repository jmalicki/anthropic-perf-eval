# Independent coefficient-classifier control

This separate finite-control workload exercises private-word promotion. A
64-way physical switch selects two scalar coefficients; a common consumer
computes `x * coefficient0 + coefficient1` modulo 2³². The original case
writes two private memory words and reloads them. The alternative is generated
by `promote_private_words`: each case copies the selected coefficients to
fresh scratch words, and the same consumer reads those words directly.

The entry contract supplies the switch target, `x`, all 128 coefficient
words, two private addresses, and scratch zero. It does not charge for
constructing the switch target or loading its coefficient table. The two
private memory words may change in the original; all other memory is protected.
The promoted arm does not write them. Each executed path includes both
physical jumps. Excluding independent background work, dynamic issue counts
are original: 2 ALU, 2 LOAD, 2 STORE, 2 FLOW; promoted: 4 ALU, 0 LOAD,
0 STORE, 2 FLOW. Neither uses VALU.

The generic scheduler compares fixed original, fixed promoted and open choice
with the same common background, one worker, seed zero and one deterministic
unit per arm. Every result below is OPTIMAL with a matching bound. The
independent `window_floor` gives the same bound, so the archived result can be
checked without solving.

| Background | Original | Promoted | Open |
| --- | ---: | ---: | --- |
| None | 5 | 4 | 4, promoted |
| 58 compulsory ALU issues | 5 | 6 | 5, original |

The pressure case has 60 ALU issues for original versus 62 for promoted;
12 ALU slots per tick give respective capacity floors of five and six. The
quiet case exposes the original's store/reload dependence, while the promoted
scratch copies feed the consumer one tick sooner. This is a small independent
control, not a claim about a full benchmark kernel.

For each of the six calendars the checker independently validates source
scratch and memory dependencies, the entry deadline and issue capacities,
materializes the actual case families, and runs all 64 cases for two input seeds on both local and
frozen machines: 1,536 physical executions in total. It checks both coefficient
scratch words, the arithmetic result, the common ALU outputs, the cycle count
and every non-private memory word. Source fingerprints, exact calendars and
solver receipts are in [independent.json](independent.json). `--verify` rechecks
those calendars, the source-derived lower bounds and physical executions
without running a solver. Tests invoke that check in a child process to keep
OR-Tools out of the pytest parent.

```sh
python scripts/research/dispatch_independent.py --verify docs/research/dispatch-choice-schedule/independent.json
python -m pytest -q tests/test_dispatch_independent.py
python scripts/build_slot.py run --slot S --who independent-classifier --minutes 5 \
  --purpose 'Schedule independent coefficient classifier' -- \
  python scripts/research/dispatch_independent.py --out "$NEW_RECEIPT"
```

`NEW_RECEIPT` must be a fresh path. The source uses only this explicit entry
contract; it assumes no benchmark-specific memory layout or path.
