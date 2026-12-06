# The first central window obstruction in the native K5 guide

The [joined startup and drain calendars](k5-reverse.md#common-startup-and-drain-modes)
fit their local projections and all 588 shared source guards. They cannot
extend to 882 cycles in the [original source model](../native-proof-strength/native-control.pb.gz).
The obstruction already appears at **tick 7**, immediately after the
observed seven-tick startup. This certifies an exclusion for those observed
startup events. The native optimum still lies in **[882, 883]**. The
[owner-free count follow-up](startup-count-windows.md) tests broader
startup circumstances on the same original solver export.

## The startup events alone suffice

Keep the **106 positive startup issue events** and the **29 original mode
values required for those events to be present**. Leave every other
instruction choice, every tail date and the total shift count free. The
two shared subtract issues at tick 5 activate different source producer
groups. The original clauses require at least one distinct FMA in each
group, so their total optional cost is at least four vector issues.

The source needs 52,655 compulsory arithmetic lanes and at least 32 more
for those optional vectors. Its last three ticks can serve at most 64
counted lanes. Each other tick supplies at most 12 scalar issues and six
eight-lane vector issues. Conservation thus requires the following startup
service at horizon 882.

| Startup window | Upper bound after keeping the positive events | Required lanes |
| --- | ---: | ---: |
| [0, 8) | 356 | 363 |
| [0, 9) | 416 | 423 |
| [0, 10) | 476 | 483 |

Negative membership in the archived startup calendar is free. The
relaxation permits additional endpoint issues whenever its slot and
source window rules allow them. Arithmetic outside the weighted demand
can still count toward the measured upper bound, which weakens the
exclusion.

A deletion pass grouped the observed arithmetic issues by engine and date.
The checked [reduced support](central-reduced-startup.json) uses 32
positive events and their 19 required guards.

| Retained resource | Issue events |
| --- | --- |
| LOAD | Both slots on ticks 0–5 |
| FLOW | One slot on ticks 0–5 |
| VALU | Both shared subtracts on tick 5 |
| ALU | All twelve scalar issues on tick 6 |

With only these events pinned, the eight-tick weighted upper bound
is 357. The two subtracts still imply at least four optional vector
issues, so the source still requires 363 lanes. The static replay checks
that every retained event came from the observed calendar and recomputes
both sides of the contradiction. The matched solver comparison below
uses the original 106-event branch.

## Source timing and capacity separation

A pinned issue occupying the last available slot on an engine forbids
additional issues of that engine on that date. The checker trims each
unconditionally active interval's first or last possible issue date
accordingly, then closes the original signed clock dependencies again.
For two complementary native intervals sharing a clock, it takes the
weaker bound across their available arms. Anything still unknown stays
free. This updates 238 issue-clock hulls using just the positive startup
events and their required modes.

The separator routes weighted work from original intervals to eligible
engine dates. A fixed vector issue contributes eight lane units. An
unresolved native shift supplies eight units, one from each of its
distinct scalar lanes or the complementary vector interval. Each unit
can independently use either of its source-supported engine windows.
This drops the requirement that all eight units agree on the mode or
that vector units issue together, so a native schedule always maps to
a legal flow. Prefix maximization also admits unresolved extra eligible
arithmetic independently. LOAD, FLOW and STORE clocks still participate
in source timing and the saturation propagation.

The exact integral flow has a compact interval representation. The
checker recovers the union of engine slots on the minimum cut and
independently recounts the available capacity and confined work from the
original window supports. Timestamps in the receipts are half-open.
The 883-cycle native assignment passes all original constraints and
routes all 55,266 weighted engine units. An independent exhaustive matcher
checks 512 small integral calendar instances, including a two-engine
overload and its one-slot escape.

## Central windows under stronger endpoint premises

For comparison, keep both observed endpoint calendars and the related
919 source guards. The separation succeeds under either interpretation
of the endpoint issue calendars.

| Additional premise | ALU window | VALU window | Confined lanes | Capacity | Deficit |
| --- | --- | --- | ---: | ---: | ---: |
| Exact endpoint memberships | [8, 872) | [10, 872) | 51,828 | 51,744 | 84 |
| Positive endpoint issues only | [7, 872) | [9, 872) | 51,852 | 51,804 | 48 |

The strongest scratch compulsory part under the exact endpoint calendar is
324 words at tick 871, below the 1,535-word source limit. The sampled
scratch energy checks also survive. This leaves joint scratch scheduling
open for other endpoint calendars.

## Matched full-model branch decision

Both arms keep all original constraints of the [13-row composite](../native-proof-strength/composite-decision.md).
They impose the same 882 horizon and the same 106 positive startup
events. The two distinct issued subtracts supply the lower bound of four
optional issues, so the query adds no explicit optional-count row.
The second arm gives CP-SAT the contradiction derived independently by
the Hall check.

| Formulation | Status | Deterministic units | Branches | Conflicts |
| --- | --- | ---: | ---: | ---: |
| Composite with startup events | UNKNOWN | 2.050348 | 8,170 | 6 |
| Same query plus checked branch exclusion | INFEASIBLE | 0 | 0 | 0 |

The candidate can reject this conjunction at presolve because the
computed service upper bound is already below the necessary workload.
The comparison measures transport of the external certificate into the
specific query. It does not measure unrestricted proof time.
[Full decision receipt](central-decision-receipt.jsonl) ·
[Window and scratch receipt](central-window-receipt.jsonl)

## Reproduction

Use the project OR-Tools environment. The graph runs use exact integer
capacities and no CP-SAT search. The separate matched branch solve uses
one worker, seed zero and two deterministic units per arm.

```sh
study=docs/research/native-suffix-projection
export PYTHONPATH=packages/cpsat_lab:.
python "$study/central_windows.py"
python -m pytest -q tests/test_native_central_hall.py
python "$study/central_decision.py" --positive-only --minimum-k 0 --check-only \
  --support "$study/central-reduced-startup.json"
python -m scripts.build_slot run --slot S --who exact883-startup-hall --minutes 6 \
  --purpose 'Compare the checked startup branch exclusion' -- \
  python "$study/central_decision.py" --positive-only --minimum-k 0 --budget 2
```
