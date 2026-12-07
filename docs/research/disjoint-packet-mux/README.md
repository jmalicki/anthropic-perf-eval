# Disjoint packet bank and parallel mux alternatives

The native solver can choose between the original vector mux and a fused multiply-add while independently choosing between the original scalar bank, direct scalar register selects, and copied vectors. Offers use unique template operation IDs across both families. The packet proof still checks physical access bounds, observers, and restoration under both header layouts.

The compatibility check follows scratch producers through vector aliases and includes explicit, conditional, and memory dependencies. It declines when either choice depends on the other. Shared mandatory suppliers are allowed. Unrelated group providers retain the existing conservative handling. The scheduler applies the packet-specific restrictions on optional producers in the packet demand cone, so the independent mux can still drop its unused upper arm.

## Reduced native experiment

The fixture starts from the typed cross-round packet bank and adds one mux. The mux and the bank share early mandatory input and predicates. The mux writes its own eight-word result. A negative variant reads a predicate computed from the bank-selected load. A second negative variant adds an explicit order edge from the mux to a bank write. Both are refused.

Each native run used a two-unit deterministic cap, one worker, seed zero, the makespan objective, force-load scalar constants, zero gap, and no greedy ALAP cap. Each lowered result checks the entire memory image on both header layouts with three salts.

| Native compilation | Cycles | Bound | Deterministic time |
| --- | ---: | ---: | ---: |
| Original mux and scalar bank | 45 | 37 | 2.00004244 |
| Forced FMA and direct register selects | 47 | 47 | 0.48214616 |
| Both choices open | 36 | 36 | 1.91059039 |

The open solver chose FMA and copied vectors. The bound of 37 applies only to the original fixed emission. The open proof covers this fixture, its offered arms, and its native scheduling model.

For the six pair controls, the solver pinned one mux arm and one bank arm in the exact exported open model. The original mux and FMA each reached 45/37 with the scalar bank, 47/47 with direct register selects, and 36/36 with copied vectors. All six assignments satisfied the unpinned source model across all 799 coordinates, and each passed native replay through allocation and lowering followed by six full-memory runs. The [exact product receipt](product-receipt.json) records each deterministic budget and result.

## Reproduction

From a checkout with the native OR-Tools test build environment configured, run the following. For the final replay loop, use the test executable path printed on Cargo's `Running unittests` line.

```sh
cargo test --manifest-path scheduler_rs/Cargo.toml --features cpsat \
    packet_payload_and_parallel_mux_require_disjoint_dependencies
study=$(mktemp -d)
CPSAT_EXPORT_MODEL_DIR="$study" cargo test --manifest-path scheduler_rs/Cargo.toml \
    --features cpsat matched_disjoint_payload_and_mux -- --ignored --nocapture
PYTHONPATH=.:packages/cpsat_lab python docs/research/disjoint-packet-mux/product.py \
    "$study/model_002.pb" "$study" --budget 2
test_binary=/path/from/cargo/output
for rho in "$study"/replay-*-*; do
    CPSAT_REPLAY_DIR="$rho" "$test_binary" matched_disjoint_payload_and_mux --ignored --nocapture
done
```

## Full native admission

On the [full graded source](../joint-packet-payload/README.md), replacing the driver option `parallel-mux-fma` with `parallel-mux-delta` discovers 94 mux groups. With packet site 14 offered, full-model construction refuses at the first mux, operation 1857 (template 12939). One shortest path in the bank's read and order cone is `1857/vselect → 1858/fma → 3536/fma → 3537/fma → 3538/vload → 5504/store → 5945/store`. This workload requires support for dependent choices. The disjoint guard produces no CP-SAT model or bound for it.

With the native Python extension installed, the full admission check can be rerun using the same temporary directory.

```sh
sed 's/"parallel-mux-fma"/"parallel-mux-delta"/g' \
    docs/research/selected-packet-payloads/build.py > "$study/build-open.py"
PYTHONPATH=. CPSAT_EXPORT_ONLY=1 CPSAT_EXPORT_MODEL="$study/full.pb" \
    python "$study/build-open.py" "$study/full" --parallel-mux --joint-site 14 --budget 2
```
