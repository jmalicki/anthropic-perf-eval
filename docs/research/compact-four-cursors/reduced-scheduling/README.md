# Reduced anchored register and bank scheduling

The original 621-cycle register hint and 622-cycle bank hint run all seven rounds in disjoint clock ranges. For example, register rounds one and two issue in ticks 80–134 and 135–233. Native CP-SAT removes the six barriers before search, but the hint still has the original timing. The original one-deterministic-unit runs retain those hints.

Removing the greedy round barriers alone gives a 435-cycle register tape. With ordinary wavefront scheduling, four-cycle stagger, split shifts, and six iterations of greedy justification, the standalone greedy register schedule takes **380 cycles**. It uses the same 21,954 arithmetic lane issues as the 621-cycle schedule. Its physical peak falls from 1,294 to 937 words. The two-bank greedy schedule takes 383 cycles. The typed dataflow verifier and both machine layouts pass each listed tape on two random batches and a batch covering every depth-five input path.

## Matched native schedule hints

The routing mask chooses which of two groups uses the bank. Each arm is separately lowered and receives 0.25 deterministic units. The original and new runs consume the same deterministic units for each corresponding arm.

| Bank mask | Original incumbent | Overlap-capable incumbent | Native bound | Consumed deterministic units |
|---|---:|---:|---:|---:|
| 0 | 621 | 381 | 366 | 0.297912122 |
| 1 | 622 | 381 | 366 | 0.293496055 |
| 2 | 622 | 381 | 366 | 0.295480871 |
| 3 | 622 | 382 | 365 | 0.263153055 |

Both fixed controls also reproduced their corresponding new incumbents at one requested deterministic unit. For each mask, the original and overlap exports are identical after clearing the solution hint field. Both complete hints for every arm pass every original row, including scratch and memory. They preserve the schedules' value and memory contracts under both ABIs. The register and bank choice moves the matched incumbent by one cycle, while changing the hint moves it by roughly 240 cycles.

## Certified lower bound

The exact native model's startup projection bounds arithmetic work across ALU and VALU regardless of encoding. On the register and mixed masks, a makespan of 367 provides at most 21,899, 21,898 and 21,898 lane slots after startup, below the corresponding 21,954, 21,931 and 21,931 mandatory lane counts. The two-bank graph excludes 366 because at most 21,845 slots are available for 21,891 lanes. At a longer prefix budget, the register graph also excludes 368 with 21,946 slots for 21,954 lanes. The two-bank graph's 367-cycle projection has capacity and demand both equal to 21,891. Its 367-cycle case stays open. The certified portfolio lower bound is 367 and the matched native incumbent is 381.

The startup rows refer to the exact four native protos. They count paired shift guards once, retain optional constant and selection choices, and keep scratch and memory constraints. The same 381-cycle register hint returned 381/366 in the raw model and after adding a 381-cycle objective cutoff. Adding the certified 368 floor yielded 381/368. These three runs requested one deterministic unit each and consumed 1.067991, 1.004835, and 1.021421 units. Each returned the identical checked assignment. The subsequent 369 floor comes from the tighter prefix certificate.

## Reproduction

The evidence branch carries the driver and receipts. The native producer and fixture are on the separate compiler branch. Start from this evidence checkout, then build and run in the exact producer worktree. The project build script uses the local C++ OR-Tools installation, with the prefix detected by the script or supplied through `ORTOOLS_PREFIX`.

```sh
study_root=$(git rev-parse --show-toplevel)
git fetch origin research/compact-four-r7
reduced_tmp=$(mktemp -d)
git worktree add --detach "$reduced_tmp/compiler" 00bc2604fa083d2e82edbc659684d50b77394915
cd "$reduced_tmp/compiler"
uv sync --locked
./scripts/build_scheduler_rs.sh --features cpsat

driver="$study_root/docs/research/compact-four-cursors/reduced-scheduling/measure.py"
tuned=$(cat "$study_root/docs/research/compact-four-cursors/reduced-scheduling/tuned.json")
PYTHONPATH=. uv run python "$driver" "$reduced_tmp/greedy-register" --mode greedy --mask 0 --options "$tuned"
for mask in 0 1 2 3; do
    PYTHONPATH=. uv run python "$driver" "$reduced_tmp/original-$mask" --mode cpsat --mask "$mask" --budget 0.25
    PYTHONPATH=. uv run python "$driver" "$reduced_tmp/overlap-$mask" --mode cpsat --mask "$mask" --budget 0.25 --options "$tuned"
done
```

The standalone command emits the verified **380-cycle** register tape. The `overlap-0` command runs native CP-SAT and emits the verified **381-cycle** register tape. The checked physical tape digests are `8e63609319a17f51204385a09617a1d170f176e3adb7585c3447d72385e83500` and `cd8323098d95d9420c52226ac38584e909357a5a7762c652f4b5b11d77cf1432`, respectively. The driver prints the digests only after the typed dataflow and dual-ABI leaf-cover checks pass. The `original-*` and `overlap-*` folders also contain the native model exports.

The exact native exports can also be passed to the endpoint proof driver from [#898](https://github.com/jmalicki/anthropic-perf-eval/pull/898). For the tighter register certificate, use `--window 368 5 2 --budget 2`. The matched register formulation check applied the earlier `--window 366 3 2 --window 367 4 2 --window 368 5 2 --budget 0.5` batch.

The study is the 176-element, seven-round anchored control with two selectable groups. Its timing result applies to those reduced graphs.
