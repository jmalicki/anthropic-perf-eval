# Gathering one successor base through two store banks

An eight-parent, 32-child layout with four words per child fits entirely inside disposable Indices on both header ABIs. Child fields 0–2 are the original payload. Field 3 is the base pointer for the four outgoing D7 records. Each child VLOAD supplies its scalar base directly to a STORE in the query's bank lane. One VLOAD reloads all eight bases after their stores. Two FMAs subtract eight times the first late branch bit and four times the second. The existing D7 gathers and round-9 address path continue to consume the resulting cursor.

The placement search finds 18 minimum-span layouts with four-word row alignment, a 200-word live span and 204-word VLOAD span. Nine layouts admit packed stage clocks on the joined source, including six with 20 packed stores. The selected layout is the first of the six under the deterministic enumeration. For Indices base I and the original Boolean path bits, it forms these addresses.

```text
P3 = I + 64 + 4*b0 + select(b1,24,16)*(2-b2)
P5 = P3 + select(b3,40,-40)*(2-b4)
P00 = Tree + 55 + 64*(7-4*b0-2*b1-b2) - 32*b3 - 16*b4
P7 = P00 - 8*b5 - 4*b6
```

The bank occupies Indices offsets 208–215 and 216–223. It is disjoint from the entire D3/D5 read span, including unused lanes. A bank is free again after the reload, while its former contents live in scratch for the two FMAs. On the source clock, no more than two groups overlap when the reload follows the last store immediately. The pack setup generates bank and row addresses from the runtime Indices pointer with FLOW add-immediate, and generates outgoing bases from the runtime Tree pointer. It uses no additional constant LOAD. Staging 20 full eight-word stores replaces 22 source setup stores, and 32 reloads plus 31 removed constant LOADs leave a net increase of one LOAD.

| Tape | Cycles | ALU | VALU | LOAD | FLOW | STORE |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Joined tagged source | 1,080 | 10,514 | 5,241 | 1,684 | 857 | 118 |
| Tagged source after first-use retiming | 886 | 10,514 | 5,241 | 1,684 | 857 | 118 |
| Four-field routing with adjacent packing | 1,354 | 11,898 | 5,146 | 1,734 | 905 | 136 |
| Two-bank routing with adjacent packing | 1,287 | 10,642 | 5,212 | 1,685 | 887 | 372 |
| Two-bank routing after retiming, either priority | 923 | 10,642 | 5,212 | 1,685 | 887 | 372 |

The two-bank representation replaces 1,024 field copies with 256 scalar STOREs and 32 VLOADs. The 35 unused LOAD slots at a horizon of 860 do not overcome the arithmetic count. The bank tape issues 52,338 arithmetic lanes, which requires at least 873 cycles at 60 lanes per cycle. The fixed issue assignments require at least 887 cycles for each of ALU and FLOW. These bounds apply to this emitted work. Both retiming arms use the same deterministic greedy forward/backward procedure with no solver. The first-use arm peaks at 1,200 live scratch words and checks 144,620 reaching reads.

On each ABI, the checker enumerates conservative addresses for every memory issue. It rejects any unlisted operation that could touch a bank word, verifies that each scalar STORE is supplied by its corresponding D5 VLOAD's field 3, and verifies that each reload sees exactly its eight associated STOREs rather than earlier occupants. The retimed check authenticates the original bank tape against its recorded digest, requires a bijection between all original and retimed issue slots, and checks every mapped opcode, immediate and reaching scratch definition before following the remapped bank stores and loads. An independent correlated check on both tapes proves all 256 actual bank forwards per ABI, the D7 and R9 address paths, and the equality of all 256 final Values words. For the 923-cycle tape the checker discharges 1,536 address relations per ABI through ten distinct 32-bit UNSAT queries. [Correlated proof and receipts](https://github.com/jmalicki/anthropic-perf-eval/blob/299f2cd1766856698bef4a9e137e14569f8e7606/docs/research/graded-tree-d7/product-lease/single-base.json) Both tapes replay for four seeds per ABI and preserve the original output and frame contracts. The retimed tape passes all nine vendored tests.

## Binding and engine controls

Allowing each group a private bank and dropping physical scratch reuse dependencies leaves a 897-cycle FLOW floor on the source graph under the same instruction encodings. All 887 FLOW instructions must issue at least ten ticks before completion, even after removing 480 memory edges for bank sharing. This is an analytical relaxation, without a physical allocation for the private banks. Separately, transforming 12 constant-result FLOW additions into literal LOADs and rerunning the same retimer yields a physically verified 912-cycle program with a different issue mix. Both controls and their replay scope are documented with the [independent checker](https://github.com/jmalicki/anthropic-perf-eval/blob/299f2cd1766856698bef4a9e137e14569f8e7606/docs/research/graded-tree-d7/product-lease/README.md).

CP-SAT retained the 923-cycle hint and raised the lower bound to **910 cycles** on that tape's fixed physical scratch binding, two-bank memory dependencies, and issue encodings. It returned `FEASIBLE` at its deterministic limit with 13,588 branches. The requested budget was 2 deterministic units and the solver consumed 3.130573, recording the first incumbent at 0.017489. The returned program has the same instruction digest as the verified hint. Rebinding scratch or changing bank addresses or encodings can change this bound. [Fixed-graph solver receipt](base-bank-fixed-cp.json)

## Reproduce

Use the [tagged producer](../signed-parent.md) to generate the 1,180-bundle unstripped source and its matching audit. The historical run used retiming and fixed-graph solver helpers from `a57a8662`. Starting with the two producer files in an absolute `out` directory, the bank construction, retiming, verification and solve below run from this checkout with the project Python on `PATH` and fresh output paths. On integration with `349dbb50`, the updated helpers reproduced the historical tape, slot map and checked provenance byte for byte, including the 923/910 fixed-graph result and its 3.130573 deterministic units. Run the final CP-SAT command under the repository solver slot.

```sh
study="$PWD/docs/research/graded-tree-d7"
s="$study/product-lease"
PYTHONPATH=. python "$s/base_bank.py" "$out/source.json" "$out/audit.json" "$out/bank.json" \
  --provenance "$out/bank-provenance.json"
PYTHONPATH=.:docs/research/vectorize-scalar-users python \
  "$study/first_use_retime.py" "$out/bank.json" "$out/bank-retimed.json" --slot-map "$out/slot-map.json"
PYTHONPATH=. python "$s/base_bank.py" "$out/source.json" "$out/audit.json" "$out/bank-retimed.json" \
  --provenance "$out/bank-provenance.json" --bank-source "$out/bank.json" --check-slot-map "$out/slot-map.json" \
  --retimed-provenance "$out/bank-retimed-provenance.json"
PYTHONPATH=. python "$study/pure_replay.py" "$out/bank-retimed.json" --grader
PYTHONPATH=. python docs/research/vectorize-scalar-users/full.py \
  "$out/bank-retimed.json" "$out/bank-fixedcp" --arms original --budget 2
```

The adjacent-packed tape's instruction digest is `89a5e01fc9da8df1eaf2affdb603052d5c59e2b3de1a793b3fef2b4326070796`. The first-use retimed tape's digest is `17499abe53be8bc51de1a6b6618be7cdd424e76294cc187b6e87b45a93356d08`.
