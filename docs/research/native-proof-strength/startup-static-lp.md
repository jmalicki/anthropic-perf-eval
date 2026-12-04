# Why the five-tick static LP admits 151 net lanes

The [five-tick startup projection](load-startup.md) reaches at most 146 net lanes when the first mandatory LOAD `c1` starts at or after tick 3. A full 882-cycle schedule in that branch would need at least 151. A static linear relaxation of the same Boolean projection reaches **248**. An exact rational point with 431 fractional variables and an exact upper certificate both give 248. The 146-point integer witness also replays in the static LP. [Explicit LP rules](../../../packages/cpsat_lab/docs/boolean-lp.md) · [Full certificates](startup-static-lp.json.gz)

The original projection includes 1,743 variables, 4,227 clauses, and 414 linear constraints. The static translation gives 4,968 inequalities. GLOP proposes rational point and bound certificates, which the verifier checks independently using exact arithmetic. This translation has a fixed set of rows. CP-SAT's search can add other relaxations and cuts.

## Where the original relaxation gives extra issue mass

The vector arm of original clock `c10` has presence mass `1/2` in the 248-point witness. Its five issue masses are `[1/2, 1/2, 1/2, 1/2, 1/5]`, totaling `11/5`, while the clock threshold values are `[1/2, 1/2, 1/2, 1/2, 1]`. At each interior plateau tick, the threshold difference is zero. The separate clause inequalities permit positive issue mass at those ticks.

| Family | Fractional coordinates | Issue mass exceeds threshold difference | Total issue mass exceeds presence |
| --- | ---: | ---: | ---: |
| Clock thresholds | 254 of 483 | — | — |
| Original mode symbols | 33 of 624 | — | — |
| ALU issue events | 60 of 230 | 33 | 11 |
| VALU issue events | 51 of 65 | 34 | 13 |
| LOAD issue events | 19 of 173 | 7 | 2 |
| FLOW issue events | 14 of 168 | 3 | 0 |

The middle column counts individual tick events. The last column counts projected issue families, one per original interval with at least one eligible tick.

## Equivalent issue-channel rows

For a projected issue family, let `a_t` be the threshold mass for the clock at or before tick `t`, `p_t = a_t − a_(t−1)` the date mass and `g` the original presence mass. The original Boolean clauses imply these linear consequences.

- `y_t ≤ p_t` for each issue indicator. An active issue implies both threshold literals, and source monotonicity gives `p_t ≥ 0` when it is inactive.
- `Σy_t ≤ g` since an original interval issues at most once, and only if present.
- `Σ(p_t − y_t) ≤ 1 − g`. If an interval is present, its in-window date mass equals issued mass. If it is absent, date mass totals at most one.

These rows give the local convex hull for one interval's date and presence channel when combined with the existing threshold box and monotonicity. Use a two-row table for present and absent mass, with columns for each in-window date and an outside-window bin. Inside the window assign `y_t` to the present row and `p_t−y_t` to the absent row. The two sum inequalities ensure that each side's remaining mass can go in the outside bin. Conversely each such table gives the three inequalities above. Cross-interval constraints still couple these local tables in the full projection.

The checker verifies the original signed issue implications and threshold monotonicity before adding rows. It omits individual telescope rows whose clipped endpoint already gives the same upper side through a source implication, and omits sum rows for single-tick families where existing rows and the telescope suffice. Each ablation preserves the original Boolean feasible set, and all arms replay the original optimum witness at 146.

| Static rows added | Count | Exact LP optimum | Simplex iterations |
| --- | ---: | ---: | ---: |
| Original translation | 0 | 248 | 1,190 |
| Per-interval total only | 148 | 174 | 1,169 |
| Individual telescope only | 439 | 184 | 1,313 |
| Telescope, total, and optional block lower | 701 | 6851/41 | 1,902 |

All four point certificates and dual bounds agree exactly. The last arm still admits 151. It reduces the gap to the integer optimum from 102 to `865/41` without restricting any Boolean solution. Iteration counts describe these GLOP runs with one thread, seed zero, a cap of 20,000 simplex iterations and a four-unit deterministic time cap.

## Reproduce and verify

The first command rebuilds each model and checks both exact certificates, with no solver run. The second rebuilds the four GLOP measurements in the shared solver slot. Choose a fresh output path.

```sh
study=docs/research/native-proof-strength
export PYTHONPATH=packages/cpsat_lab:.
python "$study/startup_static_lp.py" "$study/native-control.pb.gz" "$study/startup-static-lp.json.gz" --check
scratch=$(mktemp -d)
python scripts/build_slot.py run --slot S --who native-startup-static-lp \
  --purpose 'Solve the explicit five-tick Boolean LP' --minutes 4 -- \
  python "$study/startup_static_lp.py" "$study/native-control.pb.gz" "$scratch/static-lp.json.gz"
```
