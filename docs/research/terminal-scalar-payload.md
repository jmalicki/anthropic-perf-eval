# Optional scalar payloads in carried terminal gathers

A portable carried gather uses `P = B + i - k`, where `B` is the runtime tree pointer and lane `k` of the load holds node `i`. The ordinary portable window uses `k = 7`. Its terminal window ends at the selected node, so every load stays in the tree.

The new scalar form changes the preceding carried-address bias. For the left-branch bit `b` the heap successor is `j = 2*i + 2 - b`. The final address is therefore

```text
2*P + ((2*k + 2) - B) - b = B + j.
```

The existing FLOW select chooses between the two adjacent addends before the existing FMA. The base uses the runtime tree pointer and works with either header. For every final parent (i) in the penultimate level, both successors are in the leaf level; the new one-word load describes exactly that range. The scalar values assemble into one vector, and the node XOR consumes the same input and tree word as the old scalar lane XORs. Native tests use both extreme leaves and a wrap, with one group on each form under both header layouts.

The public 864 source rebiases its penultimate window by three to make a final scalar load viable under its lane-six layout. The portable preceding-bias formula above handles lane seven without assuming a fixed header or moving the payload lane in the preceding window. The rule is restricted to consecutive portable `window-flow` carriers ending at a leaf and retains the ordinary window option per site.

## Planner path

`emission_structure refine --terminal-payload` captures the incumbent SSA and locates groups by their eight single-lane consumers and the carried-address producer. CP-SAT can select any subset, including zero. The objective estimates saved payload scratch word-cycles in the incumbent calendar, charging for the live span of the shared scalar address bias. That measure is a proposal heuristic for Stage 1. The native compiler reschedules and allocates the proposal, and the existing simulator checks both layouts before the planner compares measured cycles and then peak scratch. It tries at most one proposal per invocation. The trace records the solver status and all eligible sites. A feasible proposal may be measured while its footprint ranking remains unresolved. When the solve returns without a witness, the pass keeps the zero-option fallback and records the pending sites.

```sh
uv run -m scripts.emission_structure refine --budget 0 --execution-contract graded \
  --terminal-payload --seed-plan "$PLAN" --out /tmp/winner.json \
  --save-kernel /tmp/winner.kernel.json --trace /tmp/terminal-trace.json
```

The standalone proposal tool also accepts a scheduler JSON from the matched source build.

```sh
uv run -m scripts.select_terminal_payloads "$SCHEDULER" "$PLAN" --out /tmp/proposal.json
```

## Measured scope

| Source plan | Scalar groups | Graded cycles | Peak scratch words |
| --- | ---: | ---: | ---: |
| Matched 895, zero option | 0 | 895 | 1533 |
| Matched 895, proposed | 8 | 896 | 1517 |
| Matched 897, zero option | 0 | 897 | 1525 |
| Matched 897, proposed | 10 | 898 | 1509 |
| Matched 895, 16-word top reservation, zero option | 0 | 896 | 1485 |
| Same reservation, original proposal | 8 | 897 | 1509 |
| Same reservation, one solver feedback pass after the new source allocation | 14 | 897 | 1501 |

All rows passed the strict frozen suite and reference simulation on both layouts. The transformed schedules also passed kernel dataflow checks against their native SSA. Each reservation build used a 1520-word native budget, and an independent emitted-operand scan confirmed its highest scratch address was below 1520. The unselected build already supported this reservation and ranked first. Neither mixed selection enabled it.

The two unreserved experiments are local comparisons with their matched source plans. The normal 895 planner invocation retained 895. Its extra source capture and replay took about 1.91 seconds, the isolated choice solve took 0.72 seconds, and the single candidate rebuild and replay took 2.07 seconds on the study machine.

The scalar form keeps the same number of LOAD slots and payload arithmetic lanes. It adds shared bias setup. Both original calendars fully occupy combined scalar and vector arithmetic during the leaf-load span, and neither original global scratch peak overlaps a leaf-payload lifetime. The observed peak improvement comes from the resulting schedule and allocation. The original arithmetic issue floors are 888 and 890, so a payload change that only rebinds arithmetic cannot account for a target of 860. These measurements leave upstream address and packet alternatives open.
