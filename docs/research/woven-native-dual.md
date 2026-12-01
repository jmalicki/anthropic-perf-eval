# Weaving the bank-preserving fixed-header arms

The [native dual-header study](dual-header-deep-diagnostic.md) provides two
bank-preserving 895-cycle arms with all 64 deep pointer advances. Each arm
starts at 53,253 arithmetic lane units. The [woven affine constructor](affine-constant-views.md)
independently rediscovers the shared coefficient windows in both compiled
arms, then a scalar-carrier pass elides two scalar-only broadcasts. All
changes use the original per-arm bundle positions.

| Executed path | Cycles | ALU + 8 × VALU | LOAD | STORE | FLOW |
| --- | ---: | ---: | ---: | ---: | ---: |
| Woven linear arm, either header | 895 | 53,219 | 1,684 | 1,087 | 782 |
| Woven and guarded, seven-word header | 895 | 53,223 | 1,684 | 1,087 | 782 |
| Woven and guarded, eight-word header | 895 | 53,223 | 1,684 | 1,087 | 783 |

The shared guard costs four arithmetic lane units per path and uses the
existing FLOW slot. The eight-word path has one additional FLOW exit
coissued with the final stores. The combined image has 1,786 bundles.
The constructor recipes bind their exact native parent instruction streams
and record only the 18 setup writes per arm.

The reproducer runs machine-to-SSA equivalence on the exact selected
straight-line path for each ABI after eliminating only the already matched
guard and end transfers. Both final-store proofs succeed for the matching
benchmark header and zero initial indices, with zero unproved Boolean
conditions. Portable equivalence of the native SSA bodies is the separate
obligation of the native dual-header study. Four complete frame replays and
the frozen strict correctness and speed suite pass at 895 cycles.

First rebuild the native arms as described in [the dual-header study](dual-header-deep-diagnostic.md).
Then run:

```sh
python -m scripts.research.prove_woven_native artifacts/dual-header-arms \
  /tmp/woven-native-dual.kernel.json --recipes docs/studies/native-woven-recipes
sh scripts/check_upstream.sh --strict --kernel /tmp/woven-native-dual.kernel.json
```

The composed JSON SHA-256 is
`327a879f67162661a59ef1ef322b42f35dba8dbacf5f92703ab77eb82163ca6f`.
