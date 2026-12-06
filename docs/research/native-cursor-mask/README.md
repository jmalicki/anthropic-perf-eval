# Native conditional cursor masks

The opt-in whole-kernel CP-SAT setting `--cpsat-cursor-mask-choice` recognizes the ordinary SSA expression `(x & page) + vselect(p, a, b)`. It offers a bitwise OR or AND of the original cursor and a selected mask. The original expression remains a solver choice.

The compiler computes a set of possible words for every lane of a candidate cursor. The set contains every lane's possible values and can include unreachable combinations. Uniform constants, broadcasts, selects, modular sums/products and FMAs propagate finite sets. AND/OR with a constant can bound an otherwise unknown operand. A set that exceeds 64 words becomes unknown. For each of the two biases the compiler constructs a mask, then tests the proposed operation against the original modular arithmetic on every word in the set. The proof uses SSA producer definitions and accepts arbitrary lane predicates under the machine's nonzero select semantics.

If the original selected bias already matches both masks, the alternative consumes it directly. Otherwise the candidate reuses existing mask constants when supplied and schedules missing literals, broadcasts and the mask selection. The alternative goes through the same liveness, side-effect, shift and dependency checks as the supplied affine select offer.

| Native source | Baseline cycles | Open cycles | Lowered choice |
| --- | ---: | ---: | --- |
| Two-row cursor with both mask constants supplied | 10 | 10 | OR with a selected mask |
| Eight-row signed FMA cursor | 11 | 11 | OR with the original selected bias |

The eight-row native emitter fixture uses a selected signed product and three independent bits. The solver replaces the alignment and addition with one OR while preserving the selected bias, the original parent observer and the output. Lowered replay checks complete memory for both header ABIs across all eight parent rows and both bias arms. An incompatible row disables the alternative. A separate cold-supplier test checks that both missing masks are charged as two literal/broadcast pairs. A stock two-round, height-three, batch-eight Python compiler invocation offered zero sites and stayed at 38 cycles with one worker and a 0.1 deterministic-time budget. The full tagged layout still needs an ordinary SSA producer before it can use the offer.

Run `./scripts/test.sh rust-shallow -- cursor_mask` from the repository root for the native regressions.
