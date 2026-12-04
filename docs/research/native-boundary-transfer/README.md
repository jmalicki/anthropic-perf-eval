# Where a 32-tick interior calendar loses timing information

Two H882 projected calendars for the 905-shift donor agree on the bin of every original active issue. In the first calendar, all 18,362 unit issue dates meet their fixed-mode windows and all five engine capacities on every tick. In the second, all 71,133 original numeric coordinates satisfy the selected signed precedence graph and every active issue belongs to the same 32-tick bin as in the first calendar. This supplies a counterexample to excluding H882 using these bin memberships, their resource counts, and signed precedence feasibility. The complete native H882 decision remains open.

The donor is a complete 883-cycle native assignment with 905 shifts and zero optional vector issues. The checker verifies it on the original model before extracting its modes. At H882 these modes require 5,272 VALUs. At most 14 can issue in the first four ticks and at most eight in the last three. Consequently a native extension would have to issue six VALUs on every tick from 4 through 878. In the resource calendar the cumulative VALU count equals 6b−10 at every interior boundary b from 32 through 864. At b=32, 448 and 864 the measured counts are 182, 2,678 and 5,174. The archived dates make these counts simultaneous across all 27 boundaries. [Native 883 donor](../native-middle-shifts/README.md) · [Source vector service proof](../native-proof-strength/vector-startup-ceiling.md)

| Quantity | Replayed result |
|---|---:|
| Active source intervals | 18,362 |
| Selected signed inequalities | 455,726 |
| Compressed active-clock links | 98,136 |
| Cross-bin links respected by the resource calendar | 50,676 of 50,676 |
| Same-bin links violated by the resource calendar | 16,556 of 47,460 |
| Violations in the signed calendar | 0 |

The checker extracts unit intervals, signed presence literals, original difference rows and Boolean-offset clock hulls. It fixes the original encoding to the verified donor. For every ordered pair of active issues connected through intermediary clocks, it keeps the greatest lag along paths that encounter no other active issue internally. It checks both directions of each threshold implication on the resource dates. If a consumer starts before b and the source lag is d, its predecessor must start before b−d. If the predecessor starts at b or later, the consumer must start at b+d or later. The checker also validates every direct cross-bin lag on the resource dates.

To construct the separate signed calendar, the checker restricts each active clock to its bin, closes the full graph, and takes the earliest coordinates. It verifies every signed inequality on the resulting single assignment. This assignment can use too many issue slots within a bin. The resource calendar has the converse limitation recorded in the table. Scratch occupancy, remaining non-difference constraints, and exact startup and terminal issue patterns are outside this witness. [Original-clock dates](width32-issue-dates.json.gz) · [Full replay](width32-replay.json)

Run the static replay from the checkout root.

```sh
study=docs/research/native-boundary-transfer
PYTHONPATH=packages/cpsat_lab:. python "$study/study.py" \
  docs/research/native-proof-strength/native-control.pb.gz \
  docs/research/native-middle-shifts/donor-905.json.gz \
  "$study/width32-issue-dates.json.gz" --horizon 882 --width 32
```
