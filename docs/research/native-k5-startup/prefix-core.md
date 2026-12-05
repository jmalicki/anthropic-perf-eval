# The archived W6 calendar in the W7 startup projection

The unrestricted seven-tick projection for H882 and K=5 retains all startup
calendar and mode choices. Its necessary constraints include the original
source projection, nested service floors, six counted VALU issues per middle
tick, and the corresponding scalar intervals. The [W6 archive](w6-witness.json.gz)
supplies a checked six-tick calendar.

The experiment rebuilds the common projection with `study.build(7, True,
True)`. It checks the W6 assignment against the model that produced it, then
maps its 45 positive issues in ticks 0–3 to their W7 issue indicators using
the underlying source interval and tick. Only the restricted arms assert
issue indicators. Hints map matching clock thresholds, guards, and issue
indicators, and the two unrestricted arms use the same hints.

Each solve uses OR-Tools 9.15.6755, one worker, seed 0, and linearization level
2. The runner uses the solver's deterministic budget for each arm and records
its consumed deterministic time and stop condition.

```sh
python scripts/build_slot.py run --slot S --who k5-prefix-core \
  --purpose 'Audit the W7 conflict in the archived W6 prefix' --minutes 12 -- \
  python docs/research/native-k5-startup/prefix_core.py
```

## Source implications inside the archived prefix

The checker `prefix_implications.py` independently verifies that 34 archived
issues force the other 11 in the W7 projection. It sets only the premises
shown below for each check. It normalizes the original projected rows into
integer upper inequalities and propagates a Boolean value whenever its
opposite would make a row's minimum exceed the row's upper bound.

| Premises | Forced archived issues |
| --- | --- |
| VALU `c7132` at 2 | LOAD `c1` at 0 and ALU `c7131` at 1 |
| VALU `c7132` at 2, FLOW `c29` at 0 | LOAD arm of `c28` at 0 |
| ALU `c35` at 2 | LOAD `c24` at 1 |
| ALU `alu_c876_1` at 3 | VALU `c875` at 2 |
| VALUs `c39,c40,c45,c46,c48` at 3 | Each respectively forces ALU `c37,c38,c41,c42,c44` at 2 |
| ALU `c35` at 2, ALU `alu_c876_1` at 3, LOAD arm of `c18` at 1 | LOAD `c49` at 2 |

All LOAD and FLOW slots in ticks 0–3 are occupied by the archived issues.
In particular, the LOAD arms of `c0` and `c8` occupy both tick-3 slots.
Together with the [source release at tick 3 or later](load-clocks.md), this
forces LOAD `c3` to tick 4 or later under the archived issues.

Reproduce the 11 row implications without a solver call.

```sh
python docs/research/native-k5-startup/prefix_implications.py
```
