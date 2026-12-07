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

The matched fixed-address CP-SAT runs on the projected graphs retained both source makespans at the corresponding capacity-window bounds.

| D9 arm | Fixed incumbent | Fixed bound | Deterministic time consumed |
| --- | ---: | ---: | ---: |
| Carried | 898 | 896 | 6.760618049 |
| Direct copy | 922 | 919 | 7.143236789 |

The configured budget was six deterministic units per arm. Both returned feasible schedules and completed without hitting the wall-clock backstop.

An independent fixed carried-rank run used the union of the conservative physical memory-alias constraints for both benchmark headers. CP-SAT accepted the original 898-cycle calendar as a complete hint, kept it at bound 896, and consumed 6.777983801 deterministic units at a configured budget of six. The rescheduled output passed eight upstream input replays. The corresponding generic direct-copy lift was canceled during alias preprocessing before CP-SAT started, with zero deterministic CP-SAT time consumed. The direct-copy floor in the table comes from the projected compiler memory rows.

## Reallocated physical tapes

Alternating backward and forward list scheduling, then allocating the reaching scratch versions at the new clocks, reduces direct copy from 922 to 896 cycles with the same 52,613 arithmetic lanes. Applying the same constructor to carried rank retains 898 cycles. The mixed transfer schedule reaches 911 from 972, with 52,548 arithmetic lanes. The carried and direct calendars use the memory rows from their native models. The mixed calendar uses the archived compiler memory dependencies in its SSA receipt. The allocator uses the reaching-version checks from the R8 donor study. [R8 donor allocator](https://github.com/jmalicki/anthropic-perf-eval/pull/492)

| D9 arm | Source cycles | Reallocated cycles | Peak live scratch words | Checked reaching word operands |
| --- | ---: | ---: | ---: | ---: |
| Carried | 898 | 898 | 1,102 | 148,211 |
| Direct copy | 922 | 896 | 1,209 | 145,584 |
| Mixed | 972 | 911 | 1,245 | 145,608 |

The constructor preserves each instruction's engine, opcode, and reaching producer and lane for every operand. Each resulting tape passed output and protected memory-frame checks on 64 seeds per header. Direct copy and mixed passed the strict vendored upstream suite. Their normalized instruction SHA-256 digests are `212cd313bf8e57d8a764b00ddd1935114cc514c58ebb0e49a67ebf8931153661` and `dfa46aa0f60c9d248e8c759335f41863db86a1ea1e40437b171ae6727008d917`.

A second constructor grants pooled arithmetic capacity before scratch allocation. Its direct-copy tape runs in 888 cycles, shifting 63 eligible vector issues to synchronous scalar lanes and preserving all 145,584 reaching word operands. It uses 1,207 peak live scratch words and retains the 52,613 arithmetic lanes. It passes protected frames and output checks on 64 seeds per layout as well as strict upstream grading. The normalized instruction SHA-256 is `f8eae1b78aa6f3f339aeef91acc47121a29a24b3c655780114fcfc336d412198`.

The order of these decisions matters. With the 896-cycle allocation fixed, the synchronous shift capacity window gives a floor of 890 cycles. A matched CP-SAT replay kept the 896-cycle incumbent at that bound after 8.797184881 deterministic units at a configured budget of eight. Constructing the issue calendar and selecting scalar encodings before placement produced the 888-cycle tape.

## Full-size work and the 861/859 targets

| Tape | Cycles | VALU | ALU | LOAD | FLOW | STORE | Arithmetic lanes | Fixed-engine floor | Pooled arithmetic floor |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Pinned 881 | 881 | 5,266 | 10,505 | 1,651 | 856 | 95 | 52,633 | 878 | 878 |
| Reallocated carried | 898 | 5,359 | 10,642 | 1,657 | 845 | 95 | 53,514 | 894 | 892 |
| Reallocated direct | 896 | 5,326 | 10,005 | 1,670 | 847 | 137 | 52,613 | 888 | 877 |
| Reallocated direct with synchronous shifts | 888 | 5,263 | 10,509 | 1,670 | 847 | 137 | 52,613 | 878 | 877 |
| Reallocated mixed | 911 | 5,393 | 9,404 | 1,688 | 847 | 209 | 52,548 | 899 | 876 |

Direct copy uses 20 fewer arithmetic lanes than the pinned 881 tape. It issues 60 more VALU ops and 500 fewer ALU ops, raising the fixed VALU floor by ten cycles. It also uses 19 more LOADs and 42 more STOREs. The two-seed physical role trace found the same hash, hash-repair, node-XOR and parity work in both. Direct copy uses 216 fewer address lanes and 16 fewer broadcast lanes. Its R9 address role grows from 512 to 768 lanes, and seed 123 reports 176 additional setup lanes and 40 additional lanes classified as dead. [Pinned 881 physical tape](881-constant-issue/README.md)

For direct copy, perfect arithmetic packing still requires removing or relocating 953 lanes for 861 cycles and 1,073 for 859. At the pinned 881 tape's 99.57% arithmetic occupancy, those requirements rise to approximately 1,175 and 1,295 lanes. At the 888-cycle tape's occupancy they reach 1,600 and 1,719 lanes. The current direct tape leaves 52 LOAD and 14 FLOW slots at 861 cycles, or 48 LOAD and 12 FLOW slots at 859. The all-bank stored-prefix arm reaches a pooled floor of 873 cycles while increasing LOADs to 1,707 and FLOW to 851. Its arithmetic savings still leave 704 lanes above the ideal 861-cycle capacity.

An unpacked D7 prefix readout could remove the 256 scalar copies if a revised scratch layout keeps the prefix word live alongside the child readouts. The current stride-two overlap clobbers that word. The existing full-depth stored-prefix configuration requires its exact records and rejects the raw-tree anchor option. A full-size comparison must price the revised record setup, the prefix's lifetime, and any added selector, LOAD or FLOW work. [Raw-tree field readout](raw-tree-descendant-anchors.md)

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

uv run --locked python -m scripts.research.stored_d9_schedule_comparison fixed \
  "$run/carried-native/model.pb.gz" "$run/base/two-hop.kernel.json" "$run/base/two-hop.ssa.json" \
  "$run/carried-projected"
uv run --locked python -m scripts.research.stored_d9_schedule_comparison fixed \
  "$run/direct-native/model.pb.gz" "$run/stored/copy.kernel.json" "$run/stored/copy.ssa.json" \
  "$run/direct-projected"

uv run --locked python -m scripts.research.stored_d9_prefix_native --out "$run/mixed-source" --profile mixed
uv run --locked python -m scripts.research.stored_d9_reallocate \
  "$run/base/two-hop.kernel.json" "$run/base/two-hop.ssa.json" "$run/carried-renamed" \
  --model "$run/carried-native/model.pb.gz"
uv run --locked python -m scripts.research.stored_d9_reallocate \
  "$run/stored/copy.kernel.json" "$run/stored/copy.ssa.json" "$run/direct-renamed" \
  --model "$run/direct-native/model.pb.gz"
uv run --locked python -m scripts.research.stored_d9_reallocate \
  "$run/stored/copy.kernel.json" "$run/stored/copy.ssa.json" "$run/direct-packed" \
  --model "$run/direct-native/model.pb.gz" --synchronous-valu-shift
uv run --locked python -m scripts.research.stored_d9_reallocate \
  "$run/mixed-source/mixed.kernel.json" "$run/mixed-source/mixed.ssa.json" "$run/mixed-renamed"
```
