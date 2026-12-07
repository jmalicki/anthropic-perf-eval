# Lower bounds for the two native digit-choice exports

| Source | Native domain floor | Required arithmetic lanes | Upper in first 3 ticks | Upper in final 3 ticks | Certified floor |
| --- | ---: | ---: | ---: | ---: | ---: |
| Full, 2 choices | 878 | 52,655 | 74 | 64 | **882** |
| Protected, 34 choices | 879 | 52,703 | 74 | 64 | **883** |

The full source SHA-256 is `31d55cb5e1e93962619d362388b06ce5494fbdfe749898d190a3d3ca7f910b41`. The protected source SHA-256 is `375a8b6e6e14f0e826d360d674b79fb39b6b52b0167701930b66f11937a73d7d`. The bounds hold for every feasible assignment to each source's digit and encoding choices, including mixed choices. They do not extend to other compiler exports.

A scalar ALU issue uses one lane and a VALU issue uses eight, giving 60 per tick. We count mandatory issue intervals and equal work on both polarities of a Boolean presence variable. For a balanced variable, its positive sign pays the mass once in the receipt. Its negative sign pays exactly the same mass if that encoding executes. Other optional issues are omitted. Each counted active interval lies between tick zero and the exclusive makespan.

The first three ticks can supply at most 74 counted lane issues. The driver constructs the native necessary startup projection from the original proto and reproduces its three width bounds with one worker, seed zero and a 0.2 deterministic-unit budget per width. For this step it assumes makespan ≤883. Longer schedules already satisfy both conclusions.

In the protected source the 32 digit groups each gate a use of a Boolean producer. Each producer has nine possible issue clocks, one vector version and eight scalar versions. For each original exactly-one row in isolation, we propagate nonnegative clock differences backwards under each arm. If a clock must be at least four ticks before makespan under both signs, it cannot use the final three ticks. This excludes 288 interval alternatives and leaves every other group free. The full source needs no such exclusions.

Every remaining possible late arithmetic interval has a proved positive-lag path to a mandatory STORE. Summing the two largest admissible owner populations for each possible STORE tick allows at most 16 and 48 lane units respectively. Opposite guards at a single owner contribute their larger cost, and each interval is assigned to a single owner. The two disjoint windows therefore leave at least 106 + 116 lane slots unused by the counted core. Dividing the required core work plus 222 by 60 and rounding up proves the floors.

## Reproduction

From the project checkout, run the driver with the project Python and OR-Tools. The directory argument contains `full/model.pb` and `protected/model.pb`. It verifies both original hashes and recomputes all counts and projection bounds.

```sh
python docs/research/boolean-digit-choice/endpoint_floor.py /path/to/export-directory
```

The driver reuses `docs/research/native-proof-strength/{endpoint,choice_lags,global_service,startup_choices,drain}.py` and `packages/cpsat_lab/cpsat_lab/choice_windows.py` from repository commit `24bcfc29`. It reads no public program, donor schedule or earlier benchmark receipt. [Complete source-specific certificate](endpoint-floor.json)
