# Carrying branch-selected D5 addresses through the D4 child selectors

On the verified 881-cycle tape, 448 arithmetic lanes construct D5 packet addresses. The verified public 864 and 861 tapes both use 256. This is the largest address difference outside D7–D9. The native 883 SSA identifies 24 D5 groups using two FMAs and one vector selection, and eight groups using one FMA and three selections. Each group already has two half-demanded D4 child selections. A proposed D3 record holds the D4 child payload and the corresponding D5 prefix pointer for each possible D3 branch. The D4 selections would then deliver both values. A final FMA adds a stride times the D4 branch bit and yields the D5 lookup address. The nominal saving on the 24 ordinary groups is 192 arithmetic lanes.

| Earliest address consumer | Native 881 | Public 864 | Public 861 |
|---|---:|---:|---:|
| R3 | 272 | 256 | 256 |
| R5 | 448 | 256 | 256 |
| R7 | 512 | 256 | 0 |
| R9 | 512 | 256 | 256 |
| R10 | 256 | 256 | 256 |
| R14 | 256 | 256 | 224 |
| All arithmetic lanes | 52,628 | 51,665 | 51,499 |

The native input digest is `343392ed229cb393d09aa919f527cd1b21357970099e05084777e88a035973f2`. Both seeds, 123 and 9241, give the same address counts. The public instruction digests are `3f4cc919d7c5b05d105b5e41ba2ea3502020a03ec1318388a1138718abf2d4f1` for 864 and `e25422b9281428cbde21b50e12606a9d672e9c34ecf706ed186b18c98572b4d4` for 861. [Native tape generator](https://github.com/jmalicki/anthropic-perf-eval/pull/461)

## Physical lower bound and matching construction

With one eight-word VLOAD per item and each field left where it was loaded, **at least eight VSELECTs per group** are necessary. This bound allows arbitrary fixed order for the four packet fields, arbitrary scratch bases, different masks per select and shifted windows into the original contiguous group predicates. It assumes that all eight packet loads complete before the group finishes its D3 hash, as in the native grouped dataflow. Intermediate data movement, changing the production of the predicates, or interleaving another group can change the problem.

Let `xᵢ` be the scratch base of item `i`'s VLOAD. The four live field offsets form a set with span `s = max(field) − min(field) + 1 ≥ 4`. Any two distinct item bases differ by at least `s`. At a smaller positive distance the right VLOAD overwrites the left item's largest field, and the left VLOAD overwrites the right item's smallest field. Their order cannot preserve both through the D3 barrier. This uses four independently demanded words. For each group, actual reference trajectories on 32 trees separate every one of the 496 unordered pairs of arm values under both headers, so overlapping words cannot provide unconditional equalities.

Each source arm of a VSELECT is a contiguous bank. For a fixed role, a selector serving items `i,j` requires `xᵢ−i = xⱼ−j`. A shift of the predicate window only changes the selector's common base offset. At spacing of at least four, at most two of eight item positions have the same value of `xᵢ−i`.

* If the signed offset between true and false fields differs between child and pointer roles, one selector cannot serve both roles. Each role needs at least four selectors.
* Otherwise let `d>0` be the absolute difference between the two false-arm field offsets. Both pairs have the same nonzero branch displacement, so `s > d`. Set `S = {xᵢ−i}`. Even after arbitrary translation, the number of required selector bases is at least `|S ∪ (S+d)|`. Partition `S` into maximal chains separated internally by `d`. A chain of `m` values contributes `m+1` selector bases and spans no more than `(m−1)d+7` physical scratch positions from first to last item base. It can contain at most `m+1` items because `(m+1)s > (m−1)d+7` for `s≥4` and `s>d`. Summing over chains gives at least eight selectors.

The witness places adjacent active pairs at logical lanes `i,i+4`, for `i=0,1,2,3`. Their physical packet starts are four words apart. Each VLOAD supplies left and right child words, the two branch-specific prefix words, and a D3 root. The root is consumed before the following overlapping write. The four active pair windows need eight selections in total. The downstream pointer FMA also consumes a contiguous vector, which requires eight scalar word copies in the witness.

An ordinary group would therefore need at least five more FLOW issues than its current two D4 and one D5 selectors, even before paying for pointer packing or table initialization. The complete native source has 858 FLOW issues. If other groups and instructions are held unchanged, no ordinary group fits this direct replacement at horizons 859 or 861. At horizon 880, at most four ordinary groups can fit, for at most 32 saved arithmetic lanes before packing.

## Physical rearrangements

At the actual 64 half-demanded D4 selects in the 881 tape, the alternative of computing child and pointer side by side for each owner needs two copies of each of the four owner predicates. We located the sites by their actual selected payloads, then compared zero/nonzero signatures across 16 seeds on each real ABI. Among all 1,529 possible eight-word scratch windows, even allowing any permutation within a window, every site has at most four of the eight requested positions. No matching duplicate-predicate bank was present. The sum of per-site position deficits is 256.

With only two fully occupied selectors, both true/false input banks must be disjoint within each select. Any overlap would equate two independent input fields. One eight-word packet positioned for an item cannot cover both arms of either output at their corresponding lane. Even if the same item has two different output lanes in one of the selectors, their four arm locations sort into two pairs separated by at least eight, so no three fit inside one VLOAD. Thus the single original VLOAD can deliver at most two of the four fields. When using extra item VLOADs, each covers at most two more. Under this field delivery model, every selected group therefore needs at least 16 extra word deliveries minus two per extra VLOAD. This is separate from the no-move selector bound.

The relaxed CP-SAT model credits all removed D5 selectors and extra FMAs. It prices additional VLOADs against the full tape's 1,651 LOAD issues and extra FLOW against its 858 FLOW issues. It grants free table construction, unlimited scratch and arbitrary retiming. With scalar ALU and FLOW transfers it permits at most 72 net arithmetic lanes of savings at 859, 75 at 861 and 128 at 880. A second relaxation grants eight useful deliveries per additional FLOW, allowing all 192 lanes at all three horizons. That upper bound leaves the feasibility of actually assembling such word transfers open.

## Full execution

The constructive program traverses all 16 rounds for all 256 items on a height-ten tree. It builds its packet and prefix table in the original index region, delays final index stores until the last lookup, and restores the full reference output including indices. Both interpreters reproduce the complete output on seeds 123 and 9241. Its serial schedule takes 17,040 cycles versus 16,094 for the ordinary traversal control. Both use the same unoptimized hash and index carriers. The measured 881-cycle source provides the separate fast-graph port baseline.

The matched CP-SAT controls keep the exact issued operations and scratch addresses for rounds 3–5, use the union of both layouts’ memory dependencies, and forbid vector shifts. Each arm uses one worker, seed zero and a three-unit deterministic budget. The complete traversal is replayed after replacing all 32 identical group regions with the solver result.

| Three-round region | Serial clocks | Greedy hint | CP-SAT optimum | Deterministic time | Full-program replay |
|---|---:|---:|---:|---:|---:|
| Ordinary gather | 93 | 60 | 60 | 0.001131 | 15,038 |
| Four-field packet | 114 | 61 | 61 | 0.013165 | 15,344 |

These fixed-encoding optima describe the two generated controls. The structural selector bound applies to the separate 881-cycle source without assuming either control calendar.

## Reproduction

Run the scripts from the project root. Supply the generated 881 tape and the native 883 SSA. [Native 883 plan](../../studies/stage1-graded-883-plan.json)

```sh
PYTHONPATH=. uv run python docs/research/d3-pointer-pair/predicates.py "$source881"
PYTHONPATH=. uv run python docs/research/d3-pointer-pair/witness.py
PYTHONPATH=. uv run python docs/research/d3-pointer-pair/witness.py --control
PYTHONPATH=. uv run python scripts/build_slot.py run --slot S --who d3-packet-bounds --purpose "price D3 transport" --minutes 1 -- \
  uv run python docs/research/d3-pointer-pair/bounds.py "$source881" "$source883ssa"
PYTHONPATH=. uv run python scripts/build_slot.py run --slot S --who d3-packet-fixed --purpose "compare fixed D3 regions" --minutes 2 -- \
  uv run python docs/research/d3-pointer-pair/fixed.py --deterministic-time 3
uv run python -m scripts.lane_role_attribution "$source881" artifacts/public-kernels/864.kernel.json artifacts/public-kernels/861.kernel.json --seeds 123 9241
```
