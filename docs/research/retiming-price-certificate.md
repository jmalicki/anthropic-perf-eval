# Exact mixed-resource prices for fixed retiming

The guarded 884-cycle physical tape has an **883-cycle lower bound** for retimings that retain the lifted dependence edges and the issued instructions' engine assignments. Its best makespan in that model is 883 or 884. An exact integer certificate rules out 882 across the full issue calendar.

## Full-calendar certificate at 882 cycles

The [certificate](../studies/retiming-price-882.json) prices three intervals at unit weight. Every schedule respecting the priced engine capacities could pay at most **5,268**. Minimizing over the lifted dependence graph alone gives **5,273**, a deficit of five issue slots.

| Resource | Priced ticks, inclusive | Capacity contribution |
|---|---:|---:|
| LOAD | 0–1 | 4 |
| VALU | 3–879 | 5,262 |
| STORE | 881 | 2 |

The 18,320 issue groups of the guard-4 tape originally occupy ticks 0–883. Allowing up to 883 ticks of movement in each direction gives every issue its full initial domain [0, 881] at horizon 882. The compact export has no additional per-operation bounds. The checker reproduced the same integer result from the full tape and compact export. Both checks retain 57 varying thresholds, 16 projected implications, and a certified maximum flow of 14. At horizon 883 with the same prices and full movement, the minimum is 5,254 against the same capacity of 5,268, so this price certificate leaves 883 open.

The lower bound is for this physical tape with its opcodes, addresses, engines, and lifted dependencies held fixed. A different encoding, register assignment, or ALU/VALU lane assignment can change the graph and its makespan.

## Bound after removing scratch reuse and memory ordering

The horizon-882 certificate also applies with unlimited scratch renaming and with all explicit memory ordering removed. Start from the physical tape's individual slots, retain each slot's engine, and connect a read only to the operation that last wrote the same scratch word in a strictly earlier tick. Reads before a word's first write retain their initial-zero value, with no scheduled producer. This retains 48,120 distinct unit-lag scratch RAW edges. It drops scratch WAR and WAW constraints and all store/load memory dependencies.

The checker still finds **5,272** units of minimum priced work against **5,268** capacity with only these scratch RAW edges. This instance has 148 varying thresholds and 23 projected implications, with max flow 21. Retaining the lifted memory edges gives the same minimum on 74,039 edges, with 85 varying thresholds, 23 projected implications, and max flow 21. At horizon 883 with the same prices, both relaxed graphs have minimum 5,242 and the certificate is inconclusive. Separate checks of the physical operand sets and a cycle-by-cycle reaching-writer walk agree on the edges. Reassigning scratch or relaxing memory order alone therefore cannot reach 882 while preserving these physical operations, engine demands, and scratch value producers.

To reconstruct the scratch-only instance, decode the guarded tape with `scripts.research.scratch_order_cut.decode(instrs, split_binary=False)`. Keep only the RAW set returned by `scripts.kernel_lift.scratch_edges` on those operations, with lag one for each edge. Use the individual operations' issue cycles and demand one on their original engine in the compact format below. The scratch-only compact graph has file SHA-256 `e194fdf848a9b4b4f082bf08fdaa25fa72ea180ef20bc0f425e6de9a85932dc1` when written in that format with the default `capacity` map, operations in engine-name order within each bundle, sorted predecessor edges, compact JSON and sorted object keys.

## Restricted certificate at 883 cycles

A sparse three-interval integer certificate rules out all 883-cycle retimings of the guarded 884 tape in which each issue can move at most two ticks earlier or one tick later. The check minimizes priced work over the tape's fixed dependence graph and bounded issue domains. The result is **5,273**, above the **5,270** priced issue slots available. The certificate applies to these movement bounds, exact instruction encodings, and fixed dependence edges.

| Resource | Priced ticks, inclusive | Price per slot | Capacity contribution |
|---|---:|---:|---:|
| VALU | 4–880 | 1 | 5,262 |
| LOAD | 0–2 | 1 | 6 |
| STORE | 882 | 1 | 2 |

