# Shared predicate-derived addresses

The mixed-CSE seed remains at **950 simulator cycles (948 scheduled)**. On four compiler-discovered three-reader predicate families, sharing the route address reduced the number of emitted address FMAs, but every routed trial took 951 or 952 simulator cycles. Keep this transform opt-in.

Stage 1 matched live vector selections with the same exact predicate VReg and lane order, three distinct true/false payload pairs, and a proved Boolean predicate. The seed supplied 64 matching families. The ordinary lease query could not prove that later dynamic reads avoided the bank. A conservative affine interval analysis followed arithmetic, broadcasts and lane aliases, then checked the full vector footprint against the array extent. This proved legal leases in all 64 families. The compiler checked each candidate payload separately, using the same disjoint bank and sink for the selected payloads. It also checked that potentially overlapping original accesses carry sound physical footprints for scheduling. Neither a region annotation nor an in-bounds first lane is enough to prove disjointness.

The CP-SAT neighborhood allowed the unchanged control and the nearest legal pair and full triple from each of four families. The family slots are compiler ordinals for this seed. Their destination VReg triples were `[1548, 2422, 2424]`, `[1552, 2432, 2434]`, `[1560, 2452, 2454]` and `[1564, 2462, 2464]`. The seed issued each family in three consecutive cycles. The bounded search ranked families by the measured issue gaps, scheduled both address policies for each payload count, and retained the measured incumbent on ties.

| Payloads | Address policy | Simulator cycles | Peak live words | Address FMAs | ALU / VALU / load / store / flow |
|---|---|---:|---:|---:|---|
| 0 | Unchanged | 950 | 1361 | 0 | 11247 / 5649 / 1791 / 47 / 730 |
| 2 | Separate | 952 | 1330 | 2 | 11232 / 5655 / 1795 / 65 / 728 |
| 2 | Shared | 951 | 1374 | 1 | 11264 / 5650 / 1795 / 65 / 728 |
| 3 | Separate | 951 | 1362 | 3 | 11256 / 5653 / 1796 / 74 / 727 |
| 3 | Shared | 952 | 1322 | 1 | 11232 / 5654 / 1796 / 74 / 727 |

The four families had identical aggregate metrics within each arm and distinct emitted instruction streams. The full catalog, trial points, issue cycles and instruction digests are in the [trace](shared-route-addresses-trace.json). Slot counts include pause bundles. The two-payload arms add 18 store slots, two vector reloads and two physical constant loads. The three-payload arms add 27 stores, three vector reloads and the same two constant loads. Both modes pay for fixed lane bases and a broadcast stride. Each routed address is `sink + lane + predicate * (bank - sink)`, with bank words 8–15 and sink words 0–7 relative to the values array. Each payload initializes the bank from its false input, makes eight lane-private stores, then reloads it. RAW, WAR and WAW dependencies order initialization, stores, reload and reuse. The original final value stores cover every leased word, so there are no added restoration slots.

The saved 33-class CSE selection ran before the shared-route pass in every arm. The address FMA counts were taken from concrete instructions correlated with the SSA definitions of the conditional stores. All 16 routed instruction streams differed from one another and from the seed. The current expression-sharing pass also excludes definitions with decomposed lane aliases, including these address vectors.

The unchanged seed and all 16 routed kernels passed strict frozen correctness and all eight speed tests. All 17 passed machine-to-SSA replay on both supported layouts. Temporal SSA equivalence proved the fastest shared arm (two payloads) and fastest separate arm (three payloads) against the unchanged seed on both layouts, including output values and memory outside indices. Those comparisons needed zero Z3 queries. The replay and proofs use benchmark headers and zero initial indices. The focused test fixture also verifies that both address policies preserve full output, with all vector lanes in bounds.

## Reproduce

```sh
sh scripts/build_scheduler_rs.sh --release
uv run python -m scripts.emission_structure shared-route \
  --seed-plan docs/studies/stage1-cse-950-plan.json \
  --out shared-route.json --keep-trials shared-route-trials
for kernel in shared-route-trials/*.kernel.json; do
  sh scripts/check_upstream.sh --strict --kernel "$kernel" || exit
  uv run python -m verification.kernel_dataflow \
    --kernel "$kernel" --scheduler "${kernel%.kernel.json}.ssa.json" || exit
done
for trial in 02 03; do
  uv run python -m verification.ssa_equivalence shared-route.winner.ssa.json \
    "shared-route-trials/trial-$trial.ssa.json" --temporal-memory --values-only || exit
done
```

The winner and the best routed alternative are emitted as replayable plans beside the trace. For a zero-search rebuild, pass the relevant plan to `shared-route --replay PATH --out replay.json`.
