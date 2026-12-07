# Can sums of start dates link the five middle calendars?

The 882-cycle endpoint witness fixes the instruction choices, the first 14 ticks, the final three ticks and which operations execute between them. Every active scalar, vector, LOAD, FLOW and STORE issue in the middle occupies one of ticks 14 through 878. Six vector starts per tick are compulsory there. Consequently their dates sum to exactly 2,314,740. Only ten scalar slots can be empty. Their locations can put the scalar start sum anywhere between its extreme bounds of 4,620,700 and 4,629,340. [Endpoint witness and scope](unconditioned-startup.md)

We tested whether the five engines’ start sums together contradict the activated clock precedences. One rational assignment satisfies the source-derived signed difference inequalities, clock bounds, fixed modes and boundary dates, while giving each engine the exact sum below.

| Middle engine | Operations | Sum of start dates |
| --- | ---: | ---: |
| Scalar | 10,370 | 4,625,020 |
| Vector | 5,190 | 2,314,740 |
| LOAD | 1,627 | 725,642 |
| FLOW | 847 | 377,762 |
| STORE | 89 | 39,694 |

Each sum equals the number of operations times the midpoint date 446. An engine of constant positive capacity can attain this sum in isolation. Fill pairs of slots equidistant from the middle, and use the central tick for any remaining slots. This establishes compatibility with each engine’s total count and capacity at the level of start sums. The assignments of individual operations to specific engine slots and the full native scheduling constraints remain open.

The checker constructs six feasible clock potentials using earliest and latest precedence dates, sometimes pinning an engine to one extreme and closing all the other clocks toward the opposite extreme. The six nonnegative integer weights in the checker specify a convex combination with a common denominator. It checks every signed edge on the resulting rational point, then sums the original middle issue coordinates for each engine. This explains why aggregate date sums alone leave this branch alive even when the source precedence relations are present. Capacity constraints on shorter windows or stronger integer deductions could still exclude it.

From the repository root, run `PYTHONPATH=packages/cpsat_lab:. python docs/research/native-proof-strength/middle_start_moments.py`. The replay uses exact integer arithmetic throughout.
