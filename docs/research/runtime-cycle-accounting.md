# Runtime is not instruction-image length

`static_bundle_footprint` counts nonempty entries in an instruction image. It is a diagnostic, not a runtime for a program containing jumps or halt. `simulator_cycles` gives an exact static answer only when the program is straight-line under the benchmark's pauses-disabled execution; it refuses control flow. `cycle_counts` also requires the expected pause/schedule shape before reporting an exact static score. A non-linear or otherwise unverified shape carries `cycles: null` and `score_kind: unmeasured`, plus the separate static footprint.

`scored_cycle_counts` leaves verified straight-line behavior unchanged. Otherwise it runs the actual frozen simulator on explicit seeds 123 and 9241, validates the benchmark's final values (and indices if requested), and returns the maximum of those measured times as `sampled_max_not_proven_worst`, together with the individual samples. The generator and Stage 1 scoring use this helper; failed simulation is not a candidate score. A bounded executed-bundle counter rejects a nonterminating jump loop. The number of stored PCs or nonempty branches is not used as a measured runtime. Static per-engine totals for a branchy image are also not fed back as exact issue offsets in refinement.

`solver.count_bounds.replay.simulate_samples` validates the existing stronger frame on both local and frozen layouts, records each layout/seed time, and exposes the observed **frozen** maximum as the benchmark score. Different input-dependent runtimes are allowed and recorded. `simulate` is a compatibility wrapper returning that observed frozen maximum. These samples are correctness and timing observations, not a proof for every input or a certified global worst case. An independently checked complete path-domain certificate may provide such a stronger claim; this helper does not.

The existing full graph lifter models a straight-line schedule and now refuses jump/halt images instead of describing their static entries as executed work. A separate path-aware model must provide its own graph and scope.

A two-arm diamond regression executes in four or six cycles on two inputs while its stored image has seven nonempty entries. A wrong count for a linear kernel still raises an error. The local public 861 cache, when present, is an integration check: 61,904 stored PC positions, 2,877 nonempty entries, and 861 cycles on each of the two sampled frozen inputs. That third-party kernel is not bundled and the test skips when the cache is absent. [Pinned public cache and replay](public-kernels/README.md)

```sh
uv run pytest -q tests/test_runtime_cycle_accounting.py tests/test_kernel_build_args.py
```
