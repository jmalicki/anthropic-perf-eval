# Seven ticks of native vector service

At makespan at most 882, the four-tick vector ceiling requires at least 905 shifted operations plus the number of optional vector choices. Equality requires 14 vector issues in the first four ticks, six in every tick from 4 through 878, and eight in the final three ticks. No scalar issue can share those three drain ticks, because eight vectors exhaust their 64 weighted lanes. The seven-tick startup projection can meet these service requirements with all optional vector modes off.

| Tick | 0 | 1 | 2 | 3 | 4 | 5 | 6 | Total |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Compulsory VALU | 1 | 1 | 6 | 6 | 6 | 6 | 6 | 32 |
| Compulsory ALU | 0 | 1 | 0 | 4 | 3 | 3 | 4 | 15 |

The source core requires 3,239 scalar issues plus eight per shifted operation. With 905 shifts and no optional vectors, 10,479 compulsory scalar issues must fit. The 872 ticks between startup and drain have 10,464 scalar slots. This witness uses exactly the remaining 15 in its first seven ticks. All three source noncore ALU jobs are disabled. An extension of this particular calendar needs full scalar and vector utilization through tick 878.

The first feasibility experiment admitted all source modes and reached 32 total vector issues in 3.026281 deterministic units. It placed two optional CSE operations in the window and selected 130 optional source literals, exceeding the prior H882 budget of five. The second experiment retained the budget and required at least 15 plus eight times the optional count in compulsory scalar service. It found the displayed assignment in 12.485580 deterministic units. Both used one worker and a 32-unit limit.

The second assignment satisfies every row of its seven-tick projection. Of the 3,816 original shift decisions, 77 appear in that model and 53 are true. Setting 852 of the 3,739 omitted decisions true attains the shift sum 905. This completes the count in the relaxation. A full native completion must satisfy the remaining issue, dependency and scratch constraints.

The early fixture records 65 original issue clocks and 26 presence guards. A separate gzip file records all original guard values represented in the projection, and the deterministic choice of omitted shifts used for the count. To replay and independently recover the original-coordinate exports, run from the proof directory:

```sh
python vector_startup_threshold.py native-control.pb.gz --shift-class --replay vector-startup-w7-shift-class-witness.json.gz --check-export
```

Omit --shift-class and --check-export and use vector-startup-w7-witness.json.gz to replay the unrestricted optional-mode experiment.
