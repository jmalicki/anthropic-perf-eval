# Full kernels at reduced shapes

These are full native compiler builds, not slices of the 895 tape. Each uses the graded, values-only contract, merged hash, mirrored index, bits-flow cached select, path bits and the same greedy scheduler. The named option is the only changed compiler choice. `simulate_samples` executes both the seven-word frozen and eight-word local layouts on seeds 123 and 9241; every row below has identical times across those four executions and checks the final values and memory outside the index array. The reported cycle numbers are observed, not all-input worst-case bounds. The builds are straight-line, so the emitted issue counts below are also executed counts on these paths. The compiler's machine-to-SSA replay proved for every emitted program; that proof is not itself a proof of reference equivalence.

| Height / batch / rounds | Baseline cycles | Two-bit-path cycles | Shallow-packet result |
|---|---:|---:|---|
| 4 / 8 / 5 | 86 | 87 | Refused: needs 32 index words |
| 4 / 16 / 5 | 104 | 106 | Refused: needs 32 index words |
| 6 / 8 / 7 | 126 | 127 | Refused: needs 32 index words |
| 6 / 16 / 7 | 152 | 154 | Refused: needs 32 index words |
| 4 / 32 / 5 | 135 | 139 | 107 cycles |
| 6 / 32 / 7 | 199 | 203 | 172 cycles |

The shallow-packet table uses temporary space in the index array. Its current legality guard needs at least 31 tree words, 32 index words, an aligned batch and no partition stores. At batches 8 and 16, silently offering it would violate its existing setup-footprint contract. Batch 32 is the smallest requested follow-up that satisfies that guard. Its h4 result reduces the observed whole-kernel time by 28 cycles; this is an empirical comparison, not a lower bound or a prediction for the 895 workload. The two-bit option remains legal at all tested sizes but is slower in this fixed greedy configuration.

| Height / batch / option | ALU | VALU | LOAD | STORE | FLOW |
|---|---:|---:|---:|---:|---:|
| 4 / 8 / baseline | 51 | 103 | 30 | 1 | 24 |
| 4 / 8 / two-bit | 51 | 103 | 31 | 1 | 26 |
| 4 / 32 / baseline | 57 | 301 | 58 | 4 | 58 |
| 4 / 32 / packet | 161 | 277 | 59 | 7 | 32 |
| 6 / 32 / baseline | 59 | 423 | 122 | 4 | 60 |
| 6 / 32 / packet | 163 | 403 | 123 | 7 | 34 |

The additional packet stores are setup inside the permitted index-array frame and are included in the counts and timing. The candidate's arithmetic/load/store tradeoff and reduced FLOW issue work are measured together. A different general packet representation with a smaller verified temporary footprint could be admitted for b8/b16, but that is a separate choice and is not established by these refusals.

Reproduce from a clean checkout with the current native extension built:

```sh
sh scripts/build_scheduler_rs.sh --release
python -m scripts.research.reduced_full_kernels --out artifacts/reduced-full-kernels
```

The fixed matrix includes all six listed shapes and three modes; logs and generated kernel/SSA files remain in the output directory. The JSON report includes both layout/seed observations, issued slots, validation results and explicit footprint refusals. Unexpected build failures abort instead of being labeled as legal refusals.
