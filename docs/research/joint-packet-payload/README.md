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

Each cell gives incumbent / lower bound. Selecting copied vectors adds only the single implementation equality to the open program. Its 58-cycle feasible schedule and the open lower bound of 58 therefore close the spread fixture. The verifier replayed the 747- and 1,418-coordinate copied assignments on their respective unrestricted source protobufs with every coordinate fixed to its witnessed value. It recovered the same solutions at 36 and 58. The cold open run itself returned 87. [Exact arm budgets and source hashes](paired.json).

The full site-14 source includes the optional parallel-mux rule as in the parent study. Both register routes compete against the original bank with all 12,833 inline operations. Previously unobserved sink writes preserve their exemption only after checking a surviving covering write on the graph without the optional stores or reload. Rebuilding every alias edge without that exemption rejected the original hint and cold search returned UNKNOWN at 2.001539 deterministic units. The surviving-source check instead accepts the internal 908-cycle hint. Cold search selected the original bank at **908 / 883** in 2.00106 deterministic units. Physical replay verified 844 FLOW, 1,279 STORE, 1,671 LOAD, 5,422 VALU, 9,483 ALU and 1,353 peak live words. The 883 lower bound covers the complete native emission model for this one-site choice. [Full physical receipt](full-cold.json).

```sh
CPSAT_EXPORT_MODEL="$OUT/full.pb" python docs/research/selected-packet-payloads/build.py "$OUT/cold" --parallel-mux --joint-site 14 --budget 2
```

The full source hash is `e3ba517411c38491889f23f658180ad334814a5d51f7f20adf5eb2db8228eae5`. It has 73,379 variables and 404,624 constraints.

Full site 14 has three private FLOW address selectors (SSA operation IDs 5940, 5941 and 5942) and shared address setup. Against the bank, either alternate removes 32 STORE issues and one LOAD. Direct adds 14 net FLOW and zero arithmetic. Copies add 32 scalar ALU issues and zero net FLOW. Those are branch costs, independent of a choice of issue clocks.

The 887-cycle donor and the native bank source agree on all 12,833 operation IDs, opcodes, destinations, operands, regions and source coordinates. Importing 49,400 issue/mode/presence coordinates from the fixed model, including the original bank decision, allowed native CP-SAT to complete a 73,379-coordinate assignment at 887 in 0.032930 deterministic units. The completion bound with coordinates fixed applies only to the pinned calendar. The unrestricted lower bound remains 883.

```sh
mkdir -p "$OUT/replay"
cp "$OUT/full.pb" "$OUT/replay/model.pb"
gzip -dc docs/research/joint-packet-payload/887-assignment.json.gz > "$OUT/replay/solution.json"
CPSAT_REPLAY_DIR="$OUT/replay" python docs/research/selected-packet-payloads/build.py "$OUT/bank887" --parallel-mux --joint-site 14
```

A matched two-unit solve with the entire verified assignment supplied as a hint returned **887 / 883**, bank selected, at 2.001056 deterministic units. The resulting 73,379 values were identical to the supplied witness. Cold and warm use the same source model, worker, seed, resource rows and objective. Reproduce with `PYTHONPATH=. python docs/research/joint-packet-payload/warm.py "$OUT/full.pb"`.

Native replay regenerated the exact source bytes on the review branch with the optional mux discovery overlay, validated all 73,379 values, and lowered the 887-cycle assignment. Both header layouts passed physical replay at both seeds; the native dataflow verifier proved final stores match the compiled SSA for its admitted inputs. [Full warm physical receipt](full-warm.json).

## Validating the bank at the scheduling boundary

The offer checks the current physical address of the reload and each bank and sink lane, including writes that use a conditional address. It follows actual memory readers and only releases a dirty word after a store with an exact physical address and matching footprint overwrites it. A late divide, a late out-of-bounds LOAD, a reader hidden by disjoint metadata, or a restore that actually writes elsewhere fails the offer. The positive reduced fixtures keep the same lowerings and schedules.

The address analysis retains every original memory operation while representing each authenticated bank result as its equivalent direct select. This lets downstream address proofs see the selected pointer. It requires bounded actual accesses in both header layouts and rejects header writes. The original memory operations still enter the solver through their implementation choices.

Two facts matter in the full native program:

- R8 group 0 VLOAD 6997 uses the R5 address `Indices + 7*j` for `0 <= j <= 31`. The modular multiplier `3067833784` satisfies `7 * 3067833784 == 8` in 32-bit arithmetic. The actual address reduces to `Tree + 255 + 8*j - 4*b5 - 2*b6 - b7`. Its head stays in Tree-relative words 248 through 503, so the last lane stays within word 510. The late LOAD of the immediate `4294967292` has a single machine encoding even though no literal alias names it. Removing the stride-seven fact admits invalid addresses.
- R6 scalar STORE 4588 selects between Indices-relative words 264 and 296 on both layouts. A whole-vector hull includes neighboring lanes and the gap between the two addresses. The lane proof checks the two actual alternatives against the annotated pair.

At the guarded comparison revision `d4558ccca4ac52c8b7212e6d09c442a3fd6c064e`, the full model has the same SHA256 as the archived 887-cycle model, `e3ba517411c38491889f23f658180ad334814a5d51f7f20adf5eb2db8228eae5`. Native replay validated all 73,379 coordinates and reproduced the kernel, scheduler JSON and [physical receipt](full-warm.json) byte for byte. The two header layouts each passed seeds 123 and 9241.

Bringing in main at `be82200a95ecebbd84cd0a6073cf944a3c56b79f` increases parallel-mux discovery from 32 to 94 sites on this plan and changes the native model. Its full export at `7682bc0511621307d2e31d22390b53070a5cf2ed` has 73,241 variables, 403,957 constraints and SHA256 `aa42076bc0c2d03672b54bd4e04a947dd87f62a23987d556883165ec3b8d8ae1`. Native replay rejects the earlier assignment against this export. A fresh open run with the same one-worker, seed-zero, two-deterministic-unit budget returned 917 cycles with lower bound 891 after 2.00033 deterministic units. It retained the bank at the offered site and passed physical replay and symbolic SSA checking on both layouts. The emitted kernel SHA256 is `13fe00e69429d8a9876f273fed49a1d08f429141e8e0760d261faab04a972ed4`. The guarded reduced results reproduce on the new base.

```sh
cargo test --manifest-path scheduler_rs/Cargo.toml --features cpsat --lib packet_payload_offer
cargo test --manifest-path scheduler_rs/Cargo.toml --features cpsat --lib address_bounds::tests
CPSAT_EXPORT_ONLY=1 CPSAT_EXPORT_MODEL="$OUT/joint.pb" \
  PYTHONPATH=. python docs/research/selected-packet-payloads/build.py \
  "$OUT/full" --parallel-mux --joint-site 14 --budget 2
```
