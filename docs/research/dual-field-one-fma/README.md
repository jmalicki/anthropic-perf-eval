# One address FMA at D7 and D9

On the complete height-10, batch-256, 16-round native graph, changing the D5 record and its D6 readout reduces R7 and R9 address work to **32 vector FMAs each**, one per eight-lane group. The archived machine tape uses **52,220 arithmetic lanes**, 402 fewer than the packed 880-cycle tape. Its allocation witness takes **5,328 cycles**. The protected frame and all outputs pass on both header layouts, and the unmodified upstream correctness suite reports 5,328. The best measured throughput remains 880.

| Full program | Arithmetic lanes | LOAD | FLOW | STORE | Cycles |
|---|---:|---:|---:|---:|---:|
| Native reserve control | 52,655 | 1,655 | 861 | 95 | 883 |
| Restored D5, selected D7 half and D9 full bias, all 32 groups | 52,348 | 1,747 | 901 | 1,170 | 5,328 |
| After verified removal of 128 unobserved D7 padding producers | 52,220 | 1,747 | 901 | 1,170 | 5,328 |

## Where the costs move

Each D5 record contains the parent, both D6 payloads and both D7 half pointers. Setup borrows the tree band [39,199), saves the overlapping source blocks before changing them, and restores them after the packet visits. The D7 table spans the last eight pitch-four rows of tree storage and 480 disposable input words. Its gather address has the form `indices_base − 36 + 4 × row`. The D5 half pointers match already-computed D7 staging addresses. Giving 63 of those address producers their final D5 packet lane removes 63 scalar copies. The input-offset-zero header pointer still needs a copy.

At D6 the two eight-lane results use the same predicate. Each group writes its eight default values to a bank, conditionally overwrites them, and reloads the selected field. Reusing the same target bank and conditional address vector for the second field pays for **one FLOW, two VLOADs and 32 scalar STOREs per group**. Neighboring groups use alternating 16-word banks in the final 32 output words. This replaces all 512 scalar copies of D5 pointer arms. D7 adds the final branch bit with one FMA. At D9, a two-bit FLOW bias and the retained pitch-four D7 pointer buy the second one-FMA address. The 128 removed producers feed only unobserved padding in VSTOREs. Both ABI traces retain 2,873 memory events after this removal.

The post-padding graph has 1,703 mandatory LOADs and 593 mandatory FLOWs. Ninety-six literal choices and 256 vector selects compete for the remaining slots. Seven literals have a scalar-ALU alternative. Even granting a free shared arm difference to every vector alternative, one arithmetic issue to every eligible scalar literal, and free retiming and scratch, the first aggregate issue-feasible horizon is **874**. At 859, plain arithmetic alone exceeds capacity by 680 lanes. A different producer or memory readout is needed.

Ordinary greedy placement exceeds scratch. A full native rank ordered around D6 consumers had a typed peak of 1,585 live words. Applying the project's finite minimum cuts at every 100th rank position reduced that estimate to 1,358. Replaying within a 16-operation rank window used 1,358 scratch words with a reported peak of 1,359. The slow calendar demonstrates full-size allocation and correctness. It is unsuitable as an incumbent.

## Fixed-instruction native comparison

Each warm fragment covers group zero, uses the original physical instructions of its respective parent and receives 2 deterministic units on one CP-SAT worker. The verifier checks every retained write for seeds 123 and 9241. Memory edges are based on observed word overlaps on those seeds. Setup outside the window enters through live-ins. Neither row compares to an external donor.

| Window | Reserve 883 | One-FMA pair | Solver result |
|---|---:|---:|---|
| D5–D7 | 23 | 35 | Both optimal for the sampled fixed fragment |
| D7–D9 | 18 | 17 | Both optimal for the sampled fixed fragment |

The new fragments consumed 0.124895 and 0.273681 deterministic units. For each of the 256 D10 inputs the runner checks that the native VLOAD matches the physical slot, the reference tree address and the reaching node version. This resolves extra address matches introduced by staging and restoring tree words.

## Reproduce

The archive contains the final compressed machine tape, a checked native rank, the source patch and the replay receipt. The patch targets commit `a3b8d15286b6442e07c597eddadd71c50ea7e93f` of the same repository. It is an experimental source fixture for this measured shape. The production emitter and its defaults are unaffected.

From this study checkout, set `study_dir` to its absolute path, create a fresh worktree at the pinned commit, and run the following in that worktree using the normal project build slots. Use an absolute output path that does not exist. The first native placement exports a scratch failure. The runner uses that graph for the 32 R3 matches, then replays the archived rank and verifies both instruction hashes.

```sh
git apply "$study_dir/native.patch"
./scripts/build_scheduler_rs.sh
PYTHONPATH="$PWD" uv run python "$study_dir/replay.py" "$output_dir"
PYTHONPATH="$PWD" uv run python "$study_dir/ports.py" "$output_dir/physical.json" "$output_dir/receipt.json"
PYTHONPATH="$PWD" uv run python "$study_dir/rungs.py" "$output_dir/original.kernel.json" --ssa "$output_dir/physical.json"
```

To rerun the reserve control, pass its tape to `rungs.py` without the SSA option. The complete replay checks the original against native dataflow, the padding change against both ABI memory traces, and all 256 final values plus the protected words on each of four seeds per ABI.
