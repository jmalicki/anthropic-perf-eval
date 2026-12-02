# Time-indexed relaxation IP to optimality as a floor (r3, G = 1..8)

Historical experiment. These numbers predate the corrected two-cycle FMA slot timing in
#335 and use the former time-indexed formulation. The recorded optimization statuses
describe those formulations. The corrected r3b64 floor is in the
[main comparison](r3b64_table.md).

Budget 60 dtime, 4 workers, horizon = greedy makespan, IP floor starts at the certified LP floor (FMA latency). One run each. scripts/research/ti_ip_sweep.py; what the relaxation omits is in its docstring.

| instance | ops | LP floor | TI IP status | TI IP opt / bound | dtime used | wall | full model |
|---|---:|---:|---|---|---:|---:|---|
| G1 | 110 | 39 | OPTIMAL | 39.0 / 39.0 | 0.152 | 0.1 | 39 |
| G2 | 156 | 40 | OPTIMAL | 40.0 / 40.0 | 0.287 | 0.1 | 40 |
| G3 | 201 | 40 | OPTIMAL | 40.0 / 40.0 | 0.802 | 0.4 | 40 |
| G4 | 247 | 41 | OPTIMAL | 41.0 / 41.0 | 3.049 | 3.0 | 41 |
| G5 | 293 | 41 | OPTIMAL | 42.0 / 42.0 | 17.109 | 8.1 | 42 |
| G6 | 339 | 43 | FEASIBLE | 44.0 / 43.0 | 61.263 | 32.2 | 43-45 |
| G7 | 385 | 48 | FEASIBLE | 49.0 / 48.0 | 60.036 | 44.5 | 48-49 |
| G8 | 431 | 53 | FEASIBLE | 54.0 / 53.0 | 61.439 | 36.8 | 53-54 |

- G=1..5: the IP proves the relaxation's optimum in 0.1-17 dtime and it equals the full model's proved optimum; at G=5 it is one above the LP floor (42 vs 41), the floor the full model needs 20 dtime to reach.
- G=6..8: the solver reached the 60-unit budget. Its incumbents (44, 49, 54) equal or beat the full model's best (45, 49, 54) and its bounds stay at the LP floor. These solves leave open whether additional search on the same relaxation would close the gaps.
