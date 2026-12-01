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

The default matrix includes all six listed shapes and three modes; logs and generated kernel/SSA files remain in the output directory. The JSON report includes both layout/seed observations, issued slots, validation results and explicit footprint refusals. Unexpected build failures abort instead of being labeled as legal refusals.

## Mid-sized COLD kernels

These runs start with the raw tree, root indices and input values. The kernel
pays for setup, all rounds and the final value stores. The native compiler
was built at `2cad1886`. Both variants use the same options as the reduced
matrix above. Each shape makes one complete D3/D4 visit.

| Height / batch / rounds | Groups at D3 and D4 | Baseline cycles | Shallow-packet cycles | Cycles saved | Allocated scratch words, baseline / packet |
|---|---:|---:|---:|---:|---:|
| 6 / 32 / 7 | 4 | 199 | 172 | 27 | 358 / 294 |
| 6 / 64 / 7 | 8 | 298 | 250 | 48 | 522 / 458 |
| 8 / 32 / 9 | 4 | 263 | 236 | 27 | 358 / 294 |
| 8 / 64 / 9 | 8 | 394 | 346 | 48 | 522 / 458 |
| 8 / 128 / 9 | 16 | 662 | 571 | 91 | 850 / 786 |

The baseline emits bits-flow lookup at D3 and scalar gather at D4 for every
group. The shallow-packet variants pass the native setup guard. The emitted
SSA has eight packet vector loads per group at D3 and one child selection
with no reload per group at D4. Those are the two packet stages exercised.
All later depths use the baseline gather path. The standalone packed D5/D6
table would require 104 aligned index words, so b32 and b64 lack its backing.
The b128 pair measures the same shallow choice and leaves the deep provider
disabled.

The packet constructor writes 24 index words with three vector stores. The
last possible packet starts at offset 21 and reads eight words, so the read
envelope occupies 29 words and the aligned guard requires 32. Those numbers
are constant across the measured pairs. The actual index arrays are 32, 64
and 128 words. A fixed-frame prefix experiment keeps its larger ABI buffers
and arena while changing how many groups use a provider. Here each batch
size changes the workload, ABI buffer lengths and index backing together.

| Height / batch / rounds | Baseline ALU / VALU / LOAD / STORE / FLOW | Packet ALU / VALU / LOAD / STORE / FLOW |
|---|---:|---:|
| 6 / 32 / 7 | 59 / 423 / 122 / 4 / 60 | 163 / 403 / 123 / 7 / 34 |
| 6 / 64 / 7 | 195 / 791 / 225 / 8 / 105 | 435 / 758 / 225 / 11 / 56 |
| 8 / 32 / 9 | 61 / 545 / 186 / 4 / 62 | 165 / 525 / 187 / 7 / 36 |
| 8 / 64 / 9 | 213 / 1031 / 353 / 8 / 107 | 453 / 998 / 353 / 11 / 58 |
| 8 / 128 / 9 | 517 / 2003 / 683 / 16 / 201 | 1053 / 1941 / 683 / 19 / 104 |

Allocated scratch is the allocator's highest address plus one. It equals the
reported peak live words in these rows. At b128 the baseline reaches 850 of
1,536 words, and packets still reduce both cycles and scratch. The tested
range shows no scratch-capacity crossover.

All 40 machine replays passed. Each build ran seeds 123 and 9241 under both
the seven-word frozen ABI and the eight-word local ABI. The four executions
of each build agree on cycles. Every final value matches its reference,
and the final header, tree and extra memory match as well. The simulator
also checks every store target, including transient writes. The baseline
writes the full values array and leaves the index region intact. The packet
variant writes the full values array and exactly the first 24 index words.
All ten machine-to-SSA checks passed.

```sh
uv run python -m scripts.research.reduced_full_kernels --out artifacts/mid-cold \
  --mode base --mode packet \
  --shape 6 32 7 --shape 6 64 7 --shape 8 32 9 --shape 8 64 9
uv run python -m scripts.research.reduced_full_kernels --out artifacts/mid-cold-b128 \
  --mode base --mode packet --shape 8 128 9
```

Repeat `--shape`, `--mode` or `--seed` to select the matrix and replay
seeds. The runner writes each completed row to `report.json`, including
the emitted D3/D4 provider census, scratch accounting, issue counts, and
per-layout seed and write-footprint coverage.
