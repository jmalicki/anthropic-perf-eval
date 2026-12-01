# A fixed scratch-order lower bound of 895 on the woven arithmetic tape

The native 895-cycle candidate with woven affine constants and two scalar constant substitutions cannot reach 894 by retiming its current work while preserving its scratch-word access order. The result uses the physical instruction tape. It permits each binary VALU lane to issue independently and drops all memory-order edges. The scored 895 schedule supplies an upper bound for this candidate.

For each scratch word the checker obtains the last producing write, intervening readers and next write from the actual operands. RAW and WAW impose one cycle. WAR permits zero cycles because a bundle reads the old words before committing its writes. A `vselect` reads all eight lanes of each of its three inputs. The checker refuses a bundle with two writes to the same scratch word. The longest-path bounds for each issue atom give an earliest tick and, under the proposed makespan, a latest tick. Every atom whose bounds lie inside the chosen interval consumes its arithmetic work there. At most 60 arithmetic lanes can issue per cycle.

At a proposed makespan of 894, ticks `[194,844)` have room for 39,000 arithmetic lanes.

| Assumptions retained | Mandatory lanes | Excess |
|---|---:|---:|
| Actual scratch RAW, WAW and zero-lag WAR | 39,049 | 49 |
| RAW and WAW, plus 61 listed WAR edges | 39,001 | 1 |
| Reconnect live scratch versions after ignoring all 8,193 unread output words | 39,049 | 49 |
| Allow each packed multiply-add to issue as eight independent lane MACs | 39,035 | 35 |

All unread output words on this tape belong to VLOADs. Ignoring their writes still keeps the live-word dependence paths used by the bound. The VLOAD operations and their address operands remain in the graph. In the 61-edge case, deleting any one edge from that selected set removes the overload for this particular interval. Other sufficient sets can exist. The remaining assumptions include all RAW and WAW edges. A different allocation or representation can change those assumptions.

One concrete layout change moved the vector FMA destination at tick 194 from scratch 418–425 to 65–72 and rewrote its consumers. That removed a read-before-write conflict with the scalar XOR consuming word 425 in tick 194. The demand at `[194,844)` fell from 39,049 to 39,041. Another interval, `[212,844)`, then required 37,968 lanes against 37,920 available. A valid local rehome can reduce pressure while leaving the timing target excluded.

## Dropping every WAR still excludes 894 with the original packed FMAs

With RAW and WAW alone, ticks `[208,889)` require 40,856 lanes against 40,860 available. The terminal FMAs writing scratch 49 at source tick 889 and scratch 41 at tick 890 each issue eight lanes together. Their earliest ticks are 827 and 828. Four spare lanes cannot accommodate either FMA, so both issue at tick 889 or later. Each has a chain of four RAW/WAW steps to stores. The VSTOREs with operands (1506,17), (1508,25), (1507,1) and (1509,9) must consequently issue at or after tick 893. The final tick has only two STORE slots. The paired cut excludes 894 across every change confined to WAR ordering. Changing the write order, packed work or representation falls outside this result.

## Reproduce

Generate the native input via the offline recipe and scalar substitution from [the woven affine-constant study](https://github.com/jmalicki/anthropic-perf-eval/blob/9973c19a2d9567e41ae4dec8bc64b08799f3bcca/docs/research/affine-constant-views.md). The normalized instruction digest is `b6d6e321b16126883ede70d32d7f0c317d0083802d87dbdd446ab31f43e46889`. The interval checker also accepts other straight-line tapes for which it can decode the physical operands.

```sh
python -m scripts.research.scratch_order_cut artifacts/affine-scalar.kernel.json --horizon 894 --interval 194 844
python -m scripts.research.scratch_order_cut artifacts/affine-scalar.kernel.json --horizon 894 --interval 194 844 --woven-support --verify-minimal
python -m scripts.research.scratch_order_cut artifacts/affine-scalar.kernel.json --horizon 894 --interval 194 844 --omit-unread-writes
python -m scripts.research.scratch_order_cut artifacts/affine-scalar.kernel.json --horizon 894 --interval 194 844 --split-fma
python -m scripts.research.scratch_order_cut artifacts/affine-scalar.kernel.json --horizon 894 --interval 208 889 --packed-store-cut
```

The first row uses the whole tape and therefore also excludes a one-cycle gain from opening only a prefix or suffix under the same scratch order. Each conclusion concerns this physical program and the named preserved accesses. It supplies no lower bound on the traversal problem across different programs.
