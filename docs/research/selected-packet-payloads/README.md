# Select packet payloads before routing

One eligible group in the native 887-cycle schedule can release **32 STOREs and one LOAD at the same 887 cycles and 52,859 arithmetic lanes**. It costs 14 FLOW instructions. Both header layouts replay physically. The temporal SSA checker proves equality of every output value and the protected frame for all inputs covered by the original contract.

The existing four-field rule writes four possible values per scalar lane, using conditional bank or sink addresses, and reloads the assembled vector. The new options consume the same four packet fields and the same two predicates. Each site accepts one implementation. Unselected sites retain the original bank.

- The memory form performs two scalar FLOW selects per lane on the first predicate, writes one selected payload unconditionally and conditionally overwrites it with the other, then reloads the original bank. This saves 16 STOREs per eight lanes.
- The register form places the sixteen scalar select results directly in the lanes of two fresh vector groups. A single vector VSELECT on the second predicate defines the original output. Existing scalar gathers and the later vector subtract consume the same lanes. This saves all 32 STOREs and one reload. Physical allocation determines whether the resulting vector groups fit.

Both choices are opt-in through lists of zero-based ordinals of eligible, selected bank sites. The compiler checks disjoint selections, existing packet-field lifetime and capture requirements, and the existing bank lease. A selected child bank retains its own memory operations. Current candidate discovery still requires eligibility for the original bank, including its lease. These controls compare fixed source choices; CP-SAT schedules all their instructions and scratch intervals freely within the configured model.

| Full workload and sites | Greedy cycles | Arithmetic lanes | FLOW | STORE | LOAD |
| --- | ---: | ---: | ---: | ---: | ---: |
| Ordinary banked plan | 888 | 52,999 | 860 | 1,279 | 1,672 |
| Ordinary register site 14 | 896 | 52,999 | 874 | 1,247 | 1,671 |
| Combined shallow/mux bank | 887 | 52,859 | 844 | 1,279 | 1,671 |
| Combined memory site 0 | 890 | 52,859 | 858 | 1,263 | 1,671 |
| Combined register site 0 | 891 | 52,859 | 858 | 1,247 | 1,670 |
| Combined register site 6 | 889 | 52,859 | 858 | 1,247 | 1,670 |
| Combined register site 10 | 891 | 52,859 | 858 | 1,247 | 1,670 |
| Combined register site 14 | 887 | 52,859 | 858 | 1,247 | 1,670 |
| Combined register sites 0–2 | 953 | 52,859 | 886 | 1,183 | 1,668 |
| Combined register sites 0–6 | 966 | 52,859 | 942 | 1,055 | 1,664 |

Sites 6, 10 and 14 have active earlier child banks. All three single-site builds had the same physical issue deltas; scheduling determines which one retains 887 cycles. The seven-site control retained linear issue costs while increasing total cycles. A local three-level nested-select simplification exposes the repeated tests in the original priority-store sequence to the existing temporal checker. Each arm substitutes only conditions already known on that branch.

Independent reduced native fixtures use the same packet pointer for eight scalar loads and subsequent vector arithmetic, and compare final memory including restored banks on both headers. Each row below uses seed zero, one worker, a two-unit deterministic budget per fixed source, the makespan objective, and no greedy ALAP clamp. The cells give the incumbent and solver lower bound. The spread fixture adds 96 output rows to increase STORE pressure.

| Fixture | Original bank | Selected payloads in memory | Grouped registers |
| --- | ---: | ---: | ---: |
| Ordinary | 45 / 37 | 49 / 49 | 47 / 47 |
| With STORE pressure | 76 / 74 | 67 / 66 | 60 / 58 |

Run from the repository root with a matching native module on PYTHONPATH. The combined plan additionally requires the `parallel-mux-fma` rule from PR #875. The full combined comparison at site 14 was independently regenerated on this main-based compiler with discovery commit `18674073` applied, reconciling the transform catalog length to 42. The remaining combined controls use the same lowering on #875 head `ae79f39f`. Exact physical digests, counts and per-seed replay results are in [physical.json](physical.json).

```sh
study=docs/research/selected-packet-payloads
python "$study/build.py" "$OUT/base"
python "$study/build.py" "$OUT/direct" --registers 14
python "$study/build.py" "$OUT/mixed" --memory 0 --registers 14
python -m verification.ssa_equivalence "$OUT/base/ssa.json" "$OUT/direct/ssa.json" --values-only --temporal-memory --samples 8
cargo test --manifest-path scheduler_rs/Cargo.toml --lib --features cpsat selected_payload_bank_releases
cargo test --manifest-path scheduler_rs/Cargo.toml --lib --features cpsat matched_scalar_payload_bank_routes -- --ignored --nocapture
```
