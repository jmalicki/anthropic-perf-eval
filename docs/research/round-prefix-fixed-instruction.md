# Fixed-instruction CP-SAT round-prefix references

Direct CP-SAT proved the original instruction encodings optimal for all 12 round-prefix references shared by the 36 published compiler comparisons. The fixed optima match the original-encoding greedy schedules and the optional VALU-to-ALU shift optima in the published comparison. The fixed runs used 0.000542 to 0.223700 deterministic time units each, with a configured budget of 10, four interleaved workers and seed 0. Every emitted tape preserved the original instruction multiset, satisfied the lifted dependence graph and machine issue widths, and replayed correctly on 64 frozen inputs (seeds 20000 through 20063).

The fixed control keeps instruction engines, opcodes, operands, scratch addresses and the dependence graph lifted from the donor slice with its stores appended. The optional-shift control permits supported VALU issues to run as eight scalar ALU issues on that graph. The renamed relaxation also drops scratch and memory WAR/WAW edges and reports a bound. The executable checks compare the requested prefix values on the donor's frozen batch-256 image. The native rows retain their graded batch-specific layout and frame check.

## Results

All cycle counts in the fixed and shiftable columns have `OPTIMAL` status and each schedule was replayed. The shiftable column shows the number of VALU instructions replaced by scalar ALU issues in parentheses. The renamed column gives the relaxation's lower bound.

| Donor and prefix | Original | Greedy | Fixed CP-SAT | Fixed deterministic time | Shiftable CP-SAT (shifts) | Renamed bound | Published native base / base transforms / recipe 891 |
|---|---:|---:|---:|---:|---:|---:|---:|
| 864-b8-r3 | 45 | 38 | 38 | 0.000542 | 38 (0) | 38 | 39 / 37 / 35 |
| 864-b8-r4 | 70 | 55 | 55 | 0.088247 | 55 (0) | 54 | 50 / 48 / 51 |
| 864-b32-r3 | 85 | 48 | 48 | 0.003357 | 48 (0) | 47 | 41 / 39 / 37 |
| 864-b32-r4 | 103 | 76 | 76 | 0.223700 | 76 (0) | 66 | 52 / 50 / 55 |
| 865-b8-r3 | 48 | 42 | 42 | 0.027792 | 42 (0) | 39 | 39 / 37 / 35 |
| 865-b8-r4 | 67 | 61 | 61 | 0.083487 | 61 (0) | 54 | 50 / 48 / 51 |
| 865-b32-r3 | 72 | 54 | 54 | 0.004494 | 54 (0) | 48 | 41 / 39 / 37 |
| 865-b32-r4 | 91 | 73 | 73 | 0.011337 | 73 (0) | 66† | 52 / 50 / 55 |
| 880-b8-r3 | 43 | 37 | 37 | 0.000758 | 37 (1) | 37 | 39 / 37 / 35 |
| 880-b8-r4 | 58 | 52 | 52 | 0.001585 | 52 (1) | 52 | 50 / 48 / 51 |
| 880-b32-r3 | 70 | 51 | 51 | 0.001380 | 51 (0) | 46 | 41 / 39 / 37 |
| 880-b32-r4 | 94 | 74 | 74 | 0.006031 | 74 (0) | 65 | 52 / 50 / 55 |

† The 865-b32-r4 renamed relaxation ended `FEASIBLE` with an objective of 67 and a lower bound of 66 after 10.893558 consumed deterministic units on the configured 10-unit interleaved budget. The other 11 renamed solves proved their bounds optimal.

The current reference runs use `4e3dc9b8` plus the fixed-control implementation. All original prefix instruction streams match the published slices. The lifted dependence graphs differ on the four 864/865 four-round references because the memory alias analysis changed. Their fixed and optional-shift optima still match the original published cycles. The native compiler columns are the published `df9f328e` runs. Against the now explicitly solved fixed control, the published native rows still have 33 slice-only beats, one match and two losses. [Solver records and schedule hashes](round-prefix-fixed-instruction.json)

## Reproduction

Fetch the three pinned donor tapes, then reproduce each reference's fixed schedule with the reference-only CLI. Output JSON includes the verified schedule bundles so they can be saved locally. [Public kernel provenance](public-kernels/README.md)

```sh
for donor in 864 865 880; do
  uv run python -m scripts.public_kernel_archive fetch "$donor"
  for groups in 1 4; do
    uv run python -m scripts.research.prefix_fixed_reference \
      "artifacts/public-kernels/$donor.kernel.json" --groups "$groups" --rounds 3 4
  done
done
```

`uv run python -m scripts.reduced_ladder --family round-prefix --native-cpsat 10` uses the fixed, optional-shift and renamed arms in a full ladder run. The fixed control is shared by the three compiler variants at each donor and shape. Its standalone cache under the ladder output retains emitted schedules and repeats the identity and replay checks when a later rung reuses one.
