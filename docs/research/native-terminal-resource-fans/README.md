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
