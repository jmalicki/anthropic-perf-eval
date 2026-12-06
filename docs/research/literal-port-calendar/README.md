# Routing constant definitions across real issue ports

The guarded 894-cycle program can release **20 LOAD and four FLOW issues** by rematerializing constants on the scalar ALU. CP-SAT proves that 11 LOADs are necessary for the 40 eligible definitions in its entry block. The new tape spends 24 additional ALU issues. Both header layouts replay at 894 cycles, with every fixed scratch read, memory operation and block exit checked. On the ordinary 883-cycle program, the same transformation reduces 21 constant LOADs to six. Both layouts replay at 883 cycles. The full clocks stay fixed outside the selected definitions.

| Program and local optimization arm | Constant LOAD | Constant FLOW | New scalar ALU | Full cycles |
|---|---:|---:|---:|---:|
| Guarded, original instructions rescheduled | 31 | 9 | 0 | 894 |
| Guarded, open encodings at original dates | 21 | 7 | 12 | 894 |
| Guarded, open encodings and dates | 11 | 5 | 24 | 894 |
| Ordinary, original instructions rescheduled | 21 | 12 | 0 | 883 |
| Ordinary, open encodings at original dates | 14 | 7 | 12 | 883 |
| Ordinary, open encodings and dates | 6 | 5 | 22 | 883 |

Forcing every selected definition off LOAD is infeasible on both programs. The mixed optimization minimizes LOAD, then FLOW, then changed dates. The retimed guarded tape executes 10,593 ALU, 5,193 VALU, 1,695 LOAD, 541 STORE, and 825 or 826 FLOW issues per path. It exposes a tradeoff for a compiler trying to reach 860 cycles. The freed LOAD ports require additional scalar arithmetic. A count model can only spend those ports after pricing the new arithmetic and the real dates.

## How the compiler experiment works

The adapter operates on any supported physical straight-line entry region starting with zero scratch. It checks all reachable static control transfers for re-entry and rejects unresolved indirect targets. It identifies scalar literal loads and, optionally, scalar `add_imm` definitions whose results are provably constant. It can derive the same value from known scratch operands using one scalar ALU instruction, add an immediate to a known scratch word on FLOW, or retain a literal LOAD. The extended grammar includes the remaining single-issue binary arithmetic operators, with defined division and shifts below 32. Memory starts unconstrained. Every donor must have an individually proved constant value.

The original arm can reschedule the source instructions over their legal destination and source lifetimes. In the open arm the compiler chooses the encoding and date together. It checks the scratch definition at each operand, including when the donor is itself a movable constant. Reads take place before writes at a shared clock. The solver preserves destination write order, fixed instructions and all scratch live-outs. A separate replay of both calendars compares the reaching words of fixed operations and proves each replacement produces the required constant. Benchmark replays check Values and the protected frame on both machines.

These are exact optima for the stated local routing grammar and fixed surrounding instructions. The whole-program scheduling and scratch-allocation stages could expose other donors or issue dates. The saved schedules still exceed 860 cycles.

## A bound the solver can use

Map each definition to its possible non-LOAD engine/date pairs. Each pair has the physical port capacity remaining after the fixed instructions. Maximum bipartite matching relaxes donor order and competing literal LOAD dates. Its unmatched count lower-bounds the number of LOADs. A minimum cut identifies the specific definitions sharing too little capacity. The generic [CP-SAT Lab implementation](../../../packages/cpsat_lab/cpsat_lab/capacity_matching.py) also identifies the choices supported by at least one maximum matching, using the residual graph. The underlying filtering argument applies to capacitated assignment problems. [Régin, AAAI 1996](https://aaai.org/Papers/AAAI/1996/AAAI96-031.pdf)

For the guarded program, 13 definitions jointly reach only FLOW at ticks 0 and 18. Those slots accept one issue each. The other 11 definitions in that cohort must use LOAD. The compiler finds a feasible tape at that bound. This establishes the primary optimum before any argument about the secondary FLOW count.

At the matching bound, every CP solution must project to a maximum matching. Removing only unsupported choices before building that subproblem preserves all its solutions. When the requested bound cannot be attained, `--match-first` retries the unrestricted model with the remaining deterministic budget. On the ordinary tape seven definitions reach two non-LOAD slots. Matching gives five, but the source timing and donor constraints make five infeasible. The unrestricted solver proves six. A separate three-clock preparation control reproduces the simpler circular-donor failure where each literal could be formed by negating the other and one seed must still be loaded.

| Guarded primary objective | Encoded alternatives | Result at 0.06 deterministic units | Deterministic work to optimality with budget 2 |
|---|---:|---|---:|
| Ordinary CP-SAT encoding | 1,470 | Unknown | 0.09920 |
| Add the deficient-cohort row | 1,470 | Unknown | 0.09787 |
| Require 11 LOADs | 1,470 | Unknown | 0.10669 |
| Require 11 and filter unsupported choices | 1,000 | Optimal at 11 | 0.03208 |

These numbers measure single-worker CP-SAT deterministic work. The matching preprocessing is separate and uses 40 jobs, 23 non-LOAD engine/date pairs and 491 eligibility edges on the guarded case. On the ordinary tape the filtered probe disproves five in 0.00356 units. Including the unrestricted fallback costs 0.01184, versus 0.00828 for unrestricted CP-SAT alone. The matched positive and negative results support testing this as a scoped scheduling method.

## Controls and reproduction

An independent eight-lane affine transform computes `5*x + 13` in four cycles. CP-SAT proves the original needs two constant LOADs, the mixed arm needs one, and forcing both definitions off LOAD is infeasible. Zero-initialized scratch cannot supply either coefficient via ALU at tick zero, and FLOW has one slot. Coefficients, vector broadcasts, arithmetic and store form a four-cycle dependence chain. Both feasible tapes physically reproduce the output. Another control verifies that replacing a selected instruction frees its former donor from a read that has disappeared.

With the repository environment and OR-Tools 9.15, run from the project root with assertions enabled. Use a fresh output directory for the input extracts and emitted tape.

```sh
export PYTHONPATH=.:packages/cpsat_lab
study=docs/research/literal-port-calendar
git show 975b8a45:docs/research/dual16-terminal-coordinate/guarded-894.json.gz > "$OUT/guarded.gz"
git show 975b8a45:docs/research/interleaved-pooled-retiming/ordinary-883.json.gz > "$OUT/ordinary.gz"
python "$study/check.py" "$OUT/guarded.gz" --paired "$OUT/ordinary.gz" > "$OUT/results.json"
cmp "$OUT/results.json" "$study/results.json"
python "$study/route.py" "$OUT/guarded.gz" --joint --extended --write "$OUT/routed.gz"
python "$study/check.py" "$OUT/routed.gz"
```

[Source digests, matched solve results, Hall witnesses and physical replays](results.json)
