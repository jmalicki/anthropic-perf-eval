# Optional ALU-octet re-vectorization

The physical retimer can keep eight scalar issues independent or replace them with a single vector issue. A candidate has the same binary opcode and consecutive lane offsets in its destination and both operands. The retimer matches candidates in the original bundles. It retains every original operation clock and scratch and memory edge.

```sh
uv run python -m scripts.reschedule_kernel kernel.json --hint original \
  --revectorize-alu --target-horizon 881 --workers 1 \
  --cpsat-deterministic-time 6 --save-kernel candidate.json
```

When the solver selects an octet, it equates its eight clocks, drops their scalar capacity intervals, and charges one VALU interval at the common tick. If candidates overlap, a shared lane can remain scalar or belong to one selected candidate. A fused operation reads the same eight pairs of scratch words and writes the same eight results at the chosen tick. The original per-lane RAW, WAR, and WAW edges apply in both branches.

The [synchronous VALU-shift projection](../studies/projected-vector-issue.md) remains available in the opposite direction. A fused octet contributes eight arithmetic lanes, the same as its original eight scalar issues. The ALU row counts scalar operations that remain in that engine. The mandatory VALU row includes fused octets and original vector-only operations. The retimer first counts the fused VALUs, then recovers any original vector instructions that must shift to keep the physical VALU capacity. Before emitting a fusion, it checks the selected lane geometry, common clocks, all original dependence edges and the resulting physical capacities. Supplied graphs with longer dependence lags retain empty issue ticks in either encoding.

## Affine FLOW 882 tape

The [archived affine FLOW repair](https://github.com/jmalicki/anthropic-perf-eval/pull/418) at `6012a1b8` has compact instruction SHA-256 `0d2cf43ddb60e7bb25d4dcec57f9fc1ef4af12adfce743efdc2f68db6f5cab6e`. The benchmark used file SHA-256 `fce6f885edeac809231d6e38ffebd787cc060eb5abea37e99d8babe260783f5d` and the union of lifted dependence edges for both header layouts. The graph contains 18,367 instructions and 161,881 edges. The checked compact graph SHA-256 is `377599669781a52713aaaf066b393a29bc53be67aba14ed2e8306f7d583b30e6`.

There are 199 candidates, each originating at a tick with all six VALU slots occupied. They include 107 XOR, 47 right-shift, 42 AND, and three other octets. At the original 882 issue times, 196 can be fused by pairing each with an original VALU-to-ALU shift. The resulting tape preserves the multiset of scalarized arithmetic instructions and ordered memory slots at each tick. Ordered symbolic memory equivalence, strict frozen grading and protected frame checks passed for the re-encoding, with both header layouts checked.

The exact H881 search used one worker, seed zero, identical original issue hints and six requested deterministic units per arm. Interleaved batches exceeded the requested limit.

| Encoding options | Status | Bound | Variables | Constraints | Branches | Consumed deterministic units |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| VALU-to-ALU shifts | UNKNOWN | 879 | 18,368 | 180,266 | 18,035 | 10.549557 |
| Also allow scalar octets to fuse | UNKNOWN | 879 | 18,567 | 183,450 | 18,433 | 10.586279 |

A separate local repair started from the same precedence-valid H881 compression seed in both arms. It retained exact per-tick capacity rows with slack, allowed each touched operation up to three ticks of movement, and selected windows of 20, 32 or 40 cycles around a violation. Both arms used seed zero and six deterministic units, with at most 0.8 per window. Excess arithmetic lanes and scalar slots had weight one. Excess vector, load, store and flow slots had weight eight.

The first common window, ticks 570 through 589, reached an optimum of 80 with fixed scalar encodings in 0.165539 deterministic units. Optional fusion found 78 in 0.800053 units. The control exhausted 20 distinct windows at 5.159647 units with score 80. Optional fusion used seven octets and reached 68 at 4.264171 units, removing all 12 mandatory ALU overflow slots. The score remained 68 at 6.000021 units, with 60 pooled arithmetic lane overflow units and one excess FLOW issue. The exact 881-cycle decision remains open.

## Bounds under both encodings

For a cheap lower bound, omit the mandatory ALU demand of any lane in a candidate octet. Keep combined arithmetic lane demand, mandatory VALU demand, and all other engine demands and dependence edges. Every exact encoding satisfies the resulting weaker capacities.

The integer certificate at H881 with movement limited to two earlier or one later still verifies on that weakened graph, with priced demand 2,263,325 and capacity 2,262,876. The unrestricted H880 certificate still verifies with 52,609 against 52,576. The ALU-priced H881 certificate for at most one tick earlier and zero later becomes inconclusive when those candidate ALU demands are omitted.
