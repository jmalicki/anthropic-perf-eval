# Fixed-operation retiming control

The original native tape and three physically routed field tapes used the repository's fixed-operation CP-SAT retimer. It retained every operation and every architectural scratch address. All four solves used one worker, seed 0, a configured four-unit deterministic budget and the shorter of the tape's legal original schedule and its legal height-greedy schedule as a warm start. A tie keeps the original schedule.

A 45-second symbolic lifting pilot on the four-field tape did not complete the first ABI. All four arms instead use exact physical scratch dependencies and the same conservative memory order. Stores that originally issued together keep their slot order and issue cycle in common. The store bundles remain ordered. A load can move freely within the same memory version. It issues after the preceding store bundle and may issue with the next bundle because the machine reads before committing stores. This rule holds under both header widths and requires no sampled addresses to choose dependency edges.

| Fields | Routed tape cycles | Hint cycles | Retimed physical cycles | CP-SAT bound | Result | Fixed issue floor | Deterministic time consumed |
| ---: | ---: | ---: | ---: | ---: | --- | ---: | ---: |
| 0 | 883 | 883 | 883 | 883 | Optimal | 879 | 0.045823 |
| 1 | 1378 | 1032 | 1032 | 975 | Feasible | 925 | 5.437084 |
| 2 | 1446 | 1094 | 1094 | 1035 | Feasible | 1008 | 5.710209 |
| 4 | 1724 | 1241 | 1241 | 1180 | Feasible | 1154 | 6.223029 |

The solver's interleaved batches exceeded the configured deterministic limit in the three incomplete solves. No arm reached the wall-clock backstop. CP-SAT retained the routed arms' greedy makespans. The bounds in this table apply to the conservative order with fixed scratch and instruction encodings. The expanded native graph with free instruction choices has a separate 882 lower bound and a 883 incumbent. [Expanded native graph](../native-affine-expanded/README.md)

The fixed issue floors follow from the operation counts regardless of memory order or scratch assignment. The 1-, 2- and 4-field tapes require 925, 1008 and 1154 FLOW issues at one per cycle.

Each incumbent passed the exact instruction multiset, dependency and issue-limit checks. Both ABI simulators matched the entire memory image of the original tape at seeds 123 and 9241. The output values also matched the corresponding reference program. The largest referenced scratch word plus one was 1302, 1420, 1412 and 1493 for the four arms.

The runner records the input tape and SSA digests authenticated by the physical study. It creates a fresh output directory and writes each artifact exclusively. Verification reads an existing directory, rebuilds the graph, recomputes the operation counts and structural floors, checks the digests, and repeats both ABI replays from the recorded issue cycles. Verification checks the reported solver status, objective and bound for consistency with the rebuilt graph and schedule. Search counters, any tighter solver bounds and timing are recorded measurements. The solve command reproduces those measurements. [Solve and replay receipt](retiming-control.json)

The receipt retains the digest of the route builder used for the solves. Verification also accepts its explicitly checked successor from #668, whose added padding analysis is opt-in. In that case it prints both source digests after reconstructing every recorded source tape, schedule, and replay with the successor. The historical solver measurements and their source digest stay in the receipt.

```sh
export PYTHONPATH=.:docs/research/native-lease:docs/research/ssa-gather-fields
uv run python scripts/build_slot.py run --slot S --who full-affine-field-retime \
  --purpose 'matched four-arm fixed physical retiming' --minutes 18 -- \
  python docs/research/ssa-gather-fields/retiming_control.py ARCHIVE OUT
uv run python docs/research/ssa-gather-fields/retiming_control.py ARCHIVE OUT \
  --verify-receipt docs/research/ssa-gather-fields/retiming-control.json
```
