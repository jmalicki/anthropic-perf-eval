# Full-depth two-hop packets with a carried D9 rank

The [terminal two-hop layout](terminal-two-hop-packets.md) can compile the full height-10, batch-256, 16-round kernel. It keeps D3, D5 and D7 packets in the 504-word input lease and feeds the native WindowFlow suffix at R9 and R10. The separate rank carry pays for a raw D9 address and retains the native R14 and R15 access forms. The option remains restricted to the demonstrated shape and suffix.

Let `F` be the tree base and `g` the ordinary D3 node offset. The D3 packet address is `p3 = F + 2077 + 63*g`. With `M = 64/63` in 32-bit word arithmetic, a vector FMA recovers `F + 559 + 64*g` from `p3`. Its uniform term is `F*(1 − M) + 559 − 2077*M`. At R5 subtract `16*(2*b3 + b4)`, at R7 subtract `4*(2*b5 + b6 − 2)`, and at R9 subtract `2*b7 + b8`, where `bi` is the mirrored path bit at zero-based depth `i`. The offset 559 includes the seven-word gather bias. The R7 rank uses the same lazy OR as the physical packet hop.

## Matched native runs

Both variants used the reserve plan's greedy settings and identical form entries at all 32 R3 sites. Thirty explicitly change the native address expression. Both emitted 32 affine second-visit address rewrites. At R14, each emitted 96 vector selects, 32 address FMAs, and 256 vector loads. At R15, both emitted 64 demanded packet selects. Both passed the strict vendored grader, both-header sampled replays and frame checks, and the physical machine-to-SSA proof.

| Variant | Cycles | Arithmetic lanes | Arithmetic floor | Peak scratch | LOAD | FLOW | VALU | ALU | STORE |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Native reserve | 883 | 52,655 | 878 | 1,224 | 1,655 | 861 | 5,273 | 10,471 | 95 |
| Two-hop with rank carry | 898 | 53,514 | 892 | 1,307 | 1,657 | 845 | 5,359 | 10,642 | 95 |

The [native reserve tape](native-reserve-shift.md) has a fixed physical schedule certificate at 883 cycles. The two-hop tape needs at least `ceil(53,514 / 60) = 892` cycles just for its recorded arithmetic work. Synchronous VALU-to-ALU shifts preserve this lane count.

| Stage | Two-hop lane delta | Cost in the emitted SSA |
| --- | ---: | --- |
| Setup | +3 | Additional scalar constant generation |
| R3 | +282 | +256 for rank-origin FMAs and +26 for shared address setup |
| R5 | +331 | +512 for digit and rank FMAs, offset by 181 saved on packet-address work |
| R6 | −256 | The explicit low-bit extraction becomes dead |
| R7 | +536 | +512 for digit and rank FMAs and +24 net for packet addressing |
| R9 | −37 | The final rank uses one FMA and one subtract per group, with reduced uniform address setup |
| R10, R14, R15 and remaining rounds | 0 | Matched arithmetic lane counts |
| Total | +859 | Arithmetic lanes counted from SSA and reconciled to the physical tape |

A separate matched enqueue sweep changed the reduced-kernel standings and retained 883 as the fastest full native reserve control. The 892-cycle floor here applies to the emitted full two-hop tape with its carried D9 rank. A change to that lowering or its instruction encodings would require a new comparison. [Matched enqueue study](https://github.com/jmalicki/anthropic-perf-eval/pull/465)

The R7 physical hop removes 32 FMAs and uses 32 lazy ORs, two broadcasts, and one vector add. The 160 carried-rank FMAs across R3, R5 and R7 are the main gap. The changed tree-access sites add no payload copies or duplicate hash XORs.

The saved kernels had SHA-256 digests `d282b6b6b705427dfad2ebf1f29a06e04421fc46de2663552d84b884ebb41213` (native reserve) and `61dfdb5d60ab4880c8347dbbdfba48ae161a30aec73d5f108b5ae6a56225ac5f` (two-hop).

## Reproduction

```sh
run=$(mktemp -d)
uv run --locked python scripts/build_slot.py run --slot any-build --who full-two-hop \
  --purpose 'Build and check both full-depth packet tapes' --minutes 6 -- sh -ec '
    ./scripts/build_scheduler_rs.sh --release
    uv run --locked python -m scripts.research.full_two_hop_native --out "$1"
    for t in native two-hop; do
      sh scripts/check_upstream.sh --strict --kernel "$1/$t.kernel.json"
    done
  ' _ "$run/paired"
```
