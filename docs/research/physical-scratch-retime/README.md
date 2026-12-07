# Retiming after physical scratch relocation

The optional `generate_ssa_kernel.py --physical-scratch-retime` stage reduced the ordinary automatic packet-band kernel from 936 to 932 cycles. The compiler used the same input plan and native scheduler in both builds. The stage retains the incoming tape when it cannot prove the preconditions or find a strictly shorter calendar with fewer occupied bundles. It runs after native allocation and any requested physical word rewrites. The schedule JSON holds the native scheduler’s clocks, bindings and bound. Its `physical_postpass` entry identifies the emitted kernel and records the separate physical result.

| Input and stage | Native cycles | Emitted cycles | Deterministic solver work |
|---|---:|---:|---|
| Automatic greedy layout | 936 | 936 | Greedy |
| Same layout with physical stage | 936 | 932 | No solver in the stage |
| Native makespan CP-SAT | 936 (bound 889) | 936 | 2.001459 |
| Same CP-SAT with physical stage | 936 (bound 889) | 932 | 2.001459, plus the solver-free stage |

The stage checks each memory access over both header layouts, keeps every memory write epoch in its original order, and checks that all scratch reads reach their original word versions. It refuses control flow, potential arithmetic traps and unproved addresses. Candidate generation uses the existing deterministic gap-four scratch placement and six backward/forward rounds twice, yielding 24 calendars. The first round of 12 keeps every issue’s engine and reaches 934. The remaining 12 may issue a binary vector operation as eight scalar lanes in the same tick. The winner shifts 83 vector issues. Scratch placement respects the configured machine budget.

The 932 tape has identical final symbolic memory to the native SSA over all 504 potentially written words in each ABI. The physical source and result also have identical multisets of 13,065 load and 1,528 store word address/value pairs per ABI. The four full-machine samples for seeds 123 and 9241 pass the frame and value checks on both header layouts.

For the source operations with every original scratch value dependency, arbitrary scratch renaming, the stage’s conservative memory chronology and its atomic engine substitutions, a separate certificate gives **903 cycles**. These operations require 53,225 weighted arithmetic lanes. The first 32 ticks can issue at most 1,868 and the last 32 at most 1,052. At 60 lanes per interior tick, the lower bound is 64 + ceil((53,225 − 1,868 − 1,052) / 60) = 903. The endpoint solver uses at most 0.1 deterministic units per maximum and requires an optimal result. Omitting the stage’s memory ordering gives 889. The 903 certificate applies to this post-allocation family. Native alternative choices are covered only by separately verified native bounds.

## Reproduction

Run from the repository root with the project Python and native extension. The selectors choose the layout afresh. The stage consumes only the resulting executable and its benchmark shape. Save the original and retimed kernels to distinct files.

```sh
common=(--index-form mirrored --select-bit-source path --merge-hash-stages
  --cached-select bits-flow --execution-contract graded --memory-contract frame-preserving
  --greedy-priority wavefront --greedy-barriers none --greedy-groups-in-flight 32
  --greedy-stagger-cycles 9 --greedy-load-priority final-last
  --pressure-inflation-threshold .95 --greedy-split-shift --auto-packet-band)
python generate_ssa_kernel.py "${common[@]}" --use-greedy --save-kernel original.json --output-json source.json
python generate_ssa_kernel.py "${common[@]}" --use-greedy --physical-scratch-retime --save-kernel retimed.json --output-json before-retiming.json
PYTHONPATH=. python docs/research/physical-scratch-retime/evidence.py original.json source.json retimed.json
```

For the two CP-SAT rows replace `--use-greedy` in both calls with `--cpsat-workers 1 --cpsat-random-seed 0 --cpsat-deterministic-time 2 --cpsat-probing-level 0 --cpsat-objective makespan --cpsat-makespan-rows floor --cpsat-greedy-bounds policy-only --cpsat-greedy-alap-slack none --cpsat-split-shift-hint`. The native stage ranking, physical source and result are identical for the two scheduler configurations on this input. The focused test includes a reduced scratch-reuse improvement, an already-short incumbent and a potential trapping load.
