# Scheduling the carried and stored D9 prefix

The stored-prefix direct-copy arm reduces emitted arithmetic from 53,514 to 52,613 lanes. Under the same full-depth greedy policy it takes 922 cycles, while the carried-rank tape takes 898. [Stored prefix](stored-d9-prefix-native.md) · [Carried rank](full-two-hop-native.md)

## Native production solver

Both tapes use height 10, batch 256 and 16 rounds. The native solver can choose encodings, move operations and reallocate scratch. Each arm uses the reserve policy, retains split lane hints, and leaves production search open without per-op greedy ALAP caps.

| D9 arm | Greedy warm start | Incumbent | Bound | Deterministic time consumed |
| --- | ---: | ---: | ---: | ---: |
| Carried | 898 | 898 | 892 | 6.00006 |
| Direct copy | 922 | 922 | 877 | 6.00096 |

Both arms use one worker and six configured deterministic units each. CP-SAT accepted both complete hints. Each hint matches the archived issue and active scalar lane clocks for every operation. The carried hint has 12,116 operations, 926 shifted vectors and 541 split shifts. The direct-copy hint has 12,434 operations, 793 shifted vectors and 464 split shifts. Both results reproduce their archived physical instruction streams exactly. They pass the physical machine-to-SSA proof and sampled output and memory-frame checks on both header layouts.

## Fixed instructions and scratch

A controller holds each instruction, engine and scratch address fixed, and moves the physical issue cycles. It preserves scratch dependencies and projects the unconditional memory rows from the corresponding native CP-SAT model onto the archived physical instructions. The driver checks each source and destination against the original issue, verifies every projected memory row's coefficients and latency, and checks the original calendar against the result.

| D9 arm | Native memory rows | Precedence floor | Capacity-window floor | List schedule, original order | List schedule, longest tail first |
| --- | ---: | ---: | ---: | ---: | ---: |
| Carried | 46,818 | 850 | 896 | 898 | 934 |
| Direct copy | 62,051 | 913 | 919 | 922 | 934 |

In the carried graph, 3,781 VALU issues are released at or after cycle 265. Six VALU slots require at least 631 cycles from there, for a floor of 896. In the direct graph, 4,215 VALU issues must run before the last 216 cycles, giving a 919-cycle floor. The direct tape has at most three cycles of scheduling headroom under these fixed decisions and the compiler's memory order. Its pooled arithmetic floor of 877 applies before those decisions are fixed.

Granting synchronous VALU-to-ALU shifts while preserving scratch order lowers the capacity-window floor to 895 for carried rank and 915 for direct copy. Dropping the scratch write-after-read and write-after-write edges while preserving the compiler's memory rows, scratch dataflow, and engine choices reduces the bounds to 895 and 889. For direct copy the precedence floor drops from 913 to 362 in that scratch reallocation relaxation. The relaxed capacity window removes 30 cycles from the 42-cycle gap between its 877-cycle pooled arithmetic floor and its 919-cycle fixed-decision floor.

An independent fixed carried-rank run used the union of the conservative physical memory-alias constraints for both benchmark headers. CP-SAT accepted the original 898-cycle calendar as a complete hint, kept it at bound 896, and consumed 6.777983801 deterministic units at a configured budget of six. The rescheduled output passed eight upstream input replays. The corresponding generic direct-copy lift was canceled during alias preprocessing before CP-SAT started, with zero deterministic CP-SAT time consumed. The direct-copy floor in the table comes from the projected compiler memory rows.

## Reproduction

The measurements use the compiler from #467 at `165bd745` and the #460 carried-rank receipt. Build both receipts with the same compiler and default reserve policy. The native driver records compressed model and SSA exports.

```sh
run=$(mktemp -d)
uv run --locked python -m scripts.research.full_two_hop_native --out "$run/base"
uv run --locked python -m scripts.research.stored_d9_prefix_native --out "$run/stored" --profile copy

uv run --locked python -m scripts.research.stored_d9_schedule_comparison native carried \
  "$run/base/two-hop.ssa.json" "$run/carried-native" --dtime 6
uv run --locked python -m scripts.research.stored_d9_schedule_comparison native direct \
  "$run/stored/copy.ssa.json" "$run/direct-native" --dtime 6
uv run --locked python -m scripts.research.stored_d9_schedule_comparison verify-hint \
  "$run/carried-native/model.pb.gz" "$run/base/two-hop.ssa.json"
uv run --locked python -m scripts.research.stored_d9_schedule_comparison verify-hint \
  "$run/direct-native/model.pb.gz" "$run/stored/copy.ssa.json"

uv run --locked python -m scripts.research.stored_d9_schedule_comparison fixed-bound \
  "$run/carried-native/model.pb.gz" "$run/base/two-hop.kernel.json" "$run/base/two-hop.ssa.json"
uv run --locked python -m scripts.research.stored_d9_schedule_comparison fixed-bound \
  "$run/direct-native/model.pb.gz" "$run/stored/copy.kernel.json" "$run/stored/copy.ssa.json"
uv run --locked python -m scripts.reschedule_kernel "$run/base/two-hop.kernel.json" \
  --both-headers --hint original --workers 1 --cpsat-deterministic-time 6 --cpsat-time-limit 900 \
  --save-kernel "$run/carried-fixed.kernel.json" --json "$run/carried-fixed.json"
```
