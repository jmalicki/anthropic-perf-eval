# Vector occupancy at 884 cycles with the 885-cycle instruction choices

The pitch-four native export schedules 5,284 vector instructions with the Boolean assignments from its 885-cycle witness. An 884-cycle schedule retaining those choices can leave exactly 20 of its 5,304 vector issue slots idle.

| Native interval within an 884-cycle calendar | Available vector slots | Certified maximum issues | Necessary idle slots |
| --- | ---: | ---: | ---: |
| First four ticks | 24 | 14 | 10 |
| Last three ticks | 18 | 8 | 10 |

These windows are disjoint. Every speculative schedule meeting the target with the same choices must issue six vector operations per tick at ticks 4 through 880 inclusive. If every active issue may advance at most one tick from its original start, the first-four upper bound falls to 12. This rules out that neighborhood even with unrestricted delays. Allowing advances of two ticks admits 14 in the startup projection. Whether that startup extends to a full 884-cycle schedule remains open.

The driver checks the supplied 885 assignment against every native constraint. It substitutes the Boolean choices into linear precedences, propagates necessary bounds, and maximizes the number of vector issues in a resource-constrained startup projection. For the drain it applies the same construction after reflecting clock values about the target calendar. Each upper bound used above reaches OPTIMAL. These results condition on all Boolean variables, including scalarization and constant materialization.

To reproduce from this worktree, use the original model and complete witness in the pitch-four export directory.

```sh
python scripts/build_slot.py run --slot S --who fixed-mode-frontier --minutes 1 \
  --purpose 'Check startup and drain service for the fixed pitch-four witness' -- \
  python scripts/research/fixed_mode_frontier.py \
  "$EXPORT/model.pb" "$EXPORT/charged/solution.json" --cap 884
```
