# Terminal scalar choices at five optional vectors

At makespan 882 with five optional vector issues, at most two of the eight eligible terminal groups can select their eight-scalar alternative. At most one can come from each of two groups of choices described below. The source frontier then limits the total number of shifts to 914. All 32 STORE identities remain available to the optimizer.

The four-tick ALU/VALU frontier and the native total-work equations give the following exhaustive possibilities. Here V₄ counts actual compulsory startup vectors, C counts eligible terminal groups, S counts all shifts and X counts shifted eligible groups.

| V₄ | C | S − X |
|---:|---:|---:|
| 12 | 8 | 912 |
| 13 | 8 | 911 |
| 14 | 8 | 910 |

In each row the vector workload consumes every vector slot allowed by the startup, middle and drain bounds. Every eligible unshifted operation therefore issues as a vector in the drain. Weighted demand is 52,655 compulsory lanes plus 40 optional lanes. The 876 middle ticks and startup can supply at most 52,560 and 74 lanes. With 64 possible drain lanes, at most three weighted slots in the schedule's combined budget may go unused.

**Six groups have only the first drain tick available.** The two penultimate stores each own one group, with a lag of at least one. Each of the two final stores owns two groups with a lag of at least two. All eight scalar lanes of each group have the same verified owner lag as its vector alternative. Any drain issue in one of these six groups must therefore issue at M−3. If two select their scalar alternative, at most 12 of the 16 lanes can issue there. At least four lanes of drain credit would be lost, so at most one such group can shift.

**The remaining two groups cannot both shift.** Each belongs to a final STORE. When one shifts, a positive-lag path in the original source constraints connects each unshifted early sibling vector to each of its eight scalar lanes. Every final owner has at least one unshifted early sibling, since at most one of the six early groups shifts. That sibling must actually issue at M−3. Every scalar lane of the shifted group must then issue at M−2, the last permitted arithmetic tick. Two such groups would require 16 ALUs on that tick and only 12 are available.

The checker verifies relative owner/lag roles on all 96 possible vector issues and 768 complementary scalar lanes. It then checks 1,024 individual sibling-to-lane paths over the 32 owners using nonnegative-lag source edges. Each path has positive total lag. Its conditional edges can use only the three local source mode values fixed for that case. The finite table starts with all 256 patterns on the eight eligible groups, independent of which owners the original schedule selects; 21 patterns pass these necessary tests. Adding the two group upper bounds gives X ≤ 2. Combining X ≤ 2 with S − X ≤ 912 gives S ≤ 914.

In the unrestricted native optimizer an exact horizon flag and an exact optional-count flag guard the four inequalities. These flags have unique values for every assignment. The complete 883 native incumbent replays. To run the matched feasibility test on H882, K5 and S915, pass the original export and --compare 4 to terminal_ancestry_cut.py in the solver slot. Both arms clear the objective and hint for this decision and impose the same horizon, count and shifts. All original mode bits and STORE dates remain free. The strengthened arm includes the direct S ≤ 914 consequence, allowing propagation to detect this specific contradiction.

In the matched decision, the reference returned UNKNOWN after 4.000456 deterministic units, 18,156 branches and 11 conflicts. The strengthened model proved INFEASIBLE after 0.00000013 units with zero branches and zero conflicts. Both used one worker, seed zero and a four-unit deterministic limit.
