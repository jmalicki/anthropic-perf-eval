# An 882-cycle physical tape with an affine select replacement

The saved tape runs in **882 cycles** and passes strict frozen grading. Its outputs and complete write footprint match the 883-cycle parent on both the frozen seven-word and local eight-word header layouts. The frame writes 256 index words and 256 value words, with no writes to the header, tree, or extra room. This is an emitted physical retiming and instruction replacement built from the native reserve lineage.

## Source and calendar

The native 883 reserve pin uses the full 16-round, batch-256, height-10 graded shape. Starting from that pin, the source for this experiment reuses 30 previously computed equal store pointers at fixed positions, lowers unit FMAs at fixed positions, and repacks physical scratch with guard 4. The physical pointer substitutions are a separate step from the native address-CSE compiler pass. [Native reserve pin](../native-reserve-shift.md) · [Matched physical source provenance](https://github.com/jmalicki/anthropic-perf-eval/pull/415)

The [source tape](parent-883.kernel.json.gz) has compact instruction-list SHA-256 `1ecc068a227f3d6e4dc9fc49246b15abfbe5680a77eb84906642d7bac2eb5752`. The compressed file preserves the archived source JSON byte ordering. The [882-cycle seed](seed.json.gz) indexes its physical slots in the dependency lifter's order. The seed satisfies the original lifted precedences and all projected arithmetic, load and store capacities, with one extra FLOW issue at cycle 109. The seed was first reached after 9.039506147724019 deterministic units of neighborhood solves. The archived seed is the input to the reproduction below.

## Exact alternatives and selected plan

For a vector condition \(p\) whose lanes are proved Boolean, each active word obeys
\[
\operatorname{select}(p,a,b) = b + p(a-b) \pmod{2^{32}}.
\]
The catalog derives affine expressions from the physical register versions held at the issue cycle. It treats non-affine subexpressions as opaque atoms. A delta vector may have different values in different lanes. A multiply-add is offered when the full delta vector is already available in scratch. The census also checks exact add, subtract, multiply and XOR encodings and retains the existing VSELECT in every row. It intersects the offers from both supported layouts. The verification relies on the benchmark's stated header layouts and input preconditions. The arithmetic identity itself is independent of the memory layout.

On the near-feasible calendar, 52 of 846 VSELECTs have at least one one-slot alternative already present. There are 32 subtract, 20 multiply-add, two add and two XOR offers, with some sites offering more than one encoding. Neither conflicting VSELECT at 109 has an available delta vector, and that tick's 60 arithmetic lanes are full. None of the existing one-slot VSELECT alternatives fit the arithmetic slack at their seeded issue cycle.

The [selected plan](plan.json) pays for a shared scratch operand in otherwise available startup slots. One vector subtraction forms −2 at cycle 2, and a vector FMA forms −6 at cycle 3. At cycle 43, one exact VSELECT uses the Boolean predicate and two arms offset by −6. One vector FMA takes its place. The original destination and all users are preserved. The paid startup, conversion, and changes to issue modes are included in the emitted tape.

## FLOW-only repair and verification

The repair retains every non-FLOW issue time in the recorded 882-cycle seed. It keeps the original lifted dependencies and adds scratch dependencies for the rewritten instructions and startup reads and writes. Each remaining FLOW operation takes one tick on a single engine. Edges to fixed operations supply releases and deadlines. A precedence between two FLOW jobs becomes a unit separation because their issue times must differ.

Propagating these unit separations gives each predecessor a strictly earlier release and deadline than its successor. Earliest-deadline-first assignment of released jobs therefore respects every FLOW precedence. If that algorithm misses a deadline, no unit FLOW-only calendar fits those propagated windows. This completeness statement depends on holding all non-FLOW issue times and the selected encodings fixed. It does not certify infeasibility of the full graph with movable non-FLOW operations.

The selected change opens one FLOW slot at cycle 43. Repacking moves 673 FLOW operations, and six whole-vector shifts reconstruct the legal arithmetic slots. All issue widths and original and added dependencies were checked. The verifier independently replays the parent and output symbolically with temporal scratch and memory on both layouts and compares the same 512 written words, including their addresses and final values.

| Tape | Cycles | ALU | VALU | LOAD | FLOW | STORE |
|---|---:|---:|---:|---:|---:|---:|
| Physical source | 883 | 10,441 | 5,272 | 1,654 | 861 | 95 |
| Affine FLOW repair | **882** | 10,489 | 5,269 | 1,654 | 860 | 95 |

The [certified tape](kernel.json.gz) has compact instruction-list SHA-256 `0d2cf43ddb60e7bb25d4dcec57f9fc1ef4af12adfce743efdc2f68db6f5cab6e`. The published reproducer regenerated it byte for byte. Strict frozen correctness, all eight speed thresholds, and the frozen memory-frame report passed.

## Reproduction

Run the repacker under a build/test slot. These inputs are sufficient to reproduce the witness without building a native extension. The catalog command can also be used alone or with `--auto-existing` to try eligible pre-existing single-slot alternatives. The original witness uses the explicit startup plan. The [startup discovery pass](discovered-startup.md) recovers a strict 882-cycle tape directly from the parent and seed.

```sh
root=docs/research/882-affine-flow
uv run python -m scripts.research.affine_select_repack \
  "$root/parent-883.kernel.json.gz" "$root/seed.json.gz" \
  --plan "$root/plan.json" --catalog /tmp/affine-flow-catalog.json \
  --output /tmp/affine-flow-882.kernel.json
scripts/check_upstream.sh --strict --kernel /tmp/affine-flow-882.kernel.json
```
