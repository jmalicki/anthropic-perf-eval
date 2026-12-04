# Hint-centered coordinates for the native 883 model

The unrestricted native model remains at an 883 feasible makespan and an 882 independently proved lower bound. A complete change of coordinates centered on its incumbent did not find an 882 solution in the trial below. It leaves the complete feasible set, instruction choices, and makespan objective unchanged. This is a single search observation, not an optimum proof or a comparison with the separate capped 882 runs.

The input is the control model in [native proof strength](../native-proof-strength/README.md), with 71,133 variables, 345,127 constraints and uncompressed SHA-256 `2ba06456f1b1cc7217983e36f183c998bd617aa3e7bc210967681ce3330603a7`. Its hint supplies 71,126 variable values; singleton domains supply the remaining seven. CP-SAT accepted the completed hint as feasible with objective 883. This is the native model and its scheduling freedoms, not the separate 880 physical tape.

For each non-Boolean variable, the script substitutes `x = d + hint[x]`, shifting all domain endpoints, linear row bounds, linear-expression offsets and the objective offset. Boolean literals are unchanged, and the script rejects any shifted variable used as a literal or any unsupported constraint or objective. It shifts 66,684 variables. All constraint guards, intervals, cumulative capacities and demands, no-overlap membership, search strategies and existing choices remain present. The script translates the completed hint too. Before solving, it reverses the substitution and requires every source protobuf field except the deliberately completed hint to match byte for byte; this check passed on the full instance. CP-SAT also accepted the translated proto and the translated hint.

With OR-Tools 9.15.6755, one worker, seed 0, linearization and probing level 2, and a 16 deterministic-unit limit, the unrestricted optimization returned `FEASIBLE` 883, solver lower bound 880, 12,178 branches, zero conflicts, 10,132,192 integer propagations and 36,323 LP iterations, consuming 16.002525 deterministic units. The separate proven 882 lower bound is not inserted into this run. The resulting gap remains 882–883; no improved schedule or new proof was obtained. [Machine-readable receipt](report.json)

Run from the repository root under solver slot S, with the project Python environment and OR-Tools installed. Supply a fresh non-existing output path whose parent exists. The script records the translated proto, receipt and a solution mapped back to the original coordinates. The 600-second wall limit is a backstop; if reached first, the result is incomplete at its reported deterministic time.

```sh
run=$(mktemp -d "${TMPDIR:-/tmp}/native-coordinates.XXXXXX")
uv run python scripts/build_slot.py run --slot S --who native-coordinates \
  --purpose 'Hint-centered native optimization' --minutes 30 -- \
  uv run python docs/research/native-clock-coordinates/study.py \
  docs/research/native-proof-strength/native-control.pb.gz "$run/output" --budget 16
```
