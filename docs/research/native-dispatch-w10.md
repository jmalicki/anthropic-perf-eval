# Native dispatch built the 861's way (W10): fragment, sizing, compiler path

## Stage 1: a native dispatch that matches the 861 encoding

`native-chain` (`scripts/research/dispatch_rungs.py`) is a native dispatch form built on the
[dispatch rungs](dispatch-rungs.md) interface: per lane, `x = V ^ node[k]` and both children,
where `k = 4·b0 + 2·b1 + b2` and the records are in memory at `P − 3k`. It follows the list
of fixes from the rung analysis:

- **Table loaded once.** The cohort's 8 records (24 words) are read with 3 VLOADs.
- **Targets are vector ops, formed ahead of the chain, with no per-group constant LOADs.**
  Per group: `K = 4·b0 + 2·b1 + b2` (two FMAs), `U = 8·K + bases` (one FMA over a resident
  per-family base vector) and `T = K[+1] + U` (one add). Lane 2j of T is pair j's target.
- **One chain and one rejoin.** All 16 lane pairs of the 4-group cohort are chained, and only
  the last case jumps to the exit.
- **One-bundle cases with the consumer folded in.** A case holds both XORs, two record
  VSTOREs (one per lane) and the next jump.
  - Each VSTORE copies its record's node, child1 and child2 from the scratch table into the
    lane's 3-word memory slot.
  - The VSTORE writes 8 words, so its 5-word tail lands in the next slots. Later lanes, in
    order, overwrite those words, and the tail after the last lane is workspace.
  - The 861's cases take two bundles only because they share them with other work.

**Memory.**
- The records are read from, and the child slots written to, the `indices` region: records
  at `inp_indices_p + 224..247` (the 895's packet table), slots at `inp_indices_p + 0..100` for G4.
- The memory contract API of #262 (`MemoryContract.preset(...).may_write`, the benchmark
  instance's region ranges) confirms that the only region written is `indices`. That is
  allowed under `frame-preserving` and under `graded`, on both layouts. The fragment
  proof checks the declared scratch and memory outputs. The contract check classifies
  the addresses written by the fragment.
- The 861's own encoding stores children into header word 1 and tree words, which only
  `graded` allows.

**Proof.**
- Every row below is PROVED by `cfg_dataflow` on every path, for all inputs with Boolean
  bits.
- Every worst case is exact: each cycle value is witnessed by an input.
- The unloaded G1 and the LOAD-bound G4 rows were also proved on both header layouts
  (`frozen7` and `local8`), with P and the slots at that layout's real addresses and the
  header as known memory.
- No row needs Assumption D: every store address is a constant.

**Measurement.** The cycle counts are executed path lengths, not bounds.
- The background is the rungs' 40 cycles of independent work. "895 mix" uses the 895's
  average issue rates, "LOAD-bound" halves FLOW and "FLOW-bound" halves LOAD.
- G4 is four groups, the 861's 16-stage cohort.

| Program | G1 unloaded | G4 unloaded | G4, 895 mix | G4, LOAD-bound | G4, FLOW-bound |
|---|---:|---:|---:|---:|---:|
| **`native-chain`** | **9** | **21** | **57** | **43** | **57** |
| `861-dispatch-store` (861 encoding) | 13 | 37 | 57 | 43 | 57 |
| `native-gather` (895 site) | 11 | 23 | 56 | 56 | 52 |
| `native-dispatch` (prototype) | 19 | 66 | 66 | 66 | 66 |

Fragment comparisons against the 861 encoding: BEAT by 4 (G1), BEAT by 16 (G4 unloaded), and
MATCH in all three loaded G4 regimes. **The G4 LOAD-bound row is a MATCH at 43**, where the
gather loses by 13 and the prototype by 23.

Executed issues per path for the cohort (G4, unloaded):

| Program | ALU | VALU | LOAD | STORE | FLOW |
|---|---:|---:|---:|---:|---:|
| `native-chain` | 35 | 16 | 3 | 32 | 17 |
| `861-dispatch-store` | 35 | 16 | 3 | 64 | 17 |
| `native-gather` | 32 | 8 | 32 | 0 | 12 |

The first version of `native-chain` copied lane b's children by ALU (2 stores + 2 ALU per
case). It lost the LOAD-bound row by 3 (46 against 43), because its 16 extra ALU made ALU
bind. Moving the children onto STORE with VSTOREs fixed it.

What still loses: in the FLOW-bound regime the gather is better, 52 against 57. A 2-lane
dispatch needs 4.25 FLOW per group against the gather's 3 vselects. Wider dispatch (3 lanes
and 512-case families: 11 target jumps and one rejoin instead of 17 jumps) would cut that. It is not built:
the 512 × 512 children per stage are beyond the replay's present speed.

## Stage 2: where could dispatch pay in our kernel?

This stage records a census of the historical 892 integration kernel (W2's
`~/.cache/anthropic-perf-eval/frontier/892/CP_FOLD_HR_PI_R15-8_R4-8.plan_justify10`) with
`scripts/research/dispatch_sizing.py`.

| | ALU | VALU | LOAD | STORE | FLOW |
|---|---:|---:|---:|---:|---:|
| Issues | 10,593 | 5,315 | 1,664 | 1,087 | 862 |
| Floor | 883 | **886** | 832 | 544 | 862 |

- **Binding engines.** The 892 is bound by arithmetic: VALU at 886, then ALU at 883. FLOW
  (862) and LOAD (832) are below. LOAD has the lowest floor of the four busy engines.
- **Where FLOW has slack.** Only 8 of the 28 windows of 32 bundles have any: 30 slots in
  all, 27 of them in cycles 672–891 (2, 1, 1, 3, 6, 4, 2, 11 at windows 288, 320, 672, 736,
  768, 800, 832, 864). FLOW is 100% busy everywhere else.
