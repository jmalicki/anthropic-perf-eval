# Eight-tick service anchors

If the twelve clocks c20, c29, c33, c50, c54, c61, c72, c89, c120, c155, c299 and c3832 all start on or after tick 7, source signed closure leaves at most 330 compulsory weighted arithmetic lanes before tick 8. The verifier counts unguarded issues and takes the larger launch work among each guard's two polarities. Every H882 schedule needs 331 compulsory lanes in that window because the source has 52655 compulsory lanes, the 871 middle ticks provide 52260 lanes, and the drain provides at most 64. The prior global weighted bound gives M at least 882. These facts yield the all-horizon row `M + sum(anchor advances) >= 883`. The standalone horizon variant adds this row and twelve exact flags to the raw model and replays the full original incumbent.

The 330 lanes consist of 26 mandatory ALUs, 26 mandatory VALUs, and twelve complementary shift decisions that can contribute at most eight lanes each in either encoding. The 883-cycle witness issues eight of the twelve service clocks before tick 7. The matched full-model test holds all twelve clocks and caps the makespan at 882 in both arms, leaving every native mode, shift and STORE date free. The raw model stopped at root with UNKNOWN after 0.197251 deterministic units. With the exact flags and the single row, root propagation proved INFEASIBLE in 0.00000013 deterministic units. This excludes one timing class. The full 882 decision remains open. [Matched raw-source comparison](w8-anchor-horizon-root.jsonl)

Greedy deletion from the fourteen-clock union removed c0 and c2. The recorded 81 release cutoff pairs for each attempted deletion retain the same twelve clocks. The deletion check certifies the surviving cohort without requiring minimum cardinality.

The source makespan domain is 878 through 12027. Its total vector work is 6177 minus the original shift count S plus the number K of charged optional vectors. The existing global service certificate bounds compulsory VALUs in ticks 0 through 3 by 14. Optional vectors cannot issue in those ticks, so full vector capacity allows at most 38 VALUs through tick 7. The relative drain holds at most eight VALUs and the intervening ticks have six VALU slots each.

Keep the original modes open and require c50, c20, c61, c89, c72, c3832, c54, c29, c33 and c0 to start at tick 7 or later. Source signed difference closure and each issue's own presence guard leave 37 compulsory vector candidates and three optional candidates. The latter use original mode variables 50738, 50740 and 50742. The source is uncapped, so this bound holds throughout the source makespan domain.

Let each advance indicator equal one exactly when its original clock is at most 6. If at least one anchor advances, the prior global bound of 6197 plus the advance credit is at least 6198. If every anchor is held, the calendar can use at most 37 VALUs plus the three respective optional mode bits before tick 8, which yields the same inequality. The native linear row is

```
6*M + S - K + sum(advance indicators) + sum(three early optional modes) >= 6198
```

The emitter cancels the three positive credits against their terms in K and uses ten of the exact clock indicators. The complete original 883 assignment replays against the emitted model.

For scalar anchors c20, c50, c61, c299, c72, c54, c155, c89, c120 and c2, holding their clocks at 7 or later leaves 24 unconditional ALU candidates, one singleton guarded ALU, and eight lanes each under shift modes 10, 11, 12, 13, 14, 15, 17, 876, 940, 941, 942 and 7133. Let J count those twelve original shift modes. When all scalar anchors are held, W8 can use at most 25 plus 8J core ALUs. The global vector balance requires at least 6205 minus 6M minus S plus K terminal vectors using the W8 ceiling of 38. Consequently the 64-lane drain can accommodate at most 64 minus eight times that vector lower bound in core ALUs. Subtracting drain and middle ALU capacity from the compulsory ALU total gives W8 a lower bound of 52947 minus 60M plus 8K. When all ten scalar anchors are held, this implies `60M + 8J - 8K >= 52924` after rounding to a multiple of four, and in particular J is at least K plus one at H882. If any scalar anchor advances, the prior global weighted service bound `60M - 8K >= 52877` rounds up to 52880, and J is nonnegative. The emitter therefore adds a separate row `60M + 8J - 8K + 44*sum(scalar advance indicators) >= 52924`. The shared clock indicators are exact and the expanded original hint is replayed against both cuts.

The all-mode held-anchor projection remains feasible with only one early optional mode. The checked one-mode witness uses guard 50742 and has 38 VALU issues and 17 total ALU issues. That witness fails a necessary full H882 scalar requirement.

For H882 at S minus K equal to 905, exactly 38 vectors are needed through tick 7, six at every middle tick, and eight at the drain. Those drain vectors use all 64 allowed weighted lanes. Of the 3239 plus 8S compulsory ALUs, at most 10452 can issue in the 871 ticks from tick 8 through 878. The resulting W8 scalar floor is 27 plus 8K. Source Boolean rows require each of the three early optional CSE owners to activate at least one distinct optional consumer. If e owners are selected, K is at least 2e. The weighted startup and drain bounds give K at most five at H882, so e is at most two and W8 needs at least 27 plus 16e compulsory ALUs. The joint projection applies those necessary bounds on the uncapped source calendar with all original mode encodings open.

Run the verifier from the repository root with the project Python environment. The optional root comparison keeps original owner and mode bits open, sets M to 882 and S minus K to 905, and holds the ten vector anchors in both arms. The vector cut raises the root lower bound of the early optional count from zero to one. The separate scalar root comparison caps M at 882, holds the scalar anchors, and projects the exact J minus K count with the shift total open. The scalar cut raises the root lower bound from minus five to one. These are root domain comparisons.

```sh
export PYTHONPATH=packages/cpsat_lab:.
proof=docs/research/native-proof-strength
python "$proof/w8_anchor_service.py"
python "$proof/w8_anchor_service.py" --horizon-root --budget 2
python "$proof/w8_anchor_service.py" --root --budget 2
python "$proof/w8_anchor_service.py" --scalar-root --budget 2
for cap in 1 2 3; do
  python "$proof/w8_anchor_service.py" --projection-max-optional "$cap" --budget 2 \
    --vector-receipts "$proof/w8-anchor-projection-vector-receipts.json"
done
python "$proof/w8_anchor_service.py" --projection-max-optional 2 --joint --budget 4
```

The vector-only receipts preserve calendars and exact model digests. The verification command reruns those deterministic decisions, checks every projected row against each regenerated complete assignment and compares the full issue calendar and decision counters with the archived receipt. The joint scalar-and-vector decision reached its four-unit deterministic budget with UNKNOWN, leaving feasibility of that relaxation open. Full H882 feasibility remains open.
