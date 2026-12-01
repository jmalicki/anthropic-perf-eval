# Dual-header deep-pointer diagnostic

This is a scoped materialization, not a new default or a solver bound. It rebuilds the saved graded 895 address plan with the same 32 address-form decisions and either the portable `window-flow` recurrence or an exact-layout recurrence for tree bases 7 and 8. A research-only guard change allows the fixed-header forms to reuse the existing round-8 packet address. That guard had admitted only portable forms; the reuse initializer itself computes `B + L_d/2 − k` for the destination pointer, and `k=B−1` gives the fixed recurrence's required `L_d/2 + 1`. The two arms still need independent verification, including frame and alias conditions.

The portable control rebuilds at 895 cycles and 1,533 scratch words. Each fixed-header build takes 912 cycles, uses 1,303 scratch words, and reports zero applicable packet-grandchild-bank sites, versus 32 for the portable control. Each has 782 FLOW, 1,651 LOAD, 63 STORE, 10,758 ALU and 5,431 VALU slots; the control has 846, 1,684, 1,087, 10,614 and 5,332 respectively. The fixed variants remove 64 FLOW slots but increase arithmetic by 936 scalar lanes in this combined implementation. Those changes include the lost bank choice and cannot be assigned solely to header portability.

A single binary reads the tree base once and branches to full clones. Its 1,829 static bundles include four entry bundles and one jump after the eight-word arm. It uses two scratch words outside both arms' allocated ranges. On seeds 123 and 9241 it executes 916 cycles on the seven-word layout and 917 on the eight-word layout, with output values and memory outside the index array matching the reference. It passes the strict frozen harness at 916. Each arm independently passes machine-to-SSA replay on its intended benchmark header with zero initial indices. Temporal SSA equivalence to the portable control is proved separately for both arms under their benchmark headers and zero initial indices. The guard compares the actual tree-base header word, uses scratch outside both arm allocations and dispatches to the corresponding unchanged arm. This composes the arm proofs for the two benchmark layouts, conditional on the portable control’s reference correctness. The 917 sampled worst of the dual program is the relevant diagnostic score; neither 912-cycle single-arm result is a dual-layout result.

Run from this branch after building the native extension:

```sh
sh scripts/build_scheduler_rs.sh --release
python -m scripts.research.dual_header_deep --out artifacts/dual-header-deep
sh scripts/check_upstream.sh --strict --kernel artifacts/dual-header-deep/dual.kernel.json
python -m scripts.research.prove_dual_header_deep artifacts/dual-header-deep
```

The helper saves both arm SSA/kernel pairs, the portable control, the full dual kernel and a report labeled as sampled. It refuses to use the guard scratch words if either arm allocates them. Improving the bank matcher, co-issuing or sharing the guard, and searching a genuine Stage 1 macro choice remain separate work.
