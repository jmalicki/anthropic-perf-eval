# Exact retiming with elastic movement

This fixed-tape search gives every issue group an asymmetric hard window around its source clock, clipped by the target horizon and original precedence. The outer window covers all issue groups, including the startup and the tail. An optional smaller envelope defines the ordinary movement range. The solver can choose which groups leave it. A group that leaves counts once, and an optional limit caps the total. Without that limit, minimizing departures leaves the hard-window feasible set unchanged. The optional clock hint is projected onto the precedence domains and remains a hint.

Each condensed issue group takes one cycle. Resource intervals impose exact machine capacity at each tick with either fixed engine choices or synchronous binary VALU shifts. Decoded clocks are checked against all original edges and issue limits. An emitted tape reconstructs the concrete shifts and checks the symbolic memory behavior under both benchmark headers. This differs from the LP-guided coarse-bucket study, which freezes a subset of LP decisions during an attempt and may leave exact tick overloads. [LP-guided study](https://github.com/jmalicki/anthropic-perf-eval/pull/440)

## Independent H880 obstruction

Use the lane-packed 881 tape recolored by the five-component ordered scratch allocator. Its bundle-order instruction digest is `cf984ff508db1b4a59edc8b04289619d066de967ef49679cee535094f8cd4a00`. The initial H880 scope allows every operation to move at most one tick earlier or later. There is no fixed prefix and no extra saved clock cutoff. [Ordered scratch reproduction](../ordered-scratch-tail/README.md), [packed input reproduction](https://github.com/jmalicki/anthropic-perf-eval/pull/469)

Initially no contiguous interval has greater compulsory resource work than its capacity. The certificate identifies three saturated STORE intervals ending at tick 880 and eighteen saturated FLOW intervals ending at tick 870. If the time windows of some groups lie wholly inside an interval and exhaust its capacity for a resource, every other group that needs that resource must stay outside. When only one side is available, the checker tightens the group's bound. After applying all 21 restrictions and propagating the original dependencies, `[3,877)` requires **52,442 arithmetic lanes** for **52,440 available**. The independent integer replay recomputes each compulsory total and the final overload.

The wider asymmetric windows allowing two earlier and one later, or three earlier and two later, had no initial saturated resource window useful for this restriction. The proof also establishes that a wider H880 model with the one-earlier, one-later inner envelope needs at least one departure.

```sh
uv run --locked python -m scripts.research.elastic_retiming "$RECOLORED_KERNEL" \
  --horizon 880 --outer 1 1 --project-valu-shift \
  --verify-saturation docs/research/elastic-retiming/recolored-880-one-tick.json
```

## Whole-tape CP-SAT comparison

All three rows use the recolored tape, one worker, projected synchronous VALU shifts and the same precedence-clipped ordered-scratch hint. The hint is the published `docs/research/ordered-scratch-tail/seed.json.gz`. The wider outer windows leave all 18,365 issue groups movable after hard precedence propagation. These measurements use `--all-edges` to retain the full precedence row list.

| H880 movement | Inner envelope | Budget | Status | Deterministic units | Branches |
| --- | --- | ---: | --- | ---: | ---: |
| 1 earlier / 1 later | — | 4 | Infeasible | 0.063891 | 0 |
| 3 earlier / 2 later | — | 8 | Unknown | 8.000114 | 473,524 |
| 3 earlier / 2 later | 1 earlier / 1 later | 8 | Unknown | 8.032732 | 851,113 |

The two wider runs exhaust deterministic work without finding a calendar or proving infeasibility. Branch counts describe search activity. The exact one-tick obstruction and its independent certificate apply only within the stated movement limits.

```sh
uv run --locked python scripts/build_slot.py run --slot S --who elastic-recolor \
  --purpose 'Solve a physical H880 window with collective releases' --minutes 12 -- \
  uv run --locked python -m scripts.research.elastic_retiming "$RECOLORED_KERNEL" \
    --horizon 880 --outer 3 2 --inner 1 1 --all-edges --project-valu-shift \
    --hint docs/research/ordered-scratch-tail/seed.json.gz --deterministic-time 8 --first
```

Omit `--inner` for the matched feasibility control. Use `--outer 1 1` for the narrow exact decision.

For the H881 positive control, the existing recolored clocks satisfy the same 3-earlier, 2-later outer domain and the 1-earlier, 1-later inner domain with zero departures. Materializing those checked clocks preserves the tape digest and its dual-header memory behavior. A separate H881 solve from the overloaded alternate hint was unresolved at 4.016591 deterministic units with 304,766 branches. Replaying the known clocks is a control for scope and encoding, while the solve measures recovery from that alternate hint.

### Unit-cutoff comparison

The same tape and clipped hint were also tested using individual Boolean cutoffs at every tick. At a group's source tick `s`, the cost of leaving inner advance `a` and delay `b` is `by(s−a−1) + 1−by(s+b)`. Earlier and later comparisons outside the hard domain are constants. The unit model retains every original resource limit, and the optional objective adds only signed weights to those exact cutoff variables.

| H880 movement | Inner envelope | Budget | Status | Deterministic units | Branches |
| --- | --- | ---: | --- | ---: | ---: |
| 2 earlier / 1 later | — | 8 | Unknown | 8.000366 | 108,815 |
| 3 earlier / 2 later | — | 12 | Unknown | 12.000341 | 182,049 |
| 3 earlier / 2 later | 1 earlier / 1 later | 12 | Unknown | 12.000557 | 182,110 |

At the wider scope, both models have 91,031 cutoff variables and 194,040 constraints. The extra objective returned a lower bound of zero at timeout. The checked saturation proof independently raises the bound on the number of departures to one. None of the wider arms produced a checked H880 assignment.
