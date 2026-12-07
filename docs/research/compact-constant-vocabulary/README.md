# Sharing constants and address biases on the paid compact 885

Keeping the compact packet and child-routing choices fixed, the full tape retires nine broadcasts and one uniform coefficient FMA. The replacement uses 34 more scalar ALUs and saves **46 weighted arithmetic lanes**, with the same 885 cycles and LOAD, FLOW and STORE counts. Two symbolic checks and the native-to-SSA verifier cover the successive transformations. Full execution on seeds 123 and 9241 matches the original on frozen7 and local8, including the complete final memory image. [Paid compact source](https://github.com/jmalicki/anthropic-perf-eval/pull/893) · [Replay receipt](receipt.json)

| Arm | VBROADCAST | Weighted arithmetic | ALU | VALU |
|---|---:|---:|---:|---:|
| Paid compact | 32 | 52,737 | 10,481 | 5,282 |
| Share the R5/R7 biases | 30 | 52,719 | 10,479 | 5,280 |
| Pair the hash coefficient windows | 29 | 52,720 | 10,496 | 5,278 |
| Combine bias sharing and coefficient windows | 27 | 52,702 | 10,494 | 5,276 |
| Also share three scalar literals and use shifted views | 23 | 52,691 | 10,515 | 5,272 |

## What the public 861 materializes

The two frozen7 executions each issue six broadcasts by tick 2. Their values are 16, a data-dependent root word, 2,127,912,214, 2,310, 4,097 and 9. The same 16 and 9 vectors appear in hash and address operations. Part of its hash uses overlapping coefficient views. The six-site count measures broadcast issues, including the root-dependent one. Other instructions also materialize constants. [Donor instrumentation and hash-operand check](../bulk-splat-supply/README.md)

The paid compact tape issues eight hash-literal broadcasts, including the pending XOR mask, eight Tree broadcasts and sixteen address broadcasts. Its Tree set includes the root and a masked copy, together with the six masked words used for shallow selection. Its address set comprises four R3/R14 biases, four R5 terms, two R7 terms, five R9 terms and a shared 4. The audit follows exact scalar versions and physical vector users, including readers split into scalar issues. [Full site and consumer census](receipt.json)

## The retained suppliers

- **R5 and R7 biases.** Two broadcast pairs normalize to the same value on each admitted ABI. Each pair can use an already allocated vector throughout the discarded copy's lifetime. Redirecting all 56 operands also leaves the two original scalar subtracts without a reader. Both subtracts disappear. The ordered memory proof checks the whole tape on each header.
- **Hash arms.** The 512 pairs of affine vector operations feed exclusive XOR joins. Swapping affine arms in alternating lanes preserves each join. Two nine-word windows supply both coefficients to every pair. Three LOADs and fifteen scalar ALUs construct the windows before the original first use. Three old LOADs, three broadcasts and one uniform VALU retire. The native-to-SSA checker proves all final stored words on both headers. [Constructor recipe](affine-recipe.json) · [Deterministic solve](affine-solve.json)
- **Shifted register views.** Four broadcasts use overlapping views over a four-copy scalar carrier. Existing header or coefficient words supply the displaced literals 16, 33 and 9, making their FLOW slots available. The fourth displaced literal, 27, takes one scalar add. The replacement spends sixteen scalar copies and four comparisons for the shared mask. The replayer compares the exact ordered prefix memory operands, all 750 scratch words the unchanged suffix can read from the prefix, and the byte-identical suffix beginning at tick 31. [Shifted-view recipe](shift-recipe.json)

The combined tape closes 72 of the 208 broadcast lanes separating the two captures. Its fixed physical issue shape still has a pooled arithmetic floor of 879 cycles. At 860 cycles, charging the rest of this tape and giving every remaining broadcast for free leaves 907 arithmetic lanes over capacity. The shifted-view recipes change how values reach unchanged consumers within the existing calendar. Generating and selecting those overlapping-register alternatives inside the native allocator is separate work.

## Reproduction

Set `PAID` to the output directory of `docs/research/compact-child-record/build.py --direct` at #893 commit `794969ed30ee246f668afbd4dabb83a4f7bf54c3`. Use the frozen `861.kernel.json` from the [public cache](../public-kernels/README.md). The checked replay needs no solver.

```sh
d=docs/research/compact-constant-vocabulary
PYTHONPATH=. python "$d/study.py" "$PAID/kernel.json" "$PAID/ssa.json" "$PUBLIC_861" \
  --recipe "$d/affine-recipe.json" --shift-recipe "$d/shift-recipe.json" --output "$OUT/receipt.json"
diff -u "$d/receipt.json" "$OUT/receipt.json"
```

To regenerate the affine constructor under the usual solver slot, use the native SSA and physical tape from the paid run.

```sh
PYTHONPATH=. python scripts/build_slot.py run --slot S --who compact-affine --purpose compact-affine --minutes 5 -- \
  python -m solver.count_bounds.affine_constant_views "$PAID/kernel.json" "$PAID/ssa.json" \
    --write-recipe "$OUT/affine-recipe.json"
```
