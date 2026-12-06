# Early vector loads from overlapping address windows

Moving a conditional gather earlier removes a real dependency on the 887-cycle dual16 program. CP-SAT still selects the original implementation when it can choose between the two in the affected region. The transformed region needs one extra FLOW slot. Across the full program, the final pointer calculation has another consumer at every one of the 256 gather sites. Accelerating the gather alone leaves the 864-cycle arithmetic floor intact.

## Transformation and its proof

Suppose a vector load reads eight words from `P = H - d * b`, with a Boolean predicate `b` and a positive displacement `d < 8`. For each demanded lane `i >= d`, the result is already present in a vector loaded at `H`. Select lane `i-d` when the bit is one and lane `i` when it is zero. The load can issue as soon as the high address is available and crossed stores preserve the needed words.

The physical recognizer tracks definitions with bundle reads preceding writes. On each supported header layout it proves the stride, Boolean domain, both address ranges, and a common high-address domain. Every physically read lane must be covered. The earliest issue date uses the last possible intervening write to either candidate word on either layout. An extra in-bounds read of ordinary RAM is permitted by this machine. [Recognizer](sites.py) · [Z3 identity and counterexamples for a non-Boolean predicate, a crossed store, and a missing lane](identity.py)

Of 256 scaled-pointer gathers, 243 have three physically read lanes (5, 6, 7) and one has four (4, 5, 6, 7). The other 12 have a physical reader outside the common window. Of the resulting 244 candidates, 230 can issue before the predicate becomes available while preserving the checked address and memory versions. The existing placement has both LOAD slots occupied on every one of their candidate dates.

## What joint scheduling buys

The full tape has 1,715 LOAD issues in 887 cycles. Min-cost matching assigns every LOAD to a port and date, maximizing early choices before minimizing the number of other LOADs moved.

| Assumptions about normal LOAD motion | Maximum early issues | Minimum other LOAD moves at that maximum |
| --- | ---: | ---: |
| Normal LOAD dates fixed | 0 | 0 |
| Preserve scratch reuse against fixed instructions and order with possibly aliasing STOREs | 32 | 57 |
| Preserve scratch RAW against fixed instructions and the same STORE order | 81 | 125 |

The latter two rows bound achievable early choices when non-LOAD dates remain fixed. They omit LOAD-to-LOAD scratch ordering, staging storage and the new selects. Freeing scratch names or moving arithmetic can change the bounds. [Matching checker](mobility.py) · [Receipt](mobility.json)

The materializer also tries a direct two-LOAD exchange and checks each donor's inputs, live output words and memory ordering. This supplies a candidate early slot for 53 sites. The implementation tries scalar selects and one vector select with a paid predicate broadcast. It prices scratch at read and write half-ticks, checks the full vector footprints, and retains the downstream address computation. These counts describe a local placement search. [Materializer](experiment.py) · [Packed selection](packed.py) · [Witness](witness.json)

The selected witness issues the speculative load at the position of source tick 296, before the predicate write at 304 and the original gather at 317. Its temporary occupies eight scratch words starting at 1257. A broadcast and a vector select recover the demanded values. The constructed tape takes 889 cycles including the two inserted bundles.

## Fixed, forced and open CP-SAT comparison

The smallest changed region has 296 common prefix bundles and 569 common suffix bundles. The solver retimes all real operations inside the boundary with the same four-unit deterministic-time limit, one worker, and seed zero. The two alternatives share the outside frame. Checks cover issue capacities, fixed scratch word dependencies and possible memory aliasing on both headers. Regional clocks are spliced back into complete programs.

| Arm | Proven regional optimum | Replayed full cycles | Deterministic work to proof (rounded) |
| --- | ---: | ---: | ---: |
| Original instructions rescheduled | 22 | 887 | 0.024 |
| Forced early-load implementation rescheduled | 23 | 888 | 0.438 |
| Both implementations available | 22 | 887 | 0.003 |

The original issues 264 ALU instructions, 44 LOADs and 22 FLOW instructions in those 22 cycles. Each engine is saturated. The forced version needs 23 FLOW instructions, exactly the length CP-SAT attains. Each result passes the protected-memory proof for both headers and a full reference-output and protected-frame machine replay on two seeds per header. The proof of regional optimality fixes the incoming and outgoing schedule and the two candidate programs. [Model and replay](region.py) · [Clocks, bounds, budgets and machine receipts](region.json)

## Which change could affect 860?

Grant all eight results of every scaled-pointer gather as free, correct values at entry, including the 12 physically excluded sites. The normalized program still forces 51,569 arithmetic lanes into ticks [3, 859) at horizon 860. The 856 available ticks provide 51,360 lane slots. The 209-lane deficit implies **at least 864 cycles** under the parent study's lane-CSE and recoding assumptions. This relaxation covers any subset of the gather substitutions whose outputs are used in place of the original gather outputs. It grants the select, scratch and load for free. The 256 downstream address additions still consume their original inputs. [Normalized arithmetic accounting](../packet-recoding-proof/semantic_floor.py) · [Grant experiment](floor.py) · [Full results](floor.json)

For comparison, granting only the results of the 256 terminal address FMAs lowers this particular floor to 855. Those FMAs feed only load results. This sensitivity test identifies a more promising place to change program representation. It gives no construction or 855-cycle schedule. A candidate transformation would need to produce the terminal data through another layout or address representation and pay for setup, movement and selection. Prior compiler experiments already price some of these alternatives. [Three-word descendant layout](../three-word-descendant/README.md) · [Two-hop packets](../terminal-two-hop-packets.md)

## Reproduction

Use the project Python environment from the repository root. The input is the physical dual16 tape archived in the parent study. The three-arm comparison uses the physical program extracted from that tape. Native SSA fixed-arm controls are tracked separately in [PR #724](https://github.com/jmalicki/anthropic-perf-eval/pull/724).

```sh
study=docs/research/predicate-window-gathers
export PYTHONPATH=.:docs/research/packet-recoding-proof:docs/research/scatter-alias-retiming:$study
python "$study/identity.py"
python "$study/experiment.py"
python "$study/mobility.py"
python "$study/floor.py"
python "$study/region.py" --dtime 4
```
