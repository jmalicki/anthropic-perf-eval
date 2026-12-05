# Pure-expression CSE across two compiler shapes

The finished-SSA `pure-cse` pass is a general pre-scheduling transformation. It
hashes the engine, opcode, result width, typed operands and constant metadata;
the first equal expression supplies the value to later uses. The supported
commutative binary operations also normalize operand order. Its legality rests
on straight-line SSA: the earlier definition dominates each replacement, and
deterministic pure operations on equal operands produce equal results. The
argument applies inductively to chains of equal expressions. The pass excludes
control flow, memory operations, division, implicit vector-lane aliases,
traces and scheduler metadata that explicit-use renaming cannot preserve.
Existing pass tests and rewrite R26 cover the applicable operations; this
measurement examines the actual compiler output rather than adding another
local identity proof.

Two independently built programs below use height 10, a graded memory contract,
values-only output, default emitter settings and the same greedy scheduler.
Each pair differs only in `--transform pure-cse`; both graphs are independently
scheduled. CSE selected every reported class. SSA counts include barriers and
other exported operations; scheduled ops are the compiler's `total_ops`.

| Batch, rounds | CSE | Classes | SSA ops | Scheduled ops | Greedy cycles | Peak live words |
|---|---|---:|---:|---:|---:|---:|
| 32, 3 | off | — | 322 | 343 | 74 | 301 |
| 32, 3 | on | 8 | 306 | 313 | 74 | 277 |
| 16, 5 | off | — | 337 | 358 | 115 | 268 |
| 16, 5 | on | 6 | 331 | 352 | 115 | 268 |

The graphs differ and both contain live CSE opportunities; these are not
identical-graph controls. Neither example improves the greedy cycle count.
The result shows reduced work, not an optimality or general speedup claim.
Sharing may extend live ranges and can change allocation and scheduling.

The existing temporal SSA checker proved the two programs equivalent for each
shape on both the frozen seven-word and local eight-word header layouts. It
compared output values and memory outside indices under its documented input
preconditions. All four proofs simplified structurally without a Z3 query;
they are program-level checks, not independent physical-kernel replay.

## Provenance and reproduction

The measurement used checkout `c6cbad607fc2d2a8bc2c55edb12885f3f6c64c48`;
`pure_cse.rs` is identical to the copy on main at the time of this study. The
previously built native extension had SHA-256
`ce01f3bc71b78f2e10349af7075910694eed60a5df88a5e4ad40341516fad109`.
That historical binary includes a CP-SAT export-only debugging hook, which
was inactive here because these are greedy builds. It is not represented as a
clean rebuild of that commit. Exact cycle reproduction requires the same
compiler binary and configuration; the following commands specify the source
inputs and report actual output with any installed compatible build.

```sh
python docs/research/pure_cse_cross_shape.py
```

The script builds all four schedules into a new temporary directory and runs
the temporal checker on each pair. It prints the generated-file SHA-256 hashes,
operation counts, peak live words, exported schedule cycles including the two
pause bundles, and checker output. The table uses the compiler's reported
cycles excluding pauses. The archived run
had the following schedule JSON digests, in table order:

```text
5ce640660c3d00836da25e292597be70634c223eba76b206fcc435889afd5815
aea65f5847baf3441708e130d6cdb51191262cf901fd635a542f8584a3d79722
d229ef544ca9ebaa3c67bb851a409c50d3912b8e4f1e40d019e40140fb3d8d3f
8d07f141dee1d6244e498dba049b5e6c76d6289c7b697eedd278e62c12f44723
```
