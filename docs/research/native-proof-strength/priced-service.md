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

## Matched full-model root query

Both arms were asked whether M = 882 and S + K = 920, with every original compiler choice and store identity free. The only difference was the additional unconditional row. With a budget of two deterministic units per arm, the two-row control stopped at the root with `UNKNOWN` after 0.195477 units. The third row proved `INFEASIBLE` after 0.00000026 units and zero branches. Both arms retained the full scratch and scheduling constraints. This result eliminates the queried instruction mixes. The original optimum remains in [882,883]. [Model digests, witness and paired root report](priced-service-receipt.json)

Use the original native export and the two-row model produced by the global service study. Set `scratch` to the directory containing that `model.pb`. The receipt path must be new.

```sh
study=docs/research/native-proof-strength
export PYTHONPATH=packages/cpsat_lab:.
python -m scripts.build_slot run --slot S --who native-priced-service --minutes 6 \
  --purpose 'reproduce the priced native service inequality' -- \
  python "$study/priced_service.py" "$study/native-control.pb.gz" "$scratch/model.pb" "$scratch/price.json" --probe 2
python -m pytest -q tests/test_native_priced_service.py
```
