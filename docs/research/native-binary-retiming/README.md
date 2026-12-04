# Binary one-tick native retiming

This fixed-mode neighborhood starts from the complete 883 hint for the full [native control model](../native-proof-strength/README.md), uncompressed SHA-256 `2ba06456f1b1cc7217983e36f183c998bd617aa3e7bc210967681ce3330603a7`. The target caps makespan at 882. Each `cN` issue clock and `alu_cN_lane` clock can either stay at its hint or advance one tick, independently: `clock + advance = hint`, with a Boolean `advance`. Every original binary variable other than a clock is fixed to its hinted value. Auxiliary nonbinary variables remain free within their original domains. All original rows, resource cumulatives, scratch lifetimes and objective remain present. A failure or proof of infeasibility applies only to this restricted neighborhood, not the full native model.

The candidate adds redundant zero-slack binary relations for active two-clock difference rows and exact per-tick boundary deltas for every active unit engine interval: advancing an issue removes its demand at the incumbent tick and adds it at the previous tick. The builder checks that every relevant constraint guard and interval presence is fixed to its hinted truth, and that each active interval start outside the bit set is fixed. It checks unit sizes and constant demands and capacities; scratch remains in the original model. The two-clock rows require one ordered domain interval, and their shifted bounds use exact integer arithmetic clipped to signed 64-bit bounds. Scratch stays in the original cumulative, with its interval endpoints free to adjust. The control keeps the identical links and fixed binary choices but omits these redundant rows. All raw model constraints remain intact in either arm. Input structures outside the supported native engine interval form cause an error.

Both arms used one worker, seed 1, OR-Tools 9.15.6755, linearization and probing level 2 and a four-unit deterministic budget. Each proved the restricted neighborhood `INFEASIBLE` during presolve in 0.00000013 deterministic units with zero branches. The strengthened arm contains 42,555 clock bits, 47,960 zero-slack rows and 3,586 engine boundary rows; the [control](control.json) has the same clock bits without those extra rows. The [strengthened receipt](with-boundaries.json) reports the same result. Both were closed by presolve, so the additional rows showed no measurable benefit in this comparison. There was no 882 contender to validate against the original model or replay. This does not prove anything about 882 schedules outside the fixed-binary, one-tick neighborhood.

From the repository root, run each command under solver slot S, with OR-Tools installed. Each output path must be new and its parent must exist; the 600-second wall-clock backstop marks an interrupted run incomplete.

```sh
run=$(mktemp -d "${TMPDIR:-/tmp}/native-binary.XXXXXX")
uv run python scripts/build_slot.py run --slot S --who binary-retiming --purpose 'Binary retiming with boundary rows' --minutes 20 -- \
  uv run python docs/research/native-binary-retiming/study.py \
  docs/research/native-proof-strength/native-control.pb.gz "$run/with-boundaries" --budget 4
uv run python scripts/build_slot.py run --slot S --who binary-control --purpose 'Binary retiming control' --minutes 20 -- \
  uv run python docs/research/native-binary-retiming/study.py \
  docs/research/native-proof-strength/native-control.pb.gz "$run/control" --budget 4 --no-redundant
```
