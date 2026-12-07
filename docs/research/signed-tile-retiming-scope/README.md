# Signed tile retiming at fixed addresses and in a native cut

The [full native comparison](../temporal-signed-packet-placement/cpsat.md)
leaves the two whole-emission optima open. Fixing the machine instructions
and their scratch addresses gives a different scheduling problem. On that
problem, the exact two-ABI lifted dependency graph proves both measured
incumbents optimal.

| Physical tape | Original charged cycles | Fixed-address critical path | Path with scratch anti- and output dependencies released | Two-sided fixed-engine floor with those edges released |
| --- | ---: | ---: | ---: | ---: |
| Packed | 203 | 203 | 87 | 164 |
| Split | 205 | 205 | 85 | 159 |

The lift authenticates each instruction list, unions memory dependencies
from both ABIs, and checks the installed schedule against the union. The
relaxation keeps all memory dependencies and all value-producing scratch
RAW edges. It releases 6,675 other scratch ordering edges for packed and
6,405 for split. The dominant measured difference is the ordering imposed
by the concrete scratch assignment. The fits use 511 and 619 peak scratch
words, so the result does not show nominal 1,536-word capacity being
exhausted. It also does not make the fixed-address optima applicable to
the native model, which can choose a different operation order and
encoding. The relaxed floor is a lower bound for the relaxed projection.

## Native mixed-region cut

The cut is selected from one group of the same height-6, batch-88,
seven-round forced split build. It includes the real R3 prefix and row
FMAs, the R5 child FMA that reads that R3 cursor, and all eight parent
and eight child VLOADs. The existing native subprogram entry point
schedules those 19 ops. The entering scratch values and staged tables
come from the physical full forced run. This boundary leaves setup,
hashes, other groups and final output stores outside the measured cut.

Native CP-SAT proves 10 cycles at requested budget 1 and consumed
deterministic time 0.006744383. A resource count gives the same lower
bound. Every LOAD reads an address with two preceding dependent FMAs,
and sixteen LOADs use the two-port engine for at least eight cycles.
The child FMA can run while parent loads issue. The returned cut has
peak live scratch of 128 words. Both ABIs and seeds 123 and 9241 run it
in 10 charged cycles. The two seeds make six and four Tree reads,
respectively, with the remainder in Indices. All sixteen physical
result vectors match the full native witness and the cut writes no
memory.

## Reproduction

Use the matched native CP-SAT driver to produce the packed and forced
arms at budget 8 with the tight horizon. Set the repository and both
study directories on `PYTHONPATH` and make the native CP-SAT extension
importable. The two census runs use the pinned physical tapes rather
than the native solver's operation dates.

```sh
study=docs/research/signed-tile-retiming-scope
export PYTHONPATH=.:docs/research/temporal-signed-packet-placement:packages/cpsat_lab
python "$study/census.py" "$packed"
python "$study/census.py" "$forced"
python scripts/build_slot.py run --slot S --who split-tile-study \
    --purpose "Close the native signed address cut" --minutes 2 -- \
    python "$study/cut.py" "$forced" "$out"
```
