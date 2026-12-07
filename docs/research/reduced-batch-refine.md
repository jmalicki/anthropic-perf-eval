# Stage 1 refine at batch 32

The reduced build uses forest height 10, 16 rounds, batch 32 and the graded
execution contract. Stage 1 calibrates the costs at that shape, searches for an
emission plan, schedules it with the greedy and validates the winning kernel at the
same shape.

The historical result in PR #272 recorded **243 cycles** with four local
proposals. All 148 calibration
plans built. The global and four local candidates took 243, 243, 247, 243 and 243
cycles respectively. The 14 solver phases all proved their restricted optimization
models optimal, consuming 0.0845 deterministic time in total with the 2-unit
per-phase budget. The winner passed dataflow replay and simulation.

```sh
uv run python -m scripts.emission_structure refine --batch-size 32 --budget 4 \
  --execution-contract graded --out plan.json --save-kernel kernel.json
uv run python -m scripts.reduced_ladder --prefix slice/h10-b32-r16/stage1
```

The ladder command compares this native build with reduced slices of the locally
reconstructed public tapes. Its results record the sampled slice comparisons.

## Current-main reconciliation

At `fdda62213` the ladder rebuilt its native h10/b32/r16 arm and executed
the winning **243-cycle** kernel. Re-emitting its plan produced identical
ordered instructions, SHA-256
`13be615c9b0607d0577c9b342829e98da363ff725c4ec0ec55a7bc6779134313`.
Final stored words matched native SSA symbolically, and both ABI layouts
passed the two reference and frame samples. That source used 669 scratch
words. The global and four local proposals ran in 243, 243, 247, 243 and
243 cycles. The 14 restricted solves consumed a total of 0.0845
deterministic units as recorded in the trace.

The pinned 880 reference has ordered instruction SHA-256
`40df13783044d0d9f41c58cf749978663383cef8e956a02171d736581c64cfb4`.
At B32, its retained fixed-address slice has a checked 290-cycle
incumbent and a lower bound of 281 with status FEASIBLE after 10.476393
deterministic units on a 10-unit, one-worker request. The slice was
checked on 128 inputs. The live rung therefore reports a lead of at
least 38 cycles for that fixed reference slice. The original table
rows record historical results.

Run `python -m scripts.public_kernel_archive verify 880` against a
reconstructed local reference before running the individual rung:

```sh
uv run python -m scripts.reduced_ladder --rung slice/h10-b32-r16/stage1-vs-880
```

A completed clean refinement publishes its validated kernel, plan,
trace, and log together under `stage1/<revision>/b32-budget4/verified`
in the results directory. A cache hit replays the kernel. Dirty
checkouts build in fresh temporary directories, and previously saved
unsealed artifacts remain readable outside the cache path.
