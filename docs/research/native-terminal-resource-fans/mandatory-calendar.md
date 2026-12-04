# Constructive compulsory-calendar barrier

The native primary and reserve sources admit the following integer calendars in their original donor modes when resources count only unguarded issues. Each calendar obeys the activated signed difference graph and all five compulsory engine capacities.

| Export | Verified donor makespan | Compulsory calendar makespan | Last compulsory issue tick |
| --- | ---: | ---: | ---: |
| Primary native | 883 | 880 | 866 |
| Reserve native | 884 | 878 | 864 |
| Reduced calibration | 134 | 85 | 84 |

Any inequality implied solely by the retained constraints must hold for the replayed potential. Excluding these potentials in the native model requires constraints outside that relaxation, such as resource use by active guarded issues or scratch lifetime occupancy. The primary potential leaves out the resource usage of 7,232 active guarded ALUs and 2,912 active guarded VALUs. The reserve leaves out 7,216 and 2,914 respectively. The replay includes only recognized unary and difference hulls from affine clock rows. For a maximum row, it retains the extracted lower-bound directions. [Per-engine counts and potential digests](mandatory-calendar-receipt.json)

The verifier checks the full original donor assignment, including all source rows. It pins each variable whose original domain contains only zero and one, including singleton domains and any clock with a binary domain. It then evaluates every enforcement literal, checks the activated Boolean clauses and the activated linear rows that become constant, and substitutes fixed values in the other activated linear rows before extracting their unary or difference hull. It checks the constructed integer potential against all original variable domains and assumptions, all retained signed edges, and the original makespan objective domain.

For each engine, sort the compulsory issues by donor date then by source clock ID. Add a one-tick precedence from each issue to the issue one engine-capacity group later in that order. If more than capacity issues occupied one tick, two of those issues would be separated by one of the added precedences. The donor verifies each added edge. Closing the signed graph gives the integer potential, and the verifier independently recounts each compulsory engine calendar.

The potential also replays every activated inequality from the native choice-lag extraction used by the bidirectional scan.

The primary and reduced sources are in the repository. The reserve source comes from the normal compiler build with address form `b` at `r3.g0`. The reserve export instructions are in the [compiler transfer study](../native-proof-strength/transfer-service.md). The checker accepts only the pinned uncompressed SHA-256 values of these three models.

```sh
study=docs/research/native-terminal-resource-fans
PYTHONPATH=packages/cpsat_lab:. python "$study/mandatory_calendar.py" \
  --check "$study/mandatory-calendar-receipt.json" \
  docs/research/native-proof-strength/native-control.pb.gz \
  docs/research/cpsat-lab-reduced/native-model.pb.gz
```

Add the reserve protobuf path to check its receipt in the same command. The [terminal scanner](README.md) also accepts the reserve digest. At `c11002`, the reserve has the same strengthening from 20 to 21 as primary, with one tick of slack in the verified 884-cycle incumbent. [Reserve FLOW replay](reserve-c11002-receipt.json)
