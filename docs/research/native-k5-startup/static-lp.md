# K5 startup static LP calibration

The source-bound W6 and W7 experiments relax the H882, K=5 startup projection to an explicit Boolean LP. All source modes remain free. They add the audited local issue-time hull and shared-clock exclusive-arm rows from the [five-tick study](../native-proof-strength/startup-shared-clock-lp.md). This is a separately defined LP, not CP-SAT's internal LP or a complete native schedule.

The experiments maximize counted prefix lanes after removing the W6/W7 weighted floor and the four associated first-four-tick core and vector bounds. The builder identifies and verifies all five original rows before removing them. It retains K=5 and the original source projection and choice rows. This weaker model makes its upper bounds valid for every original H882 K=5 schedule without assuming the target being tested. The W7 necessary floor is 311 lanes.

| Width | Exact checked feasible point | Exact checked upper bound | Required floor |
| --- | --- | --- | --- |
| 6 | 254 | 254 | 251 |
| 7 | not recovered | 314 | 311 |

The independently archived integer W6 witness also checks at 251. The 254 W6 point and matching dual give its explicit LP optimum. The W7 GLOP run reported an optimum near 314, but its rounded point failed exact replay; only its exact checked dual upper bound of 314 is reported. Because 314 is above 311, it does not exclude H882 K=5. There is no certified W7 fractional feasibility claim or full schedule here.

A subsequent Z3 QF_LRA witness search pinned 6,796 variables within `1e-8` of zero or one in the numeric W7 point and left 1,865 variables free, with a four-million Z3 resource limit. It was stopped after the 15-minute slot expectation without a solver result; the consumed Z3 resource count was unavailable. This incomplete restricted trial proves neither feasibility nor infeasibility. Its numeric values and individual anchors were not saved before interruption. The [recovery script](recover_lp_point.py) preserves the method and now writes them before the Z3 call, so a future interrupted run retains them. Any point it finds is checked against every original unpinned LP row.

Both runs used OR-Tools 9.15.6755, GLOP seed zero, one thread, an eight-unit deterministic budget and 40,000 iterations. W6 and W7 used 12,091 and 17,197 iterations, respectively. W7 has 8,661 variables and 33,799 LP rows; its added rows include 33 source-audited shared-clock families and 231 date equalities. The full rational receipts retain solver output and dual multipliers. Rebuild and check every source digest, row family, W6 witness and exact certificate without solving:

```sh
python docs/research/native-k5-startup/static_lp.py docs/research/native-k5-startup/static-lp-w6.json.gz
python docs/research/native-k5-startup/static_lp.py docs/research/native-k5-startup/static-lp-w7.json.gz
```

[W6 receipt](static-lp-w6.json.gz) · [W7 receipt](static-lp-w7.json.gz)
