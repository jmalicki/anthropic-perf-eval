# Terminal store placement in the 884-cycle model

The native endpoint checker recovers 32 terminal arithmetic chains. Each
has two checked arithmetic parents and its own mandatory unit-duration
store. These links let the CP-SAT model express the actual late placements
behind the endpoint capacity proof. [Endpoint certificate](native-884-endpoint-certificate.md)

The experiment introduces two Boolean variables for each store. For
makespan $H$ and store cycle $t$, the first is equivalent to
$t \ge H-1$ and the second to $t \ge H-2$. The model already requires
$t \le H-1$. Summing the first variables counts final-tick stores.
Subtracting that total from the sum of the second variables counts the
penultimate tick. Both totals must fit the existing store capacity.

The checked order from the parents through terminal completion to the
store also bounds when those producers can finish. A store outside the
final tick forces its terminal completion to finish by $H-3$ and the
parent completions by $H-4$. A store outside both ticks forces its
terminal completion to finish by $H-4$. The model makes those
implications explicit.

The arithmetic row uses the same per-lane proof as the endpoint checker.
For this graph let $L$ count stores at $H-1$ and $P$ count stores at
$H-2$. Cycles 1 through $H-4$ have at most $60(H-4)-19$ counted
lane issues because the startup cycle has capacity 41. Each final store
admits up to eight counted lane issues at $H-2$ and up to 16 at
$H-3$. Each penultimate store admits up to eight at $H-3$.
The 52,666 mandatory lane issues therefore imply
$60H+24L+8P \ge 52{,}925$. This row links actual placement to capacity
even when a store slot is empty.

The thresholds uniquely extend any original assignment, and the other
rows follow from the original producer links and resource limits. The
ordered arm adds only a decision prefix. It chooses on final-tick bits
first, then penultimate-suffix bits, trying occupancy first in either
phase and keeping both values available. The original decision
strategies follow this prefix.

The control, placement and ordered arms all impose the certified
$882 \le H \le 883$ range before writing their protobufs. They all
start without the 884-cycle hint. The placement arm adds 64 variables
and 291 rows. The ordered arm keeps those same variables and rows.
The exact 884-cycle hint was also extended in the uncapped model, using
two stores in each tick and matching all original hinted values.
A direct protobuf check reported zero violations.

## Results

The interleaved fixed-search portfolio reached a lower bound of 882 in
all three arms and returned UNKNOWN without a schedule at the 883 cutoff.

| Arm | Deterministic time used | Lower bound | Response branches | Conflicts |
| --- | ---: | ---: | ---: | ---: |
| Control | 12.866698 | 882 | 8,306 | 6 |
| Placement rows | 12.198831 | 882 | 8,432 | 5 |
| Placement rows and decision prefix | 12.198831 | 882 | 8,432 | 5 |

The placement and ordered arms had identical deterministic outcomes.
Every branch reported by the fixed subsolver was also a backtrack to
root. The portfolio comparison therefore measures root-level work.

The direct fixed-search comparison used a four-unit deterministic budget
and zero probing budgets. The single search worker reported no backtracks
in any arm. The placement rows alone gave the same branch and integer
propagation counts as the control. Both counts changed with the prefix.

| Arm | Deterministic time used | Lower bound | Response branches | Integer propagations |
| --- | ---: | ---: | ---: | ---: |
| Control | 4.001931 | 882 | 1,306 | 150,242 |
| Placement rows | 4.001911 | 882 | 1,306 | 150,242 |
| Placement rows and decision prefix | 4.002148 | 882 | 1,028 | 269,325 |

All three returned UNKNOWN with no incumbent and zero conflicts. The
prefix changed search work without yielding a tighter bound or a witness
in this budget.

## Reproduce

Generate the 10-pass greedy 884 export using the linked recipe and set
`cpsat_makespan_rows="factored_static"`. This experiment used main
`816f9563`, which shares the native compiler and 884 plan with the
`f10fde72` merge commit. The unmodified input had SHA-256
`75a8087f9c2381a6c3d17d7b6e2c453b2e6ae69fff71d172bf4e436c3221d3ba`.
[Native export recipe](native-resource-order-search.md#reproduce)

Recheck the proof and generate the three decision models. The input
digest is required. The tool proves the startup limit with Z3 and
checks the terminal structure before writing a model.

```sh
uv run python -m scripts.research.terminal_store_placement "$OUT/factored-884.pb" \
  --output-dir "$OUT/models" --cutoff 883 \
  --sha256 75a8087f9c2381a6c3d17d7b6e2c453b2e6ae69fff71d172bf4e436c3221d3ba
```

Run the exported solves under slot S on the shared machine. The solver
version was OR-Tools 9.15.6755 with one worker, a fixed seed and a
12-unit deterministic budget.

```sh
for arm in control placement ordered; do
  uv run python scripts/research/cpsat_plain.py "$OUT/models/$arm.pb" \
    --preset prod --fixed-search --workers 1 --seed 1 --probing-level 2 \
    --dtime 12 --wall 1800 --log --report "$OUT/$arm-12.json"
done
```

Use the same model files for single-worker fixed search with zero probing
budgets. This comparison isolates the decision sequence after presolve.

```sh
for arm in control placement ordered; do
  uv run python scripts/research/cpsat_plain.py "$OUT/models/$arm.pb" \
    --preset direct-fixed --workers 1 --seed 1 --dtime 4 --wall 600 \
    --log --report "$OUT/$arm-direct-4.json"
done
```

Use these SHA-256 digests to check the three decision models.

```text
88aca46d7576863eb7467117f062550bab8de9ad79a85d4555d6fd67d6831005  control.pb
ba063b2767dc80b6855555e10d01e6793d7cda85acffa423657df43c8abc9fb0  placement.pb
b7cde9aa40596fc9e6585061b1fcf5a0e36ea25089a81284b5afd73a3ddd18bb  ordered.pb
```
