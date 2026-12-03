# Fixed-instruction references for the 16-round batch-32 ladder

The two public references retain groups 0 through 3 throughout the
16-round height-10 computation. They keep the donor's batch-256
frozen image, instruction encodings, engines, operands and addresses.
The alias lift supplies the dependence graph. The original and
height-priority greedy calendars supply checked starting points for
fixed-instruction CP-SAT. The solver uses the shorter calendar as its
hint. Each calendar is replayed for the 32 output values on seeds
10000 through 10127. The batch ladder also repeats the instruction
identity and replay checks on a cache hit. [Batch slice method](https://github.com/jmalicki/anthropic-perf-eval/pull/387)

The donor runs use main `359d335237f3567e39caaceccdcfec58ad8ebed0`,
OR-Tools 9.15.6755 and Z3 4.15.8. Each run configures 10 deterministic
units, one worker, seed 0 and a 600-second wall backstop. This revision
includes the sparse head/tail capacity floor introduced after the
original #387 experiments. The source fingerprints keep these caches
independent of the older solver version. [Sparse capacity floor](head-tail-work-formulations.md#sparse-capacity-floor-for-fixed-tapes)

The donor tape roots and instruction SHA-256 digests are pinned in the
archive. [Public kernel provenance](public-kernels/README.md)

| Donor | Instruction SHA-256 | Current four-group cache key |
| --- | --- | --- |
| 864 | `3f4cc919d7c5b05d105b5e41ba2ea3502020a03ec1318388a1138718abf2d4f1` | `61ee4be75944eae11426b0af` |
| 865 | `c7b31c595738d19b3e0e8ba1b91f7d226afcecd667f617615c807ab2c5401ea3` | `f9eb33c93376c0c35e1d65c6` |

## Donor results

| Donor | Original cycles | Greedy cycles | CP-SAT cycles | Status | Deterministic units used | Retained calendar |
| --- | ---: | ---: | ---: | --- | ---: | --- |
| 864 | 461 | 315 | 315 | FEASIBLE | 12.291637 | Greedy |
| 865 | 506 | 349 | 348 | FEASIBLE | 10.000306 | CP-SAT |

Both runs stopped on deterministic time. CP-SAT can finish an internal
batch past the configured limit. Each slice found closure with 34
traced inputs and passed all 128 held-out checks for all three calendars.
The fixed solve retained all 2,846 instructions for the 864 and all
3,219 for the 865. Both cache entries passed replay on reuse.

| Donor | Total issue-capacity floor | Fixed-graph longest path | Sparse window floor | CP-SAT lower bound |
| --- | ---: | ---: | ---: | ---: |
| 864 | 144 | 296 | 302 | 302 |
| 865 | 158 | 318 | 318 | 320 |

The 864 sparse witness counts 214 stores that each need at least 195
later cycles. Two stores per tick give $195 + 214/2 = 302$. The 865
sparse witness counts one store with an earliest cycle of 317, giving
a floor of 318. Both CP-SAT lower bounds apply to the corresponding
fixed graph. Their feasible incumbents leave the exact optima open.

For context, #387 reported a 290-cycle 880 batch-32 fixed incumbent
with a 281-cycle lower bound, and a 227-cycle 864 batch-8 fixed optimum
at its earlier revision. #272 reported the earlier greedy calendars
of 315 and 355 for the 864 and 865 batch slices. The table above
records the current solver revision for both batch-32 donors.

## Stage 1 comparison

A clean build of the exact #272 head
`9feae67c4627dae5ed2ea8db185a9674d91055f8` reproduced the 243-cycle
graded, values-only height-10/batch-32/16-round program. The global
plan and four local proposals measured 243, 243, 247, 243 and 243.
The compiler checked dataflow against its SSA and validated the
winning build. Its score was `exact_linear` and each of the 14
Stage 1 model phases returned `OPTIMAL` on its own plan objective.
The reproduced instruction SHA-256 is
`13be615c9b0607d0577c9b342829e98da363ff725c4ec0ec55a7bc6779134313`.
An independent replay on main used 128 held-out seeds per layout.
All 256 executions returned 243 cycles and the expected values.
[Stage 1 reduced-batch experiment](https://github.com/jmalicki/anthropic-perf-eval/pull/272)

The native build uses the graded layout for a batch of 32. The donor
results bound retiming the selected instructions at their inherited
addresses. The 243-cycle calendar is **59 cycles below** the 864
fixed-graph lower bound and **77 cycles below** the 865 fixed-graph
lower bound. These are slice-only comparisons on the requested
values at the tested layouts and allocations.

## Round-prefix controls

The separate round-prefix family cuts the donor after three or four
rounds and appends stores for the intermediate state. Its fixed
batch-32 optima for the 864 donor were 48 and 76. For the 865 donor
they were 54 and 73. Those solves used four interleaved workers, seed
0 and 10 configured deterministic units, and replayed 64 seeds
starting at 20000. Their fixed graphs, depth, stores and schedules
are distinct from the full 16-round slice controls above.
[Round-prefix results](round-prefix-fixed-instruction.md)

## Reproduce

Use the reference-only measurement from the current worktree with
the two archived tapes and the normal build-slot workflow.

```sh
for donor in 864 865; do
  uv run python -m scripts.public_kernel_archive verify "$donor"
  uv run python -m scripts.research.public_batch_slice \
    "artifacts/public-kernels/$donor.kernel.json" --groups 4 --memory alias \
    --cpsat-deterministic-time 10 --cpsat-workers 1
done
```

Build the release extension on the historical #272 head to
reproduce the Stage 1 score and save the independently replayable
kernel.

```sh
./scripts/build_scheduler_rs.sh --release
uv run python -m scripts.emission_structure refine --batch-size 32 --budget 4 \
  --execution-contract graded --trace trace.json --out plan.json --save-kernel kernel.json
```
