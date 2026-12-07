# Composing the terminal cursor with late pointer palettes

Rebasing the two terminal reads removes 256 select terms from each matched expression graph. It leaves the strongest arithmetic window unchanged in every comparison. A separate engine-count model starts from the physically replayed guarded 894-cycle tape. Its ABI8 result at a horizon of 860 uses **51,588 of 51,600 pooled arithmetic lanes**, **1,720 of 1,720 LOAD** and **860 of 860 FLOW** issues. That leaves 12 arithmetic lanes for any costs omitted by the model.

## Matched expression graphs

Let `P` be the original penultimate pointer, `B` the tree base, and `b` the low bit of the lazy hash. The original reads demand `P + 7` and `2P + 9 − B − b + 7`. Moving the penultimate payload to lane `k` sets the new pointer `P′ = P + 7 − k`. The existing odd-mask XOR supplies `t = 1 − b`, so the terminal VLOAD can start at `2P′ + t`. Its demanded lane is `1 − B + 2k`.

| Penultimate payload lane | ABI7 terminal lane | ABI8 terminal lane |
| ---: | ---: | ---: |
| 4 | 2 | 1 |
| 5 | 4 | 3 |
| 6 | 6 | 5 |

The bit-vector checks cover both demanded addresses and both eight-word read footprints for each pair in the table, using the level-nine heap indices 511–1022. The reads can extend into the disposable indices region. The two ABIs require opposite terminal-lane parity for this address form, even if they use different penultimate lanes. The expression comparison uses `k = 6`, matching the specialized bodies in the guarded control.

The checker starts from [the dual16-887 tape](../interleaved-pooled-retiming/dual16-887.json.gz) and applies the [four-field late pointer rewrite](../packet-recoding-proof/late-pointer.md) to identical groups on both sides. It matches all 256 terminal cursors in every graph. A matched pointer may feed only its expected load lanes and, for the penultimate pointer, the terminal address calculation. The matcher also checks direct store address and value operands. Both original reads demand exactly one lane. The term rewrite shifts the palette leaves, then rebuilds every downstream use of the two loaded words from the store roots.

| Missing-high groups | Existing dual groups | Free pointer fields | Mandatory arithmetic terms | Select terms before → after | Coupled deficit at 860 before → after | Graph floor before → after |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 0 | 0 | 0 | 51,588 | 5,522 → 5,266 | 128 → 95 | 864 → 864 |
| 14 | 0 | 336 | 51,364 | 5,858 → 5,602 | −54 → −87 | 860 → 860 |
| 8 | 16 | 448 | 51,332 | 5,970 → 5,714 | −72 → −105 | 860 → 860 |
| 16 | 16 | 640 | 51,204 | 6,162 → 5,906 | −176 → −209 | 858 → 858 |

Each row also drops one flexible immediate add. Both ABIs give the same results. Positive deficits exceed capacity. The checker prices the original memory-read dependence with unlimited scratch, free fields where granted, and pooled repacking. The graph floors are necessary bounds for the normalized expressions. The per-horizon engine counts below use a different source and model. [Term receipt](terms.json) · [Window calculation](../packet-recoding-proof/README.md)

## Engine counts on the guarded paths

The guarded control replays at 894 cycles under both ABIs and starts at 52,113 pooled arithmetic lanes and 1,715 LOAD issues. FLOW starts at 829 for ABI7 and 830 for ABI8. The model prices the separate and shared producer routes with their recurring LOAD, FLOW and STORE costs from the late-pointer study. It charges 64 scalar midpoint definitions if any palette route is used, with the option to issue each on FLOW instead of ALU. It credits a coefficient broadcast and its literal only when the required cohort has been fully replaced.

The guarded traces expose 37 broadcasts, including six whose consumers can take the source through binary operations and three with a single demanded lane. These two classes and the eligible retired coefficients are disjoint on the source. The model can also buy broadcasts back through a memory bank and move literal materialization off LOAD. The source-literal policy caps ALU replacements at the number of literal sites with a one-operation recipe from words available at that source bundle, adjusted for retired literals. FLOW literal alternatives use the remaining budget. The model enforces aggregate disjoint materialization counts and leaves the concrete producer, operand and destination assignments to scheduling.

| Choices at horizon 860 | ABI7 arithmetic | ABI8 arithmetic |
| --- | ---: | ---: |
| Original guarded path | 52,113 | 52,113 |
| Forced palette on all 32 groups, literals kept on LOAD | Infeasible | Infeasible |
| Open palette scope, literals kept on LOAD | 51,839 | 51,840 |
| Open palette and banked broadcasts, unrestricted literal alternatives | 51,616 | 51,623 |
| Add forwarding and narrowing to the unrestricted case | 51,550 | 51,551 |
| Forwarding and narrowing with source-literal cap and 64 setup operations | 51,581 | **51,588** |
| Source-literal case with free setup | 51,517 | 51,524 |

The priced ABI8 assignment uses 12 missing-high groups (2 separate and 10 shared) and 16 existing dual groups (1 separate and 15 shared). It banks 27 broadcasts, forwards six and narrows three. It places 20 literals on ALU and 11 on FLOW, with one of the 64 midpoint definitions on FLOW. It consumes 1,701 of 1,720 STORE slots. Opening palette scope lets the model leave four missing-high groups native in this assignment.

The model pools arithmetic across the whole horizon. It omits the issue calendar, scratch and vector lane allocation, memory ordering, and bank placement and restore costs. It also grants movement of literal operands, broadcasts and narrowed producers within that count budget. The 860 results establish count feasibility for the modeled choices only. The physical replay is the original guarded control at 894 cycles. [Resource receipt](resources.json) · [Guarded producer and replay receipt](https://github.com/jmalicki/anthropic-perf-eval/tree/975b8a454f018900b642fe54ea38bb4e7a869203/docs/research/dual16-terminal-coordinate)

## Reproduction

Run from the repository root with the project Python dependencies, Z3 4.15.8 and OR-Tools 9.15.6755. The count solver uses one worker, seed zero and a one-unit deterministic budget per case. It requires an optimum or a proved infeasibility before writing each result. The guarded resource check replays seed 123 at height 10, 256 items and 16 rounds, and checks Values, the protected frame and the 894 cycles on each ABI.

```sh
set -e
set -o pipefail
study=docs/research/cursor-family-composition
export PYTHONPATH=.:docs/research/packet-recoding-proof
python "$study/compare.py" | diff -u "$study/terms.json" -

guarded_tape=$(mktemp)
trap 'rm -f "$guarded_tape"' EXIT
git fetch origin pull/710/head
git show 975b8a454f018900b642fe54ea38bb4e7a869203:docs/research/dual16-terminal-coordinate/guarded-894.json.gz > "$guarded_tape"
python "$study/ports.py" "$guarded_tape" | diff -u "$study/resources.json" -
```
