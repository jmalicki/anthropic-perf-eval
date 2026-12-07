# Fixed S907 active-clock CP calendar

The 882-cycle witness search fixes the actual S907 instruction tuple and the 253 startup and drain issue dates from the archived S907 point. It uses source-derived windows and keeps middle issues in the point's middle band, but imposes no distance limit around the repaired guide. These endpoint and tuple restrictions make it a witness search, not a global feasibility test.

The CP model has 18,376 issue-clock variables, 98,188 source-projected active-to-active signed precedence spans, 18,376 unit intervals and five issue-capacity cumulatives. Its complete hint is the [capacity-feasible repaired guide](s907-guide.md), whose 304 violated projected spans are independently checked when building the model. The CP model omits scratch and other source constraints, so its feasibility alone cannot establish a native solution. If it finds dates, the driver independently checks all projected spans, capacities and fixed endpoints, then tries to extend the fixed modes and dates through every original source constraint. A full original assignment must still be replayed through the compiler.

The tuple has 10,495 ALU, 5,270 VALU, 1,655 LOAD, 95 STORE and 861 FLOW active issues. The actual source export has 71,133 variables and 345,127 constraints. The compact model SHA-256 is `625c454a329f0691666bba63bdcdcde5207d03598039ca9d48866d8a450eb348`; the original source SHA-256 is `2ba06456f1b1cc7217983e36f183c998bd617aa3e7bc210967681ce3330603a7`.

| Hint handling | Status | Deterministic units | Branches | Conflicts |
| --- | --- | ---: | ---: | ---: |
| Repair enabled, 10,000 hint conflicts | UNKNOWN | 8.000970 / 8 | 0 | 0 |
| Repair disabled, 10 hint conflicts | UNKNOWN | 8.000058 / 8 | 44,046 | 1,871 |
| Repair disabled, 10 hint conflicts | UNKNOWN | 64.000192 / 64 | 509,442 | 6,409 |

With repair enabled, the solver consumed the budget trying to repair the infeasible complete hint before it entered normal search. The matched arm with repair disabled reached normal search and recorded 38,855,097 integer propagations, but still found no calendar. The fresh 64-unit ordinary-hint run recorded 182,058,262 integer propagations and also found no calendar. No source extension ran. The first two arms share the same model digest, one worker, seed and budget; they change hint handling and its conflict limit together. These results do not exclude any 882-cycle solution, including the tested fixed tuple. [Repair receipt](s907-compact-hint-repair.json) · [ordinary-hint 8-unit receipt](s907-compact-ordinary-8.json) · [ordinary-hint 64-unit receipt](s907-compact-ordinary-64.json)

## Reproduce

```sh
study=docs/research/native-proof-strength
scratch=$(mktemp -d)
PYTHONPATH=packages/cpsat_lab:. uv run python scripts/build_slot.py run --slot S --who s907-compact --minutes 18 --purpose 'search fixed-tuple issue calendar' -- uv run python "$study/s907_compact_cp.py" --export "$scratch/run" --solve --dtime 8 --workers 1
```

`--no-repair` selects ordinary hint handling. The model is serialized before solving. The trial used Python OR-Tools 9.15.6755, one worker and seed zero. An export-only call omits `--solve` and does not require the solver slot.

Each invocation requires a new output directory. The model digest is computed from the in-memory model bytes sent to the archive; an extension checks and records the digest of its input dates and its exact fixed-source model before solving.
