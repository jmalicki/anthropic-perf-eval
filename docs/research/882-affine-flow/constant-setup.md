# Cheaper constant setup for the 882-cycle affine repair

A fixed-calendar synthesis pass replaces the two vector instructions that form the affine select's −6 operand. The selected tape still runs in **882 cycles** and spends **eight fewer arithmetic lanes**. Both vector issue slots used by the old setup are available to later experiments.

The pass takes only the [certified physical tape](kernel.json.gz). It traces scratch values under each supported header and intersects the constant facts. It follows physical def-use versions to find a uniform vector producer and the pure dependencies exclusively owned by it. It then looks for either a live scalar to broadcast, an exact scalar operation followed by a broadcast, or eight copies of an exact scalar operation in a tick with enough scalar capacity. All arithmetic is modulo 2³².

The search keeps each destination word within its existing physical lifetime. It waits for outside reads of the previous version, avoids overlapping the preceding and following writes, and finishes before any outside consumer of the replacement. Candidate source operands must still have the same physical producers after removal. A full paired-header symbolic replay checks the final memory and complete write footprint of each accepted recipe. The pass ranks by saved arithmetic lanes, followed by fewer vector issues. It changes only the selected producer cone and does not retime the rest of the tape.

## Measured alternatives

The pass found two improving recipes, both for the same affine operand. The live operands come from the loaded header values for tree height and rounds. In this pinned height-10, 16-round shape, both header layouts prove the same difference, 10 − 16 = −6. The code discovers the operands and destination from the tape.

| Setup | Placement | Cycles | ALU | VALU | Arithmetic lanes saved | Compact instruction SHA-256 |
|---|---|---:|---:|---:|---:|---|
| Original two vector ops | Ticks 2 and 3 | 882 | 10,489 | 5,269 | 0 | `0d2cf43ddb60e7bb25d4dcec57f9fc1ef4af12adfce743efdc2f68db6f5cab6e` |
| [Eight scalar lanes](scalar-lanes.kernel.json.gz) | Tick 1 | 882 | 10,497 | 5,267 | 8 | `46db7878329fe29afcc94abff0f6283fc02bf3b7f2eca2dfcec8aba19ae89f6c` |
| Scalar and broadcast | Ticks 1 and 2 | 882 | 10,490 | 5,268 | 7 | `83f33a0e1e7a0d47fa864a58924be9f69cfeb0fa339661f2ffd648ff14b9f122` |

Both emitted alternatives passed strict frozen grading, the frozen frame report, and paired-header symbolic memory equivalence. The eight-scalar setup matches the independently constructed eight-scalar tape byte for byte. Its additional scalar issues fit the existing startup ALU budget. Both alternatives preserve the 1,654 LOAD, 860 FLOW, and 95 STORE issues.

## Additional affine select encodings

A separate census checked all 845 remaining VSELECTs on the eight-scalar tape for an existing lane-wise affine recoding `q = k*p + c` of the Boolean predicate. For a live vector factor `r` and addend `s`, the candidate is `fma(q, r, s)` when `k*r = a-b` and `s = b-c*r` lane by lane. Restricting the census to zero intercept found no matches. Allowing a lane-wise constant intercept found five additional operand choices at sites that already have a direct FMA offer. No new selectable site emerged from this grammar on the measured tape. These candidate encodings were evaluated symbolically on both header layouts.

The five sites have physical operation IDs 1554, 1639, 2584, 3001, and 3377 in the saved tape's lift order. The diagnostic prints their issue cycles, original slots, and proposed operands.

```sh
PYTHONPATH=. uv run python docs/research/882-affine-flow/scaled_select_census.py \
  docs/research/882-affine-flow/scalar-lanes.kernel.json.gz
```

Add `--zero-intercept` to repeat the narrower census.

## Reproduction

```sh
root=docs/research/882-affine-flow
uv run python -m scripts.research.constant_splat_calendar "$root/kernel.json.gz" \
  --out /tmp/affine-882-scalar.kernel.json --report /tmp/affine-882-setup.json
scripts/check_upstream.sh --strict --kernel /tmp/affine-882-scalar.kernel.json
```

Use `--mode scalar-and-broadcast` with separate output paths to reproduce the alternate placement. [Selected operations and digests](constant-setup-results.json)
