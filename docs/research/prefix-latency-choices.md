# Startup and cached-select latency on the reduced ladder

The two fixed-instruction round-prefix losses are one compiler result compared with two donors. The h10/b8/r3 base kernel needs 39 cycles. The fixed 864 and 880 slices prove 38 and 37 cycles. The native base's pre-allocation SSA and physical reaching-value graph each contain a 39-cycle dependence chain. CP-SAT proves 39 on that emission. [Fixed-instruction controls](round-prefix-fixed-instruction.md)

## Where the cycles go

| Archived h10/b8/r3 arm | First value XOR | Selects on the output path | Final store | Reaching-value path | Schedule |
|---|---:|---|---:|---:|---:|
| Compiler base | 6 | 16, 27 | 38 | 39 | 39 |
| Compiler base with setup transforms | 4 | 14, 25 | 36 | 37 | 37 |
| Compiler recipe 891 | 3 | 13, 24 | 34 | 35 | 35 |
| Fixed 864 slice | 2 | 6, 13, 25, 26 | 37 | 37 | 38 |
| Fixed 880 slice | 2 | 5, 12, 24, 25 | 36 | 36 | 37 |

Cycles are zero-based; the value paths follow scratch reaching definitions and store-to-load value edges. The donor paths describe the replayed slice calendars on the donors' frozen batch-256 images. Each donor's fixed optimum has a one-cycle gap over its value path. The native paths account for their whole calendars.

The base compiler starts with constant 4, a scalar header load, an add of zero, a scalar root load, a scalar XOR of the root and the pending hash constant, then a broadcast. The header vector load removes two levels: the root load can use its forest pointer directly. The raw-root arm removes the scalar XOR before the broadcast by consuming the unmasked root. At the output, the sole-reader hash-tail fold computes the restore XOR alongside the last right shift and joins them one level earlier. The two inter-round selects are still 11 cycles apart in all three archived compiler arms.

## Matched native ablations

All runs use the same h10 geometry, the same frame-preserving contract and the same native CP-SAT makespan settings (10 deterministic units, four interleaved workers, all constraint groups). Every reported arm proved its objective optimal and passed native dataflow and both-layout replay. The columns are measured issue cycles.

| Compiler choice | h10/b8/r3 | h10/b8/r4 | h10/b32/r3 |
|---|---:|---:|---:|
| Base | 39 | 50 | 41 |
| Header read only | 37 | 48 | 39 |
| Coalesce loads only | 39 | | |
| Standard setup transforms | 37 | 48 | 39 |
| Setup transforms with raw root | 36 | | |
| Setup transforms with hash-tail fold | 36 | | |
| Setup transforms with raw root and hash-tail fold | 35 | 46 | 37 |
| Recipe 891 | 35 | 51 | 37 |

The 35-cycle subset uses 9 ALU, 61 VALU, 11 LOAD, 1 STORE and 4 FLOW slots at b8/r3. Recipe 891 reaches the same path length with 174 ALU, 41 VALU, 7 LOAD, 1 STORE and 6 FLOW slots. The two emissions trade work across ports. At b8/r4 their schedules diverge by five cycles.

## Early cached select predicates

The compiler already proves the R19 identity for extracting the deferred hash bit without waiting for the last XOR. Its load-address transform selects only sites that feed a nearby load and so selects zero sites on the b8/r3 cached prefix. The cached-select transform uses the same identity at a live vector select's predicate. Its eligibility follows SSA uses. It does not require a particular round, group, frame layout or address expression.

The native rule reaches 33 cycles when both critical predicates are enabled and 34 with either predicate alone. An empty prefix reproduces the exact 35-cycle tape. All four native schedules proved optimal and passed dataflow, values and write-footprint checks on both layouts. The 33-cycle arm consumes 0.0619985 deterministic units and issues 9 ALU, 67 VALU, 13 LOAD, 1 STORE and 4 FLOW slots. Its two scalar constant loads and their two broadcasts are shared by the sites, which each add one FMA and one shift. The compact instruction-list SHA-256 is `d8e1f65be6d458e3516be8adc4336eb74fefa5c6d9b54af6e51ae79d8191d1dd`.

An independent physical-tape experiment takes the same 35-cycle input and changes just these two predicates and their setup. The fixed-tape solver proves 35 and 33, consuming 0.00001977 and 0.01515167 deterministic units respectively. A 32-bit mismatch query proves the bit identity, and symbolic replay proves equal writes and final memory under both headers. The full hash word still reaches the next round's data XOR.

A solver comparing emission candidates can keep the original predicate, use the early predicate for cached selects, or offer it on selected production rounds and groups. The early form saves dependency depth and increases arithmetic and setup demand. That combination matters when the workload moves away from these latency-bound prefixes. [R19 derivation](../CRITICAL_PATH.md#early-branch-bits-for-load-addresses)

## Full-size applicability and cost

The [pinned 883 plan](../studies/stage1-graded-883-plan.json) gives a byte-identical 883-cycle greedy control with 52,655 arithmetic lanes. Prepending `early-select-bit` finds 160 sites, 32 each at zero-based production rounds 0, 1, 9, 11 and 12. With every site enabled, the native greedy runs 926 cycles. The candidate uses 55,231 arithmetic lanes and two more LOAD slots, with peak scratch of 1,168 words versus 1,224. Both builds pass dataflow and values replay under both headers. The full-size comparison uses the pinned greedy settings.

Each eligible site adds two vector instructions, and the shared broadcasts add another 16 arithmetic lanes to the total. The all-site arm therefore adds `160*16+16 = 2576` lanes. This alone puts its lower bound at 921 cycles at the machine's combined 60 lanes per cycle. Keeping the rest of the 883 arithmetic work fixed, a candidate can add at most 19 such sites to fit within 883 cycles and at most 15 to fit within 882, including shared setup. These are capacity ceilings on the number of sites. Dependencies, per-port restrictions and setup placement can reduce the useful subset.

## Reproduction

Use a CP-SAT-enabled build. The published ladder's base row and its historical donor inputs are reproducible with the round-prefix driver. This command replays the narrow native composition under a frame-preserving contract. Omit `early-select-bit` for the matched control. Apply it before `vector-constants`, which replaces the broadcasts used to establish the R19 match.

```sh
uv run python generate_ssa_kernel.py \
  --forest-height 10 --batch-size 8 --rounds 3 --values-only \
  --execution-contract graded --memory-contract frame-preserving \
  --merge-hash-stages --index-form mirrored --cached-select bits-flow \
  --select-bit-source path --raw-root-groups 1 \
  --transform early-select-bit --transform coalesce-loads --transform pure-cse --transform vector-constants \
  --transform header-read --transform pointer-increments --transform hash-tail-fold \
  --cpsat-deterministic-time 10 --cpsat-workers 4 \
  --cpsat-greedy-alap-slack none --cpsat-symmetry-rows checked \
  --cpsat-objective makespan --disable-cpsat-constraints '' --validate \
  --output-json /tmp/prefix-early-ssa.json --save-kernel /tmp/prefix-early.kernel.json
```

The existing `--early-branch-bit-groups` list applies to the cached-select rule too. Its entries select group prefixes in branch production rounds. When the producer has no group tag, the rule uses the group shared by the predicate's live select consumers. An explicit prefix requires a known coordinate. Omitting it considers all eligible consumers.

For the full-size arm, prepend `early-select-bit` to `build_options.transform` in a copy of the pinned 883 plan and run the same greedy control export with the copied plan. [883 export command](native-reserve-shift.md#reproduction)
