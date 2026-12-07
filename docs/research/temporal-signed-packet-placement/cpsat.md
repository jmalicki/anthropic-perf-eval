# Matched native CP-SAT for compact split signed tiles

The height-6, batch-88, seven-round fixture uses ordinary compiler input. Each
tile has four three-field parents and sixteen three-field children. The complete
eight-word reads span 83 words inside an 88-word tile. The forced signed provider
uses one such tile in Tree `[8,96)` and the other in Indices `[0,88)`.
The original packed provider stages the same record contents in the ordinary
Index/Values lease. It loads the original input Values before that lease
overwrites them and still produces the correct final Values.

| Arm | Charged cycles | Native lower bound | Deterministic units consumed | Peak scratch | LOAD | STORE | FLOW | VALU | ALU |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Original, Tree may overwrite | 203 | 147 | 8.003967 | 511 | 228 | 26 | 85 | 965 | 1047 |
| Forced signed split | 205 | 144 | 8.001091 | 619 | 228 | 31 | 105 | 934 | 1111 |
| Original, frame preserving | 203 | 147 | 8.003967 | 511 | 228 | 26 | 85 | 965 | 1047 |

All three use the same single-worker native CP-SAT makespan settings and an
eight-unit requested deterministic budget. They keep the greedy-derived
horizon with a feasible native hint and have no per-operation hint-relative
ALAP cap. Each stops at its deterministic budget with status `Feasible`.
The bounds have native `emission` scope for each compiled provider.
The physical instructions of the two packed arms are identical. Their
replays leave Tree untouched.

For the open choice across the two complete native emissions, the best
verified schedule is the original at 203 cycles and the lower bound is
the smaller of the two bounds, 144. Protected mode admits only the original
and has a `[147,203]` interval. The forced split is 205 cycles on this fixture.
The bounds do not prove an optimum or a strict preference between providers.
The open result combines complete provider solves. These data are separate
from the larger [477 versus 489 greedy control](native-split.md).

Every reported schedule was executed on both ABIs with seeds 123 and 9241.
The split schedule writes eighty Tree words. Each replay checks the last
original read against the first covering write for all eighty words.
For each item it checks the actual R3 and R5 VLOAD starts against the signed
row arithmetic and the reference input path. Tree outside the eighty words,
Header, extra memory and final Values all match their required observations.
The packed control passes the same output checks and writes no Tree word.
Forcing the split under the protected contract is refused before scheduling.
See [native-cpsat.json](native-cpsat.json).

The broader default horizon controls at requested budgets one and eight also
returned the same incumbent and lower bound for each emission. With the
greedy-derived horizon, native engine-load rows and probing disabled also
leave both intervals unchanged after 6.001220 and 6.000920 deterministic
units for original and forced, respectively. This control is available with
`--budget 6 --tight-horizon --engine-rows`. The tighter horizon retains the full optimization range because it is still larger than
a concretely executable incumbent. The runs use OR-Tools 9.15 and the native
scheduler extension with its `cpsat` feature.

## Reproduction

The driver uses the normal compiler binding and production scheduler. It
writes the whole physical tape, SSA schedule and result for each arm to the
specified scratch paths. The compare command computes the bounds over the
eligible complete emissions from those arm receipts.

```sh
study=docs/research/temporal-signed-packet-placement
out=$(mktemp -d)
for arm in original forced protected; do
    python scripts/build_slot.py run --slot S --who split-tile-study \
        --purpose "Native split tile $arm" --minutes 4 -- \
        python "$study/split_cpsat.py" "$arm" "$out/$arm" --budget 8 --tight-horizon
done
python "$study/split_cpsat.py" protected-refusal "$out/protected-refusal"
python "$study/split_cpsat.py" compare "$out"
```
