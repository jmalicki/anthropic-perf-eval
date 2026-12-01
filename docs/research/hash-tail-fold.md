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

## Reproduce

```sh
# provenance of the adjusted node and the C5 XOR totals (public tapes: docs/research/public-kernels/README.md)
uv run python -m scripts.research.node_c5_provenance artifacts/public-kernels/864.kernel.json --rounds 7,8,9 --seed 9241
uv run python -m verification.rewrites            # R28-hash-tail-fold, R28-hash-tail-fold-general
uv run python -m scripts.research.hash_tail_fragment --groups 1,2,4,8 --stagger 0,1,2,4
```
