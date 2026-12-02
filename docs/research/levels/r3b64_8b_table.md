# Historical Stage 1 pick run

Original pre-#345 export and solve. See the [matched Stage 1 arms](r3b64_table.md) for the control
and a fresh run on the reconstructed pick.

| Level | Step | vars | domain width | cons | intervals | choice literals | status | best | bound | dtime used | to best | to OPTIMAL | restrictions |
|---|---|---:|---:|---:|---:|---|---|---:|---:|---:|---:|---:|---|
| 4 | 8b. Stage 1 pick (FOLD+HR) on the packet-free 902 base, open model + certified LP floor 48 | 3216 | 1096213 | 12767 | 2411 | const_choice 19, cse_sub_active 8, select_choice 32, shift 195 | FEASIBLE | 51 | 48 | 30.865 | 25.976 |  | capacity_valu / capacity_load off (D); no checked symmetry, free lanes, no makespan rows (-) |
