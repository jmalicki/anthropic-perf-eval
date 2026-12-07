# Joint scheduling of a four-field packet bank

The optional native `cpsat_packet_payload_choice` argument takes one eligible four-field bank ordinal. Its three implementations share a vector output. The original does 32 scalar stores and reloads their eight destinations. The direct implementation issues 16 scalar selects and one vector select. The copied implementation issues 32 scalar copies and three vector selects. Scheduling and physical register allocation cover the complete source graph.

The offer checks the original routing predicates, lane order, disjoint bank and sink, and unconditional overwrites of all 16 words before another read or final observation. The compiler materializes memory dependencies around the choice. Independent and named constant suppliers can stay live, so this model does not assume all exclusive-looking loads disappear.

The two compressed protobuf files are exact native inputs for the reduced fixtures. Use one worker, seed zero, and the same two-unit deterministic budget for every arm. The driver adds one equality for each forced arm, retaining the original hint, variables, objective, and all resource and precedence constraints. Bounds on a pinned row apply only to its implementation. The open row covers all three.

```sh
study=docs/research/joint-packet-payload
PYTHONPATH=packages/cpsat_lab python "$study/controls.py" "$study/ordinary.pb.gz" "$study/spread.pb.gz"
cargo test --manifest-path scheduler_rs/Cargo.toml --features cpsat --lib matched_scalar_payload_bank_routes -- --ignored --nocapture
```

Native open fixture replay checks every final memory word under both headers and three initial salts. The ordinary fixture attained 36 cycles and proved 36 at 1.623983 deterministic units. With 96 extra output rows it attained 87 with a bound of 58 at 2.499360 consumed units. Both selected copies and omitted 20 private suppliers. The original fixed-source controls and independently replayed full 887-cycle tapes are in the parent selected-packet-payloads study.

| Fixture | Bank | Direct FLOW | Copied vectors | Open cold | Open optimum using fixed witness |
| --- | ---: | ---: | ---: | ---: | ---: |
| Ordinary | 45 / 37 | 47 / 47 | 36 / 36 | 36 / 36 | 36 |
| 96 more output rows | 76 / 74 | 60 / 58 | 58 / 58 | 87 / 58 | 58 |

Each cell gives incumbent / lower bound. Selecting copied vectors adds only the single implementation equality to the open program. Its 58-cycle feasible schedule and the open lower bound of 58 therefore close the spread fixture. The cold open run itself returned 87. [Exact arm budgets and source hashes](paired.json).
