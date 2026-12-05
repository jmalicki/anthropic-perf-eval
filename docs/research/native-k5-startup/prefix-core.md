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

### A conditional W8 change bound

With all 67 positive W7 issues in ticks 0–4 fixed, W8 is INFEASIBLE at
0.060524 deterministic units. Bounded deletion reduced this to 28 issues.
The 28 hard pins refute W8 without hints at 0.619731 deterministic units.
The [deletion receipt](prefix-branch.jsonl) identifies the 28 events by
original clock, resource, signed guard and tick. They include all six
tick-4 VALUs and seven `c876` scalar lanes, one at tick 3 and six at tick 4.

**If the other 24 core events stay, at least two of tick-4 VALUs
`c16`, `c26`, `c39` and `c15` must change.** An event changes if its clock
or its required mode changes. The 28-pin proof excludes retaining all
four. Separate probes hold the other 27 events and forbid exactly one
of the four.

| Released tick-4 VALU | Result | Deterministic time |
| --- | --- | ---: |
| `c26` | INFEASIBLE | 0.863218 |
| `c16` | INFEASIBLE | 1.020465 |
| `c15` | INFEASIBLE | 0.588500 |
| `c39` | INFEASIBLE | 0.914798 |
| `c2164` | UNKNOWN | 2.000084 |
| `c46` | UNKNOWN | 2.000103 |

The [release receipt](prefix-branch-relax.jsonl) also records UNKNOWN
when allowing changes to the seven `c876` lanes, the two tick-0 modes
of `c28` and `c29`, or all six tick-4 VALUs.

The [pair receipt](prefix-branch-pairs.jsonl) tests the six pairs among
`c16,c26,c39,c15` while holding the other 26 core issues. The single-change
proofs already require both issues in such a pair to change.

| Tick-4 VALUs released | Result | Deterministic time |
| --- | --- | ---: |
| `c16,c26` | UNKNOWN | 2.023361 |
| `c16,c39` | INFEASIBLE | 0.821261 |
| `c16,c15` | INFEASIBLE | 1.274778 |
| `c26,c39` | UNKNOWN | 2.000179 |
| `c26,c15` | UNKNOWN | 2.009549 |
| `c39,c15` | INFEASIBLE | 1.018333 |

Together these proofs give the stronger conditional cut
`2*c26 + c16 + c39 + c15 <= 2`, where each clock name denotes its
signed tick-4 VALU issue indicator. This cut applies when the other 24
core events hold. Keeping `c26` forces all three others to change.
Changing `c26` still requires at least one of the others to change. The
unrestricted W8 projection remains open.

```sh
python scripts/build_slot.py run --slot S --who k5-w8-hard-branches \
  --purpose 'Check W8 archives under selected issue pins' --minutes 4 -- \
  python docs/research/native-k5-startup/prefix_branch.py
python scripts/build_slot.py run --slot S --who k5-w8-targeted-relaxation \
  --purpose 'Relax marked issues of the checked W8 core' --minutes 4 -- \
  python docs/research/native-k5-startup/prefix_branch.py --budget 2 \
    --relax-receipt docs/research/native-k5-startup/prefix-branch.jsonl
```

Append `--target-pairs` to the second command to repeat the pair tests.

### Tick-zero routing and the surviving W8 branches

The [alternate W7 witness](w7-route-swap-witness.json.gz) preserves every
clock date, all other issue choices, and all 311 counted lanes. At tick 0
it keeps the mandatory LOAD `c1` and replaces LOAD `c29` and FLOW `c28`
with LOAD `c28` and FLOW `c29`. Recomputing the three affected mode flags
and four issue flags changes seven Boolean values. The result checks
against every original W7 row without a solver.

The four [route probes](prefix-route.jsonl) and
[surviving cases](prefix-route-surviving.jsonl) use the original W8
projection, one worker, seed 0 and a two-unit deterministic budget each.
An arm with the swapped route fixes its two tick-0 issues and the other
22 support events. An arm with the original route fixes all 24 original
support events. The additional restrictions are listed below and the
receipts record their exact clock, resource, tick, and signed guard.

| Tick-0 route | Additional W8 restrictions | Result | Deterministic time |
| --- | --- | --- | ---: |
| Swapped | Both tick-4 VALUs `c26` and `c16` present | INFEASIBLE | 0.902860 |
| Swapped | Tick-4 `c26` present and `c16` absent | INFEASIBLE | 0.993918 |
| Original | Tick-4 `c26` present and `c16,c39,c15` all absent | INFEASIBLE | 0.689450 |
| Original | Tick-4 `c26` absent and at most two of `c16,c39,c15` present | INFEASIBLE | 1.570588 |

Under either routing, the other 22 events force `c26` to change its tick-4
issue. For the swapped route the two `c16` branches cover both Boolean
values. For the original route the conditional cut above leaves precisely
the two tested alternatives, so **the original 24 support events alone
give a W8 no-good**. The unrestricted W8 projection remains open.

```sh
python docs/research/native-k5-startup/prefix_route.py --replay-swap
python scripts/build_slot.py run --slot S --who k5-w8-route-swap \
  --purpose 'Check the two tick-zero W8 routes' --minutes 3 -- \
  python docs/research/native-k5-startup/prefix_route.py
```

Append `--surviving` to the second command to replay the remaining cases.
