# The C5 tail restore: a moved cost, and a fold that saves latency, not lanes

The [hash trace](public-hash-traces.md) matches 256 lanes of the 895 → 861/864 arithmetic gap to an extra round of C5 tail restores: the 895 restores the true hash after rounds 7, 8, 9 and 15, the 861/864 only after 8, 9 and 15. Those 256 lanes are paid elsewhere in the public kernels. Every kernel below executes **the same 1,279 XOR lanes with a C5 operand**, 880 excepted. The public kernels spend the 256 on encoding the depth-8 tree words. The hash row of that trace does not count those encodes, and they land in its remainder. Restore and encode are both XORs, so the whole-program XOR excess of [child-xor-accounting](child-xor-accounting.md) is unaffected: its "−260 other XOR roles" contains these 256 encodes.

| Executed XOR lanes with a C5 operand (seeds 123 and 9241, identical) | 895 | 861 | 864 | 865 | 880 |
|---|---:|---:|---:|---:|---:|
| Restores of the hash state | 1,024 | 768 | 768 | 768 | 1,024 |
| Raw tree words encoded `node ^ C5` (stored to packet records, reloaded) | 255 | 511 (510 from VLOADs, the root after a broadcast) | 511 | 511 | 273 |
| Levels encoded | 0–7 | 0–8 | 0–8 | 0–8 | 0–7, 18 shallow words twice |
| **Total** | **1,279** | **1,279** | **1,279** | **1,279** | **1,297** |

The 861 encodes its root with one scalar XOR on a broadcast of the root word rather than on a VLOAD lane. Counting that lane as an encode gives 768 restores and 511 encodes, like the 864; a count that leaves it out sees 768 + 510 = 1,278. Checked on seeds 123 and 9241: exactly one C5 XOR lane has the root value as its other operand, at cycle 10.

The provenance tracer follows write provenance through scratch and memory. On round 8, the 864's adjusted node is `vselect(bit, vload(store(alu ^(vload raw, C5))), …)`. That is a scalar XOR of the raw depth-8 word with C5, done once per tree word while building the packet records.

**A floor within this family** (my arithmetic, not a solver result). Each round's mix is either `true ^ raw node` or `lazy ^ (node ^ C5)`. A level visited by lazy rounds pays one encode per tree word, `2^d`. A raw round after a lazy round pays 256 restores, and the output needs 256. Encoding levels 0–7 costs 255 and saves a restore at each of their rounds. Depth 8 is an exact tie: 256 encodes or 256 restores. Depths 9 and 10 are cheaper restored, at 512. The minimum is 255 + 256 + 512 + 256 = 1,279, and both the 895 and the 861/864/865 reach it. A lower count needs a form outside this family. [deep-xor-domains](deep-xor-domains.md) rules out a single-op join of raw node and lazy word at the D8–D10 ports.

## The fold (R28)


What the 864 does differently is where the restore sits on the dependency chain, not how many lanes it costs. Its sole-reader raw-hash fold computes the true word as `(e ^ C5) ^ u` instead of `(e ^ u) ^ C5`, where `u = e >> 16`. `e ^ C5` runs alongside the shift, so the true word is ready one level earlier, at the same op count. This only works when the lazy word `e ^ u` has no other reader. If the branch bit `(e ^ u) & 1` also reads it, folding costs an op.

- Proof: `R28-hash-tail-fold` (the instance with C5 and shift 16, and that the folded word is the reference stage 5) and `R28-hash-tail-fold-general` (any `u`, `k`, either operand order), in `verification/rewrites.py`.
- Reduced fragment: `scripts/research/hash_tail_fragment.py`. G groups, from the mixed word to the stored true hash, VALU 6 and STORE 2, no scalar shift. Each lowering's DAG gets a CP-SAT makespan, and the emitted schedule is executed on the frozen simulator. Every stored word is checked against `myhash`.

| Groups | Stagger | VALU ops | restore-after (bound) | fold-before (bound) | Saved |
|---:|---:|---:|---:|---:|---:|
| 1 | 0 | 11 | 10 (10) | 9 (9) | 1 |
| 2 | 1 | 22 | 11 (11) | 10 (10) | 1 |
| 4 | 2 | 44 | 16 (16) | 15 (15) | 1 |
| 8 | 0 | 88 | 17 (16) | 17 (16) | 0 |
| 8 | 2 | 88 | 24 (24) | 23 (23) | 1 |

The fold saves exactly one cycle in every row proved optimal, all latency-bound. With 8 groups released together, both forms schedule at 17 against a bound of 16, unproved, and the fold saves nothing there. Bound is the largest of the CP-SAT objective bound (1 worker, 10 s), the last release plus the chain, and `ceil(VALU / 6) + 1` (the last store reads the last VALU result). A row is optimal when it equals the cycles or CP-SAT reports OPTIMAL.

