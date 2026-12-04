# K=5 near-saturated startup projection

This is a necessary H882 projection, not a full native schedule. It uses the source-bound startup model and audits documented in [the W4 frontier](../native-w4-service-frontier/README.md). Original resource intervals, signed precedence consequences and Boolean choice rows are projected into the startup window; later scheduling and other native constraints are relaxed. All 323 source-audited optional vector selectors remain free except that their sum K is fixed to five. The work counted here is compulsory arithmetic plus those selected optional vectors, not other actual arithmetic.

The source audit gives 52,655 compulsory weighted lanes, 40 lanes from K=5, and at most 64 compulsory drain lanes in the last three ticks. The 323 optional vectors are all in the 875-tick middle [4,879). Since the first four ticks have at most 134 compulsory lanes, the total middle deficit is at most `134 + 875*60 + 64 - 52695 = 3`. Consequently every middle interval `[a,b)` has counted work at least `60*(b-a)-3`, and every prefix of length `w >= 4` has at least `60*w-109` counted lanes. The source-bound W4 frontier implies that the compulsory W4 vector count lies in 12–14 under this prefix requirement. These are necessary bounds; none fixes native clocks or modes.

The source digest is checked before constructing the model. `study.py` optionally adds all nested prefix and middle-interval floors; it transfers hints by source clock, selector, and issue identity rather than projected variable index. Each feasible projection is checked row by row and its full Boolean assignment is stored in the compressed output. A feasible projection need not extend to a native schedule. UNKNOWN supplies neither a witness nor an infeasibility proof; timings are deterministic units with one worker and seed 0. New receipts classify the stop, including a wall-clock backstop as incomplete, and are created exclusively to avoid overwriting existing files.

Reproduce in the repository environment, using the shared solver slot:

```sh
python scripts/build_slot.py run --slot S --who k5 --purpose 'K5 startup' --minutes 5 -- python docs/research/native-k5-startup/study.py --width 5 --floors --budget 12 --output /tmp/k5-w5.json.gz
python scripts/build_slot.py run --slot S --who k5 --purpose 'K5 startup' --minutes 5 -- python docs/research/native-k5-startup/study.py --width 6 --floors --budget 12 --hint /tmp/k5-w5.json.gz --output /tmp/k5-w6.json.gz
```

The checked W5 projection produced `[8, 10, 55, 60, 58]` counted lanes in 7.914314 deterministic units. The W6 run with nested floors transferred 3,290 hints and returned UNKNOWN at 12.018483 units. The matched no-floor arm found the W6 projection `[8, 9, 54, 60, 60, 60]` at 3.697904 units; this assignment also replays against every nested floor. These results demonstrate a reversal for this seed, not a general performance claim. The additional V4=13 branch is UNKNOWN at 24.057896 units. A W7 continuation from the checked W6 hint without nested floors returned UNKNOWN at 24.000609 deterministic units; with nested and split floors it returned UNKNOWN at 24.005739 units. The hints are suggestions, not restrictions on later assignments. No full K5 infeasibility is established.

Each middle tick must issue exactly six counted vector operations and at least nine counted scalar operations: five vectors and twelve scalars reach only 52 lanes. The optional `--split` rows expose that consequence and the corresponding scalar interval floors; they do not restrict any H882 K=5 schedule.

The [source clock audit](load-clocks.md) derives forced LOAD and VALU dates
and the gate occupancy of the first two ticks in all six tight terminal-credit
branches.
