# Native two-hop packets for terminal D7 and D8

The compiler can pack D3, D5 and D7 node records into eight 63-word tiles in the consumed input slab. Each tile holds one D3 record, four D5 records and sixteen D7 records. The root and its children always occupy ports 2, 0 and 1. Setup materializes each aligned input block once across all three depths. It uses the input-storage memory effect so the compiler orders setup after input reads and final output stores after packet reads. The native child selectors reuse the existing overlap lowering.

From a D3 address, D5 selects step 9 or 24 with the first mirrored bit and applies one FMA with the sign of the second bit. D7 selects step −3 or 3 and applies one FMA with the value of the last mirrored bit minus two. The latter factor is the lazy hash word OR −2. Enumerating ordinary heap paths gives 504 distinct payload words. The largest full VLOAD ends at offset 509 exclusive, within the 512-word lease at batch 256.

The `terminal_two_hop` option belongs to all three child-first packet records. It requires a complete values-only mirrored tree, path bits, a batch of at least 256, height at least eight, and eight or nine rounds. This option reserves the input slab for the three records and rejects other packet families, encoded gathers, and deep-pointer carries. R8 can load its final D7 parent from the record. R9 uses the same record's children at D8.

## Matched builds

At heights 8 and 10 and batch 256, all tapes passed both-header output and protected-memory replay, the memory-frame checks, and the machine-to-SSA proof. Issue counts and executed cycles matched across the two heights. All variants use the same greedy settings and compiler transforms.

| Rounds | Access | Cycles | Arithmetic lanes | Peak scratch | LOAD | FLOW | STORE |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 8 | Gather | 688 | 28,957 | 928 | 1,344 | 142 | 32 |
| 8 | Linear D3/D5 | 582 | 27,558 | 1,170 | 848 | 271 | 47 |
| 8 | Two-hop | 609 | 26,814 | 1,207 | 933 | 367 | 95 |
| 9 | Gather | 816 | 32,806 | 840 | 1,601 | 142 | 32 |
| 9 | Linear D3/D5/D7 | 779 | 30,853 | 1,232 | 928 | 335 | 95 |
| 9 | Two-hop | 617 | 29,886 | 1,207 | 933 | 431 | 95 |

Linear R8 uses a final D7 gather and does less packet setup. Its measured schedule is 27 cycles shorter than the two-hop schedule. At R9 both packet layouts materialize the same three depths. The two-hop lowering saves 967 arithmetic lanes and spends another 96 FLOW and five LOAD issues.

For the R9 packet tapes, the union of the lifted scratch and two-header memory edges gives a precedence floor of 674 for linear packets and 616 for two-hop. The arithmetic capacity floors are 515 and 499. With a requested two deterministic units per tape and synchronous binary VALU shifts allowed, fixed-tape CP-SAT returned the linear incumbent at 779 after 2.009580 units and stopped unresolved on two-hop after 2.010275 units. The known native 617-cycle two-hop schedule gives an upper bound. The resulting ranges are **[674, 779]** and **[616, 617]** for these particular fixed graphs. Rescheduling the linear graph cannot close this gap under those dependencies. The experiment leaves other layouts and producer choices outside those bounds.

## Enqueue-policy comparison

The table above uses one wavefront recipe for all layouts. A matched recompilation study varied FIFO or wavefront order, whole or split vector shifts, and the reserve policy. Its best height-8 R8 schedules measured 465 cycles for linear and 478 for two-hop. At R9, linear reached 530 and two-hop reached 504. Each R9 result reaches its own physical precedence floor. The earlier 674-cycle lower bound applies to the original 779-cycle linear tape. For that original instruction stream, the separate fixed no-shift study narrows the optimum to 675–676 cycles and certifies 617 for the original two-hop tape. [Native enqueue study](https://github.com/jmalicki/anthropic-perf-eval/pull/465), [fixed-stream study](https://github.com/jmalicki/anthropic-perf-eval/pull/464)

## Reproduction

Build the release Rust extension, then run the matched native comparison under a build slot. The command saves both the physical kernel and its SSA evidence for each row. Its retiming mode takes those physical tapes and runs under solver slot S.

```sh
run=$(mktemp -d)
uv run python scripts/build_slot.py run --slot any-build --who terminal-packet-build \
  --purpose "Build and check the reduced kernels" --minutes 5 -- sh -c '
    ./scripts/build_scheduler_rs.sh --release &&
    uv run python -m scripts.research.terminal_two_hop_packets --out "$1" --height 8
  ' _ "$run/h8"
uv run python scripts/build_slot.py run --slot S --who terminal-packet-retime \
  --purpose "Compare fixed-tape retiming" --minutes 4 -- \
  uv run python -m scripts.research.terminal_two_hop_packets --deterministic-time 2 \
    --retime "$run/h8/r9-linear.kernel.json" "$run/h8/r9-two-hop.kernel.json"
```
