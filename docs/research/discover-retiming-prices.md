# Discovering sparse retiming price certificates

The [bucket calendar](retiming-buckets.md) can supply a floating-point search for an exact [retiming price certificate](retiming-price-certificate.md). The discovery command accepts a physical native tape or the same graph exports as the independent checker. It preserves the input's lifted precedence and uses fixed issue engines by default. For a tape, the lift includes the seven-word and eight-word header layouts.

```sh
uv run python -m scripts.research.discover_retiming_prices guarded.kernel.json \
  --horizon 882 --endpoints 4 2 --deterministic-time 32 \
  --certificate /tmp/price-882.json &&
  uv run python -m scripts.research.retiming_price_certificate guarded.kernel.json /tmp/price-882.json
```

Omitting `--advance` or `--delay` leaves that direction limited by the horizon and precedence. Use `--endpoints HEAD TAIL` to make those first and last ticks unit buckets. Optional `--interior-width` partitions the remaining interval. The report records the exact input digest, movement limits, inclusive bucket ends, the iteration count and configured deterministic work budget for one-thread GLOP, and any verified certificate. GLOP's Python interface reports iterations but does not expose consumed deterministic units.

Use `--project-valu-shift` to allow [synchronous scalar encoding](shift-aware-retiming-proofs.md) when discovering prices. The input must carry original slot opcodes, and a verified certificate records the selected mode.

## From a bucket LP to integer prices

CP-SAT and GLOP use the same inclusive cutoff variables, projected precedence arcs, and capacity terms. The LP allows a cutoff to vary continuously from zero to one. A monotonicity or precedence implication from cutoff `x` to `y` becomes `x <= y`. Add a separate nonnegative slack to each capacity row, then minimize the sum of those slacks. An optimal positive-slack solution can suggest an obstruction. The absolute values of its nonpositive capacity duals give candidate nonnegative prices on the corresponding resource intervals.

The discovery command tries a fixed sequence of integer scales and rounds each price independently. It combines adjacent equal-weight intervals and divides out a common factor. Each distinct nonempty candidate is checked by rebuilding the fixed graph's implied windows and computing a certified integer minimum priced demand. The command reports `capacity_infeasible` only when the exact checker proves demand exceeds priced capacity. A propagated empty domain also receives an independent `precedence_infeasible` check. Both return zero and can write a standalone certificate.

A zero-slack optimum, unavailable optimal duals, or unsuccessful integer proposals produce `unresolved` and exit 1. With `--certificate`, choose a new path for each scope. The CLI rejects existing entries, including aliases of the source, with exit 2. A completed run reports `certificate_file: null` when it writes no file. The pooled relaxation can have zero slack even when issue capacity at an individual tick makes the exact problem infeasible. An unresolved report leaves the specified scheduling problem open.

## Guard-4 fixed-engine tape

Use the physical 884-cycle tape from the [scratch reuse study's recipe](../studies/retiming-scratch-gap.md). The native input's sorted instruction digest is `40b1973a29f32c5132eee4af435f1f8cb5012add41dd48304fa3aa806ee22b56`. Its file SHA-256 is `3d477fdb30eeb31ef6255573f79376c2900e00b661b7ade0670797236abc424c`. The trials use OR-Tools 9.15.6755, 32 configured deterministic units, and endpoint counts 4 and 2.

| Horizon | Advance and delay | Cutoffs | Capacity rows | LP iterations | LP slack | Exact priced demand / capacity |
| ---: | --- | ---: | ---: | ---: | ---: | --- |
| 882 | Unrestricted within horizon | 380 | 17 | 283 | 5.285714 | 5,273 / 5,268 |
| 883 | 2 earlier, 1 later | 95 | 13 | 43 | 3 | 5,273 / 5,270 |
| 883 | 4 earlier, 2 later | 191 | 16 | 106 | 0 | Unresolved |

Both proofs were discovered at scale one. The [unrestricted 882 decision](https://github.com/jmalicki/anthropic-perf-eval/pull/404) uses unit prices on LOAD `[0,2)`, VALU `[3,880)`, and STORE `[881,882)`. For 883, set the horizon to 883, add `--advance 2 --delay 1`, and use a new path such as `/tmp/price-883-narrow.json`. It reproduces the [narrow-window certificate](retiming-price-certificate.md) on LOAD `[0,3)`, VALU `[4,881)`, and STORE `[882,883)`. The standalone checker reproduced both integer inequalities on the separate compact dual-header graph with file SHA-256 `d8691fbc622d9e1a7eb83541462c78777508b161825c63c68470c002ea422e11`. Using `--advance 4 --delay 2` and the fresh path `/tmp/price-883-wide.json` returned `unresolved` and emitted no certificate.

## Recovering small integer ratios

The finder also tries the common denominator of the active LP prices. It approximates each nonnegative capacity price by a fraction with denominator at most 128, accepting a proposal within 1e-7. When their least common multiple fits the existing maximum scale, that scale is tried immediately after one. Every proposed vector is checked by the same integer capacity proof. Generic rounding remains available if reconstruction or verification fails.

On the 881-cycle mixed-port and startup-shadow graph (ordered instruction digest `312d46a75903a7491464c24028c3126d733a581b087275dd9c3af2b778d827a2`), the 880 decision used 12 head and 8 tail unit buckets, unrestricted retiming, synchronous vector shifts and an eight-unit deterministic LP budget. Both runs took 6,604 simplex iterations. The original search checked seven price vectors and certified weights 43, 341 and 1,024 at scale 1,024. Rational reconstruction checked two vectors and certified weights 1, 8 and 24 at scale 24. The independently verified minimum priced work was 52,612 against capacity 52,600. This proves 880 infeasible for the checked graph and encoding scope.
