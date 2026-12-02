# Historical r3b64 seed sensitivity

Five seeds per row at a budget of 30 deterministic units and four workers. These runs predate the
no-symmetry bucketed-row comparison. Rows 6 and 7 use the old checked-symmetry detector, so their
solver bounds describe those historical restricted models. The separately certified LP floor of
53 applies to the benchmark SSA graph. Status, total deterministic time, and time to OPTIMAL are
from seed 0. The incumbent and time to it show min/median and median respectively.

| Level | Step | vars | domain width | cons | intervals | choice literals | status | best | bound | dtime used | to best | to OPTIMAL | restrictions |
|---|---|---:|---:|---:|---:|---|---|---:|---:|---:|---:|---:|---|
| 5 | 3. + sorted/pinned lanes | 3307 | 1228814 | 15275 | 2506 | const_choice 18, const_choice_enc 14, cse_sub_active 8, select_choice 8, shift 200 | FEASIBLE | min 54 / med 54 (5 seeds) | 47 | 30.815 | 24.302 |  | energetic ASAP/ALAP (D)<br>sorted-pinned lanes (D) |
| 3 | 6. Historical bucketed rows with old checked symmetry | 3317 | 1233754 | 16228 | 2506 | const_choice 18, const_choice_enc 14, cse_sub_active 8, select_choice 8, shift 200 | FEASIBLE | min 54 / med 55 (5 seeds) | 49 | 30.328 | 19.367 |  | energetic ASAP/ALAP (D)<br>sorted-pinned lanes (D)<br>checked symmetry anchors (bug)<br>makespan rows (D) |
| 3 | 7. Historical LP-floor run with old checked symmetry | 3317 | 1233747 | 16228 | 2506 | const_choice 18, const_choice_enc 14, cse_sub_active 8, select_choice 8, shift 200 | FEASIBLE | min 54 / med 55 (5 seeds) | 53 | 30.444 | 7.863 |  | old checked symmetry anchors inherited (bug)<br>makespan >= 53 (D) |
