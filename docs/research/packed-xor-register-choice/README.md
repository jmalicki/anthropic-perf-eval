# Scheduling scalar selects before a common XOR

For each lane, either a vector select can choose between two precomputed XORs, or a scalar select can choose the input before the common XOR is applied. The opt-in native `cpsat_packed_xor_choice` offers both schedules. It discovers eight pairs of scalar XOR definitions with the same aligned vector lane and retains the existing shared inputs. A packed SelectChoice with a private subtraction keeps its original multiply-add encoding as a third implementation. The alternative vector XOR occupies one VALU issue. A selector used by a multi-consumer subtraction group, a raw field which an overlapping packet load can overwrite, an independent ordering edge or a restricted encoding menu prevents the offer.

Two independent workloads delay either the shared XOR input or the predicate. Each native run uses one worker, seed zero, a two-unit deterministic budget, full scratch accounting, zero relative and absolute gap, and ordinary physical allocation. The forced models add one implementation equality to the same open input. Complete witness vectors were validated on the unrestricted program and replayed by the native emitter against every final memory word on both headers.

| Delayed input | Packed, VSELECT | Direct selects, XOR | Packed, subtraction and FMA | Open optimum |
| --- | ---: | ---: | ---: | ---: |
| Shared XOR input | 23 | 21 | 24 | 21, direct |
| Predicate | 22 | 30 | 22 | 22, packed VSELECT |

On the ordinary 887 banked plan, the matcher found twenty eligible sites. Ordinal 19 corresponds to group 31 at the depth-six child read. The full native model contains 73,135 coordinates. At equal consumed deterministic time of 2.000548, the cold search returned **908/883** on the packed arm. A warm unrestricted search returned **886/883** on the direct arm. This 883 is the reported emission bound for the new source. The 886 direct calendar came from a separately compiled implementation. Its 12,825 active operations supplied 48,720 issue and encoding coordinates, including the new arm. Native CP-SAT completed this pinned candidate at 0.035233 deterministic units. Both the full solution and unrestricted warm result agreed coordinate for coordinate.

The native replay accepted the exact source bytes and all 73,135 solution values. Sixteen scalar XOR producers were absent. Physical output used 10,515 ALU, 5,292 VALU (52,851 arithmetic lanes), 851 FLOW, 1,671 LOAD, 1,279 STORE, and 1,457 peak live words. Both headers completed at 886 on both seeds. The dataflow verifier proved the final stores correspond to the compiled SSA for both admitted headers. The cold schedule also replayed physically at 908 on both headers and both seeds. Against the ordinary 887 packed baseline with 52,859 arithmetic lanes and 844 FLOW issues, the one-site 886 schedule saves eight arithmetic lanes and spends seven additional FLOW issues. [Full source digest, physical checks, and deterministic results](receipt.json).

Build the optional parallel-mux compiler rule from discovery commit `18674073` alongside this branch for the full study, as in the parent selected-packet-payloads study. It is unnecessary for the independent fixtures.

```sh
study=docs/research/packed-xor-register-choice
PYTHONPATH=packages/cpsat_lab python "$study/controls.py" "$study/late-common.pb.gz" "$study/late-predicate.pb.gz" --replay-directory "$OUT/reduced"
cargo test --manifest-path scheduler_rs/Cargo.toml --features cpsat --lib matched_packed_xor_register_choice -- --ignored --nocapture --test-threads=1
CPSAT_EXPORT_MODEL="$OUT/full.pb" python docs/research/selected-packet-payloads/build.py "$OUT/cold" --parallel-mux --packed-xor-site 19
mkdir -p "$OUT/replay"
cp "$OUT/full.pb" "$OUT/replay/model.pb"
gzip -dc "$study/886-assignment.json.gz" > "$OUT/replay/solution.json"
CPSAT_REPLAY_DIR="$OUT/replay" python docs/research/selected-packet-payloads/build.py "$OUT/warm" --parallel-mux --packed-xor-site 19
```

To rederive the transferred coordinates from independently emitted scheduler JSON, provide the original packed graph and the fixed direct graph used to produce the 886 tape. The mapping groups unchanged operations by semantic region and operation kind. Acceptance requires a complete native source assignment. The checked transfer used 48,720 coordinates, with no out-of-domain values.

```sh
PYTHONPATH=. python "$study/transfer.py" "$OUT/full.pb" "$PACKED_SSA" "$DIRECT_SSA" "$OUT/regenerated.json"
```

## Integrated compiler and physical transfer

On compiler `1704a6829`, the forced parallel-mux pass recognizes 94 sites before the scheduler exposes the three alternatives for child group 31. The source model has 72,997 variables and 403,182 constraints. The earlier 886-cycle assignment belongs to the historical model; its kernel and SSA digests still reproduce on that compiler. Recomputing the endpoint proof on the historical model excludes 884 cycles (52,843 compulsory arithmetic lanes against capacity 52,837). It leaves 885 open.

On the integrated source, the ordinary packed greedy program and independently compiled direct greedy program both take 894 cycles. The direct arm saves eight arithmetic lanes (53,345 to 53,337) and uses seven more FLOW instructions (720 to 727). All 48,654 transferred primary coordinates were in domain. Native CP-SAT completed the 12,759-operation direct schedule into a full assignment in 0.035570 deterministic units. The exact native replay retained 16 absent XOR producers and checked all final words on both admitted headers and both seeds. All six reduced forced-arm assignments from the original controls also replayed on the integrated native emitter.

| Integrated open model | Incumbent | Lower bound | Deterministic units |
|---|---:|---:|---:|
| Cold, ordinary hint | 917 | 891 | 2.17734 |
| Transferred direct assignment | 894 | 891 | 2.17734 |
| Same assignment with endpoint floor | 894 | 893 | 2.17734 |

At horizon 892, the source requires 53,329 arithmetic lanes and can issue at most 53,317. The three source arms remain available. The floor excludes 892 regardless of the scheduler's implementation choice. The exact 894 assignment satisfies every constraint before and after the cut. The optimum on this graph is 893 or 894. [Integrated model, transfer and physical receipts](integrated.json)

Rebuild the compiler at the pinned integrated revision and run the full export command above. Replace the historical assignment with `894-assignment.json.gz` for the warm replay. To regenerate the direct donor, use `register-child-routing/build.py "$OUT/donor" original 1` and produce its packed counterpart by running `selected-packet-payloads/build.py "$OUT/packed" --parallel-mux`. Both scripts are under `docs/research`. Feed `$OUT/packed/ssa.json` and `$OUT/donor/direct/ssa.json` to the transfer command above.

The warm comparison uses the native interval checker from [#898](https://github.com/jmalicki/anthropic-perf-eval/pull/898). Set `SERVICE` to its `docs/research/joint-packet-payload` directory at commit `2ad9fc14e` and run from the packed XOR study checkout.

```sh
PYTHONPATH=".:packages/cpsat_lab:$SERVICE" python "$study/compare_floor.py" \
  "$OUT/full.pb" "$study/894-assignment.json.gz" 892
```
