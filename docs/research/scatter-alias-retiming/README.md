# Fixed retiming of the zero-reread packet scatter

On the checked two-ABI alias graph, the original tape proves optimal at **883 cycles**. The zero-reread scatter retimes from 1,846 to **1,295 cycles**, with a proved lower bound of **1,000**. The aligned CSE form keeps the private sinks and yields **1,291 cycles**, with the same **1,000** lower bound. Both scatter solutions use the verified greedy hints. The matched runs configured four deterministic units, one worker and seed zero.

| Fixed physical tape | Source cycles | ALU / VALU | LOAD / STORE / FLOW | Pooled arithmetic lanes | Highest scratch word plus one |
| --- | ---: | ---: | ---: | ---: | ---: |
| Native | 883 | 10,471 / 5,273 | 1,655 / 95 / 861 | 52,655 | 1,302 |
| Zero-reread scatter | 1,846 | 10,599 / 5,210 | 1,728 / 1,698 / 878 | 52,279 | 1,536 |
| Aligned CSE, private sinks | 1,839 | 10,533 / 5,210 | 1,728 / 1,698 / 877 | 52,213 | 1,536 |

| Fixed physical tape | Raw engine floor | Precedence path | One-sided resource floor | CP-SAT incumbent / bound | Deterministic units consumed |
| --- | ---: | ---: | ---: | ---: | ---: |
| Native | 879 VALU | 882 | 883 FLOW | 883 / 883 OPTIMAL | 0.047772235 |
| Zero-reread scatter | 884 ALU | 920 | 950 STORE | 1,295 / 1,000 FEASIBLE | 4.000859747 |
| Aligned CSE, private sinks | 878 ALU | 915 | 950 STORE | 1,291 / 1,000 FEASIBLE | 4.000404546 |

The two-sided STORE check proves both scatter floors before search. At makespan 999, the first scatter confines 1,568 stores to ticks 96–878, with capacity for 1,566. The aligned form confines 1,575 to ticks 92–878, with capacity for 1,574. Each certificate was checked against its own source graph. The 1,568 original scatter charges include 504 scalar stores with singleton tree footprints, 1,024 scalar stores with two-address tree footprints, 28 tree VSTOREs and 12 Values VSTOREs. Both ABIs give those same counts. The aligned producers save 66 arithmetic lanes and one FLOW issue while keeping the same STORE count and floor. The aligned tape also moves its shared prologue for scratch fit.

## Memory and replay contract

The source proofs use both fixed height-10 headers, 256 initially zero index words, and arbitrary tree and Values words. The per-slot observer reads the abstract scratch and memory before bundle writes commit. Every memory access has a proved footprint. The observer checks that its per-slot union equals the source frame proof's bundle union. The independent all-pairs audit checks 25,950 potentially overlapping pairs per ABI for native and 343,812 per ABI for either scatter. Unknown addresses abort preparation. [Receipts and full STORE window certificates](receipts.json.gz)

The retimer preserves physical instruction and scratch operand identities. It preserves scratch RAW, WAR and WAW edges and the source order of every potentially conflicting memory pair. The model allows a read before a same-tick write and preserves coissue and source slot order for potentially overlapping simultaneous stores. The reported floor is for that conservative alias graph and fixed encoding. Additional address facts, instruction alternatives or scratch reallocation change the model.

For every selected tape, the simulator matched its source's complete final memory on both ABIs at seeds 123 and 9241. The Values matched the reference and the protected header and tree matched their initial image. The greedy alternatives and the selected schedules have the same multiset of engines, opcodes and physical operands as their respective sources.

## Reproduction

The driver uses the per-address pair audit from #673 at revision `01d935e1` and the mandatory-window implementation from #676 at revision `8a6c4b07`. Set `ALIAS_673` to a checkout of the former. The local source frame checker adds a pre-bundle observer to the scatter producer's all-input frame proof. Use OR-Tools 9.15.6755 and the authenticated physical tapes. The output directories must be fresh.

```sh
export PYTHONPATH=".:${ALIAS_673:?}/docs/research/ssa-gather-fields"
study=docs/research/scatter-alias-retiming
python -m scripts.build_slot run --slot S --who scatter-fixed --minutes 7 \
  --purpose 'Matched fixed scatter retiming' -- \
  python "$study/retime.py" "$ORIGINAL_883" "$SCATTER_1846" "$OUT/matched"
python -m scripts.build_slot run --slot S --who scatter-aligned --minutes 7 \
  --purpose 'Matched fixed aligned retiming' -- \
  python "$study/retime.py" "$ORIGINAL_883" "$ALIGNED_1839" "$OUT/aligned" \
    --arm scatter --scatter-label aligned-private \
    --scatter-sha 6f301df80a85350d73328c41ee526d1869008a0f70ddb3099583f010ebe4232a
```
