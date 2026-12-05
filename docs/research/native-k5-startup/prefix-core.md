# A seven-tick H882 K5 startup witness and an archived-prefix conflict

The unrestricted seven-tick projection for H882 and K=5 is feasible. The
[checked W7 witness](w7-witness.json.gz) issues
`[8, 9, 55, 60, 59, 60, 60]` counted lanes, exactly the required 311, with
14 compulsory vector issues in the first four ticks. It passes every row of
the original W7 projection with the nested and split service floors.
Feasibility of a complete H882 K5 schedule remains open.

The [archived W6 witness](w6-witness.json.gz) issues
`[8, 9, 54, 60, 60, 60]` counted lanes. Its 45 positive resource issues in
ticks 0–3 cannot coexist in W7. A bounded deletion search found the W7
witness by dropping FLOW `c87` at tick 3 from a then-current set of 18
incompatible issues. The other 17 hard pins extend to W7. The new calendar
runs FLOW `c25` at tick 3 and has no `c87` issue through tick 6. It also swaps
the LOAD and FLOW arms of `c28` and `c29` at tick 0, moves ALU `c43` from
tick 3 to 2, and uses `c36`, `c47` and `alu_c7133_6` in place of `c39`,
`c46` and `c43` at tick 3. The extra counted lane at tick 2 pays for the
missing counted lane at tick 4.

## The source-level implication

The following 14 issue events cannot all hold in W7. Each event requires
the named source clock at the listed tick and the indicated signed mode
when there is a guard. Over those indicators the no-good is
`sum(issue) <= 13`.

| Tick | Engine | Source clock | Source guard |
| --- | --- | --- | --- |
| 1 | ALU | `c7131` | |
| 1 | LOAD | `c18` | `const_choice_18 = 0` |
| 1 | FLOW | `c22` | `const_choice_22 = 1` |
| 2 | VALU | `c30` | |
| 2 | VALU | `c875` | |
| 2 | LOAD | `c49` | |
| 2 | LOAD | `c6` | `const_choice_6 = 0` |
| 2 | FLOW | `c2162` | `const_choice_2162 = 1` |
| 3 | VALU | `c7` | |
| 3 | ALU | `alu_c14_5` | `shift_14 = 1` |
| 3 | ALU | `alu_c14_7` | `shift_14 = 1` |
| 3 | LOAD | `c0` | `const_choice_0 = 0` |
| 3 | LOAD | `c8` | `const_choice_8 = 0` |
| 3 | FLOW | `c87` | `const_choice_87 = 1` |

With the other 13 events fixed, the implication rules out FLOW `c87` at
tick 3. The W7 witness satisfies exactly those 13. Some deletion trials
returned UNKNOWN, so the run leaves minimality of the 14-event set open.

## Deterministic search results

All arms used OR-Tools 9.15.6755, one worker, seed 0 and linearization level
2. The committed [trial receipt](prefix-core.jsonl.gz) includes the full W7
assignment and the source clock and guard identities behind the pins.

| Arm | Result | Deterministic time | Branches |
| --- | --- | ---: | ---: |
| 45 archived positive issues fixed | INFEASIBLE | 0.164307 | 7,365 |
| 17-pin trial after removing FLOW `c87` at tick 3 | OPTIMAL | 0.397999 | 11,352 |
| Final 14 pins fixed, without hints | INFEASIBLE | 0.375994 | 21,819 |
| Unrestricted, W6 hint | UNKNOWN | 2.000035 | 38,894 |
| Unrestricted, same W6 hint and the implied no-good | UNKNOWN | 2.000235 | 38,367 |

The 45-assumption core query reached its deterministic limit without a
core. The result comes from hard-pin deletion and a fresh hard-pin audit.
Neither unrestricted search found the witness at its two-unit budget. The
clause changed the branches and conflicts explored, and the matched run
establishes no speedup.

## Exact row implications inside the archive

The checker `prefix_implications.py` independently verifies that 34 archived
issues force the other 11. It sets only the premises shown below for each
check. It normalizes the projected rows into integer upper inequalities
and propagates a Boolean value when its opposite would make a row's
minimum exceed the row's upper bound.

| Premises | Forced archived issues |
| --- | --- |
| VALU `c7132` at 2 | LOAD `c1` at 0 and ALU `c7131` at 1 |
| VALU `c7132` at 2, FLOW `c29` at 0 | LOAD arm of `c28` at 0 |
| ALU `c35` at 2 | LOAD `c24` at 1 |
| ALU `alu_c876_1` at 3 | VALU `c875` at 2 |
| VALUs `c39,c40,c45,c46,c48` at 3 | Each respectively forces ALU `c37,c38,c41,c42,c44` at 2 |
| ALU `c35` at 2, ALU `alu_c876_1` at 3, LOAD arm of `c18` at 1 | LOAD `c49` at 2 |

The archived issues occupy all LOAD and FLOW slots in ticks 0–3. The two
tick-3 LOADs in the no-good, `c0` and `c8`, also defer the mandatory LOAD
`c3` to at least tick 4 given its [source release](load-clocks.md).

## Reproduce

In the repository's OR-Tools environment, run the deterministic search
under slot S. The runner rebuilds `study.build(7, True, True)`, checks the
archived W6 assignment, and maps the pins and hints by source interval,
clock threshold and guard.

```sh
python scripts/build_slot.py run --slot S --who k5-prefix-core \
  --purpose 'Audit the W7 conflict in the archived W6 prefix' --minutes 12 -- \
  python docs/research/native-k5-startup/prefix_core.py
```

Replay the published W7 witness and the 11 row implications without a solve.

```sh
PYTHONPATH=docs/research/native-k5-startup python -c \
  'from pathlib import Path; from prefix_core import study; study.read_hint(Path("docs/research/native-k5-startup/w7-witness.json.gz"), 7)'
python docs/research/native-k5-startup/prefix_implications.py
```

## Eight-tick continuation

Both W8 arms use the original necessary startup projection with nested and
split floors. The hint arm transfers 8,661 W7 thresholds, guards and issue
values by source identity. Issue dates and modes remain free in both arms.

| Budget | Arm | Result | Deterministic time | Branches | Conflicts |
| ---: | --- | --- | ---: | ---: | ---: |
| 4 | Unrestricted | UNKNOWN | 4.000209 | 63,793 | 84 |
| 4 | Unrestricted, soft W7 hint | UNKNOWN | 4.002713 | 60,829 | 10 |
| 12 | Unrestricted | UNKNOWN | 12.005285 | 96,051 | 1,887 |
| 12 | Unrestricted, soft W7 hint | UNKNOWN | 12.000100 | 85,992 | 1,569 |

The comparison uses the same OR-Tools version and parameters as W7. The
four searches reached their deterministic budgets before finding a W8
witness. The [four-unit receipt](prefix-extend.jsonl) and
[twelve-unit receipt](prefix-extend-12.jsonl) record the stops and solver
counters. Use `--budget 12` to repeat the second comparison.

```sh
python scripts/build_slot.py run --slot S --who k5-w8-soft-extension \
  --purpose 'Compare unrestricted W8 searches' --minutes 4 -- \
  python docs/research/native-k5-startup/prefix_extend.py
```
