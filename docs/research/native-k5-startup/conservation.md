# K5 time-indicator conservation

The [conservation comparison](conservation.py) adds rows implied by the original projection's Boolean issue definition. For issue indicator `y[t]`, threshold `L[t] = (clock <= t)` and presence `p`, that definition is `y[t] = L[t] and not L[t-1] and p`. The candidate explicitly adds `y[t] <= L[t] - L[t-1]`, plus an interval sum bounded by the difference between endpoint thresholds and by `p`. Monotone thresholds make the differences telescope. The helper checks nonnegative issue-clock bounds and contiguous retained windows; it reconstructs clipped threshold constants and positive or negative presence literals exactly as the projection does. A small Z3 check covers these cases, and the archived W6 witness independently satisfies every candidate row.

Both arms use OR-Tools 9.15.6755, one worker, seed zero, linearization level 2 and 12 deterministic units. The W6 arms use the archived W5 hint; W7 uses W6. Both keep the original weighted floor and have no nested or split floors. Any found assignment is checked against both the arm that returned it and the original projection. `OPTIMAL` here means a witness for the objective-free projection, not an optimal native schedule.

| Width | Original projection | Conservation rows | Branches, original / conservation |
| --- | --- | --- | --- |
| 6 | OPTIMAL, 3.697904 units | UNKNOWN, 12.000346 units | 57,929 / 253,336 |
| 7 | UNKNOWN, 12.000537 units | UNKNOWN, 12.000457 units | 176,786 / 250,221 |

The W6 candidate adds 2,452 per-issue and 2,132 summed rows; W7 adds 3,987 and 3,070. The W7 run supplies neither a witness nor an infeasibility proof. These bounded, single-seed results do not decide the full native H882 model or establish a general speed difference. [W6 receipt](conservation-w6.json.gz) · [W7 receipt](conservation-w7.json.gz)

To reproduce, run `conservation.py docs/research/native-k5-startup/w5-witness.json.gz OUTPUT --width 6 --budget 12` under solver slot S; for W7 substitute the W6 witness and `--width 7`.
