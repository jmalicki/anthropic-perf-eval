# Factoring parallel select arms to fund shallow lookups

The banked full program takes **887 physical cycles** when the compiler combines two choices. Forty-eight shallow packet groups select the child before XOR, saving 384 arithmetic lanes at the cost of 48 FLOW instructions. Separately, 32 four-way address selectors at R8 exchange 64 FLOW instructions for 244 arithmetic lanes after shared setup and dead code removal. Together the changes save one cycle, 140 arithmetic lanes and 16 FLOW instructions against the 888-cycle control. The altered program still exceeds the 860-cycle arithmetic capacity by 1,259 lanes.

| Native greedy build | Cycles | Arithmetic lanes | FLOW | LOAD | STORE | Peak live words |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Original | 888 | 52,999 | 860 | 1,672 | 1,279 | 1,501 |
| Shallow only | 920 | 52,615 | 908 | 1,672 | 1,279 | 1,424 |
| Forced mux only | 893 | 53,243 | 796 | 1,671 | 1,279 | 1,460 |
| Shallow and forced mux | **887** | **52,859** | **844** | **1,671** | **1,279** | **1,448** |
| Shallow and optional mux, greedy selection | 953 | 52,615 | 908 | 1,673 | 1,279 | 1,403 |

All five outputs pass machine-to-SSA stored-word verification and reference replay on seeds 123 and 9241 on both header layouts. Temporal equivalence proves the combined 887 output agrees with the 888 source for all 256 Values and the protected frame under both ABI preconditions. Kernel and SSA digests are in [physical.json](physical.json).

## SSA rule

For a lane-wise Boolean outer predicate `p`, take the four-way value `select(p, select(q,A,B), select(q,C,D))`. When `A−C = B−D = k` in every lane, retain `low=select(q,C,D)` and compute `p*k+low` modulo 2³². The inner predicate may be any word; both arms must read the same predicate register. The matcher derives the common difference from identical registers, checked literal suppliers, broadcasts and typed additions or subtractions. It refuses unequal differences and unproved outer predicates. A shared literal and broadcast supply each distinct nonzero difference. Program surgery preserves possibly faulting operations. The transform runs after deferred packet addresses have become live.

`parallel-mux-fma` forces the proved FMA. `parallel-mux-delta` offers the original VSELECT and direct FMA through the existing SelectChoice lowering. Existing builds keep their original pipeline. On the banked source the four scalar offsets are 255, 253, 251 and 249 around an ABI-dependent base. All matched groups share a difference of −4. Both redundant upper palette broadcasts retire under the forced choice. There are no new scatter addresses or borrowed windows.

The earlier [affine select study](../882-affine-flow/README.md) substitutes already available delta vectors into individual physical VSELECTs. The [late-bit join](../late-bit-affine-join/README.md) reorders a select, FMA and late-bit correction. Here the two inner muxes prove the outer displacement even though their outputs vary by lane. Dropping the now-unused upper mux saves a second FLOW instruction where its output is exclusive.

## Independent optimality controls

Each reported reduced run used one worker, seed zero, a 1-unit deterministic limit, no shift lowering, no ALAP clamp and no symmetry ordering. The objective and lower bound agreed. All lowered schedules replayed complete memory for three inputs under both ABIs.

| Reduced workload | Original | Forced FMA | Open choice | Open model forced FMA |
| --- | ---: | ---: | ---: | ---: |
| Exclusive mux arms | 10 | 9 | 9 | 9 |
| Shared upper mux and six arithmetic users of the late outer bit | 14 | 15 | 14 | 15 |

## Reproduce

Build the native Python extension from this checkout and use the project Python environment. From the repository root, place the extension directory and the repository on PYTHONPATH. Generate each arm into a new directory. The script records issue counts, file digests, physical replay and dataflow results.

```sh
study=docs/research/parallel-mux/measure.py
python "$study" "$OUT/original"
python "$study" "$OUT/shallow" --shallow
python "$study" "$OUT/mux" --mux fma
python "$study" "$OUT/combined" --shallow --mux fma
python "$study" "$OUT/offered" --shallow --mux delta
python -m verification.ssa_equivalence "$OUT/original/ssa.json" "$OUT/combined/ssa.json" --values-only --temporal-memory --samples 8
cargo test --manifest-path scheduler_rs/Cargo.toml --lib --features cpsat parallel_mux -- --nocapture
```

To export the combined native CP model, set CPSAT_EXPORT_ONLY=1 and CPSAT_EXPORT_MODEL to a new absolute protobuf path and run the same driver with `--shallow --mux fma --export`. The native export-only diagnostic ends the build immediately after writing the model. The recorded model SHA-256 is `b6accf8bea64ccb0b3b380baa2bd37e135806796a6a9c5ccbe44ad2a935dcae2`.

### Matched source model and fixed-assignment replay

Add `--matched` to `--export` for the comparison that uses the makespan objective, floor rows, expanded precedence, no greedy ALAP clamp and policy-only greedy bounds. Both export modes use one worker, seed zero, a deterministic limit of one and zero relative gap.

```sh
mkdir -p "$OUT/matched"
CPSAT_EXPORT_ONLY=1 CPSAT_EXPORT_MODEL="$OUT/matched/model.pb" \
  python "$study" "$OUT/matched" --shallow --mux fma --export --matched
```

Here `OUT` is an absolute path. The expected export-only diagnostic follows model creation. The matched file has SHA-256 `d98c71a995d71b7b3a5e2e698b322b2644a1a0494eaf54ff8973074f41ae084c`. For fixed replay, place the completed assignment in `$OUT/matched/solution.json` next to that exact model and run:

```sh
CPSAT_REPLAY_DIR="$OUT/matched" \
  python "$study" "$OUT/replayed" --shallow --mux fma --export --matched
```

The native compiler checks the source bytes and every assignment value, runs the scratch allocator and lowers the schedule. The driver's replay checks the emitted tape against SSA and both reference machines.

### Conditional producer service in the open model

With `--shallow --mux delta --export --matched`, each of the 32 outer muxes has two physical implementations. Selecting an FMA retires its exclusive upper VSELECT. The two three-operation upper palettes and their two binary literal suppliers retire only when all their readers retire. The FMA groups share two delta setup operations, which are charged whenever any FMA needs them. Memory operations, externally observed values, named constant dependencies and independently shared producers retain their service. Binary literal suppliers use a conditional LOAD or FLOW interval.

The repaired open export has 73,618 variables and 405,126 constraints (SHA-256 `594b55d8bd3cb9adb2849d4d911965242eebfed7e203a4c76765b334fbca9fcb`). Fixing the common coordinates to the forced 887-cycle assignment admitted a completion with all 32 FMAs and all 40 exclusive original operations absent. Native replay checked the complete memory on both header ABIs and produced the same physical tape as the forced assignment (52,861 arithmetic lanes and 842 FLOW operations). A cold run returned a lower bound of 879 without an incumbent. With the completed assignment as its hint, the same model retained 887/879. Each run consumed 2.083958 deterministic time against a requested budget of two.
