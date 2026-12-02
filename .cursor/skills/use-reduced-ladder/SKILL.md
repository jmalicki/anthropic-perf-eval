---
name: use-reduced-ladder
description: Run, cite or extend the reduced reference ladder - the shared scoreboard of reduced native-vs-reference rungs (warm fragments, public tape fragments, cold reduced kernels), each executed and checked on one interface, machine and contract, with a verdict (MATCH / BEAT by N / LOSE by N only for a compiler-built native; RESEARCH-SYNTH, HAND-WRITTEN, SLICE-ONLY, CONTROL-ONLY, NOT PROVED, REFUSED, NO-REFERENCE, NO-NATIVE otherwise) and per-engine issue counts. Use when comparing a native lowering with a public kernel at reduced size, when adding a reduced benchmark, or when a stream needs a native-vs-reference target smaller than the 16-round kernel.
---

# Reduced reference ladder

**Module:** `scripts/reduced_ladder.py`. **Results doc:** `docs/research/reduced-ladder.md` (generated). **Results JSON:** `artifacts/reduced-ladder/results.json` (ignored; merged per rung).

## How to run

```bash
uv run python -m scripts.reduced_ladder --list                       # every rung, family, cost, reference kind
uv run python -m scripts.reduced_ladder                              # all light + medium rungs
uv run python -m scripts.reduced_ladder --rung warm-packet/full      # one rung (repeatable)
uv run python -m scripts.reduced_ladder --prefix cold/h8 --family warm-fragment
uv run python -m scripts.reduced_ladder --include-heavy ...          # heavy rungs: get the coordinator's OK first
uv run python -m scripts.reduced_ladder --markdown                   # table from saved results, runs nothing
uv run python -m scripts.reduced_ladder --write-doc docs/research/reduced-ladder.md
uv run python -m scripts.reduced_ladder --check-doc docs/research/reduced-ladder.md   # doc vs registry
```

`--rung` names rungs exactly (placeholders are refused; it cannot be combined with `--family`/`--prefix`). Each results entry records its own revision, cases and timestamp; the doc shows them per row.

Batch-slice rungs (`slice/h10-bB-r16/{895,generic}-vs-{880,864,865}`) slice a full tape down to groups 0..B/8-1 with `scripts/research/public_batch_slice.py` (word-level, sampled closure, rescheduled over `kernel_lift`'s Z3 memory edges, checked on 128 inputs) and cache slices under `artifacts/reduced-ladder/slices/`. The 895 side needs `artifacts/native/895.kernel.json` (the graded 895 tape: `scripts.research.graded_root_prefixes --rounds 16`, file `r16-incumbent.kernel.json`; pinned sha256 in `NATIVE_895_SHA`). These slices are latency-bound (near their graph's longest path), unlike the throughput-bound b256 kernels: read their verdicts as dependence depth plus setup.

Rungs that use public tapes need `artifacts/public-kernels/<n>.kernel.json` (see `docs/research/public-kernels/README.md`; `scripts.public_kernel_archive fetch|import`). Without it the rung reports `MISSING-INPUT`, never a number. Native cold rungs need the release extension (`./scripts/build_scheduler_rs.sh --release`).

## Gate

Small-stage matches are prerequisites (WORKER_RULES, 2026-12-01): every LOSE and NO-NATIVE rung is a compiler defect.

```bash
uv run python -m scripts.reduced_ladder --gate --rung 880-group-packet/full           # from saved results
uv run python -m scripts.reduced_ladder --gate --fresh --prefix slice/h10-b32-r16/895  # run, then gate
```

