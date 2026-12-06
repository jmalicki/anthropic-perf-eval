# How much does replacing the round-seven lookup address buy?

Supplying every round-seven address for free leaves the ordinary 883-cycle program with a lower bound of **861 cycles** on its remaining normalized expressions. A change elsewhere in the program is necessary. On the two-anchor program, the same grant leaves a lower bound of **853**. That gives a paid address transformation more room on the two-anchor program.

The checker traces all 256 addresses feeding the round-seven node XORs. It also finds 32 eight-lane multiply-adds classified as round-fourteen index/address calculations on each tape. Granting an output makes its exact value available before tick zero. All its users stay in the graph. The study recomputes liveness, earliest issue dates and distances to stores after each grant. [Source cohorts](../loaded-pointer-cohorts/README.md) · [Normalization and resource accounting](../packet-recoding-proof/README.md)

| Free outputs | Ordinary 883, arithmetic results in window / floor | Two-anchor 887, arithmetic results in window / floor |
| --- | ---: | ---: |
| None | 52,160 / 874 | 51,569 / 864 |
| Round seven | 51,392 / 861 | 50,929 / 853 |
| Round fourteen | 51,648 / 865 | 51,057 / 855 |
| Both | 50,880 / 852 | 50,417 / 845 |

The window covers ticks 3 through 858 inclusive. Its 60 scalar-equivalent arithmetic slots per tick can accommodate 51,360 results. The floors in the table take the strongest of the arithmetic, FLOW and combined windows on each remaining expression graph. The native CP-SAT export has stronger resource and implementation constraints. The grant cases assume zero cost for producing, moving or storing the supplied values. They retain the remaining normalized expression graph. The ordinary program still needs 51,392 arithmetic slots after the full R7 grant, 32 more than this window provides at 860 cycles. This excludes 860 for that fixed graph and grant. The two-anchor thresholds show room in this particular window, while feasibility of a complete 860-cycle schedule remains open.

## Which combinations justify a paid implementation?

Restore each original eight-lane producer group, one at a time, to the graph in which both cohorts are free. Each restored group contributes a disjoint set of compulsory expressions to the window. Restoring more producers can only increase a surviving expression's earliest issue date and its distance to a store. Each group's disjoint contribution therefore remains a lower bound whenever that group is retained. At each threshold the checker also grants an actual set of highest-credit groups and counts the complete remaining graph.

* **Ordinary program.** One round-seven group can remove at most 24 compulsory expressions, and one round-fourteen group at most 16. For these two kinds of grant alone, the counts must satisfy `24*g7 + 16*g14 >= 800`. Freeing all 32 round-seven groups still requires at least two round-fourteen groups. Freeing all 32 round-fourteen groups still requires 12 round-seven groups. Both endpoint combinations exactly fill the arithmetic window.
* **Two-anchor program.** Half of the round-seven groups have a credit of 24 and half have a credit of 16. Each round-fourteen group has a credit of 16. The deficit is 209. Nine high-credit round-seven groups leave seven slots of margin. Eight high-credit round-seven groups and two round-fourteen groups leave 15. Fourteen round-fourteen groups alone also leave 15. Extra work forced into this window must fit those margins. Whole-program engine use and scratch still need separate accounting.

The checker verifies both ordered instruction digests. On two frozen inputs per tape it checks the final Values, the protected frame and that the same physical slots form each cohort. The resource counts then follow from the fixed program expressions. The cohort labels describe the observations on these tapes. These experiments add no clock or instruction IDs to the compiler. [Full threshold table and window evidence](report.json) · [Executable audit](check.py)

Run from the repository root with the project Python environment.

```sh
PYTHONPATH=. python -O docs/research/r7-pointer-budget/check.py
```
