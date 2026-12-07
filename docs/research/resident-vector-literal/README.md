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

Each native solve reaches its makespan bound with one worker, seed zero, and a one-unit deterministic budget. All four runs consume less than 0.000008 deterministic units. [Reduced native receipts](reduced.txt)

### Open choice

The reduced native scheduler offers one group with two implementations. The first issues the scalar LOAD and its original consumers. The second has the same ALU consumers read the existing vector lane. The resident implementation issues neither a literal LOAD nor a scalar copy. The allocator lowers the chosen graph and all six configurations pass whole-memory replay.

| Workload | Original cycles / LOAD | Forced reuse cycles / LOAD | Open cycles / LOAD | Open choice |
|---|---:|---:|---:|---|
| Cold | 6 / 5 | 7 / 4 | 6 / 5 | Scalar LOAD |
| In-place update of eight gathered words | 11 / 17 | 10 / 16 | 10 / 16 | Live vector lane |

The update reads eight input words, adds the shared bias to each, and writes them back. It also stores the independently needed vector. Every LOAD has at least two issues following it on a path to an observed STORE. Therefore 16 LOADs require at least eight two-port ticks plus two tail ticks, and 17 require nine plus two. The open solve sees the common projected LOAD row and proves the ten-cycle bound. All arms use the same one-worker, seed-zero, makespan-only configuration with a one-unit deterministic budget and the projected head/tail floor enabled. The open update uses 0.443048 deterministic units. [Open native receipts](open.txt)

The production flag forces eligible reuse. The open test uses plain scalar LOADs and independent scalar ALU consumers, with both forms present in one CP model. Offering all full-kernel literal menus and their existing solver choices together remains separate work.

## Reproduction

Build the native extension and run the compact-record driver from the same revision. The original 885-cycle comparison uses commit `7b03011c`. After integration with main, the same commands at `bc4cc0ed` produced the comparison below.

```sh
d=docs/research/compact-child-record
PYTHONPATH="$NATIVE:." python "$d/build.py" "$OUT/original" --direct --verbose --post-transform late-pure-cse
PYTHONPATH="$NATIVE:." python "$d/build.py" "$OUT/resident" --direct --verbose \
  --post-transform late-pure-cse --post-transform resident-vector-literal
```

| Integrated compiler arm | Cycles | Arithmetic lanes | LOAD | FLOW | STORE | Allocated live scratch |
|---|---:|---:|---:|---:|---:|---:|
| Existing late CSE | 894 | 53,204 | 1,655 | 726 | 95 | 1,179 |
| With resident vector literals | 892 | 53,204 | 1,651 | 726 | 95 | 1,203 |

Both headers and both seeds passed frame and physical replay checks. The integrated compiler also removes four LOAD issues. These cycle counts describe the schedules emitted by the greedy allocator. [Integrated source and physical receipts](full-native-main.json)

Run the reduced native controls with the repository's CP-SAT build environment.

```sh
BUILD_FROM_PROJECT_ROOT=1 cargo test --manifest-path scheduler_rs/Cargo.toml \
  --features cpsat --lib resident_vector_literal -- --nocapture
```
