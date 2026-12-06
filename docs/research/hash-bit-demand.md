# Bit demand of the merged hash in native SSA

The ordinary 883-cycle native graph contains 512 matched merged-hash vectors, one per group in all 16 rounds, or 4,096 word lanes. The matcher identifies the two affine arms by their exact coefficients, common input and XOR join `J`. Every `J` reaches exactly one `E = 9*J + C4`. The consumer then computes the `>>16` fold. In the last round the mask XOR is reassociated with the unshifted arm before this fold.

| Zero-based rounds | Reaching final fold consumers per round |
| --- | --- |
| 0–9 and 11–14 | 256 whole-word XORs feeding the next hash and 256 parity ANDs |
| 10 | 256 whole-word XORs feeding the next hash |
| 15 | 256 whole-word Values store lanes |

The backwards analysis seeds all load addresses and all store operands, resolves the source vector groups and demanded packet lanes, and propagates bit masks through the canonical operations. Every `J`, every `E` and every final fold receives the mask `0xffffffff`. These masks are conservative use information. They describe the existing graph with its existing consumer interfaces. They do not exclude a redesign of that graph.

Even preserving just the first-round parity requires information beyond the low ten bits of `J`. On a zero root, legal input Values 170 and 177 give `J` values 1,849,979,172 and 3,417,768,228. Both have low ten bits 292. The low bit of `E XOR (E >> 16)` is 1 for the first and 0 for the second. The constant true-state repair flips both bits, preserving the difference. This is a counterexample to reconstructing that parity from the low-ten-bit middle alone. At the whole-word interface, the odd FMA and the XOR fold are invertible as functions of `J`.

The right FMA arm of the merged middle has nine zero low bits, so a consumer demanding only those bits of its XOR join could use the left arm. No such site exists in the export. All 12,288 live XOR lanes whose inputs include an FMA result have full logical demand, and no such XOR admits a known-zero arm over its entire demand. No nonconstant FMA result has narrower logical demand. The shift outputs have 13 useful bits for `>>19` and 16 for `>>16`, with the upper bits already known zero. The other narrow dynamic producers are 32 round-1 branch VSELECT lanes reused through a multiply-by-two path, with bit 31 outside their demand. Those branches do not provide a fused FMA/XOR use of the projected hash.

## Reproduce

The checker takes the existing untracked `native.ssa.json` archive, SHA-256 `84b67184f2f5983588e585be863c43c7d9969cec7283f91088943a5c341cf43b`. It uses only the Python standard library. It fails on a different archive, including an SSA dump with the same shape but a different schedule or metadata.

```sh
python docs/research/hash_bit_demand.py /path/to/native.ssa.json
```

The archive is the output of the full 883-cycle Boolean-affine offer run at compiler revision `65d011daf608f212c56a82b8a91d2007d0f586e5`, with native OR-Tools 9.15.9999. The input is the committed reserve plan and its recorded R3 address forms. Use the release extension at that revision with the native 883 driver below, saving the compiler dump as `native.ssa.json`. The checker itself never rebuilds the extension or runs the solver. [Native 883 driver](native-883-cpsat.md#reproduce-the-production-run) [Boolean-affine export settings](native-boolean-select-fma.md)

```python
import json
from pathlib import Path

from kernel_build_args import build_kernel_with_args
from solver.emission_plan import expand_plan

plan = json.loads(Path("docs/studies/stage1-graded-883-plan.json").read_text())
options = plan["build_options"] | dict(
    rounds=16, batch_size=256, forest_height=10, use_greedy=False,
    enable_eliminate_vbroadcast=False, cpsat_split_shift_hint=True,
    cpsat_greedy_bounds="policy-only", cpsat_greedy_alap_slack="none",
    cpsat_symmetry_rows="none", cpsat_makespan_rows="floor",
    cpsat_objective="makespan", cpsat_deterministic_time=12,
    cpsat_time_limit=480, cpsat_workers=1, cpsat_interleave=True,
    cpsat_random_seed=0, cpsat_boolean_select_fma=True,
    address_forms={f"r3.g{i}": f for i, f in enumerate(plan["incumbent"]["address_encoding"])},
)
build_kernel_with_args(
    emission_plan=expand_plan(plan, 16, 32, 10),
    output_json="native.ssa.json", verbose=True, **options,
)
```

Run the compiler export through the project's solver slot. The source checker was verified with the archived dump.
