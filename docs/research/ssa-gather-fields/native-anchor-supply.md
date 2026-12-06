# What five-word records cost on the native compiler

The compiler can change the D5 row stride from three to five without adding an address instruction per group. It can also read the two extra words as candidate descendant addresses and remove 32 R7 vector multiply-adds. On the full workload the resulting two-field implementation takes **890 cycles**, compared with **884** for the arithmetic implementation on the same relocated D7 table. Collecting the fields into usable vector operands dominates the saving. The results come from ordinary native compiler inputs, with no reference schedule or physical overlay as an input. [Region-aware carry](../region-aware-packet-carry/README.md) · [Full receipts](native-anchor-supply.json)

All programs here have an explicit graded memory contract. They change 384 Tree words, leave the header intact, and return the correct Values on both machine layouts. Their intervals apply to the corresponding graded exports. The separate ordinary 883 schedule and reversible Tree experiments have different frame behavior.

## Full native CP-SAT results

Each row is a separate native instruction graph. Each solve used two deterministic units and one worker. The second solve adds one proved lower bound to the identical graph. Every returned assignment was replayed through native lowering, checked against the SSA and physically executed on two seeds under both ABIs.

| R7 implementation | Initial model bound | Proved and added bound | Replayed cycles, both solves | Deterministic work, initial / strengthened |
| --- | ---: | ---: | ---: | ---: |
| Arithmetic from the prior address | 878 | **882** | **884** | 2.13692 / 2.13688 |
| One stored pointer plus an arithmetic digit | 883 | **887** | **889** | 2.03005 / 2.03259 |
| Two stored pointers plus a selection | 884 | **887** | **890** | 2.14558 / 2.14558 |

The source certificate counts unconditional and balanced arithmetic issues, bounds service during the first three ticks, and charges the final arithmetic to mandatory stores. The three startup projections together consumed 0.1041, 0.0910 and 0.0797 deterministic units respectively, in addition to the full solves. Widening the startup window through seven ticks at 0.2 deterministic units per projection retained the same three bounds. The added row improved the reported dual bound on each arm. Each arm returned the same instructions and issue dates as its greedy hint. Per-group choice among these three graph structures remains a separate experiment.

## Where the work moves

| Native greedy control | Cycles | Arithmetic lanes | LOAD | FLOW | STORE |
| --- | ---: | ---: | ---: | ---: | ---: |
| Arithmetic, stride three | 884 | 52,674 | 1,707 | 860 | 95 |
| Arithmetic, stride five with two padding words | 886 | 52,762 | 1,711 | 860 | 103 |
| Two stored pointers, setup from separate literals | 914 | 52,989 | 1,771 | 860 | 103 |
| Two stored pointers, shared setup increments | 890 | 52,989 | 1,712 | 860 | 103 |
| One stored pointer, arithmetic digit | 889 | 52,953 | 1,710 | 828 | 99 |
| One stored pointer, select-based digit | 902 | 52,697 | 1,710 | 892 | 99 |

Let `I` be the Index base, `r` the D3 row, and `q` the two-bit descendant offset. The incoming pointer is `p = I + 3r`. For a D5 stride `v`, the address is `I + 24 + v(4r + 3 − q)`. The compiler expresses this with coefficient `m = 4v / 3` in 32-bit modular arithmetic and adjustment `(1 − m)I + 24 + v(3 − q)`. Division by three uses its modular inverse. The source audit found that expression in all 32 groups for each tested stride. Both the original and padded programs have 56 R5 address multiply-adds in their SSA. The padding control pays for eight more block addresses, eight further wide stores and 64 zero-filled words during setup. Its extra constants and broadcasts are shared.

## Why register assignment alone cannot recover the 512 copies

The two-field native tape includes 512 distinct scalar additions of zero. Each copies a word from a VLOAD result into one of the two vector inputs to a later VSELECT. The checker matches them to actual issued ALUs and traces their scalar aliases, the VLOADs, the overlapping packet selections and both physical VSELECT operands. [Copy-bound checker](anchor_copy_bound.py)

* The existing child readout lays out four eight-word VLOAD destinations two words apart. For fields 3 and 4, each following VLOAD overwrites both fields of its predecessor. The eventual whole-vector consumer requires contributions from all four loads. Only the last packet's two fields can still be forwarded in place. Each eight-lane group has two such windows.
* The two collected vectors are simultaneously live. Forwarding both adjacent fields of the same packet into their corresponding lane would put the two vector bases one word apart. The native allocator requires disjoint eight-word inputs. At most one field from that packet can therefore be forwarded.

An exact CP-SAT relaxation grants each window arbitrary scratch placement and drops all other lifetimes and issue-port limits. At most **2 of 16** copies per group can disappear. At least **448 of 512** remain across the program. With all other operations fixed, at least 52,925 arithmetic lanes remain, giving an **883-cycle** pooled floor. Even granting overlap between the two result vectors gives an 882-cycle floor. Granting free removal of *every* copy would still leave 52,477 lanes, 877 above the 860-cycle capacity.

These bounds identify a change in program representation worth pursuing. The two stored addresses differ by six for every row. A compiler that proves that relationship can carry one field and reconstruct the selected address using the predicate. Whether that saves cycles depends on the new arithmetic, its release dates, and what it enables the subsequent R9 address to reuse. The separately compiled one-field arm shows the cost of one such representation.

## Reproduction

Use the project Python environment and a native extension built with CP-SAT and the region-aware carry fix. The native build and Python OR-Tools solve run in separate processes. From the checkout root, set `OUT` to a new task directory and run the following for each of `arithmetic`, `single` and `half`. Use `CAP=884`, `889` and `890` respectively. The six greedy controls are listed by the driver's help command.

```sh
export PYTHONPATH=.:packages/cpsat_lab
study=docs/research/ssa-gather-fields
python scripts/build_slot.py run --slot any-build --who anchor-native --purpose 'compile native controls' --minutes 3 -- \
  python "$study/native_anchor_study.py" "$ARM" greedy "$OUT/machines/$ARM"
python scripts/build_slot.py run --slot any-build --who anchor-export --purpose 'export native model' --minutes 3 -- \
  python "$study/native_anchor_study.py" "$ARM" export "$OUT/exports/$ARM"
python scripts/build_slot.py run --slot S --who anchor-plain --purpose 'solve original model' --minutes 3 -- \
  python "$study/native_anchor_study.py" "$ARM" solve "$OUT/exports/$ARM"
python scripts/build_slot.py run --slot S --who anchor-floor --purpose 'prove and apply lower bound' --minutes 3 -- \
  python "$study/native_anchor_study.py" "$ARM" solve "$OUT/exports/$ARM" --endpoint-at "$CAP"
for dir in "$OUT/exports/$ARM" "$OUT/exports/$ARM/strengthened"; do
  python scripts/build_slot.py run --slot any-build --who anchor-replay --purpose 'lower and replay assignment' --minutes 3 -- \
    python "$study/native_anchor_study.py" "$ARM" replay "$dir"
done
python scripts/build_slot.py run --slot S --who anchor-geometry --purpose 'prove scratch geometry' --minutes 1 -- \
  python "$study/anchor_copy_bound.py" "$OUT/machines/half/greedy.ssa.json" "$OUT/machines/half/greedy.kernel.json"
```
