# Paired suffix search on native CP-SAT exports

[The packet warm-start study](https://github.com/jmalicki/anthropic-perf-eval/pull/475) produced separate, complete schedules on each of two identical native graphs. The R9 linear parents have makespans 779 and 530. The full reserve parents have makespans 901 and 883. The search below targets one cycle below the shorter parent and checks every returned full assignment against the original exported model.

## Neighborhoods

A suffix neighborhood releases an operation if one of its active issue clocks reaches the terminal window. The paired suffix also releases operations that reach that window in the longer parent, aligning the calendars by fractional progress. A released operation can change its cycle, mode, and active lane or FMA clocks together. Outside the window, the shorter parent's active primary choices remain fixed.

The paired-modes arm also looks outside the window for mode choices on which the verified parents disagree. It keeps those operations at their shorter-parent anchors and releases their modes and associated clocks. This permits simultaneous changes in both directions between vector and scalar issue. The windows and mode releases are temporary solver restrictions. Fixed calendar intervals are coalesced to reduce the cost of the restricted search.

The unrestricted control receives the same active primary hint and makespan target. Its full model keeps every native choice available. All comparisons use one worker and report deterministic time.

## Constructed positive control

The control has two producers on a unit-capacity vector engine and a dependent final issue. One producer can move to the scalar engine. The two feasible parents have makespans 4 and 3. At target 2 the two producers must overlap. With the first producer's clock and mode fixed, the paired suffix proves infeasible. The paired-modes arm keeps that clock fixed, switches the producer to scalar issue, and moves the other producer and the final issue one cycle earlier. CP-SAT returns makespan 2 after 0.000000035 deterministic time and the original-model verifier accepts the complete assignment. Both arms use a configured deterministic budget of 0.2.

## Native experiments

| Fixture | Target | Window | Arm | Free operation anchors | Additional open modes | Status | Consumed deterministic time |
| --- | ---: | ---: | --- | ---: | ---: | --- | ---: |
| R9 linear | 529 | 48 | Paired | 683 | 0 | Infeasible within the neighborhood | 0.21261 |
| R9 linear | 529 | 48 | Paired-modes | 683 | 578 | Infeasible within the neighborhood | 0.18862 |
| R9 linear | 529 | 48 | Unrestricted | 7,144 | 0 | Unknown at budget | 8.00296 |
| R9 linear | 529 | 128 | Paired | 2,573 | 0 | Unknown at budget | 8.04752 |
| R9 linear | 529 | 128 | Paired-modes | 2,573 | 410 | Unknown at budget | 12.83347 |
| Full reserve | 882 | 48 | Paired | 583 | 0 | Unknown at budget | 8.00074 |
| Full reserve | 882 | 48 | Paired-modes | 583 | 1,125 | Incomplete, unknown | 6.74818 |
| Full reserve | 882 | 48 | Unrestricted | 12,027 | 0 | Unknown at budget | 8.00319 |

The configured deterministic limit is 8 for every native arm. OR-Tools can overshoot that limit during an interleaved batch, as the widened paired-modes run did. The 48-cycle paired restrictions exclude a 529-cycle R9 schedule even when additional modes and side clocks are released at fixed outside anchors. The full model remains open. The full reserve neighborhood yielded no checked 882-cycle assignment in these runs.

A separate exploratory prototype, outside the command below, kept the verified 883-cycle incumbent feasible and supplied its complete assignment as the hint in both arms. The primary objective was makespan. The secondary objective minimized the sum of the same 583 paired-suffix anchor clocks in both arms. It was encoded by weighting makespan by one plus the sum of those clocks' domain spans. The paired-modes and unrestricted arms consumed 9.59953 and 8.00324 deterministic time, respectively, with a configured limit of 8 each. Both retained the incumbent's clocks and shift modes, with the same secondary score.

## Reproduce

Use the compressed CP-SAT model exports from the [packet warm-start study](https://github.com/jmalicki/anthropic-perf-eval/pull/475). Run the paired and unrestricted controls in solver slot S.

```sh
uv run --locked python scripts/build_slot.py run --slot S \
  --who paired-reserve --purpose 'Compare native paired suffix and unrestricted search' --minutes 10 -- \
  uv run --locked python -m scripts.research.cpsat_paired_suffix \
    "$packet_evidence/r16-reserve-synchronous-cpsat.pb.gz" \
    "$packet_evidence/r16-reserve-wavefront-cpsat.pb.gz" \
    --out "$packet_evidence/paired-reserve" --window 48 --deterministic-time 8 \
    --wall-backstop 300 --arm paired --arm paired-modes --arm unrestricted
```

An arm writes a complete solution JSON only after checking the full assignment on the original model. An infeasible restricted arm provides a certificate about its fixed choices.
