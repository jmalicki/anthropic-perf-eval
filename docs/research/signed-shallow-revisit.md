# Signed shallow packet addresses on the final visit

The full native packet compiler can stage a second D3 table under a restored D6 tree lease. R3 and the R5 address calculation keep their original packed table. R14 instead selects two signed address coefficients and uses a single FMA. The SHA-pinned [native 883 plan](native-reserve-shift.md) was the matched starting point.

For ordinary heap-order path bits `b0,b1,b2`, a bank at heap offset `L` chooses `C[b0]` from `[L−6,L+9]` and `A[b1]` from `[−6,−9]`. The signed digit is `lazy | 0xFFFFFFFE = −1−b2`. The FMA generates the eight record starts at `L + [0,6,3,12,15,21,18,27]`. The three payload fields are copied from the original D3 setup. The existing packet writer backs up and restores the four full vector blocks. Its memory annotation covers the five extra words read by the last VLOAD.

At R14 the emitted gather region uses 64 address VSELECTs instead of 96 and retains 32 address FMAs. The 32 signed ORs replace 32 ordinary parity ANDs at R13. The original table and its first-visit address computation remain available until their users finish. Separate backing lets R14 run while earlier groups still use the original D3 and D5 tables.

## Whole program

All rows use batch 256, height 10, 16 rounds, the reserve plan, and its address encoding. The protected tree frame and final values were sampled under both headers at seeds 123 and 9241, with machine-to-SSA proof under both headers and the strict frozen grader.

| R14 bank | Cycles | Arithmetic lanes | Peak scratch | ALU | VALU | LOAD | FLOW | STORE |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Original table | 883 | 52,655 | 1,224 | 10,471 | 5,273 | 1,655 | 861 | 95 |
| Restored bank at tree +72 | 884 | 52,735 | 1,300 | 10,495 | 5,280 | 1,665 | 828 | 103 |
| Restored bank at tree +80 or +88 | 885 | 52,733 | 1,289 | 10,477 | 5,282 | 1,665 | 829 | 103 |

The 884-cycle digest is `4a24be92cc28704bc40b264bb3ac7ff5f628551a771277bf052db014a6418a89`. It saves 33 FLOW issues over the full program after setup and still costs one additional cycle under the matched greedy policy.

## Matched R5 encodings

The first `q` R5 groups use the existing full-bias address form in both arms. The compiler derives and schedules both complete programs, including the restored bank.

| R5 full-bias groups | Cycles, original → signed | Arithmetic lanes, original → signed | FLOW, original → signed |
| --- | ---: | ---: | ---: |
| 8 | 883 → 884 | 52,655 → 52,735 | 861 → 828 |
| 16 | 892 → 886 | 52,591 → 52,671 | 877 → 844 |
| 24 | 908 → 891 | 52,527 → 52,607 | 893 → 860 |
| 32 | 920 → 899 | 52,463 → 52,543 | 909 → 876 |

The full-bias groups reduce the arithmetic work of the signed program. The resulting 899-cycle schedule saves 112 arithmetic lanes relative to the original 883-cycle control. This measures full-program work and the emitted greedy calendars.

With full bias on the last 16 R5 groups (16–31), the original layout takes 888 cycles with 52,591 arithmetic lanes, 877 FLOW, 1,655 LOAD and 95 STORE. The signed bank at +72 takes 883 cycles, matching the original eight-group reserve. This tape uses 52,671 arithmetic lanes, 845 FLOW, 1,664 LOAD, 103 STORE and 1,348 peak scratch words. Its instruction digest is `432dcba2e61a5a466e7b75aabc2d94eec6598bcc2826f14edd31909173ef0e25`. It passed the same grading, replay and machine-to-SSA checks. The calendar depends on which groups receive full bias as well as how many receive it.

To repeat, set `signed_revisit_tree_offset: 72` in the depth-three `packet_records` entry of the [reserve plan](../studies/stage1-graded-883-plan.json), using the same record options in its build settings. For the R5 sweep set `packet_address_full_bias_sites` to the pairs `[5, group]` for the first `q` groups in both locations. Run the reserve reproduction with that plan.
