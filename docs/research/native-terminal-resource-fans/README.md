# Terminal resource windows on native issue clocks

The scan strengthens the unconditional distance to makespan for 11,187 of 12,027 original native issue anchors. LOAD gives the winning resource bound for 8,113 anchors and FLOW for 3,074. Each anchor reaches makespan on the extracted graph. All 7,922 unconditional unit issues across ALU, VALU, FLOW, LOAD and STORE have a path to makespan.

For a source clock `x`, a mandatory unit issue `j` with a path lag of at least `a` from `x` and at least `b` to makespan `M` must issue in the inclusive interval `[x+a,M-b]`. If a single engine has `n` distinct such clocks and capacity `c`, the interval must have at least `ceil(n/c)` ticks. Hence `M-x >= a+b-1+ceil(n/c)`. The scan enumerates every threshold pair where membership can change and records the best bound across all five engines.

At `c11002`, unconditional precedence gives `M-c11002 >= 20`. The mandatory FLOW clocks `c11633` and `c11638` both have exact extracted path lags of nine from `c11002` and eleven to makespan. FLOW has capacity one, so the two clocks strengthen the bound to 21. At the fully replayed incumbent `M=883` and `c11002=862`, the new bound holds at equality. Eleven scanned bounds hold at equality in that incumbent, all from FLOW. The receipt records all eleven and the strongest gain for each winning engine. [Scan receipt](receipt.json)

For `c1`, LOAD raises the path lag from 199 to 838, matching the deadline from the earlier [LOAD fan study](../native-load-fans/README.md).

The source digest pins the original proto. The extractor reuses its unconditional two-clock difference and maximum rows and mandatory unit-resource issues. The 883 assignment passes every original constraint before the scan and supplies nonnegative edge slacks for shortest paths. Its dates cancel algebraically when converting the shortest slack distance back to a strongest path lag. One reverse search computes all tails. Each forward search ignores vertices that cannot reach makespan, and each resource fan sweeps release thresholds with a cumulative histogram of tail thresholds. The method does not use the incumbent to choose which issue modes are mandatory.

From the repository root, compile the static scanner and run the exact source replay. Omit `--clock` to scan all original issue anchors and emit cut records. Selected-clock runs also list the contributing jobs and their individual strongest delays. No solver is used.

```sh
study=docs/research/native-terminal-resource-fans
out=$(mktemp -d)
c++ -O3 -std=c++17 -Wall -Wextra -Werror "$study/scan.cpp" -o "$out/scan"
PYTHONPATH=packages/cpsat_lab:. python "$study/study.py" \
  docs/research/native-proof-strength/native-control.pb.gz \
  --scanner "$out/scan" --clock c11002
```

The [compulsory calendar replay](mandatory-calendar.md) constructs integer potentials for the primary and reserve models and checks the terminal bound on the reserve export.

## What happens when resource delays can chain

The bidirectional scan uses a synthetic origin S of value zero and the real makespan M. It starts with the native signed clock graph, the checked choice-derived lags, and an edge from S to each original issue clock carrying its source-proven absolute release. The direct source makespan lower bound is recorded separately. The scanner tests all 12,027 original issue clocks named by the compiler's c-clock family as inner landmarks, as well as the whole interval S to M.

If N distinct compulsory unit issues on an engine of capacity C must lie in the inclusive window [x+a,M−b], then M−x ≥ a+b−1+ceil(N/C). Reversing the edge directions and negating the clock values gives the same proof for an absolute release S→x. After a simultaneous forward and reverse pass, all strict inequalities are inserted into the shared clock graph. The next pass therefore includes paths proved using other engines in earlier rounds.

The primary and reserve exports both reach a fixed point on the eighth pass. In the first pass the strongest whole-window resource lower bound is 839. The second pass increases it to 840. No later pass improves this number. At convergence the strongest bridge through an original interior clock is 839 via c1. The fixed point records 8,472 strict added releases and 11,323 strict terminal lags on inner clocks, in addition to the origin-to-makespan bound. The primary signed graph already reports 880 and the reserve reports 878 before this scan. [Complete primary closure](closure-primary.json.gz) · [Complete reserve closure](closure-reserve.json.gz)

The integral compulsory calendars explain why inserting more mandatory-job cuts cannot by itself prove a makespan of 883. Primary admits a simultaneous 880 potential and reserve admits 878 with the verified donor guards, all five compulsory issue capacities and the retained signed clock constraints. The final compulsory issues occur at 866 and 864, respectively. Any necessary consequence of this particular relaxation must accept these points. [Constructive barrier and omitted constraints](mandatory-calendar.md)

### Weighted alternatives

The weighted study also checks the 3,816 complementary native vector/eight-scalar families. Each scalar lane can contribute one unit of guaranteed service only if both that scalar clock and the complementary vector clock meet the same two endpoint thresholds in their respective source modes. The eligible unguarded arithmetic intervals retain their original weights. The combined arithmetic capacity is 60 weighted units per tick. This gives 52,655 compulsory units in the absolute whole-horizon census.

For each selected interval, the checker tests separate startup and drain widths from zero through 24; the release offset runs from zero through five and the deadline offset from one through three. The weighted workload first proves that the credited subwindows are disjoint. To upper-bound their service, each engine may use any possibly eligible mode arm. Absolute startup and makespan-relative drain also use the digest-bound original caps of 74 and 64 in their corresponding three ticks. The full-window bound reaches 882, matching the previous endpoint certificate. The c1-to-M bound is 879, matching the earlier weighted landmark. The strongest tested release-to-c11002 window counts only 2,401 guaranteed units and gives 69 ticks. For c12025 and c12026 the corresponding count is 24,755 and the bound is 417. Thus the late clock that provides the tight FLOW tail does not also own the global compulsory arithmetic workload in these tested windows. [Weighted landmark windows](weighted-windows.json)

### Measured effect in the unrestricted native solver

The emitter selects inequalities closest to equality in the verified 883 donor in each direction. Eleven terminal lags have zero slack, and 18 releases have four ticks of slack. Selection changes which globally valid rows are emitted; the exported comparison keeps every original mode and variable free and adds no variables.

| Paired case | Original | With 29 rows | Deterministic units, original / candidate |
| --- | --- | --- | ---: |
| Root, original makespan domain | M ∈ [880,12027] | Same M domain, 18 clock domains narrowed | 0.181333 / 0.181336 |
| Root, M ≤ 882 | M ∈ [880,882] | Same M domain, 18 clock domains narrowed | 0.195497 / 0.195098 |
| Original makespan objective and complete hint | Feasible 883, lower bound 880 | Feasible 883, lower bound 880 | 4.000378 / 4.001247 |

For example, at M ≤ 882 the reported c3480 domain changes from [53,733] to [54,733]. The c11002 domain is already [183,861] in the original root and remains so. The root probes clear the objective and hint; both stop with zero branches. The optimization probes preserve both and use the same one-worker four-unit budget. Branches change from 8,936 to 8,909 and LP iterations from 18,437 to 19,020. [Matched native results](closure-probes.jsonl)

Run the full closure with the scanner binary compiled above. The primary and reserve choices are determined by the source digest.

```sh
PYTHONPATH=packages/cpsat_lab:. python "$study/closure.py" --scanner "$out/scan" --check \
  docs/research/native-proof-strength/native-control.pb.gz
PYTHONPATH=packages/cpsat_lab:. python "$study/weighted_windows.py" | diff - "$study/weighted-windows.json"
```

Use the reserve export path in the first command to check the reserve fixture. To run the native solver comparison, use `--measure` in place of `--check` under the shared solver slot.
