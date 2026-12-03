# Scalar FLOW selects on fixed compiler calendars

Some `vselect` instructions take both arms from sixteen scalar `x + 0` copies, each read only by that select. Eight scalar FLOW selects can read the original arm values directly. Each selected package saves sixteen ALU issues and adds seven FLOW issues after refunding the removed vector select's FLOW tick. This is a trade in the instruction mix. The fixed-calendar test leaves the issue ticks of all unrelated operations unchanged. Only rows that already advance the simulator can receive scalar FLOW issues. A row with an empty engine list still advances the simulator, including after the rewrite removes its last issue.

## One-port model

Each scalar lane has an inclusive release and deadline. A package either activates all of its lanes and refunds its old FLOW tick, or keeps the original issue. The time-indexed reference uses an issue literal for each possible lane tick. The [projected model](../../scripts/research/one_port_packages.py) keeps just one selection variable per package.

For any interval of ticks, count each selected package's lanes whose entire windows lie inside that interval. Subtract one if the package refunds a tick inside the interval. Their sum must fit the original vacancies in the interval. The refund may supply a lane from another package. A package with an empty lane window is disabled.

For fixed selections, these are Hall's matching inequalities specialized to consecutive integer windows. Any set of lanes with too few available ticks has a union of windows made up of disjoint intervals. Each lane belongs to one interval, so one interval must itself be overloaded. It suffices to test intervals whose endpoints are lane releases and deadlines since tightening to the outer endpoints of the counted lanes cannot add vacancies. After CP-SAT chooses the packages, assigning the earliest-deadline ready lane at each free tick produces the calendar. An exchange with the first tick of any feasible assignment preserves feasibility and justifies that choice.

## Compiler results

The native ancestor-packet experiment supplied the `fused` 915-cycle and `select` 906-cycle tapes. Both formulations used one CP-SAT worker and a requested four deterministic units per solve on OR-Tools 9.15.6755. The reported work is the solver's consumed deterministic time. CP-SAT can cross the configured limit before its next budget check.

| Source | Time-indexed selection / bound | Time-indexed work | Hall selection / bound | Hall work | ALU removed | FLOW added | Executed cycles |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Fused 915 | 10 / 24 | 4.01192456 | 10 / 10 | 0.000008598 | 160 | 70 | 915 |
| Select 906 | 0 / 38 | 4.00011233 | 1 / 1 | 0.000000010 | 16 | 7 | 906 |

These rows use producer-ready and consumer-deadline windows that allow scratch reassignment. Both formulations proved zero packages under the narrower windows that keep each reaching version at its original scratch address. The selected version windows still require physical checks. The client checked every reaching scratch value after inserting the lanes, repacked the resulting versions into 1,536 words, and proved final memory and all 512 written words equal under both benchmark headers. Both materialized tapes passed the strict upstream grader and preserve their original cycle counts. A later scheduling pass can place the reduced arithmetic work.

The same reaching-definition screen found zero exclusive-copy packages on the [native 883-cycle reserve source](882-affine-flow/parent-883.kernel.json.gz) and the [pinned 881-cycle physical calendar](881-constant-issue/README.md). These two tapes yielded no rewrites with this pattern.

## Reproduction

Use the [scalar select client](../../scripts/research/scalar_select_calendar.py) on a straight-line `--save-kernel` tape. It leaves the input file in place and writes its original instructions to the requested output if materialization is blocked. The report records the selected source operation IDs and the EDF calendar for every solve.

```sh
uv run python scripts/build_slot.py run --slot S --who scalar-flow-select \
  --purpose "Compare matched one-port package models" --minutes 5 -- \
  uv run python -m scripts.research.scalar_select_calendar KERNEL.json \
  --scratch both --formulation both --deterministic-time 4 --out /tmp/scalar-select-lowered.json
```

The native generator used `scripts.research.ancestor_packet` with `--mode fused` and `--mode select` in the ancestor-packet experiment. The raw source JSON SHA-256 values for these measurements were `652dfecc8314e221fbaff34c7d68a619bcf7e3622a3fe275c7ec04550d9dda90` and `ba970a854f1138525cd64679993c85ff7cefab54b850eb6954a7cb5222922ed2`, respectively.
