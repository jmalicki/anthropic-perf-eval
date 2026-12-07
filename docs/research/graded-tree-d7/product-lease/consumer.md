# Running the four-pointer child records

The eight-parent, 32-child product layout runs a full 16-round, batch-256, height-10 program on both header ABIs. It derives D3 and D5 addresses with one signed FMA each. It then chooses the D7 cursor from four pointers staged in the D5 record. The D7 gathers and the round-9 address computation still consume the original D7 cursor versions. This experiment uses the exact joined tagged program from the [signed-parent study](../signed-parent.md) and the [40 certified stage clocks](placement.json).

The builder reads the actual header's Tree and Indices pointers. At each old setup store, it captures the three original payload words before the source scratch binding can overwrite them. It then emits one eight-word store at each selected stage clock. A store to borrowed Values words stays after original reads on the same source tick. Parent padding and the last child lane contain zero. Every child stores its four outgoing pointers in lanes 3 through 6, indexed by twice the next branch bit plus the following bit.

Each D5 record arrives as a per-query eight-word load. Direct selection uses three scalar FLOW selects per query. Hybrid selection uses two scalar selects per query and one vector select per eight queries. Both keep 879 outgoing fields in new scratch words across intervening clobbers. The vector alternative copies all 1,024 fields into four columns, then uses three vector FLOW selects per eight queries. These are paid instructions. All three routing methods preserve the original three lookup payloads and produce the same D7 pointer.

| Physical tape | Cycles | ALU | VALU | LOAD | FLOW | STORE |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Joined tagged source | 1,080 | 10,514 | 5,241 | 1,684 | 857 | 118 |
| Direct | 2,050 | 11,753 | 5,146 | 1,734 | 1,577 | 136 |
| Hybrid | 1,826 | 11,753 | 5,146 | 1,734 | 1,353 | 136 |
| Vector | 1,394 | 11,898 | 5,146 | 1,734 | 905 | 136 |
| Vector with adjacent bundle packing | 1,354 | 11,898 | 5,146 | 1,734 | 905 | 136 |

The source calendars peak at 1,044 live words under the existing model. The physical scratch verifier checks 144,097 reaching reads for each scalar-first variant and 144,387 for the vector variant. Adjacent packing keeps physical bindings and operation order within each engine. It checks the issue caps, preserves scratch producer and overwrite order, and keeps a later memory operation after any earlier store. All four outputs replay for seeds 1, 67, 123 and 9241 on both ABIs, preserving headers and the rest of Tree beyond the existing 511-word temporary region, and producing all 256 output words. An independent symbolic check pairs 1,536 memory address relations per ABI and equates all 256 final output terms. All nine vendored tests pass for the packed vector tape. The unpacked vector tape misses the vendored 1,363-cycle speed threshold.

These are source-calendar controls with no optimization solve. Even with ideal scheduling, the packed vector tape's operation counts alone require at least 885 cycles at 60 arithmetic lanes per cycle, or 992 cycles with the current fixed ALU assignment. Those bounds apply to these emitted instructions and do not price a different packet representation or work removed from the surrounding kernel.

## Reproduce

Generate the unstripped 1,180-bundle source and corresponding address audit by following [the lease study](README.md). The exact source instruction digest is `52d69679aa1f8a8880f5a3314e2653810ba214aa5b16ecfc29ad46617d9cd732`. From the repository root, with fresh output paths and the project's Python, run

```sh
# Set out to the directory containing source.json and audit.json from the preceding lease study.
s=docs/research/graded-tree-d7/product-lease
PYTHONPATH=. python "$s/consumer.py" "$out/source.json" "$out/audit.json" "$s/placement.json" \
  "$out/vector-packed.json" --mode vector --compact --provenance "$out/vector-packed-provenance.json"
PYTHONPATH=. python "$s/../pure_replay.py" "$out/vector-packed.json" --grader
```

Omit `--compact` for the source-calendar vector output. Repeat with `--mode direct` or `--mode hybrid` and distinct output paths for the other controls. The receipts map retained source instructions to actual physical slots, name each old payload source and new stage store slot, and identify the original D5-load and D7-load groups. The packed tape instruction digest is `6a3657db19caede4139d62040c95b84ce416e9a4ecd5f3a2073c1aeb5bd06936`.