Exit status 1 unless every named rung has a saved outcome measured at the current, clean HEAD (commit first, then `--gate --fresh`) and its verdict, recomputed from the registry, is a bare MATCH or BEAT (stale, not run, placeholder, error, LOSE, NO-NATIVE, NO-REFERENCE, RESEARCH-SYNTH, HAND-WRITTEN, CONTROL-ONLY, SLICE-ONLY and NOT PROVED all fail). Open deficiencies list not-run rungs as unknown. The doc opens with the open deficiencies, most severe first, with each rung's `owner`, `fix` (the optimisation known to close it) and `fix_state` (`not started` / `hand-written match` / `compiler emits it` / `landed`). A native side the compiler did not emit (`native_kind` `research-synth` or `hand-emitter`) stays open as `hand-written match` even when it matches. Rungs owned by other streams that still run in their own PRs are listed in `EXTERNAL` until they register here; set `owner`, `fix`, `fix_state` with `annotate(prefix, ...)` or in the `Rung(...)` call.

## Reading a row

- **Cycles** are executed program lengths on the sampled inputs. They are never bounds.
- **Bounds** carry what they cover: `native lowering family` (CP-SAT over the forms that lowering could choose), `reference fixed DAG` (the donor's ops with their encodings), or `interface` (any program). Only the last bounds the rung.
- `(N span)` is a retained slice of a public tape replayed in its original bundles: not compacted, so never compared.
- **Verdict.** Only a bare `MATCH` / `BEAT by N` is a pass: compiler-built native (`native_kind` `compiler`), public or semantic reference, and every CP-SAT solve that fixed a side's timing returned OPTIMAL (a saved result without a recorded solver status is `NOT PROVED`). `RESEARCH-SYNTH ...`: the native is a research synthesizer (`research-synth`); `HAND-WRITTEN ...`: a hand emitter (`hand-emitter`); either way the compiler does not yet emit it. `CONTROL-ONLY ...`: the reference is `serial-control`, a deliberately serial re-implementation, not a public kernel. `SLICE-ONLY ...`: the reference is `public-slice`, a sampled slice of a public tape run in the shorter of its original order and a research reschedule, not the public program. `NOT PROVED (...)`: a solve stopped at its limit without OPTIMAL (load-dependent), so nothing is compared. `REFUSED`: the native builder refused the shape. Verdicts are recomputed from the registry when the table is rendered.
- Every executed program was checked bundle by bundle against the rung's machine widths (`Program.from_bundles`).

## Adding a rung

1. Write `run(ctx: Context) -> Outcome` that builds or loads both sides, executes them and checks them against the rung's semantics (reuse `FragmentMemory`, `simulate_samples`, `literal_fragment.replay_case`, the reducers' `replay`). Raise on any check failure; raise `MissingInput` for an absent input.
2. Build each side you have with `Program.from_bundles(bundles, ctx, checked=<what was compared, on which inputs>, solver_status=<CP-SAT status if a solve fixed its timing>)`: it checks every bundle against the rung's machine (`ctx.caps`) and derives cycles and issue counts; the harness refuses an executed `Program` built any other way. Put proved lower bounds in `Outcome.bounds` with `applies_to`. Raise `Refused` when a builder refuses the shape. Call `public_tape(...)` before importing solver modules, and import OR-Tools only inside the function that solves.
3. `register(Rung(name=..., family=..., interface=..., machine=..., contract=..., native_how=..., reference_how=..., reference_kind=..., native_kind=..., run=run, cost=..., doc=...))`. `native_kind` is `compiler` only when the native program is the compiler's output (generate_ssa_kernel / kernel_build_args). Names are stable identifiers other docs cite: never rename one, add a new rung instead.
4. Filling a placeholder (`run=None`): keep its name, replace it with a runnable rung.
5. Each rung runs in its own subprocess. If one rung needs both the native extension and Python OR-Tools, call one side through `call_isolated("module:function", *args)`.
6. Run it, regenerate the doc (`--write-doc`; `tests/test_reduced_ladder.py` checks the committed doc against the registry), add a test only if the rung adds harness logic. A test that solves runs the rung through `run_isolated` (child interpreter) and is `@pytest.mark.deep`.

A rung compares like with like: the same interface (ports, live-ins, outputs), the same machine widths and the same contract (values-only vs full output, frame). If the two sides differ in any of these, say so in the rung's `interface`/`contract` or make two rungs.
