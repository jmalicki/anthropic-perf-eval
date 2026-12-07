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
