# Scheduling a Boolean FMA with an existing true arm

The opt-in `--cpsat-supplied-affine-select` offers `VSELECT(b, B, A)` alongside an inline vector `FMA(b, d, A)`. The compiler proves that each lane of `b` is zero or one and that `B = A + d` modulo 2³². The producer of `B` must already be live in the inline program and precede the FMA in SSA. The solver models the chosen operation's engine, result dependencies, and scratch lifetimes. Ordinary dead-producer analysis can remove pure producers used only by the inactive arm.

The compiler can use an existing vector add, a constant offset from a shared SSA value, or exact lane values proved through stores and loads. The memory proof compares header-relative words and checks overlapping stores against both admitted header layouts. If the forward analysis could not resolve a load because a later store address had yet to be visited, the exact supplier query retries with the completed address map. The negative controls change one of eight stored words, widen the Boolean mask, and remove a necessary memory alias annotation. Each blocks the offer. The pass also validates scratch operand roles before using constant facts and preserves the input encodings required by shared subtraction and forced ALU shifts.

The existing two-anchor experiment's extra true arm is a field in a D5 gather. The competitive physical tape needs a capture and bank reload to hold all eight fields as one live vector at the later FMA. This pass creates no captures, bank leases, or loads. A compiler proposal for that tape would have to also prove the per-record field relation and price the routing required to supply the alternate vector. [Two-anchor supplier experiment](https://github.com/jmalicki/anthropic-perf-eval/pull/767)

## Matched native calibration

Each fixture uses the same ordinary SSA, scratch budget, deterministic seed, one worker and cap of three deterministic units across its three arms. The fixed arms pin the same implementation at every candidate. The open arm chooses each site independently. Every allocated and lowered schedule reproduced the original SSA's complete memory output on both header layouts. The arithmetic-heavy fixture offers ten sites and spends extra VALU issues on its result mix. The cold fixture has a late scalar load that is broadcast and used by an existing ordinary store.

| Fixture | Policy | Cycles | Bound | FLOW choices | Deterministic units used |
| --- | --- | ---: | ---: | ---: | ---: |
| Arithmetic-heavy | Fixed FMA | 40 | 38 | 0 / 10 | 3.000040 |
| Arithmetic-heavy | Fixed VSELECT | 39 | 36 | 10 / 10 | 3.000009 |
| Arithmetic-heavy | Open | 39 | 36 | 3 / 10 | 3.000053 |
| Late loaded supplier | Fixed FMA | 22 | 22 | 0 / 1 | 0.000085 |
| Late loaded supplier | Fixed VSELECT | 30 | 30 | 1 / 1 | 0.000056 |
| Late loaded supplier | Open | 22 | 22 | 0 / 1 | 0.001131 |

The arithmetic-heavy runs end with feasible incumbents at the cap. The late-supplier control proves an eight-cycle cost for forcing FLOW. The load serves another store in every arm, so this difference comes from making it a prerequisite of the result chain.

```sh
./scripts/test.sh rust-shallow -- supplied_affine_select --include-ignored --nocapture
for arm in --no-cpsat-supplied-affine-select --cpsat-supplied-affine-select; do
  python generate_ssa_kernel.py --forest-height 3 --batch-size 16 --rounds 3 \
    --cpsat-deterministic-time 0.5 --cpsat-workers 1 --cpsat-random-seed 0 "$arm"
done
```

The small generator run produced the same 62 bundles with the option enabled or disabled. Both outputs passed symbolic dataflow and the sampled frame checks in both layouts. A separate 0.5-unit discovery run on the full ordinary stage-1 layout with pinned R3 forms offered zero sites among 12,027 SSA operations. Its generated 902-cycle tape passed symbolic dataflow and reference replay in both layouts. This run checked supplier availability on the full graph.
