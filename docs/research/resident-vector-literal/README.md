# Reusing scalar literals from live vector arithmetic

The native `resident-vector-literal` transform replaces a scalar literal with a read from an already-required uniform vector. The lane is an ordinary SSA read-group element. It consumes zero new instruction issues, but its use counts toward the register's normal lifetime.

The pass proves uniformity through the existing word analysis and authenticates constant menus. It keeps literals referenced by live numeric scheduling choices and requires the supplier to precede every scalar reader in emission order. A vector built from the candidate literal cannot satisfy that order. All target uses must support ordinary SSA substitution. The transform is opt-in. Reusing an exact word can still extend liveness or change which native schedule the compiler finds.

## Paid compact benchmark

Both runs use the full height-10, batch-256, round-16 compact source from #893 with the same R6 group-31 direct choice. Both enable the existing late structural CSE before testing the new rule. The ordinary native scheduler and register allocator lower both versions. The full SSA checks and physical replays pass on frozen7 and local8 with seeds 123 and 9241.

| Native arm | Cycles | Arithmetic lanes | LOAD | FLOW | STORE | Allocated live scratch |
|---|---:|---:|---:|---:|---:|---:|
| Existing late CSE | 885 | 52,718 | 1,656 | 850 | 95 | 1,190 |
| With resident vector literals | 885 | 52,718 | 1,652 | 850 | 95 | 1,221 |

The existing vector expressions `1+2`, `3*3`, `2<<3`, and `FMA(2,16,1)` supply scalar 3, 9, 16, and 33. A dead constant menu formerly held the 9 literal live in the candidate scan. The pass now uses the same liveness calculation as the compiler rewrite when deciding which menu references survive. The compiler chooses lane zero on this input. These are scalar literal issues retired across the vector/scalar boundary. The full physical broadcast count remains 30 after late CSE. The previous physical coefficient and shifted-view study addresses different issue savings. [Physical constant vocabulary study](https://github.com/jmalicki/anthropic-perf-eval/pull/897)

See the [full native receipts and supplier IDs](full-native.json).

## Matched native CP-SAT controls

A reduced program uses an independently needed vector 9 for a scalar result. The cold scalar consumer adds a dependency and takes 7 cycles with reuse, up from 6. With a longer, observed vector tail, both implementations finish in 8 cycles. Each forced reuse saves one LOAD. The original and replayed lowered code agree on the whole memory image for four input words, including the largest unsigned word. Separate checks retain a live numeric menu supplier, reject a malformed constant menu and leave an earlier consumer on its original literal.

| Fixture | Original cycles / LOAD | Forced reuse cycles / LOAD |
|---|---:|---:|
| Cold | 6 / 5 | 7 / 4 |
| Longer vector tail | 8 / 5 | 8 / 4 |

Each native solve reaches its makespan bound with one worker, seed zero, and a one-unit deterministic budget. All four runs consume less than 0.000008 deterministic units. The flag forces eligible reuse. A joint CP choice between issuing the scalar and reusing its lane is outside this experiment. [Reduced native receipts](reduced.txt)

## Reproduction

Use the native extension built at this source revision and the existing compact-record driver.

```sh
d=docs/research/compact-child-record
PYTHONPATH="$NATIVE:." python "$d/build.py" "$OUT/original" --direct --verbose --post-transform late-pure-cse
PYTHONPATH="$NATIVE:." python "$d/build.py" "$OUT/resident" --direct --verbose \
  --post-transform late-pure-cse --post-transform resident-vector-literal
```

Run the reduced native controls with the repository's CP-SAT build environment.

```sh
BUILD_FROM_PROJECT_ROOT=1 cargo test --manifest-path scheduler_rs/Cargo.toml \
  --features cpsat --lib resident_vector_literal -- --nocapture
```
