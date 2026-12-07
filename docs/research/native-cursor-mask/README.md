# Native conditional cursor masks

The opt-in whole-kernel CP-SAT setting `--cpsat-cursor-mask-choice` recognizes the ordinary SSA expression `(x & page) + vselect(p, a, b)`. It offers a bitwise OR or AND of the original cursor and a selected mask. The original expression remains a solver choice.

The compiler computes a set of possible words for every lane of a candidate cursor. The set contains every lane's possible values and can include unreachable combinations. Uniform constants, broadcasts, selects, modular sums/products and FMAs propagate finite sets. AND/OR with a constant can bound an otherwise unknown operand. A set that exceeds 64 words becomes unknown. For each of the two biases the compiler constructs a mask, then tests the proposed operation against the original modular arithmetic on every word in the set. The proof uses SSA producer definitions and accepts arbitrary lane predicates under the machine's nonzero select semantics.

If the original selected bias already matches both masks, the alternative consumes it directly. Otherwise the candidate reuses existing mask constants when supplied and schedules missing literals, broadcasts and the mask selection. The alternative goes through the same liveness, side-effect, shift and dependency checks as the supplied affine select offer. The compiler checks physical constant menus against the first tagged supplier and proves that dropped page or bias operations and newly acquired suppliers have pure ancestry up to their shared operands. A regression exercises a division by zero hidden inside a bias whose numeric value would otherwise permit the rewrite.

| Native source | Baseline cycles | Open cycles | Lowered choice |
| --- | ---: | ---: | --- |
| Two-row cursor with both mask constants supplied | 10 | 10 | OR with a selected mask |
| Eight-row signed FMA cursor | 11 | 11 | OR with the original selected bias |

The eight-row native emitter fixture uses a selected signed product and three independent bits. The solver replaces the alignment and addition with one OR while preserving the selected bias, the original parent observer and the output. Lowered replay checks complete memory for both header ABIs across all eight parent rows and both bias arms. An incompatible row disables the alternative. A separate cold-supplier test checks that both missing masks are charged as two literal/broadcast pairs. A stock two-round, height-three, batch-eight Python compiler invocation offered zero sites and stayed at 38 cycles with one worker and a 0.1 deterministic-time budget. The full tagged layout still needs an ordinary SSA producer before it can use the offer.

Run `./scripts/test.sh rust-shallow -- cursor_mask` from the repository root for the native regressions.

## Matched original, forced-mask and open runs

The matched experiment holds the same SSA, alternative group, scheduling constraints and scratch allocator fixed. Each solve has one worker, seed zero, a 1.0 deterministic-time limit and a makespan objective. The original and forced-mask runs fix the single group decision. All 15 runs proved optimal and their reported lower bounds equal their incumbents. The allocator and normal machine lowering ran on every decision, followed by full-memory comparison with the original SSA interpreter on both header ABIs.

| Native fixture | Original | Forced mask | Open | Open selected |
| --- | ---: | ---: | ---: | --- |
| Signed cursor | 11 | 11 | 11 | Original |
| Both distinct masks supplied | 10 | 10 | 10 | Original |
| Both distinct masks materialized | 9 | 9 | 9 | Original |
| Original page and bias independently observed | 11 | 12 | 11 | Original |
| Signed cursor feeding a multiply | 12 | 11 | 11 | Mask |

One dependent multiply makes the alignment operation affect the critical path. The open mask run finishes in 11 cycles with 59 peak live words, the same scratch peak as its fixed-original 12-cycle control. The independent-observer fixture consumes both original add operands in a separate select and stores its XOR with a literal. The original arithmetic remains useful and the mask alternative needs two new broadcast constants. Its forced 12-cycle schedule reaches 67 peak live words, compared with 60 in the fixed-original 11-cycle schedule. Equal-cycle choices in the three other rows can change with solver hints. The normal pipeline experiment above includes its greedy start.

The per-run receipt records each objective, lower bound, chosen arm, deterministic time consumed, and allocated peak live words. [Matched run receipt](matched.csv)

The matched calls pass no greedy clock hints or exterior issue calendar. The model only applies its default per-operation greedy ALAP cap when compatible greedy clock hints are supplied, so that cap is inactive in all 15 matched solves. Their optima are for the emitted fixture SSA, the offered mask and original implementations, forced LOAD encoding for scalar constant choices, and vector operations on VALU with shifting disabled. The fixed-encoding solver uses the default machine capacities and the pipeline scratch budget, a makespan objective, zero absolute gap, and no symmetry-row restrictions. A normal pipeline run can supply greedy hints and use a different set of available encodings. Its selected arm on tied scores is reported separately.
