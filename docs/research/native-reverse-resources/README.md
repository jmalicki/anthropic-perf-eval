# Reversing resource calendars in the native 883 model

This experiment tests whether reflecting every resource interval in time changes CP-SAT search while keeping the original scheduling assignments and objective. The input is the [native 883 control model](../native-proof-strength/README.md), whose uncompressed SHA-256 is `2ba06456f1b1cc7217983e36f183c998bd617aa3e7bc210967681ce3330603a7`. This model is distinct from the physical 880 tape.

For every interval `[start,end)` the new interval is `[12027-end,12027-start)`, with the same size and presence. Reflection preserves all overlaps, hence all cumulative and no-overlap constraints. All 54,913 intervals are reflected, including all six cumulatives and the no-overlap calendar, and their membership and demands remain unchanged. All other constraints, original variable domains, choices and objective remain unchanged. Applying the transformation twice exactly reconstructs the source protobuf. Both arms add seven omitted singleton hint values, completing the identical 883 incumbent hint; this does not constrain either model.

Both arms used one worker, seed zero, linearization and probing level 2, and a four-unit deterministic budget. The control retained the 883 incumbent with solver bound 880, consuming 4.001136 deterministic units, with 9,295 branches, no conflicts, 8,062,769 integer propagations and 12,234 LP iterations. Its [receipt](control-report.json) records the result. The independently proved 882 lower bound is not added here.

CP-SAT validated the reflected model and accepted its complete 883 hint. The process then exited with code 137 during search setup, after the probing log reported 1.14255 deterministic units spent in that probing phase. It produced no final response or total deterministic consumption for this arm. The cause of termination is unconfirmed. The reflected run is **incomplete**, so this experiment gives no matched performance comparison and no new 882 schedule or proof.

Run from the project root with OR-Tools 9.15.6755 and the shared solver slot. The output directory must not exist and its parent must exist. Each arm has a 600-second wall backstop; any interruption is incomplete at its consumed deterministic time.

```sh
run=$(mktemp -d "${TMPDIR:-/tmp}/native-reverse.XXXXXX")
uv run python scripts/build_slot.py run --slot S --who native-reverse-resources \
  --purpose 'Paired resource calendar reversal' --minutes 20 -- \
  uv run python docs/research/native-reverse-resources/study.py \
  docs/research/native-proof-strength/native-control.pb.gz "$run/output" --budget 4
```
