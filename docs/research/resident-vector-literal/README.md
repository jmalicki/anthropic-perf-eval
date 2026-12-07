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

## Reproduction

Use the native extension built at this source revision and the existing compact-record driver.

```sh
d=docs/research/compact-child-record
PYTHONPATH="$NATIVE:." python "$d/build.py" "$OUT/original" --direct --verbose --post-transform late-pure-cse
PYTHONPATH="$NATIVE:." python "$d/build.py" "$OUT/resident" --direct --verbose \
  --post-transform late-pure-cse --post-transform resident-vector-literal
```
