# Bind static record packs directly to their suppliers

The two-bank program stages 40 records. Its baseline uses 120 scalar copies to pack the three payload words of each row and eight more copies to zero unused padding. The store sees the same payload when the allocator places each original reaching version at its row's lane in the VSTORE window. This adds relative scratch constraints and extends the original versions to the later store. A relative position can only be reused when the two live intervals are disjoint.

The experiment uses the same family of product layouts and the same stage readiness and first-read windows as the two-bank producer. It tries direct binding before spending any copies. The one-capture search prioritizes payload versions that occur in the binding conflicts. For example, the first 20-store layout ties a new outgoing-pointer word to the same scratch position as a version still needed by a retained D7 VSTORE. Delaying the store removes that collision while prolonging other live intervals. Capturing one word from the affected row preserves the original layout and binds the other 119 directly.

Splitting that conflicting pack removes the relative scratch ties between its two rows. The stage planner gives each row its own VSTORE and derives precedence from the physical eight-word footprints and the demanded fields in their neighbors. The conflicting pointer's latest retained reader supplies an additional release bound for the affected store. This yields 21 setup VSTOREs at the original product layout. One existing address supplier also covers the new VSTORE, so the program adds only a STORE issue. An alternate zero-copy layout uses 15 double-row stores and ten single-row stores under the original earliest-date policy.

| Arm | Setup VSTOREs | Payload copies | Padding copies | ALU | VALU | LOAD | FLOW | STORE | Source cycles | Retimed cycles | Retimed peak |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Copy-based | 20 | 120 | 8 | 10,642 | 5,212 | 1,685 | 887 | 372 | 1,287 | 923 | 1,200 |
| Coalesce, same layout | 20 | 1 | 0 | 10,515 | 5,212 | 1,685 | 887 | 372 | 1,279 | 923 | 1,207 |
| Split the conflicting pack | 21 | 0 | 0 | 10,514 | 5,212 | 1,685 | 887 | 373 | 1,279 | 923 | 1,212 |
| Zero-copy layout | 25 | 0 | 0 | 10,514 | 5,212 | 1,685 | 890 | 377 | 1,284 | 926 | 1,237 |

All four source allocations peak at 1,035 live scratch words. Retiming uses the same deterministic first-use list scheduler and physical scratch reallocator for all arms. The split removes 128 scalar copies at the same measured makespan. The alternate layout takes three more retimed cycles and five more STORE issues than the 20-store coalesced arm. The stage-binding search evaluates enumerated layouts and the supported store-calendar policies and capture budgets.

All four arms verify the complete record manifest against the source layout, source payload versions and audited D3/D5 readers. The checker verifies 152 supplied data and pointer words and 45,056 possible demanded field reads on each ABI. It tracks the reaching STORE and lane for each addressed word and traces demand backwards through RAM and scratch. This includes physical overreads that a later VSTORE forwards into unused D7 padding. It treats header, protected Tree tail and Values stores as observers and checks the final header and protected Tree frame symbolically on both ABIs. The checker pins both the tagged source tape and its producer audit, including the reader roles. It hashes parsed JSON in producer order so whitespace can vary. New proofs record both digests. Retimed replay of a legacy proof still requires the pinned audit, the original stage tape, and a full slot map. The copy-count metadata does not control verification. The three coalesced tapes pass both ABI replays for four seeds each before and after retiming. Their retimed tapes pass all nine vendored tests. [Issue and proof receipts](stage-binding.json)

## Compose with literal port selection

A separate pass can emit a LOAD for an immediate addition whose result is the same constant on both ABIs. Applied before the same first-use retimer, it moves 12 FLOW issues to LOAD in the 20-store arm and 11 in the split arm. The 20-store arm finishes at 912 cycles with 1,285 peak scratch words. The split finishes at 913 with 1,286. Both tapes pass the eight ABI and seed replays and the nine vendored tests. The split remains the cheaper ALU encoding, and the two alternatives place different loads on the other engines. [Literal port producer](https://github.com/jmalicki/anthropic-perf-eval/pull/812)

## Reproduce

Generate the 1,180-bundle tagged source and its audit with the [tagged producer](../signed-parent.md). Keep its `--strip-unused` flag, which removes dead pure issues while retaining the bundle positions used by the audit. Run the builder, retimer, literal conversion and checks from this checkout with the project Python on PATH. Use an absolute output directory and fresh filenames.

```sh
study="$PWD/docs/research/graded-tree-d7"
for arm in copy coalesce split zero; do
  PYTHONPATH=. python "$study/product-lease/base_bank.py" "$out/source.json" "$out/audit.json" \
    "$out/$arm.json" --stage-binding "$arm" --provenance "$out/$arm-proof.json"
  PYTHONPATH=.:docs/research/vectorize-scalar-users python \
    "$study/first_use_retime.py" "$out/$arm.json" "$out/$arm-retimed.json" --slot-map "$out/$arm-map.json"
  PYTHONPATH=. python "$study/product-lease/base_bank.py" "$out/source.json" "$out/audit.json" \
    "$out/$arm-retimed.json" --provenance "$out/$arm-proof.json" --bank-source "$out/$arm.json" \
    --check-slot-map "$out/$arm-map.json" \
    --retimed-provenance "$out/$arm-retimed-proof.json"
  PYTHONPATH=. python "$study/pure_replay.py" "$out/$arm-retimed.json" --grader
done
```

Run the negative control on the verified split source. It swaps two real D3/D5 reader labels while keeping the source tape, slot references and role counts unchanged. It also strips or corrupts stage records and forwards one D3 padding lane to the protected Tree boundary. The verifier rejects each change. Both simulators independently confirm the protected-word change.

```sh
PYTHONPATH=. python "$study/product-lease/stage_negative.py" "$out/source.json" "$out/audit.json" \
  "$out/split.json" "$out/split-proof.json"
```

For the composed comparison, run the literal pass before retiming each source.

```sh
for arm in coalesce split; do
  PYTHONPATH=. python \
    "$study/product-lease/literal_port.py" "$out/$arm.json" "$out/$arm-literal.json"
  PYTHONPATH=.:docs/research/vectorize-scalar-users python \
    "$study/first_use_retime.py" "$out/$arm-literal.json" "$out/$arm-literal-retimed.json"
  PYTHONPATH=. python "$study/pure_replay.py" "$out/$arm-literal-retimed.json"
  PYTHONPATH=. python "$study/pure_replay.py" "$out/$arm-literal-retimed.json" --grader
done
```