## In the compiler

Independent cross-checks (draft PRs at the time of writing): W8's per-tree-word lane audit reaches the same conclusion, +23 net lanes against 864 for C5 repair plus tree preprocessing (#236). W2's drain-window certificate for this rewrite ("c5-reassoc", #241) takes idle lanes in the last 6 cycles from 144 to 116 on the graded 895 graph, the bound of the 880/864/865 tapes.

`--transform hash-tail-fold` (or `"hash-tail-fold"` in a plan's `transform` list) is a finished-SSA rule in `transform/critical_path.rs`. Readers that dead code elimination removes do not count against the guard. Under the values-only contract it rewrites the 32 final restores. At rounds 7–9 the branch bit reads the lazy word, so the rule leaves those alone ([hash-tail-calendar](hash-tail-calendar.md) is the true-bit route there). Op counts are unchanged.

| Build (greedy, values-only; one build per arm at one setting; both PROVED and PASSED) | Without | With the fold |
|---|---:|---:|
| 4 rounds, batch 256, shaped greedy, `--cached-select bits`, justify 10 | 271 | 270 |
| 6 rounds, same | 416 | 415 |
| 16 rounds, the 895 plan (`stage1-graded-address-895-plan.json`) | 895 | 896 |

**Neighbourhood comparison (W2, branch study/integration2, which merges this PR's head 6582167e).** Same configuration as the pinned test, over the justified greedy neighbourhood: 5 settings (plan, stagger ±1, groups-in-flight one step down, inflation 0.98). Every build PROVED and PASSED.

| Rounds | Control, min [all] | Fold, min [all] | Verdict |
|---:|---|---|---|
| 4 | 270 [270, 270, 271, 271, 271] | **269** [269, 270, 270, 270, 272] | pays by 1 |
| 6 | 414 [414, 415, 415, 416, 416] | **413** [413, 414, 415, 415, 418] | pays by 1 |

At 16 rounds the fold is one ingredient of the current best, **892**: cached pair + fold + header read + pointer increments + R15 overlap ×8 + R4 overlap ×8, no vector constants, 892 on 4 of the 8 justified settings. Its own 16-round contribution is not isolated: the arms that leave it out also carry vector constants, and both give 895. (Logs: `~/.cache/anthropic-perf-eval/frontier/892/small/fold_r{4,6}.json`, `integration_log.jsonl`.)

Each row of the table above it is a single greedy build per arm at the plan's own settings, so a one-cycle difference is within the greedy's noise. The 4- and 6-round rows are pinned as regression checks, not claimed as gains. A gain needs the control-versus-variant minimum over a greedy-settings neighbourhood (W2's transform axis, #273). The 16-round kernels were checked with `./scripts/check_upstream.sh --strict` locally, not in CI.

At 16 rounds the folded SSA program changes the greedy's whole schedule: bundle counts differ from cycle 1. The run lands one cycle worse, ALU 10,630 / VALU 5,330 against 10,614 / 5,332, with peak live 1,469 against 1,533. Folding only some groups' restores gives 895 (groups 16–31 and subsets of them) or 896 (groups 0–15, 0–7, 0 alone), never less than 895. With every op before cycle 870 fixed, a CP-SAT re-solve of the incumbent's tail is OPTIMAL at 895 (`scripts/research/tail_window_fold.py`). The incumbent's last cycles are full of vector and scalar work up to cycle 889, so its drain is five cycles long. Folding the last restores at the scratch level within that window gives 895 for one site and 896 for three, OPTIMAL in both cases. The splice keeps the allocator's addresses, so a fold has to take a free scratch block and inherit its false dependencies. A 16-round gain therefore needs a schedule whose last groups finish latency-bound with room for one extra vector or 8 scalar issues per fold a cycle earlier. The rule alone does not deliver that.

## Reproduce

```sh
# provenance of the adjusted node and the C5 XOR totals (public tapes: docs/research/public-kernels/README.md)
uv run python -m scripts.research.node_c5_provenance artifacts/public-kernels/864.kernel.json --rounds 7,8,9 --seed 9241
uv run python -m verification.rewrites            # R28-hash-tail-fold, R28-hash-tail-fold-general
uv run python -m scripts.research.hash_tail_fragment --groups 1,2,4,8 --stagger 0,1,2,4
uv run python -m scripts.research.hash_tail_fold_895 --out OUT --control   # 16 rounds, about 15 s
uv run python -m scripts.research.tail_window_fold OUT/r16-incumbent.kernel.json --start 870 [--fold --over-capacity]
```
