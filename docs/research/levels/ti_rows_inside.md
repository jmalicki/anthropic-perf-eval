# Time-indexed rows inside the CP-SAT model vs the static floor vs the TI IP alone

Historical experiment. These numbers predate the corrected two-cycle FMA slot timing in
#335 and use the former time-indexed formulation. The recorded optimization statuses
describe those formulations. The corrected r3b64 floor is in the
[main comparison](r3b64_table.md).

Budget 30 dtime, 4 workers, interleaved, model hint, one run each (`scripts/research/ti_rows_compare.py`). Floors:
time-indexed LP with the multiply-add latency (#335), exact certificate at floor - 1. Rows: `ti_rows_in_model.py`,
issue literals cut at the hint's makespan (schedules no longer than the hint; cannot change an optimality proof).
The saved TI-only runs do not record consumed deterministic time. Dashes mark that missing data.
The historical static-floor export uses the checked-symmetry detector from before #342. The
solver statuses apply to those exports. The added time-indexed rows are D-argued, and on r3b40's proved optimum 0 of 23,064 added rows are violated.

| Instance | arm | vars | constraints | first bound | status | best | bound | dtime used | to best (dtime) | to OPTIMAL (dtime) |
|---|---|---:|---:|---:|---|---:|---:|---:|---:|---:|
| r3b40 (G=5, opt 42, floor 41) | static floor | 2,137 | 9,720 | 41 | OPTIMAL | 42 | 42 | 20.1 | 16.9 | 20.1 |
| | rows inside, no floor | 19,343 | 32,784 | 39 | FEASIBLE | 43 | **41** | 30.0 | 29.8 | |
| | rows inside + floor | 19,343 | 32,784 | 41 | FEASIBLE | 43 | 41 | 30.1 | 29.9 | |
| | TI IP alone | | | | **OPTIMAL** | 42 | 42 | — | | |
| r3b64 (G=8, best 54, floor 53) | static floor | 3,307 | 15,279 | 53 | FEASIBLE | 54 | 53 | 30.6 | 24.1 | |
| | rows inside, no floor | 61,273 | 90,505 | 46 | FEASIBLE | 57 | 47 | 41.8 | 6.7 | |
| | rows inside + floor | 61,273 | 90,505 | 53 | FEASIBLE | 57 | 53 | 40.7 | 6.7 | |
| | TI IP alone | | | | FEASIBLE | 54 | 53 | — | | |

- G=5: with the rows inside, CP-SAT's own bound reaches the certified 41 without being told (root 39, then 41), but
  the 9x larger model searches worse (43, no proof). The TI IP alone proves 42 optimal for the historical relaxation.
- G=8: the rows inside do not reach 53 on their own (root 46, 47 at the end), and the model is 18x larger.
  The TI IP alone stays at 54/53, like the full model.
- So: the time-indexed bound pays as a precomputed floor (#319/#335) and as a separate IP (a proof for the
  relaxation at small G), not as rows inside the interval model. linearization_level and the makespan interval
  were not varied here.
