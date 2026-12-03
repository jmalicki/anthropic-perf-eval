# Direct placement of ancestor packet fields

The native terminal ancestor table reads eight packets for each SIMD group. Each packet supplies six words for three full-width child selects. On the 906-cycle address-select tape, placing some packet loads directly into their final field registers removes 130 scalar ALU copies. The resulting 906-cycle tape passed the strict frozen suite. The original geometry still requires at least 896 of the 1,536 copies under arbitrary issue order when scalar field donation is the only changed operation. [Native packet generator and controls](https://github.com/jmalicki/anthropic-perf-eval/pull/436)

## What must survive a load

Let a field be word offset `f` in the packet. Let its eight-lane destination vector start at scratch word `A`. To write field lane `i` directly to its final address, that lane’s eight-word packet load must start at `A+i−f`. Another directly placed packet for the same field, producing lane `j`, overwrites words `[A+j−f,A+j−f+7]`. If lane `i` lies there and packet `j` issues later, the original value cannot reach its reader. Simultaneous overlapping packet writes also violate the machine's scratch rules.

In the placed native SSA, each of the 96 select predicates depends transitively on all eight packet loads in its group. The verifier follows both vector definitions and scalar definitions of assembled vector lanes. The dependency prevents the reader from rescuing an earlier value before the final packet load. This argument preserves the full-width predicate and packet producers. Saving a clobbered value, changing the width of a reader, or introducing a new instruction requires its own cost accounting.

For a fixed field and issue order, construct an eight-vertex conflict graph with the above overwrite rule. Enumerating its 256 subsets gives the exact maximum number of survivors **for that field alone**. Summing over fields gives an upper bound because actual fields must share one scratch assignment. The tool evaluates all 40,320 strict issue orders when clocks are free. Serializing tied loads only relaxes write constraints. The free-field column permits each group to choose any six offsets out of eight, including physically incompatible choices across shared tables.

| Full 906 graph | Upper bound on removed copies | Copies that must remain |
|---|---:|---:|
| Original load clocks and field order | 453 | 1,083 |
| Original load clocks, freely permuted fields | 547 | 989 |
| Any load clocks, original fields | 640 | 896 |
| Any load clocks, freely permuted fields | 736 | 800 |

The last row leaves at least 53,275 arithmetic lanes, or 888 cycles at the machine’s pooled capacity of 60 lanes per tick, before paying for any changed field layout. The bounds also permit freely rescheduling the remaining scalar copies. This family therefore cannot reach 861 by scratch placement alone.

## A physically realized point

A separate CP-SAT projection fixed the issue clocks of all existing operations. Per group it used 14 base variables for eight packet vectors and six field vectors. For every two distinct word identities whose physical lifetimes overlap, the difference between their vector bases excludes the displacement that would alias those words. The projection allows a source and its own identical field value to share storage. Each candidate copy earns one unit if the packet and field addresses agree. Compacting unused address gaps gives a sufficient search region of 112 scratch words per group. All 32 projections reached optimality with one worker and a deterministic limit of 0.15 per group, consuming a total of 0.234385 deterministic time. The archived assignments include chosen bases, selected copies and solver bounds.

Placing the 32 groups in separate virtual banks, deleting those copies, and recoloring the entire tape produced the physical witness. Before recoloring, all 1,775 effectful instructions had identical scratch inputs on both programs. Six otherwise unused scratch reads changed. Tracking those differences through the remaining tape verified that none reached a memory address, store data, or other observable effect. The subsequent global recolor preserved all 147,634 remaining scratch operand versions and fit 1,536 words. Ten seeds on each of the two VM layouts also reproduced the pinned 883 control’s full output and observed memory frame.

| Full-machine measure | Generator | Direct placement |
|---|---:|---:|
| Arithmetic lanes | 54,011 | 53,881 |
| Graded cycles | 906 | 906 |
| Greedy retiming, original order | 906 | 906 |
| Greedy retiming, critical-path priority | 949 | 945 |

The input tape SHA-256 is `ba970a854f1138525cd64679993c85ff7cefab54b850eb6954a7cb5222922ed2`. The uncompressed witness SHA-256 is `448f291b08182e0fef530fb448577970e12ff96d66e2cb09b9371785e6c07163`. The source is the shallow-last `--mode select` generator in the linked study. Run the checker with its placed SSA. The synthesis command runs under the repository’s solver slot. The direct lowering reproduces the saved physical tape byte for byte from the original inputs and the archived placements. The frozen harness can grade that tape or its archived copy.

```sh
study=docs/research/packet-field-placement
python "$study/survivors.py" /tmp/ancestor-906/ancestor.ssa.json
python scripts/build_slot.py run --slot S --who field-placement --purpose "solve fixed-clock placements" --minutes 2 -- python "$study/solve.py" /tmp/ancestor-906/ancestor.ssa.json /tmp/field-layouts.json
PYTHONPATH=. python "$study/direct.py" /tmp/ancestor-906/ancestor.ssa.json /tmp/ancestor-906/ancestor.kernel.json /tmp/regenerated-906.kernel.json
gzip -dc docs/research/packet-field-placement/direct-906.kernel.json.gz > /tmp/direct-906.kernel.json
sh scripts/check_upstream.sh --strict --kernel /tmp/direct-906.kernel.json
```
