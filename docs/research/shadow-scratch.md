# Allocate scratch for two calendars

On the two-site 881-cycle packet tape, uniform three-cycle spacing leaves an exact capacity-price obstruction at horizon 880. Scratch allocation driven by an alternate 880-tick clock removes that obstruction and retains the same 881-cycle source calendar. Fresh price discovery reaches zero unrestricted slack on both tested allocations.

## How it works

The allocator lifts the source under both benchmark headers. Its clock search retains true scratch read dependencies and the union of memory dependencies, and removes scratch overwrite constraints that a different physical allocation could remove. Sparse integer resource prices then select a clock vector. The existing checker verifies the max-flow value against its cut. The allocator extends that cut to integral clocks and recomputes their price to verify the minimum.

Every scratch word version has a lifetime in the source calendar and in the selected clock vector. The allocator reserves the entire interval spanning those two lifetimes, using separate half-ticks for pre-issue reads and post-issue writes. It reuses the existing contiguous-operand allocator. The extra `--reuse-gap` applies to different physical components after their lifetime hulls are formed. A search can fail when mixed-lane contiguity forces two overlapping hulls into the same physical word.

The pass emits the source calendar with recolored scratch addresses. Its report records the before and after instruction hashes and retains any previous physical postpass receipt as parent lineage. It checks every reaching writer and lane on that calendar. It then lifts the new physical graph under both headers and checks every scratch and memory precedence row on the alternate clock. A separate physical scratch replay at those clocks checks the ordered operand words, including repeated operands. The price relaxation leaves issue slots unconstrained; the alternate clock is a layout target for later scheduling.

## Matched full-size experiment

All rows preserve the two-site input's instruction mix and 881 source cycles. The uniform control uses the existing allocator with a three-cycle gap. The two shadow arms use the same unrestricted 880-horizon integer prices as the uniform control, with radii 6 and 20 when recovering the alternate clocks and two cycles of extra reuse spacing.

| Scratch layout | Old unrestricted H880 price deficit | Fresh unrestricted H880 price slack | Fresh H879 integer deficit |
| --- | ---: | ---: | ---: |
| Uniform gap 3 | +158 | 0.0361964 | +21 |
| Shadow radius 6, gap 2 | −894 | 0 | +18 |
| Shadow radius 20, gap 2 | −1,886 | 0 | +40 |

The old price is one exact certificate evaluated on each graph. Positive deficit is a capacity obstruction. Fresh continuous price discovery uses the same bucket policy on each graph, with 12 individual head ticks and 8 individual tail ticks and a deterministic budget of 32 per arm. A zero-slack optimum removes this price obstruction. The H879 integer bounds independently exclude 879 for the respective physical schedules.

The example in the focused test has two scratch words. Uniform gap zero reuses a word in an order incompatible with the alternate clock. Uniform gap one fills both words across the next source issue. The lifetime hull separates just the two versions that change order and fits both calendars.

## Reproduction

Use the archived [881 input](shadow-scratch/source.kernel.json.gz) and [uniform-gap H880 certificate](shadow-scratch/gap3-target880.json). The H879 certificates for [radius 6](shadow-scratch/radius6-target879.json) and [radius 20](shadow-scratch/radius20-target879.json) can be checked directly on the corresponding emitted tapes.

```sh
study=docs/research/shadow-scratch
scratch=$(mktemp -d)
gzip -dc "$study/source.kernel.json.gz" > "$scratch/source.json"

uv run python scripts/build_slot.py run --slot any-build --who shadow-ab --purpose 'reproduce scratch controls' --minutes 10 -- \
  bash -c '
    set -e
    study=$1
    scratch=$2
    uv run python -m scripts.research.retiming_scratch "$scratch/source.json" \
      --reuse-gap 3 --out "$scratch/uniform.json"
    uv run python -m scripts.research.retiming_price_certificate "$scratch/uniform.json" "$study/gap3-target880.json"
    for radius in 6 20; do
      uv run python -m scripts.research.shadow_scratch "$scratch/source.json" "$study/gap3-target880.json" \
        --radius "$radius" --reuse-gap 2 --compare "$study/gap3-target880.json" \
        --out "$scratch/radius$radius.json" --report "$scratch/radius$radius-report.json"
      scripts/check_upstream.sh --strict --kernel "$scratch/radius$radius.json"
      uv run python -m scripts.memory_contract_report --kernel "$scratch/radius$radius.json" \
        --contract frame-preserving --layouts all --enforce
      uv run python -m scripts.research.retiming_price_certificate "$scratch/radius$radius.json" \
        "$study/radius$radius-target879.json"
    done
  ' _ "$study" "$scratch"
```

Use `scripts.research.discover_retiming_prices` under the solver slot with `--project-valu-shift --horizon 880 --endpoints 12 8 --deterministic-time 32` for fresh price discovery. The report's solver status distinguishes an optimal zero-slack search from a stopped search.