The [certificate](../studies/retiming-price-883.json) was found with a continuous LP. Verification uses only integer capacities and integer arithmetic. It independently reproduced the same bound from the compact dependence export and from lifting the complete physical tape with the frozen and extended header memory edges. Both inputs had 18,320 issue groups. The optimization had 25 nonzero thresholds, 10 projected implications, and certified max-flow value 10. The prior matching CP-SAT run reached its six-unit deterministic-time limit without a conclusion. The proof does not cover wider retiming windows, different slot encodings, or different address assignments. [Guarded physical tape construction](https://github.com/jmalicki/anthropic-perf-eval/pull/398)

For the optional same-tick VALU-to-ALU encoding, see [shift-aware certificates](shift-aware-retiming-proofs.md).

## Checking a certificate

```sh
uv run python -m scripts.research.retiming_price_certificate \
  guarded.kernel.json docs/studies/retiming-price-882.json
```

Both certificates use the same inputs. The checked tape's compact instruction-list SHA-256 is `18897091f4f9b8635d88543d237dddd11188e4d1e6003ae65ddbd54d003953f9`. The raw tape JSON has file SHA-256 `3d477fdb30eeb31ef6255573f79376c2900e00b661b7ade0670797236abc424c`. The independently checked compact graph JSON has file SHA-256 `d8691fbc622d9e1a7eb83541462c78777508b161825c63c68470c002ea422e11`. The checker accepts a tape or a graph export, and neither the tape rewrite implementation nor the LP is needed when verifying either supplied input.

A certificate names the horizon and the maximum movement to each side of each original issue tick. Each price has a `resource`, positive integer `weight` (default 1), inclusive `start` and exclusive `stop`. Unpriced ticks have weight zero and overlapping intervals add. The checker accepts the JSON from `scripts.kernel_lift` or a compact JSON with `cycle` (original ticks), `cost` (one resource-to-demand object per operation), and `preds` (one list of `[source, minimum_lag]` edges per operation). An optional `capacity` object supplies fixed resource capacities. An optional `bounds` list gives inclusive additional `[low, high]` limits per operation, or null for no additional restriction. The checker reconstructs topology from edges, contracts zero-lag co-issue components, and propagates both bounds. Empty domains report `precedence_infeasible`. If the prices only establish a minimum at or below priced capacity, it reports `inconclusive` and exits 1. Other valid infeasibility results exit 0.

## From prices to a sparse exact cut

A tick's cost for one issue group is the sum, over resources, of its demand times the tick's price. Any schedule within resource capacity pays at most the total priced capacity. To prove a contradiction, it suffices to minimize this cost over only the movement bounds and dependence edges, then exceed priced capacity.

Write `Y(j,t)` for whether job `j` issues at or before tick `t`. With closed time bounds `[lo, hi]` and group price function `p`, the job's cost equals `p(hi) + sum((p(t) - p(t+1)) * Y(j,t))` over `lo <= t < hi`. Only changes in the group price create nonzero coefficients. The full threshold implication graph has two kinds of arcs.

- Monotonicity forces `Y(j,t+1)` whenever `Y(j,t)` holds.
- A minimum-lag edge `i -> j` of lag `L` forces `Y(i,t-L)` whenever `Y(j,t)` holds.

For each negative-coefficient threshold, walk its ancestors in reverse topological order and keep the tightest implied upper bound per ancestor. An ancestor bound within the closed domain forces all interested cutoffs at or above that bound. This includes later thresholds of the starting job. A bound at or above an ancestor's upper domain endpoint is already true and need not be searched further.

Keep one hard arc for each reachable pair from a negative to a positive coefficient. Every original threshold assignment satisfies these arcs. In the other direction, take the full implication closure of the negative thresholds selected by a projected cut. It introduces only positive thresholds already forced by projected arcs. Any new negative thresholds lower the cost. This closure extends to a legal threshold assignment because the closed time domains prevent propagation to a false threshold. The two constructions establish equality of the full and projected minima.

The min-cut charges a positive coefficient on the source side and the absolute value of a negative coefficient on the sink side. Adding the sum of negative coefficients and the fixed price terms recovers the exact minimum. The checker verifies capacities, node balances, and agreement of the integer flow and cut values. Exhaustive tests compare against all time assignments on all 64 edge subsets of a fixed four-operation topological order with varied prices and fixed bounds. Separate tests cover zero-lag co-issue and a mixed-resource obstruction whose individual price intervals are inconclusive.
