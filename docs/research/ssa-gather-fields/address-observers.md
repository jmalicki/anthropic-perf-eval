# When does changing a load address retire its producer?

The ordinary 883-cycle tape has 32 eight-lane gathers in each of rounds 5, 7, 9 and 10. Every round-5, round-7 and round-9 address supplies eight VLOAD address operands and one later vector multiply-add. Round 10 has no further address consumer. The checker binds the operands to reaching definitions on the scheduled tape, including scratch reuse.

Giving the 768 load address operands in rounds 5, 7 and 9 free alternative inputs retires **zero arithmetic lanes**. The later multiply-adds keep the original addresses live. Replacing only the multiply-add inputs also retires zero. This explains why the [whole-address grants](packed-forwarding.md) credit more work than a transformation that changes just the loads.

| Rounds with free load inputs in every group | Ordinary arithmetic lanes left | After shallow relaxation |
|---|---:|---:|
| None | 52,655 | 51,887 |
| 5, 7 and 9 | 52,655 | 51,887 |
| 10 | 52,134 | 51,358 |
| 9 and 10 | 51,329 | 50,553 |
| 5, 7, 9 and 10 | 49,812 | 48,720 |

## Minimum replacements at 860

A candidate supplies the eight VLOAD addresses of one round and one group. The 1,024 target VLOADs across these four rounds and all stores stay. The shallow relaxation separately grants the outputs of 512 shallow VLOADs. Other consumers keep reading their original producers. The table gives the fewest candidates meeting three aggregate budgets simultaneously. At 860 ticks these are 51,600 arithmetic lanes, 860 FLOW issues and 1,720 LOAD issues. Each row charges the stated fee per selected candidate and gives its other inputs for free.

| Price per selected round/group | Ordinary source | With free shallow lookups, children and root XORs |
|---|---:|---:|
| Free | 48 | 12 |
| One vector arithmetic issue | 76 | 19 |
| Two vector arithmetic issues | Infeasible | 36 |
| One FLOW issue | 49 | 12 |
| Two FLOW issues | Infeasible | 12 |
| One LOAD issue | 48 | 12 |
| Two LOAD issues | Infeasible | 12 |
| One vector and one FLOW issue | 76 | 19 |

An ordinary 48-choice witness changes all four rounds in 12 groups and retains 51,599 arithmetic lanes, 813 FLOW issues and 1,655 LOAD issues. Both contexts retain all the stores. The shallow relaxation retains the genuine keys, hash states and predicates of its 64 groups.

These necessary resource conditions omit scratch placement and latency. Concrete replacements can also keep additional inputs live. Sharing new work between groups, replacing a downstream arithmetic use, eliminating an original load or changing another part of the program alters the scope of the bound.

## Closing the resource proof gap

An issue is required if any route connects it to an observed output through original inputs. Each route is a conjunction of selectors. A conjunction containing a smaller one adds no reachable cases. The first model encodes the resulting disjunctions directly and combines the costs of issues with identical predicates.

The second model enumerates choices in blocks of up to four related selectors. Each pattern records its replacement count, local resource costs and exact set of required shared issues. Two blocks are interchangeable when they have the same set of patterns. CP-SAT counts the blocks using each pattern and charges a shared issue once if any selected block needs it. Each count assignment expands to labeled choices on the original graph. This argument applies to the resources encoded. Adding placement or scratch constraints would require distinguishing blocks where those constraints differ.

| Load inputs available in all four rounds | Formulation | Groups found | Proven lower bound | Deterministic time |
|---|---|---:|---:|---:|
| Ordinary | Path predicates | 48 | 0 | 2.00004 |
| Ordinary | Block patterns | 48 | 48 | 0.000417 |
| Free shallow context | Path predicates | 12 | 0 | 2.00001 |
| Free shallow context | Block patterns | 12 | 12 | 0.000314 |

Both formulations in this comparison use the same arithmetic budget, one worker, seed zero and a two-unit deterministic limit. The selector predicates yield three interchangeable families among 32 blocks. Direct source walks check each witness and all 16 subsets of rounds for each context and consumer scope. The independent small graph in the regression test exercises nested paths, multi-resource tradeoffs and shared producers.

## Reproduction

Use the native SSA and kernel pinned by SHA-256 in [the receipt](address-observers.json).

```sh
PYTHONPATH=. python scripts/build_slot.py run --slot S --who address-observers --minutes 5 \
  --purpose 'Price reaching address uses' -- \
  python docs/research/ssa-gather-fields/address_observers.py "$SSA" "$KERNEL" > "$OUT/result.json"
cmp "$OUT/result.json" docs/research/ssa-gather-fields/address-observers.json
python -m pytest -q tests/test_port_work.py
```
