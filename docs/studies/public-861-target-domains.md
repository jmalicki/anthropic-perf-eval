# The 861 program has a fixed executed length

From its frozen seven-word header and zeroed scratch, every nontrapping execution of the public 861 program issues **861 counted bundles**. The program contains 61,904 static bundle positions. The proof covers arbitrary unsigned data words outside the header. It assumes in-bounds memory access and defined arithmetic, including nonzero divisors. These are preconditions on execution. The existing frozen replay separately checks problem outputs on grader inputs.

The analyzer finds a finite set of 64 possible target addresses for each of the 16 indirect jumps. Each set equals the legal two-bundle family found independently by scanning for its exit jump. The program follows 829 singleton-PC layers and 32 layers with 64 possible PCs, all with one counted issue. The last case rejoins the common suffix at PC 61848. A table entry can be impossible because predicates are correlated. A proof that every input stays inside the enumerated table suffices for the execution bound. It supplies no individual path frequency or reachability guarantee.

The [fixed-work endpoint bound](public-861-endpoint-bound.md) uses these layers to exclude 860 counted bundles under retiming and checks a predicate-reuse rewrite.

## Check the certificate

```sh
python -m scripts.public_kernel_archive fetch 861
python -m solver.finite_jump_domains artifacts/public-kernels/861.kernel.json \
  --frozen-header --verify docs/studies/public-861-target-certificate.json
python -m scripts.research.check_public_target_families \
  artifacts/public-kernels/861.kernel.json docs/studies/public-861-target-certificate.json
python -m pytest -q tests/test_finite_jump_domains.py
```

The stored JSON records the exact program digest, known initial memory prefix, step budget, assumptions, every indirect jump target set and final cycle interval. The checker recomputes it from the supplied instruction image and independently supplied input contract. It rejects mismatched inputs, altered certificates and unknown results. The public-family comparison is a separate consumer. The general analysis never reads that table.

## Reusing the analysis

The word domain holds a finite set of unsigned 32-bit values or an unconstrained word. The interpreter evaluates bundle reads against the current scratch and memory, then commits writes in machine order. A known single store destination allows an overwrite. A finite set of store destinations requires keeping the old and new possibilities at each address. An unconstrained destination invalidates known memory facts. Reachable PC states are merged component by component at each step. Larger sets and costly Cartesian products widen to an unconstrained word. All these operations retain the possible concrete outcomes.

Conditional branches retain all compatible successors. An indirect jump needs a finite target domain. The interpreter tracks termination separately when arms have different lengths and adds only frozen-machine counted issues. A loop exceeding the step budget, a widened indirect target or an unsupported reachable instruction yields `UNKNOWN`. Omitting `--frozen-header` uses fully unconstrained initial memory; in that mode the public 861 target at PC 772 remains unknown. No random traces enter the analysis.

A compiler may use the upper endpoint after binding the proof to the emitted graph and the execution contract. A solver that lower-bounds cost by specific runtime paths needs separately established reachable scenarios. The unequal-arm regression recovers a 4–5 cycle interval. A second regression has concrete lengths 3 or 4, while the abstract upper bound is 6 because it includes an impossible combination of repeated predicates. This makes the direction of the bound observable in a small case.
