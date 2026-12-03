# Resource bounds between shared precedence clocks

The [shared frontier](https://github.com/jmalicki/anthropic-perf-eval/pull/486)
formulation introduces a clock `F` for the maximum of each group of sources.
Every old destination still follows `F` by its original lag. A unary domain
bound can constrain `F`, and a relative bound can constrain the time from an
ancestor to `F` or from `F` to a shared successor.

Consider a mandatory unit event whose resource starts at clock `x + offset`.
An unconditional path plus the interval offset can certify that it must issue
between `A + release` and `B + deadline`, both inclusive. For each resource
capacity `C`, sum the demand `W` of the events whose windows fit inside these
endpoints. Then every feasible assignment satisfies

```text
B - A >= release - deadline + ceil(W / C) - 1.
```

The proof is the integer capacity of that many issue ticks. The helper scans the
observed thresholds and keeps the strongest bound per pair. It reads constant
capacities, constant demands, and mandatory unit intervals from the protobuf.
It follows unconditional difference rows and one-clock terms of unconditional
maximums. Each recognized interval has clock expressions with the same variable
and an end one tick later than its start. Optional and conditional events never
contribute. Relative anchors are chosen by shared predecessor or successor
counts, which affects the rows tested and has no role in their validity.

The immediate mode counts events at the original source or target clocks.
Transitive mode also counts events with a hard path to or from `F`.
For the suffix, each selected downstream clock contributes independently using
its actual lag from `F` and its hard remaining lag to the anchor. For the prefix,
the inequalities are reversed. The constant zero can serve as either endpoint
using the actual variable domains. The pass only adds implied rows, so every
original assignment still satisfies the result.

The [fixed-tape capacity floor](https://github.com/jmalicki/anthropic-perf-eval/pull/397)
uses the same capacity principle for a constant lower bound on total makespan.
The native resource-aware head and tail pass also computes static domains.
Here the strongest rows correlate two clocks in an exported model, and continue
to apply as CP-SAT changes either clock.

## Exported examples

For the R16 synchronous reserve export, the 47 mandatory stores in one group
require 24 ticks on its two-slot port. They all follow `c22` by at least two
ticks, so their frontier satisfies `F - c22 >= 25`. Their absolute releases
are at least tick 6, giving `F >= 29`. Its 128 immediate mandatory load
targets issue at `F + 1` or later and have at least 105 hard ticks remaining,
which implies `makespan - F >= 169`.

On the same export, an earlier broadcast frontier has 1,536 mandatory
descendant LOAD events at `F + 33` or later. Each has at least 22 hard ticks
until makespan, giving `makespan - F >= 822`. The corresponding R9 two-hop
frontier has 768 mandatory LOAD events and a relative bound of 439, with
release 34, tail 22, and capacity two. These are relative separation bounds,
and the source's frontier still has freedom to move.

The input is the native CP-SAT export from the
[paired warm-start study](https://github.com/jmalicki/anthropic-perf-eval/pull/475).
For both forms, the full-model checker validates the original warm assignment
extended by the frontier maxima. The small exhaustive controls compare every
legal assignment, including optional intervals, guarded precedence, affine
interval offsets, and a bound that requires transitive resource events.

## Replay

The decoded export SHA-256 values are `06579f74de0a9d618d840e91d5cf0391db8b0032ba657c9d4380ee77d22023e7`
for `r16-reserve-synchronous` and `fa23f6a25a88c3f5aa4db8091172fe80b3f3ee3bffd86f5326e4699fdb28222b`
for `r9-two-hop-wavefront`.

Starting with the native protobuf, use the exact max representation from the
shared frontier study and pass its output to this tool.

```sh
run=$(mktemp -d)
uv run --locked python -m scripts.research.shared_precedence_frontiers \
    "$native_export" --exact --out "$run/factored.pb.gz"
uv run --locked python -m scripts.research.frontier_resource_bounds \
    "$run/factored.pb.gz" --out "$run/immediate.pb.gz"
uv run --locked python -m scripts.research.frontier_resource_bounds \
    "$run/factored.pb.gz" --transitive --out "$run/transitive.pb.gz"
```

The CLI prints the input and output digests, the endpoints by variable index,
and the resource row index, release, deadline, work, capacity and lag for each
new row. An absent endpoint denotes the constant zero.
