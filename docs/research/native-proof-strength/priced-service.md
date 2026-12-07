# A third native constraint from scalar and vector service

At 882 cycles, every schedule in the original 71,133-variable model satisfies **S + K ≤ 919**. Here S is the original count of vector operations shifted onto scalar lanes, and K is the number of optional FMA and shared subtract vector issues. The earlier four-tick startup and drain relaxation still admitted 916 shifts with four optional issues and 915 shifts with five. The new inequality excludes both cases with every store date, shift placement and optional instruction choice free. [Earlier frontier](../native-w4-service-frontier/README.md)

The emitted model adds one unconditional linear constraint to the [two-row formulation](global-service.md) and retains all 71,133 original variables. The new constraint applies to every source makespan M.

```text
9M − S − K ≥ 7019
```

## How the source implies the row

Count a compulsory ALU instruction as one unit and a VALU instruction as four. The source uses exactly `3239 + 8S` compulsory ALUs, `6177 − S` compulsory VALUs, and K optional VALUs. All K optional issues fall inside the middle window. Excluding any other ALUs gives a necessary service requirement of `27947 + 4S + 4K`.

* **Startup.** In the first four ticks, the maximum compulsory ALU count plus four times the compulsory VALU count is 86. CP-SAT proved this on a source projection with the original makespan upper endpoint of 12,027. The maximizing assignment has 38 ALU and 12 VALU starts, and replays against the projected rows. The proof took 0.222865 deterministic units.
* **Middle.** Between startup and the last three ticks there are `M − 7` ticks. Twelve ALU and six VALU slots per tick give at most `36(M − 7)` units.
* **Drain.** Across the last three ticks, the same count is at most 40. The following argument depends on the original precedences inside each potential terminal store. [Source ancestry checker](terminal_lane_ancestry.py)

Let C count the available vector-or-eight-scalar opportunities at the terminal stores, X the number of those opportunities set to scalar, and V the vector issues actually in the drain. The cap of two stores per tick gives C ≤ 8. Each unshifted opportunity can issue at most one vector, so `V ≤ C − X`. Shifted opportunities supply at most `8X` scalar lanes. Only the first two ticks of the drain can contain compulsory arithmetic, so at most 24 scalar lanes fit.

Of the X shifts, let F count those on the one short dependency of each final store. At most two such shifts exist. All other shifted opportunities can supply scalar work only at tick `M−3`. This gives the additional scalar upper bound `12 + 8F`.

If F = 2, at least one of the two final stores must have both of its longer-lag vector siblings either shifted or absent from the drain. Otherwise a vector sibling at `M−3` precedes all eight shifted lanes of each final store. Both sets of eight would then have to issue at `M−2`, which has only 12 scalar slots. The source audit verifies 1,024 positive-lag path claims across the 32 possible store owners and local mode assignments. The missing-or-shifted condition implies `(X − F) + (C − X − V) ≥ 2` when F = 2.

| Actual drain VALUs | 0–4 | 5 | 6 | 7 | 8 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Upper bound on compulsory drain ALUs | 24 | 20 | 16 | 8 | 0 |

In particular, five vectors permit at most one flexible shift and 20 scalar lanes. Omitting the sibling precedences from this counting argument would allow five vectors and 24 scalar lanes. With the precedences, every entry in the table satisfies `A + 4V ≤ 40`. The bounds need only dominate true drain schedules. Exhaustive tests recompute them over all 6,561 abstract states of the eight possible positions.

Combining the three windows gives `27947 + 4S + 4K ≤ 86 + 36(M − 7) + 40`. The result before integer rounding is `36M − 4S − 4K ≥ 28073`. The left side is a multiple of four, giving the emitted inequality.

## A scalar-only constraint

Giving vectors zero weight answers a different question about the same original shifts. The all-horizon four-tick projection proves a maximum of 42 compulsory ALU issues in 0.143630 deterministic units. The drain can contribute at most 24 and the middle permits 12 per tick. Therefore

```text
3239 + 8S ≤ 42 + 12(M−7) + 24
3M − 2S ≥ 815
```

The second line follows by rounding the integer inequality `12M − 8S ≥ 3257` to a multiple of four. At 882 cycles it requires **S ≤ 915**, regardless of which optional vector instructions or stores are chosen. The shift sum and the makespan are the only variables in this row. The four-unit vector price gives the tighter limit of 914 at K = 5. At M = 882 and S = 916, with all 323 optional choices free, the two-row control stopped at the root with `UNKNOWN` after 0.195376 deterministic units. The scalar-only row proved `INFEASIBLE` after 0.00000013 units and zero branches. [Independent scalar ceiling and paired query](scalar-service-receipt.json)

## Matched full-model root query

Both arms were asked whether M = 882 and S + K = 920, with every original compiler choice and store identity free. The only difference was the additional unconditional row. With a budget of two deterministic units per arm, the two-row control stopped at the root with `UNKNOWN` after 0.195477 units. The third row proved `INFEASIBLE` after 0.00000026 units and zero branches. Both arms retained the full scratch and scheduling constraints. This result eliminates the queried instruction mixes. The original optimum remains in [882,883]. [Model digests, witness and paired root report](priced-service-receipt.json)

With only the makespan fixed to 882 and the original 883-cycle hint present in both arms, the two-row and three-row models both exhausted a 32-unit deterministic budget with status `UNKNOWN`. The two-row model used 32.005915 deterministic units, the three-row model 32.005181. Both searched 10,492 branches and encountered seven conflicts. LP iterations were 70,914 and 70,910, respectively. Both solver logs report one LP component, 148 added cuts, and 8,242 backtracks to the root. Neither produced a complete assignment. The root exclusion has yet to yield a measured improvement on this full decision. [Full decision receipt](priced-full-decision.jsonl)

Use the original native export and the two-row model produced by the global service study. Set `scratch` to the directory containing that `model.pb`. The receipt path must be new. Supply `--vector-price 0` for the scalar-only comparison. To export either model, use a fresh model path as the output and replace `--probe 2` with `--model-only`.

```sh
study=docs/research/native-proof-strength
export PYTHONPATH=packages/cpsat_lab:.
python -m scripts.build_slot run --slot S --who native-priced-service --minutes 6 \
  --purpose 'reproduce the priced native service inequality' -- \
  python "$study/priced_service.py" "$study/native-control.pb.gz" "$scratch/model.pb" "$scratch/price.json" --probe 2
python -m scripts.build_slot run --slot S --who native-price-decision --minutes 22 \
  --purpose 'decide full H882 with all shift counts free' -- \
  python "$study/priced_decision.py" "$study/native-control.pb.gz" "$study/priced-service-receipt.json" "$scratch/full-decision" --budget 32
python -m pytest -q tests/test_native_priced_service.py
```

A [conditional four-tick study](first-issue.md) derives three bounds linking the original first instruction mode to the total shifts and optional vectors.
