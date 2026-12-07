# Carrying an R5 address from the canonical rank

The height-10, batch-256, 16-round banked 887-cycle input uses three-word R3 records and seven-word R5 rows in Indices. The physical R3 cursor is an input to the R5 address multiply-add, even though the earlier rank suffices to choose the R5 row. The rank-fed address form removes that operand at up to 32 sites. None of the measured arms beats 887 cycles.

## Exact address identity

Let (I) be the runtime Indices base and (b_j) the canonical masked branch bit from round (j). In the source, the R3 row address is (I+245-3q) for (q=4b_0+2b_1+b_2). The R5 address is (I+217-28q-14b_3-7b_4). The existing carry's scale is (28	imes 3^{-1}pmod{2^{32}}), and its selected bias cancels the scaled R3 base. Substituting the rank gives two shared biases (I+217,I+203), one shared coefficient (-28), and the same two per-group multiply-adds and one select. The actual R3 loads still need their own cursor. R5 also still uses the two later branch bits.

The auditor enumerates all 32 bit tuples for each of the 32 groups with a symbolic Indices base. It checks the actual SSA gathers, derives the address coefficients from their producer cones, and fails on the reversed rank (7-q). Temporal SSA establishes that the shared base reads the runtime Indices pointer on both header layouts. Only two R3 multiply-adds in the 887 source already take a live rank as an operand. The other 30 use the offset-select cover, which has no rank input to reuse. On each ABI, every one of the 2,048 R3 VLOAD fields has a valid concrete witness where it differs from the lane's rank and a witness where it differs from the early R5 address. This checks the loaded words as they are, including overreads. It does not cover storing a new field.

The native `e` form uses the actual rank operand of the established R3 multiply-add. For (P=mq+B), a follower of the form (nP+operatorname{select}(c,T,F)) becomes (nmq+operatorname{select}(c,nB+T,nB+F)). The implementation checks the two folded scalar bias arms against the same dominating SSA base, with coefficient one in both arms. All arithmetic wraps modulo (2^{32}). It keeps the original R3 instruction and replaces the consumer at its existing destination. Existing R5 loads, later uses, branch bits and memory footprints stay in place. This opt-in form applies only to a uniquely recognized affine follower with authenticated constants in a straight-line graph.

## Full physical controls

All arms compile from the same banked plan with the same greedy allocator, parity readouts and fixed parallel mux FMA transformation. The arithmetic column counts each ALU issue once and each VALU issue eight times. The work floor divides that exact tape's arithmetic count by 60 and rounds up. It applies to preserving that tape's instruction work.

| Address form | Rank-fed groups | Cycles | Arithmetic | ALU | VALU | FLOW | LOAD | STORE | Peak scratch | Arithmetic floor |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Stock 2 A + 30 B | 0 | 887 | 52,859 | 10,515 | 5,293 | 844 | 1,671 | 1,279 | 1,448 | 881 |
| 2 E + 30 B | 2 | 887 | 52,885 | 10,509 | 5,297 | 844 | 1,674 | 1,279 | 1,471 | 882 |
| All A | 0 | 890 | 53,115 | 10,579 | 5,317 | 810 | 1,671 | 1,279 | 1,446 | 886 |
| All E | 32 | 891 | 53,114 | 10,570 | 5,318 | 810 | 1,670 | 1,279 | 1,462 | 886 |
| Ordinary rebuilt full R5 rank, all-A policy | 32 | 894 | 53,353 | 10,625 | 5,341 | 778 | 1,668 | 1,279 | 1,428 | 890 |

With 30 untouched physical carries, the mixed form pays for both sets of biases and coefficients. The all-E form retires the prior shared carry setup, but the all-A baseline already dedicates more arithmetic to the initial R3 ranks than the stock 2 A + 30 B map. Both measured rank folds increase peak scratch. The direct-rank control disables only R5 physical reuse and drops the explicit R3 address map so the existing exclusivity matcher accepts the extra rank use. It computes the complete R5 rank from all five bits. No CP-SAT search is used for these controls.

The verified native tapes match their exported SSA on both memory layouts. The graded memory contract and reference Values pass four physical replays per arm, using seeds 123 and 9241 on each ABI. Temporal equivalence also proves the mixed pair, all-A versus all-E, and all-A versus directly rebuilt R5 on both ABIs, comparing 512 output and frame words each time. All six proofs close by normalization.

## Reproduce

Build the native extension from this branch and expose it on `PYTHONPATH`. From the repository root, run the following with a fresh output directory.

```sh
PYTHONPATH=".:${PYTHONPATH:-}" python docs/research/r5-rank-carry/measure.py /tmp/r5-rank   original mixed-carry a-original a-carry rank-direct
PYTHONPATH=".:${PYTHONPATH:-}" python docs/research/r5-rank-carry/audit.py /tmp/r5-rank/original/ssa.json
PYTHONPATH=".:${PYTHONPATH:-}" python docs/research/r5-rank-carry/audit.py /tmp/r5-rank/mixed-carry/ssa.json --rank-folded 2
PYTHONPATH=".:${PYTHONPATH:-}" python docs/research/r5-rank-carry/audit.py /tmp/r5-rank/a-carry/ssa.json --rank-folded 32
python -m verification.ssa_equivalence /tmp/r5-rank/original/ssa.json   /tmp/r5-rank/mixed-carry/ssa.json --temporal-memory --samples 4 --timeout-ms 500
python -m verification.ssa_equivalence /tmp/r5-rank/a-original/ssa.json   /tmp/r5-rank/a-carry/ssa.json --temporal-memory --samples 4 --timeout-ms 500
python -m verification.ssa_equivalence /tmp/r5-rank/a-original/ssa.json   /tmp/r5-rank/rank-direct/ssa.json --temporal-memory --samples 4 --timeout-ms 500
```

The stock export is byte-identical to the fixed combined control. The plan, export and tape hashes are recorded in the receipt. [Banked control](https://github.com/jmalicki/anthropic-perf-eval/pull/875) · [Receipt](receipt.json)
