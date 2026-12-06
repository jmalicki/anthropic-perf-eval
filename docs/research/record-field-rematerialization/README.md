# Recomputing a stored record field from its cursor

A record lookup may supply both a payload and the address of a later lookup. The record producer can omit the address field if the consumer can recover its value from another SSA value. Changing the physical layout can make the current cursor sufficient. Reconstructing the row ordinal on the existing layout is a competing implementation.

The reduced compiler represents the original lookup as a projection of named field offsets from a finite table. Its rewrite tests the complete address-to-field relation. For a 32-bit machine, each row pair restricts the multiplier modulo a power of two. Intersecting these congruences either produces an affine expression that agrees on every reachable row or excludes the entire one-multiply-add family on that coordinate. This handles even pitches and wraparound. The transformed read retains its other fields. The common lowering charges constants, broadcasts, load width, scratch words and actual stores. The producer omits the stored field only on arms that no longer read it. The front end supplies the complete table version and domain. This reduced pass has yet to be connected to automatic native SSA table discovery. [Field projection and proof](../../../solver/count_bounds/record_field.py) · [Physical comparison](compare_fields.py)

## What the reduced schedules establish

Every comparison uses a single CP-SAT worker, seed zero and a requested limit of four deterministic units. The five machine issue capacities and precedence through each written field are enforced. Every scratch value has an explicit assignment within the 1,536-word limit. The 8-row nested lookup constructs its table in the program from the same initial image for every candidate. One payload from the first lookup determines a later decision bit. The independent scanline workload takes immutable image descriptors as input. All reported optima replay on both simulators against the source computation. The directed input exercises all eight record ranks in one execution. Replay checks the final output and every memory word outside the declared writable region. [Per-arm and formulation receipts](results.json)

| Workload | Rescheduled original | Forced cursor recovery | Open choices |
| --- | ---: | ---: | --- |
| Nested records, including table production | 36 | 28 | 28, original layout with rebuilt ordinal |
| Scanline, dependent tap and descriptor payload | 12 | 13 | 12, read the stored pointer |
| Scanline, sidecar sample only | 12 | 10 | 10, recover from the cursor |

Changing only the nested layout gives 36. Rebuilding the ordinal while keeping the signed layout gives 28. Rebuilding the ordinal on the linear layout also gives 28. Thus removing the pointer field and its setup explains the eight cycles in this example. The changed layout has no demonstrated advantage over the best original-layout arithmetic. In the dependent scanline, the descriptor already has to be read for the filter tap. In the sidecar-only case the transformed options can retire that read completely.

## Diagnosing the open-model bound

The same five nested implementations admit the same set of calendars in all four formulations. A capacity-only floor divides each arm's issue demand by the corresponding engine capacities. The stronger floor also accounts for how much ancestor work must issue before dependent operations can start. In the floor-only model each arm has its own conditional bound, and the minimum over all arms is also posted unconditionally. The per-operation model additionally applies earliest-issue and trailing-work bounds to individual instructions, using the existing fixed-issue analysis. The deterministic times below are the solver's reported work at termination.

| Open nested model | Incumbent | Proven bound | Deterministic units |
| --- | ---: | ---: | ---: |
| Issue capacities and dependency edges | 28 | 1 | 4.000002 |
| Plus per-arm issue counts and their minimum | 28 | 27 | 4.000028 |
| Dependency-and-capacity floor per arm and their minimum | 28 | 28 | 0.001172 |
| Dependencies and capacity propagated to individual clocks | 28 | 28 | 0.001382 |

The comparison isolates a missing inference. All three arithmetic implementations issue 53 LOADs at two per cycle. Even the last of these LOADs has a dependent instruction, so the program requires at least 27 load-issue cycles plus one trailing cycle. Counts alone miss that last cycle. The floor-only and individual-clock formulations are different ways of posting that information. Their effects on this example do not establish an ordering for larger programs.

## Full workload

The full five-word-pitch candidate has 32 feasible cursor/field pairs for each supported header. The same finite-field pass recovers a multiplier of `0x33333330` for both. The intercept changes with the header and needs an actual producer. This is an address identity, with full-program scratch lifetimes, table setup and native option selection still to price. [Word-level test](../../../tests/test_affine_record_field.py)

A separate full canonical layout has a measured hybrid program that packs 21 setup windows. It keeps all hash arithmetic, preserves the Values result and uses 511 Tree words as workspace. List scheduling and scratch reallocation give 893 cycles. The free-scratch bound for its fixed instruction encoding is 887. With this physical assignment, a checked interval raises the bound to 890. At a horizon of 889, 10,517 ALU instructions must issue in ticks 2 through 877, which provide just 10,512 slots. Both headers passed four replay seeds and all nine frozen grader tests passed. The 860-slot arithmetic capacity is 51,600 lanes. This arm issues 52,863, including 10,631 scalar operations and 5,279 eight-lane vector operations, so even perfect scalar/vector rebalancing leaves 1,263 lanes to remove. [Full producer and layouts](https://github.com/jmalicki/anthropic-perf-eval/pull/805) · [Hybrid receipt and role comparison](full-comparison.json)

The two frozen seeds give the same address counts against the published 861. Rounds 3, 5, 7, 9, 10 and 14 spend respectively 512, 512, 256, 256, 256 and 512 address lanes in the hybrid. The reference spends 256, 256, 0, 256, 256 and 224. The middle R9/R10 pair is already matched. R3 and its revisit at R14 together account for 544 of 1,056 extra address lanes. Shared input values, late-stage scratch pressure and setup costs determine whether those rounds can use the cheaper signed address while still supplying R5 and R7. [Reference provenance](../public-reference-calendars.md)

## Reproduce

Run from the repository root in the project Python environment. For each bounds mode use the solver slot. The complete comparison uses the default `windows` mode. The other modes run the open arms.

```sh
export PYTHONPATH=.
for mode in windows none counts floor; do
    python scripts/build_slot.py run --slot S --who record-fields --purpose "record field comparison" --minutes 5 -- python docs/research/record-field-rematerialization/compare_fields.py --bounds "$mode" --budget 4
done
python -m pytest -q tests/test_affine_record_field.py tests/test_product_record_layout.py
```

The full hybrid receipt uses the #805 hybrid producer and the #803 reallocator at `a57a8662`. To reproduce the lane census, wrap the source tape array in a JSON object with one key, `instrs`, and use the pinned 861 reference on the frozen simulator.

```sh
jq '{instrs:.}' "$HYBRID" > "$OUT/hybrid-wrapper.json"
python -m scripts.lane_role_attribution "$OUT/hybrid-wrapper.json" "$PUBLIC_861" --seeds 123 9241 --target-cycles 860
```
