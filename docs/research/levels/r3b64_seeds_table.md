# Historical r3b64 seed sensitivity

Five seeds per row at a budget of 30 deterministic units and four workers. These runs predate the
no-symmetry bucketed-row comparison. Rows 6 and 7 use the old checked-symmetry detector, so their
solver bounds describe those historical restricted models. The separately certified LP floor of
53 applies to the benchmark SSA graph. The incumbent shows the minimum and median, the bound
shows the maximum, and times are medians over completed runs with the corresponding measurement.

| Level | Step | vars | domain width | cons | intervals | choice literals | status | best | bound | dtime used | to best (dtime) | to OPTIMAL (dtime) | restrictions |
|---|---|---:|---:|---:|---:|---|---|---:|---:|---:|---:|---:|---|
| 5 | 3. + sorted/pinned lanes | 3307 | 1228814 | 15275 | 2506 | const_choice 18, const_choice_enc 14, cse_sub_active 8, select_choice 8, shift 200 | 5/5 complete, 0 OPTIMAL | min 54 / med 54 | 47 | 30.78 | 24.302 |  | energetic ASAP/ALAP (D)<br>sorted-pinned lanes (D) |
| 3 | 6. Historical bucketed rows with old checked symmetry | 3317 | 1233754 | 16228 | 2506 | const_choice 18, const_choice_enc 14, cse_sub_active 8, select_choice 8, shift 200 | 5/5 complete, 0 OPTIMAL | min 54 / med 55 | 49 | 30.421 | 19.367 |  | energetic ASAP/ALAP (D)<br>sorted-pinned lanes (D)<br>checked symmetry anchors (bug)<br>makespan rows (D) |
| 3 | 7. Historical LP-floor run with old checked symmetry | 3317 | 1233747 | 16228 | 2506 | const_choice 18, const_choice_enc 14, cse_sub_active 8, select_choice 8, shift 200 | 5/5 complete, 0 OPTIMAL | min 54 / med 55 | 53 | 31.086 | 7.863 |  | old checked symmetry anchors inherited (bug)<br>makespan >= 53 (D) |
