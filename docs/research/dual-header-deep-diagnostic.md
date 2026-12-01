# Co-issued dual-header deep-pointer diagnostic

This is a materialized research choice, not a new compiler default or an end-to-end optimum. From the saved graded 895 plan, the research header guard admits both exact-layout deep-pointer modes while retaining packet-address reuse. The start-address initializer computes `B + L_d/2 − k`; for fixed layouts `k=B−1`, so both use the intended `L_d/2+1` representation. A separate checked bank-footprint change retains all 32 packet-grandchild banks in both arms.

The portable control has 895 executed cycles, 1,533 peak scratch words, 846 FLOW slots and 53,270 arithmetic lanes. Each separately emitted fixed-header arm has 895 executed cycles, 1,501 peak words, 782 FLOW slots and 53,253 arithmetic lanes; LOAD and STORE counts are unchanged. The 64 FLOW slots and 17 arithmetic lanes are actual arm-work differences, not guaranteed cycle savings. Their interaction with other rewrites must be assessed jointly.

The materializer decodes both actual arms, discovers the first scalar definitions for header-word addresses 4 and 6 and the tree base, and allocates six scratch words unused anywhere in either arm. It renames just those three initial scalar versions until their first later physical redefinition. Reads in a defining bundle retain the old word; reads in a redefining bundle still refer to the old version, following read-before-write. It rejects non-scalar consumers, mismatched normalized entry bundles, unsupported flow and insufficient slot capacity. Three co-issued scalar operations compute `one=(4<6)`, `seven=6|one`, and `condition=base&6`; the original `base+7` flow operation becomes a scalar ALU addition, leaving its FLOW slot for a conditional jump. The eight-word arm's final jump is co-issued in a bundle that has no other FLOW operation. On the supported tree bases, the guard selects 7 versus 8 exactly.

The resulting single binary contains 1,786 static bundles and has SHA-256 `9554c8968f4de5e10342c0c4a6b0f52c1d711035f0306ff8c7c1c8600fb11d13`. It executes 895 cycles on both layouts for seeds 123 and 9241, preserving values and the memory frame outside the index array. The strict frozen harness passes at 895 over its eight generated inputs. Each relocated arm passes machine-to-SSA checking under its own benchmark header with no unproved Boolean selects. Temporal SSA equivalence of the banked seven-word arm to the portable control is proved; the eight-word comparison remains pending. The exact guard/image reconstruction, arm proofs and the supported-header case split are distinct from these samples. The scope is the benchmark shape and zero initial indices, conditional on correctness of the portable control.

The three rebuilt kernels have SHA-256: portable `44c955eca6bc894580834b9df1a7bedc2d1615772e908f86e0a3bb052f6ffb23`; header 7 `af0da595a4b68ca927344cdcda5c48e2e4ce119609acad4635c04101873e35fc`; header 8 `2ae00840be724a3187522b9c8a0ed6d43795942e399f90f1afd18e75e8f209`.

Rebuild on this branch (the native source includes the private research-header guard and the bank-footprint fix):

```sh
sh scripts/build_scheduler_rs.sh --release
python -m scripts.research.dual_header_deep --out artifacts/dual-header-arms
python -m scripts.research.coissue_dual_header artifacts/dual-header-arms --out artifacts/dual-header-coissued
sh scripts/check_upstream.sh --strict --kernel artifacts/dual-header-coissued/dual.kernel.json
python -m scripts.research.prove_coissued_dual artifacts/dual-header-arms artifacts/dual-header-coissued/dual.kernel.json
```

The composition helper uses a structural matcher and validates decoded physical effects; it is a research postpass, not yet a Stage 1 provider. `compose_arms` accepts already decoded and independently checked linear arms, so callers using another physical rewrite must revalidate their arms before invoking it. Constructing a normal typed compiler choice, composing this schedule with other candidate improvements, and proving the remaining temporal arm remain future work.
