# What the 887-cycle combined program can still gain from scheduling

Factoring the two inner selections of a four-way address choice frees FLOW slots for choosing shallow children before XOR. On the banked program the original, shallow-only, factored-only and combined native greedy arms take 888, 920, 893 and **887 cycles** respectively. This study gives two scopes for the combined arm: **887 is optimal on its physical tape**, and **885–887** is the interval with native arithmetic encodings and scratch placement open. [Transformation, semantics and independent controls](https://github.com/jmalicki/anthropic-perf-eval/pull/875)

## Where the cycle bounds come from

* **Fixed physical retiming.** At 886 cycles, 2,210 mandatory VALU issues have to land between ticks 322 and 689 inclusive. The window contains 368 ticks and six VALU slots per tick, or 2,208 slots. A fresh lift of both memory layouts verifies every member. With this fact CP-SAT proved 887 at zero branches and 0.012298 deterministic units. The returned instruction list equals the original. Both tapes were physically replayed. [Evidence](physical.json)
* **Native scheduling.** The combined source requires 52,859 arithmetic lanes across its encoding menu. No more than 195 can issue in the first five ticks at a candidate of at most 887 cycles. The last three ticks can support at most 64, as certified by their final STORE dependencies. The bound is therefore `52,859 ≤ 195 + 60 × (H − 8) + 64`, giving H ≥ 885. This covers both scalar and vector encodings on this program and leaves scratch allocation free. [Source certificate](native.json)
* **Matched full searches.** Two deterministic units were requested per solve, with one worker and seed zero. The free baseline returned 909/883; transfer of the greedy SSA calendar returned 887/883; the same calendar with the certified row returned 887/885. Each consumed 2.116334 deterministic units. The partial hint supplied 48,711 clock and encoding coordinates; completing the other coordinates took 0.033598 additional units. The three free solves kept all decisions open. The completed assignment was validated against all 403,502 original constraints and lowered through native allocation. Its two extra scalar ADDs replace two FLOW immediate additions, bringing the physical totals to 52,861 arithmetic lanes and 842 FLOW. The canonical 887 greedy uses 52,859 and 844, respectively. Both use 1,671 LOAD and 1,279 STORE instructions. [Solver receipt](native.json) · [Both physical inventories](physical.json)

## Which program choices matter for 860

The canonical combined program exposes the same shallow child-selection interface in **all 64 R3 and R14 groups**. The earlier 888 program exposed that interface in 16 groups; its other 48 selected between separately mixed child values. The wider interface changes which savings a subsequent lookup transformation could realize. The following are lower bounds on retained arithmetic. A grant supplies the result of the named computation for free and then follows the actual remaining consumers. Every original STORE and the lookup's boundary inputs remain roots. The calculations ignore the cost of producing the replacement. [Lookup and address bindings](opportunities.json) · [Source for the 48 changed groups](https://github.com/jmalicki/anthropic-perf-eval/pull/871)

| Results supplied to the combined program | Retained arithmetic lanes | Arithmetic capacity left at 860 |
| --- | ---: | ---: |
| None | 52,859 | −1,259 |
| All 64 shallow lookup, selected-child and root XOR results | 52,091 | −491 |
| R5 and R9 address producers | 51,544 | 56 |
| All shallow results and R5 addresses | 50,972 | 628 |
| All shallow results and R9 addresses | 51,579 | 21 |
| All shallow results and both address families | 50,460 | **1,140** |

With all shallow results free and R9 unchanged, CP-SAT proves that at least **15 of the 32 R5 groups** must also change to fit 51,600 lanes. With R5 unchanged it takes at least **31 R9 groups**. Allowing either address family still requires at least 15 groups in total. Each threshold has a witness with 51,595 lanes, leaving five lanes for *all* replacement work at that minimum. These thresholds apply to the stated source slice. The replacement must also fit the dependency, scratch and per-engine constraints to produce a schedule. A paid R5 transformation has a larger work allowance than an R9-only one on this graph. [Group certificates](frontier.json)

Charging a separate arithmetic cost to each replaced group makes the difference between the two rounds measurable. All 64 shallow results are still supplied for free. Each cell is the minimum number of address groups needed to fit the 51,600-lane capacity at 860 cycles.

| Arithmetic lanes charged per replacement | R5 only | R9 only | Either round |
|---:|---:|---:|---:|
| 0 | 15 | 31 | 15 |
| 8 | 20 | Infeasible | 20 |
| 16 | 30 | Infeasible | 30 |

The R5 witnesses at both positive prices leave five spare lanes after charging for replacement. An R9-only design paying one vector operation per group exceeds capacity even under the free shallow assumption. Sharing a producer across groups changes that price and calls for a separate calculation. These are cost sensitivities for prospective rewrites. Physical schedules still need a concrete lowering. [Priced group certificates](frontier.json)

The [follow-up on pointer inputs](pointer-inputs.md) keeps the existing branch bits, connects their actual per-lane ready times, and distinguishes a stored successor using the existing packet address from a route that can bypass it. Under the former interface a round-five-only transformation has a 861-cycle floor even when its own instructions are free.

## Reproduce

Generate the `combined` directory and matched native model with the [pinned ordinary compiler driver](https://github.com/jmalicki/anthropic-perf-eval/blob/93e3d709b23a7aa7f423f392d7a322cd56096d5a/docs/research/parallel-mux/README.md#reproduce). Use the [banked calendar transfer driver](https://github.com/jmalicki/anthropic-perf-eval/blob/911e8a54d91cf2e066addbe5782b129f98a07077/docs/research/native-banked-incumbent/compare.py) under its original checkout and the same Python OR-Tools version (9.15.6755). Pass `--budget 2` and save the full assignment into `$OUT/matched/solution.json`; the source model SHA-256 begins `d98c71a9`. Replay it with the compiler driver and its `--matched` mode. Keep native and Python OR-Tools imports in separate processes.

```sh
export PYTHONPATH=.:packages/cpsat_lab
python -m scripts.reschedule_kernel "$OUT/combined/kernel.json" \
  --both-headers --workers 1 --hint original --cpsat-deterministic-time 8 \
  --cpsat-mandatory-window-floor --seeds 0 --save-kernel "$OUT/retimed.json" --json "$OUT/fixed.json" -q
python docs/research/parallel-mux-service/check.py "$OUT/combined/kernel.json" \
  "$OUT/fixed.json" "$OUT/retimed.json" "$OUT/replayed" "$OUT/physical.json"
python docs/research/ssa-gather-fields/banked_opportunities.py "$OUT/combined/ssa.json" "$OUT/combined/kernel.json"
python docs/research/parallel-mux-service/frontier.py "$OUT/combined" "$OUT/frontier.json"
```