- **Depth-3 gather sites.** These are what the rung models: R3 and R14, each with 256 VLOADs
  (8 per group) and about 3 address vselects per group.
  - The other gather rounds (R5 and R7–R10) are at depths 5 and 7–10. Those would need tables
    of 32 to 1,024 records and 2-lane families of 4^d cases: practical at d = 5, not beyond.
  - Rounds 1, 2, 4, 6, 12, 13 and 15 select from cached levels and issue no LOAD, so dispatch
    has nothing to save there.

**Estimate now.** This is an upper estimate at floor level: it ignores latency, scratch and
code placement.
- Per dispatched group: LOAD −7.25; FLOW +4.25 − 3 removed vselects = +1.25; VALU +3 (four
  vector ops in place of the address FMA); STORE +8. The deltas are from the proved rung.
- A greedy choice of groups (R14 first, where the slack is) adds a group only while its
  FLOW fits the round's windowed slack and the binding floor does not rise. It chooses
  **0 groups: gain 0.** VALU binds, and each group adds VALU.

**After the pending work-removal levers.** Dispatch only moves the floor while LOAD binds.
Assume every depth-3 gather group is available (64 sites) and arithmetic has dropped below
the FLOW floor, with LOAD as measured (floor 832):

| FLOW floor after other levers | Best groups | Binding floor | Gain |
|---:|---:|---|---:|
| 862 (as now) | 0 | 862 | 0 |
| 840 | 0 | 840 | 0 |
| 820 | 3 | 832 → 824 | 8 |
| 800 | 7 | 832 → 809 | 23 |
| 780 | 11 | 832 → 794 | 38 |

For dispatch to be large rather than the 861's 4 groups × 2 rounds, all of the following
would have to hold:
1. **LOAD must bind by a clear margin.** The gain is about 0.74 × (LOAD floor − the next
   floor), because each group lowers the LOAD floor by 3.6 and raises FLOW by 1.25.
   - Today LOAD is the lowest floor. Arithmetic would have to fall by more than 54 cycles and
     FLOW by more than 30 before the first dispatched group pays at all.
   - Levers that trade LOAD for FLOW (XOR-after-select) move the other way and compete for
     the same FLOW slack.
   - Keeping deep-region LOAD at 25 per group holds the LOAD floor where it is; that is what
     leaves dispatch a margin at all.
2. **FLOW slack must sit where the gathers are.** R14's windows hold 16 slots today and R3's
   hold 3. Each dispatched group needs 1.25 more.
3. **Target formation must cost no VALU.** It has to fold into the existing key or address
   computation; otherwise every group adds 3 VALU, while VALU is the binding engine today.
4. **More sites than depth 3.** Depth 5 (R5) is the only other gather round with a practical
   table (96 words, 1,024-case families). That gives at most 96 group-sites. The ceiling
   with unlimited FLOW is LOAD −7.25 × 96 = −696, which is never reachable, because FLOW
   binds first.

Conclusion (estimate, not measured on a built kernel): dispatch does not pay in the 892. It
starts to pay only after levers bring both FLOW and arithmetic well below the 832 LOAD floor,
and then by about 0.74 cycles per cycle of margin, up to the FLOW slack near R14.

## Stage 3: compiler path (design only)

What `scheduler_rs` would need is listed in [cfg-emitter-interface.md](cfg-emitter-interface.md).
The additions specific to `native-chain`:

- **IR.** Add a region op, `DispatchChain { pairs, key_vregs, table_vregs, cases }`.
  - Its cases are bundles with a fixed shape: 2 ALU, 2 VSTORE and 1 jump.
  - Its key and target vector ops are ordinary SSA ops, so the scheduler can hoist them.
  - The chain is placed as a unit: one bundle per pair on the critical path. The scheduler
    may fill each case's free slots with other ops, provided they appear identically in all
    64 cases, which is the same dynamic work. That is what the 861 does.
- **Stage 1 choice.** Make it per (round, group) site, as one more alternative beside
  gather, overlap and route.
  - Price it with the per-group deltas above, and charge FLOW against the windowed budget
    (W8's 32-bundle windows) rather than the global count.
  - Choose it only where the windowed LOAD budget binds and FLOW has slack. The sizing
    script is the screen.
- **Layout.** The case families need code address space, 64 bundles per lane pair. The
  relocation is the `base` vectors, which are resident constants written once.
- **`--validate`.**
  - For each region, emit the case table (`tables={jump_pc: cases}`), the region entry and
    exits, and the key words' Boolean domains.
  - Call `cfg_dataflow.verify` once per header layout with `order="time"` and the SSA
    program's select form as the specification.
  - Record `report_json`. Its `cycles.worst` (exact) is the headline. Require
    `assumed_distinct_address_pairs == 0`, and check the store regions against the memory
    contract.

## Reproduce

```sh
uv run python -m scripts.research.dispatch_rungs --programs native-chain native-gather 861-dispatch-store
for layout in frozen7 local8; do
  uv run python -m scripts.research.dispatch_rungs --programs native-chain --groups 4 \
    --background 480 240 80 20 --layout "$layout"
done
uv run pytest tests/test_dispatch_rungs.py
# Supply the kernel and scheduler JSON from the historical integration run.
uv run python -m scripts.research.dispatch_sizing \
  ~/.cache/anthropic-perf-eval/frontier/892/CP_FOLD_HR_PI_R15-8_R4-8.plan_justify10.kernel.json \
  ~/.cache/anthropic-perf-eval/frontier/892/CP_FOLD_HR_PI_R15-8_R4-8.plan_justify10.ssa.json
```
