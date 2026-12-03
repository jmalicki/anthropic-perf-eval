# Prepare 882 for cold contraction

The compiler can reconstruct the [prepared source](prepared-source.json.gz) from the [pinned 882-cycle kernel](../882-affine-flow/kernel.json.gz). The generated JSON has the same metadata and ordered instructions as the prepared source, with instruction SHA-256 `cc8dc2879244abd34b3eeab37f4ecc54f1b495647813ffb3dd3bdae1aeccf924`.

The existing constant setup pass replaces two vector arithmetic issues with eight scalar subtractions. The new `earlier-broadcasts` mode then combines eight coissued scalar definitions of a uniform constant into one earlier broadcast. It also advances a separate broadcast when its source word is already live. Each changed destination obeys the bounds from every earlier scratch reader and adjacent writer. The pass checks the replacement ports and compares the source and result's final memory and write footprint under both benchmark headers.

Physical equal-operand sharing then removes four FLOW immediates, two constant loads and one scalar addition. Running the first setup pass and sharing alone yields 10,496 ALU and 5,267 VALU issues. Inserting early broadcast preparation yields the prepared source's 10,488 ALU, 5,268 VALU, 1,652 LOAD, 856 FLOW and 95 STORE issues.

## Reproduction

The compiler receives only the earlier kernel and the outputs of preceding stages. The archived prepared source can be compared with the generated file after the compiler has finished.

```sh
earlier=docs/research/882-affine-flow/kernel.json.gz
run=$(mktemp -d)
uv run python scripts/build_slot.py run --slot any-build --who cold-setup \
  --purpose 'Synthesize and place constant setup' --minutes 4 -- \
  bash -c '
    set -e
    uv run python -m scripts.research.constant_splat_calendar "$1" \
      --out "$2/splat.json" --report "$2/splat-report.json"
    uv run python -m scripts.research.constant_splat_calendar "$2/splat.json" \
      --mode earlier-broadcasts --out "$2/hoisted.json" --report "$2/hoisted-report.json"
  ' _ "$earlier" "$run"
uv run python scripts/build_slot.py run --slot S --who cold-op-sharing \
  --purpose 'Share equal operands during startup' --minutes 4 -- \
  uv run python -m scripts.research.physical_operand_sharing "$run/hoisted.json" \
    --deterministic-time 1 --out "$run/prepared.json" --report "$run/sharing-report.json"
```

The cold search at #432 head `da0e2ad1` consumed 72.854602 deterministic units and emitted the same complete JSON as the [pinned 881-cycle kernel](kernel.json.gz). Its ordered instruction SHA-256 is `b7a87c948961d47829f6904c09d2f95417409a5ce4c93fc16314921af721996e`. The compiler's only comparison input was the original 882 kernel. The prepared archive and saved calendar were unnecessary for the search.

```sh
uv run python scripts/build_slot.py run --slot S --who cold-contraction \
  --purpose 'Contract the generated calendar' --minutes 12 -- \
  uv run python -m scripts.research.constant_issue_search "$run/prepared.json" \
    --reference "$earlier" --deterministic-time 90 --out "$run/recovered.json"
uv run python scripts/build_slot.py run --slot any-build --who cold-check \
  --purpose 'Replay the recovered tape' --minutes 4 -- \
  scripts/check_upstream.sh --strict --kernel "$run/recovered.json"
```


The recovered output passed all eight strict frozen speed thresholds and held the frame-preserving contract on both the frozen seven-word header and the local eight-word header.

## Starting from a compiler-generated 882

The `earlier-uniform` mode can issue an earlier broadcast for a vector arithmetic result when all eight lanes equal a live scalar on both headers. It can also move eight identical scalar binary operations together when their inputs at the earlier tick compute the same result. Earlier destination readers, other writes and engine capacity constrain the placement.

On the 882 produced by the maximum-reuse-slack temporary allocator in [#445](https://github.com/jmalicki/anthropic-perf-eval/pull/445), the pass replaced a tick-3 vector left shift with a tick-1 broadcast and advanced a separate broadcast from tick 3 to tick 2. Equal-operand sharing removed seven operations. The resulting instruction SHA-256 was `8bd136cb48e96fe5d0712a2455fe705401a9ef68f746e2496a406911197c0420`.

Starting from this generated schedule, cold contraction found 881 cycles after 152 window solves and one encoding attempt in 72.854602 deterministic units. It read no archived 881 schedule. The emitted instructions have SHA-256 `a7c4d095e843e93476879451eab80ddef3f61ac51f533675aea724a5e299f4a2`. The file matched the independently replayed warm result byte for byte and passed the eight strict frozen speed tests. The choice of temporary matters here. With the first legal temporary, the same normalization and contraction still had no 881 result after 95.000040 deterministic units.

To reproduce from the maximum-slack 882, run the three commands below in the same build slots as above. Use the search implementation from [#432](https://github.com/jmalicki/anthropic-perf-eval/pull/432).

```sh
uv run python -m scripts.research.constant_splat_calendar "$margin882" \
  --mode earlier-uniform --out "$run/early.json" --report "$run/early-report.json"
uv run python -m scripts.research.physical_operand_sharing "$run/early.json" \
  --deterministic-time 1 --out "$run/prepared.json" --report "$run/sharing-report.json"
uv run python -m scripts.research.constant_issue_search "$run/prepared.json" \
  --reference "$margin882" --deterministic-time 95 --out "$run/recovered.json"
```
