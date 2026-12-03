# LP-guided search for integer retiming buckets

A fixed-tape retiming graph constrains each operation by its issue window and minimum-lag dependencies. The bucket model adds issue-capacity rows pooled across chosen intervals. Integer bucket feasibility is useful when testing a proposed graph or scratch layout before finer scheduling.

The [search driver](../../scripts/research/retiming_bucket_search.py) runs full CP-SAT and an LP-guided arm on the same bucket rows. Both use the same threshold implication graph. For small graphs, the driver removes transitive edges by reachability. A path of threshold inequalities implies the removed inequality over both the LP and integer domains.

The guided arm first asks single-threaded GLOP for feasibility with thresholds in `[0, 1]`. It fixes near-integral thresholds in a CP-SAT neighborhood and uses the remaining LP values as hints. If that search stops or proves its neighborhood infeasible, a second search fixes only near-integral choices that agree with the source ticks. The remaining budget is available to unrestricted CP-SAT. Only the unrestricted CP-SAT attempt can report capacity infeasibility for the whole bucket model. The LP tolerance only selects the neighborhood. Each positive result comes from a Boolean solver assignment and a separate integer replay of the original dependencies, bounds and pooled capacities. The replay also reports any tick where the unpooled resource demand exceeds capacity.

## Matched H880 comparison

Each arm requested four total deterministic units on OR-Tools 9.15.6755. The guided arm allowed up to one unit for GLOP. Work totals sum the CP-SAT work and the GLOP work printed by its progress callback. Each solver can cross a requested limit before checking it again. The comparison excludes graph construction and replay.

| Graph and unit endpoints | Thresholds | Full CP-SAT | Guided search | GLOP work | Guided total work |
| --- | ---: | --- | --- | ---: | ---: |
| Changed encoding, 8 head / 6 tail | 2,198 | Unresolved at 4.000121 | Bucket feasible | 0.380923 | 0.805540 |
| Changed encoding, 12 head / 8 tail | 4,267 | Unresolved at 4.000061 | Unresolved | 1.001180 | 4.000010 |
| Shadow radius 20, gap 2, 8 head / 6 tail | 2,349 | Unresolved at 4.008582 | Unresolved | 0.465292 | 4.000062 |
| Shadow radius 20, gap 2, 12 head / 8 tail | 4,418 | Unresolved at 4.000044 | Unresolved | 1.001190 | 4.000074 |

The 8/6 changed-encoding search fixed 1,583 thresholds in its first neighborhood. CP-SAT proved that restricted problem infeasible in 0.059204 units. The retry fixed 1,284 source-agreeing thresholds and found the integer bucket assignment in 0.365413 units. The replay still had 33 overfull resource-tick rows. A feasible result at this resolution establishes the pooled assignment alone.

On both 12/8 graphs the one-unit LP stopped before finding a feasible point. The driver spent the remaining budget on unrestricted CP-SAT. The direct shadow 8/6 LP did find a feasible point. Its first neighborhood was infeasible and the second neighborhood and unrestricted fallback both stopped unresolved.

With an eight-unit total budget and a four-unit LP limit on the changed-encoding 12/8 graph, GLOP found a feasible point in 1.663940 units. The first CP-SAT neighborhood fixed 2,342 thresholds and found an integer bucket assignment in another 0.680001 units. Full CP-SAT stopped unresolved at 8.020940 units. This finer assignment still had 31 overfull resource-tick rows.

## Reproduction

The [changed-encoding graph](retiming-bucket-search/changed-encoding.graph.json.gz) archives the compact graph after fixing a set of alternative literal encodings. Its predecessor rows were rebuilt on the changed physical operands and combine scratch dependencies with the retained memory edges. The graph records synchronous VALU-to-ALU issue demand as a projected lane count. The [shadow scratch study](shadow-scratch.md) reproduces the radius-20, gap-2 tape used for the direct comparison. Its ordered compact instruction list has SHA-256 `6aa22dd0a63e8d58b310267a160d96a40ba874aa584dd5bb6494d26070cc1248`.

```sh
source=docs/research/retiming-bucket-search/changed-encoding.graph.json.gz
uv run python scripts/build_slot.py run --slot S --who bucket-search-ab \
  --purpose "Compare full and LP-guided H880 bucket search" --minutes 4 -- \
  uv run python -m scripts.research.retiming_bucket_search "$source" \
  --horizon 880 --endpoints 8 6 --deterministic-time 4 --lp-deterministic-time 1
```

For the direct comparison, pass the generated radius-20 tape and `--project-valu-shift`. The command's optional `--report` saves verified operation clocks for each successful arm. A `bucket_feasible` result gives the integer graph assignment and its remaining per-tick overflow. A `tick_capacity_feasible` result also satisfies the graph's individual tick capacities. These statuses refer to the declared graph and resource projection.
