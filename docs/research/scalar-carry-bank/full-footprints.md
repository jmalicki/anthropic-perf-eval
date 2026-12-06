# A physical bank for the four-field compiler input

The native compiler proves that all 32 candidate bank sites have legal memory leases on the full four-field graph. Enabling one site gives a physically replayed **911-cycle** schedule. Leaving the original implementation in place gives **910**. The two-graph CP-SAT comparison retained the original at a total budget of four deterministic units. The same transformation on the independent packet workload has proved optima of **52 and 45** respectively. The ordinary 883-cycle plan has no matching field selection and retains its original tape. [Independent optimum](README.md) · [Full results](full-footprints.json)

## How the compiler proves the lease

In this layout the incoming R3 pointer is the Index base plus `112 + 7r`, with eight possible rows. The R5 consumer multiplies a selected signed step, −56 or +56, by a hash word OR −2 and adds the incoming pointer. OR −2 produces either −2 or −1 for every possible hash. R5 therefore starts between Index+0 and Index+273 in seven-word increments. The eight-word load can touch Index+280. A check confined to the 256 Index words would miss the crossing into Values. The native verifier reasons about the full physical read under both header layouts before borrowing a bank or sink. [Bit-vector proof](../../../verification/rewrites.py)

The address analysis derives a signed interval from a sign-set OR mask. When a pure integer operand has few possible strided values, it multiplies by each and unions the results using machine-word arithmetic. If the set is too large, analysis can return unknown. For a select with a supplied delta, it combines the bounds of the two FLOW arms with the bound of the physical FMA expression. An inconsistent delta or a non-Boolean condition can enlarge the result. The test exercises both at once. These operations use typed operands throughout the program and require no benchmark identifiers.

The stored fields also have a scratch lifetime. Several eight-word packet loads occupy partially overlapping windows. A later store that bypasses an early scalar copy can read the next packet's word. The bank rewrite consults the same overwrite relation as the scratch verifier. It reuses the earlier scalar copy when one exists, or inserts one before the overwrite. It shares that scalar across later uses and keeps direct reads available until the overwrite. Both packet directions have a focused regression.

## Where the arithmetic went

| Full four-field graph | Cycles | Arithmetic lanes | R7 address lanes | LOAD | STORE | FLOW | Peak scratch words |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Original | 910 | 53,916 | 1,280 | 1,746 | 115 | 814 | 1,343 |
| One bank site | 911 | 53,924 | 1,254 | 1,750 | 147 | 816 | 1,404 |
| Four sites, default bank assignment | 950 | 53,953 | 1,176 | 1,755 | 243 | 816 | 1,425 |

One site saves 26 issued address lanes. Setup adds 16 lanes, and the reaching-definition trace attributes 18 further lanes to work that did not reach the observed results on the two frozen inputs. Those 18 are dynamic observations; removing instructions from the compiler requires a proof for every input. Four sites save 104 issued address lanes and add 141 in the other categories. The memory contract and protected header match across the three tapes. This four-field source already needs more issued arithmetic and LOADs than the faster one-field layout. [Single-field full program](https://github.com/jmalicki/anthropic-perf-eval/pull/849)

A single shared reload bank gave 949 cycles for two sites. With one bank, the greedy allocator failed to find a 14-word scratch window for four, sixteen, or thirty-two sites. With default bank assignment it failed at sixteen. These are allocation failures for those greedy schedules. The CP-SAT comparisons below cover the complete original graph and the graph with one bank site.

## Scheduling and proof

Each fixed arm receives the full deterministic budget. The open arm gives half to each implementation and takes the better feasible result and the lower of the two proved bounds. Each native solve retains its normal encoding, scratch, precedence and port constraints. At a budget of two, each standalone graph returns its checked incumbent. Splitting those two units leaves both halves unresolved before the first branch. At a budget of four, both halves return their checked incumbents and the open result is 910. The standalone graphs consume 4.0013 and 4.0011 units. The two open halves consume 4.2170 units in total, including CP-SAT's budget overshoot.

The full solver initially reports 899 for both graphs. Pricing mandatory arithmetic together with startup and drain raises both to 902. A split on the mode of a shared consumer proves an unrestricted **903** for each. Both branches need 54,124 arithmetic lane slots on the original and 54,132 on the forced graph. At 902 cycles the machine has only 54,120. The remaining full intervals are 903–910 and 903–911. This proof covers the two definite program implementations, including their free encoding and scheduling choices. [Source-bound case proof](https://github.com/jmalicki/anthropic-perf-eval/pull/852)

## Reproduction

Build the native extension with CP-SAT enabled. Set `NATIVE` to its directory and `OUT` to a fresh temporary directory. Native export/replay and Python OR-Tools run in separate processes. Run solver commands under the repository's S slot.

```sh
study=docs/research/scalar-carry-bank
for limit in 0 1; do
  PYTHONPATH="$NATIVE:." python "$study/full.py" "$OUT/$limit" --four --limit "$limit" --stage export
done
PYTHONPATH=packages/cpsat_lab:. python "$study/portfolio.py" "$OUT" "$OUT/comparison" --budget 4
PYTHONPATH="$NATIVE:." python "$study/full.py" "$OUT/comparison/original" --four --limit 0 --stage replay
PYTHONPATH="$NATIVE:." python "$study/full.py" "$OUT/comparison/forced" --four --limit 1 --stage replay
python -m verification.verify -t signed-mask-record-bounds
```

The greedy mode accepts the same site limit and optional `--reload-banks`. To regenerate the optimality certificates, run the #852 `consumer_split.py` driver on each export with its replayed assignment file. The receipt pins the model, assignment and ordered tape for each arm. Its startup arrays include four ticks. The driver’s default three-tick window gives the same 903-cycle bound and case totals because the fourth tick contributes the full 60 arithmetic lanes.
