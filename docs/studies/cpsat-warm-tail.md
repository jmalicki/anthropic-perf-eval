# CP-SAT tail repair from a feasible compiler schedule

CP-SAT improved its own 921-cycle schedule to **920 cycles** when it retained a
complete feasible assignment while rescheduling the last 128 cycles. Both
schedules descend from the 922-cycle native greedy input. The original model
has 71,148 variables and 376,355 constraints. The solver received no schedule
from the independent 886-, 885- or 884-cycle starts.

The 920 assignment passes all original constraints and reconstructs a native
instruction tape with SHA-256
`d6322fcea935e20e1e0ec00629d197f315ea618e4814a8ee866f9daa9872a26c`.
It takes 920 cycles on the strict upstream grader, preserves the frozen memory
frame, and has a reported peak of 1,104 scratch words. Sampled replay also
passes on both layouts for seeds 123 and 9241. The native 884 incumbent is
still better.

## What changed in the solve

The existing compression strategy translates a suffix one cycle earlier,
requires an improvement, and hints the fixed operations. The new `warm-tail`
strategy chooses a window ending at the current makespan. Operations whose
issue times intersect the window can move or change implementation. Outside
the window, prescribed operation values keep their incumbent times and modes.
The full resource, precedence and liveness constraints are present. Zero
translation lets the complete incumbent, including its auxiliary variables,
remain feasible. CP-SAT minimizes the original makespan from there.

For each new incumbent, the strategy starts with the requested window width.
If it does not improve, it tries twice and then four times the width, clipped
to the schedule. The standard full-model budget reserve still applies. Bounds
obtained in a restricted window pertain only to that window.

We tested three variants on the same 1,173 movable operations. The two arms
with a 921 upper bound have identical variable domains and constraints.
The difference is which values they supply as hints. The original fixed hint
only covers operations held outside the window. All runs used OR-Tools
9.15.6755, one interleaved worker and seed 1.

| Makespan limit | Hint | Requested deterministic units | Consumed | Result | Window bound | Branches |
| ---: | --- | ---: | ---: | --- | ---: | ---: |
| 920 | Fixed operations | 2.4 | 4.576848 | UNKNOWN | 901 | 7,366 |
| 921 | Fixed operations | 2.4 | 2.400276 | UNKNOWN | 901 | 7,146 |
| 921 | Complete feasible 921 | 2.4 | 3.486594 | FEASIBLE 920 | 902 | 11,675 |
| 921 | Fixed operations | 4 | 4.093091 | UNKNOWN | 901 | 7,366 |
| 921 | Complete feasible 921 | 4 | 5.796870 | FEASIBLE 920 | 907 | 11,675 |

CP-SAT changed 91 primary operation times between the supplied 921 schedule
and the returned 920 schedule. The two completions at target budgets 2.4 and 4
both improved the start. The consumed column gives actual work, including any overshoot of the
configured deterministic limit. Its solution callback reported identical
deterministic times for the initial hint and the later 920 witness in the
2.4-unit run, despite reporting 0 and 11,675 branches. We use the completed
run's work for comparison.

On this same tail, fixing every issue-interval presence to its 921 value
gave UNKNOWN with zero branches for both the strict and fully hinted arms
at approximately 2.4 deterministic units. Further warm-started runs from
920 with widths 128 and 256 retained 920 after 2.553872 and 2.401311 units.
Starting separately from 884, the driver tried widths 128, 256 and 512,
consumed 6.028290 units in total, and retained 884.

## Reproduction

Build the native model with zero greedy justification passes at `188b1f3e`
following [the original export instructions](https://github.com/jmalicki/anthropic-perf-eval/pull/382).
Use [the weak-start control](https://github.com/jmalicki/anthropic-perf-eval/pull/386)
to obtain the 921 vector. Replace the original proto's hint using `with_hint`
from `scripts.research.cpsat_incumbent_neighborhood` to produce `own-921.pb`.
The expected binary SHA-256 is
`900745ed42e3ed8814f7e9a167e35a9c4dd578db0af6aa2363354e032c6bc83c`.

```sh
python scripts/build_slot.py run --slot S --who warm-tail --purpose "921 tail repair" --minutes 5 -- \
  python -m scripts.research.cpsat_incumbent_neighborhood own-921.pb \
  --strategy warm-tail --span 128 --slice-time 2.4 --deterministic-time 2.4 \
  --full-fraction 0 --target 920 --out warm-tail-result
```

For independent replay without repeating the search, the
[920 witness](cpsat-warm-tail-920.json) supplies replacement values keyed by
variable index against the original 922 hint. Reconstruct it as follows.

```python
import hashlib
import json
from pathlib import Path

from ortools.sat import cp_model_pb2
from scripts.research.cpsat_incumbent_neighborhood import hint_values

raw = Path("justify-0.pb").read_bytes()
receipt = json.loads(Path("docs/studies/cpsat-warm-tail-920.json").read_text())
assert hashlib.sha256(raw).hexdigest() == receipt["weak_model_sha256"]
values = hint_values(cp_model_pb2.CpModelProto.FromString(raw))
for index, value in receipt["weak_hint_replacements_for_920"].items():
    values[int(index)] = value
vector = json.dumps(values, separators=(",", ":")).encode()
assert hashlib.sha256(vector).hexdigest() == receipt["result_920_vector_sha256"]
Path("solution.json").write_bytes(vector)
```

Point `CPSAT_REPLAY_DIR` at a directory containing the unmodified
`justify-0.pb` as `model.pb` and the reconstructed `solution.json`. Build
with the same native recipe and run `scripts/check_upstream.sh --strict` on
the reconstructed kernel.
