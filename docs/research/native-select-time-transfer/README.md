# Time-indexed transfer for native select pairs

The three-round native export contains 16 FLOW/FMA select stems and four direct select-to-select mode-dependent precedence rows. Source extraction recovers the four disjoint pairs from the existing FLOW certificate and checks each original mode channel and each original FMA issue-clock equality. The four pairs share one release, offset and tail signature. The receipt lists their original rows and clock names.

Let `a,b` be the original FLOW stems and `x,y` their Boolean FMA modes. The first source row gives `b ≥ a + 1 + x`. The physical issue times are `A=a+x` and `B=b+y`, so `B ≥ A + 1 + y`. For each mode pair `(x,y)` and tick `t`, the aggregate calendar therefore requires

```text
number of B issues at or before t
    ≤ number of A issues at or before t − 1 − y.
```

Distinct source pairs supply distinct predecessor issues. Grouping solely at the same checked signature keeps the inequality valid without equating any original clock identities. Conversely, within this single matched calendar constraint, sorting starts separately in each mode pair and matching by rank recovers a timing for every pair whenever all cumulative inequalities hold.

At H53, separate own-mode release/deadline windows admit all four pairs in mode `(1,1)`, with four VALUs at tick 38 and four at tick 39. The actual transfer requires a two-tick lag for that mode pair, ruling it out. Each pair then needs at least one FLOW issue in ticks 37–39, which supply three slots. The existing four-pair certificate reaches the same contradiction directly through the joint tail window. Applying that joint window to the independent calendars also rules out H53.

The aggregate transfer still distinguishes timing inside valid joint windows. At H54, the joint-window calendar permits one FLOW/FLOW pair whose first issue is at tick 39 and whose second is at tick 38, alongside three FMA/FMA pairs. The transfer inequality rejects this order. The actual archived H54 schedule replays in both formulations.

The whole-calendar arms group every remaining native unit issue by engine, source presence literal and proven active window. They retain all five engine capacities and the source Boolean mode rows. They relax precedence among the remaining jobs outside the window deductions.

| Projection | H53 | H54 |
| --- | --- | --- |
| Independent own-mode windows | Feasible calendar replayed | Archived native assignment replayed |
| Joint-mode windows | Infeasible by the four-pair FLOW count | Archived native assignment replayed |
| Matched cumulative transfers | Infeasible by the four-pair FLOW count | Archived native assignment replayed |

The H53 results apply both to the four-pair projection and to the whole-calendar projection. The archived whole-calendar witness changes 12 source Boolean values from the H54 reference and allocates remaining active unit issues by earliest deadline within each engine. Independent replay checks all 951 aggregate constraints for the resulting 5,742-variable witness. [Receipt](static-receipt.jsonl)

Run from the repository root. The replay-only invocation checks the H53 and H54 assignments, the H53 overload certificate and the two explicit separation examples. For the bounded H53 decisions, omit `--replay-only` and run the command in solver slot S.

```sh
PYTHONPATH=packages/cpsat_lab:. python docs/research/native-select-time-transfer/study.py --replay-only
```
