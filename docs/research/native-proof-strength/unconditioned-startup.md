# Unconditioned startup service at 882 cycles

The width-14 projection admits an integral point with 701 compulsory arithmetic lanes, ten above the 691 required. Its 125 ALU and 72 VALU starts fit with an actual six-plus-two vector drain, a single original mode tuple, and all five issue engines’ individual middle calendars. The freely chosen tuple has 907 scalar shifts and zero optional vector issues. Optimizing the startup service bound or adding the exact shared-clock rows to that relaxation cannot prove the native makespan exceeds 882. The middle calendar still violates source precedences.

## Service accounting and witness

The pinned source requires 52,655 compulsory lanes. At most 60 lanes fit per middle tick, and at most 64 fit in the final three ticks, by the [source-relative drain proof](global-service.md). A necessary test at width W is therefore 52,655 − 60(879 − W) − 64 = 60W − 149. For each selected optional vector, subtract eight from the compulsory startup score unless the vector issues in the startup itself. The source certifies all 323 optional vectors outside the final three ticks. The witness elects none.

The [previous 701-lane prefix](startup-service.md) elected 904 shifts and had three more middle VALUs than could fit. Choosing three later native shift bits, shift_6146, shift_6221 and shift_6224, exchanges three vectors for 24 scalar issues. The checker takes the original source with all choices open, caps makespan at 882, and builds the startup projection before evaluating the witness. It checks 195,642 original projection rows and 24,370 redundant strengthening rows. These include 462 shared-date equalities on 33 distinct native clocks. No search or LP run is needed.

The checker also fixes the witness choices and 253 actual endpoint issue dates, defers the other active jobs to the middle, and propagates all retained signed source difference edges including guarded choices. The feasible earliest-clock potential simultaneously supports the two endpoint calendars. Within the resulting individual clock windows, earliest-deadline-first assigns every middle issue an integer slot on its own engine.

| Engine | Startup, ticks 0–13 | Middle, ticks 14–878 | Middle capacity | Drain, ticks 879/880/881 |
| --- | ---: | ---: | ---: | --- |
| ALU | 125 | 10,370 | 10,380 | 0 / 0 / 0 |
| VALU | 72 | 5,190 | 5,190 | 6 / 2 / 0 |
| LOAD | 28 | 1,627 | 1,730 | 0 / 0 / 0 |
| FLOW | 14 | 847 | 865 | 0 / 0 / 0 |
| STORE | 0 | 89 | 1,730 | 2 / 2 / 2 |

All 18,376 active clocks are distinct. Their merged dates pass all five native issue capacities. The combiner relaxes joint middle precedence and scratch lifetime occupancy. There are 13,536 violated raw, active two-clock difference rows whose two ends are both active issue clocks. Of those, 13,506 connect different engines and 6,624 run from VALU to ALU. Row 1982 requires c864 at least one tick after c862. The calendar puts them at 47 and 349 respectively, a 303-cycle deficit. Changing only auxiliary values cannot repair this pair. This conflict applies to these particular middle dates.

The guidance fixture contains all 71,133 original coordinates, the 18,376 active issue IDs, all source binary IDs, and the indices of makespan and total shifts. Coordinates outside the issues, chosen modes and shift count come from the earlier projected donor. Raw replay of this complete guidance point records 74,935 violations, including scratch overload on 282 ticks. Its middle matchings and complete coordinates can be reused to test a different ordering.

## Full native controls and replay

Seven distinct verified 883-cycle assignments all have 124 compulsory lanes in W5 and 638 in W14. The stock and one late-shift assignment have 86 ALU and 69 VALU in W14. Five tick-8 shift donors have 94 ALU and 68 VALU. The check evaluates each complete assignment on every row of the original native model before counting.

Run from the repository root in the project OR-Tools environment.

```sh
study=docs/research/native-proof-strength
PYTHONPATH=packages/cpsat_lab:. python "$study/unconditioned_startup_service.py"
PYTHONPATH=packages/cpsat_lab:. python "$study/service_donor_census.py" \
  "$study/native-control.pb.gz" docs/research/native-middle-shifts/donor-905.json.gz
```

The first command reconstructs the integer projection, five middle matchings and original-coordinate guidance point, then compares both artifacts byte-for-byte after decompression. The second emits the seven full-assignment digests and their W1–W14 counts. [Projection and source replay](unconditioned-startup-report.json.gz) · [Original-coordinate guidance](unconditioned-startup-point.json.gz)

A further source replay finds one rational clock assignment satisfying all activated signed precedences and all five middle start-time sums simultaneously. [Middle start-time moments](middle-start-moments.md)

The same endpoint fixture supports capacity-feasible middle guides with fewer precedence conflicts. [S907 issue-date replay](s907-guide.md)
