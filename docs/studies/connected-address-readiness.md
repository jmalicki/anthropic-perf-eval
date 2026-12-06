# Scalar readiness in connected packet address selection

The first address selector costed native arithmetic and FLOW. Its best replay
was 885 cycles against the 884-cycle incumbent. This ablation measures lost
scalar issue capacity on the same graph and greedy settings, with the incumbent
as a separate replay control. [First selector study](connected-address-selection.md)

## Where cycles were lost

| Tape | Native cycles | Fixed-mode arithmetic row | Fixed-mode FLOW row | Unused scalar slots with six VALUs occupied | Such slots in cycles 128–255 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Pinned | 884 | 880 | 869 | 46 | 11 |
| Mixed proposal | 885 | 881 | 869 | 92 | 73 |
| Pooled-first proposal | 886 | 879 | 885 | 210 | 151 |

The arithmetic and FLOW rows are dependency-aware head/body/tail bounds on the
emitted work. The pooled-first proposal's FLOW row required 885 cycles. Its
arithmetic row required 879. All three tapes occupied every VALU slot
through cycles 128–255. In the mixed proposal, the recorded SSA data dependencies
showed no fully ready pending native scalar or whole shiftable vector operation
on the 11 affected cycles, using the last scalar lane as a shifted producer's
completion. This diagnostic observes one scheduled trace and whole vector
readiness. Partial lane availability and alternate schedules can differ.

## Calibration and exact graph twins

The all-BASIC schedule took 885 cycles. Its first 32-cycle window with full VALU
occupancy and a new scalar gap after saturation contained gaps at 144, 146 and
153. The blind procedure groups sites by their first packet load issued before
these gaps. The first depth's early group included eight sites and the next
included five. The ranking used the inherited three-bit address map, the
all-BASIC trace and the singleton training rows. The supplied two-bit selection
and 884 tape were reserved for replay.

Eighteen native singleton builds included ten training sites spaced by packet
issue order and eight held-out sites. Every singleton retained a nine-cycle
FLOW head/tail reserve. Interpolating occupied-VALU scalar slack from issue
order had a mean absolute error of 20.75 scalar slots on the holdouts and a
worst error of 66. The solve therefore keeps every compiler-offered site and
uses a round-level singleton statistic with separate choices for each site.

Six additional builds changed only the identities of the selected sites within
each same-size set. These were independent tests of the rank's cohort premise.

| Depth | Selected sites | Early cluster | Distributed | Late cluster |
| --- | ---: | ---: | ---: | ---: |
| Five | 8 | 884 cycles, 46 idle scalar slots | 885 cycles, 103 slots | 885 cycles, 113 slots |
| Seven | 5 | 885 cycles, 113 idle scalar slots | 885 cycles, 93 slots | 886 cycles, 173 slots |

The early depth-five cluster reproduced the incumbent's instruction hash.
At depth seven, the early and distributed twins tied on cycles. The native SSA has five early depth-five packet loads on paths to
early depth-seven packet loads. The direction of these handoffs comes from
recorded data dependencies in the all-BASIC trace.

## Ranking ablation

Both arms price native-probed arithmetic and FLOW startup work, the nine-cycle
FLOW reserve and the all-BASIC arithmetic launch and tail slack. The readiness
arm also charges positive median singleton slack for a partial or downstream
cohort and lost capacity for choices outside the early cohort. An upstream
cohort can recover the first gap's 27 scalar slots once. The final ranking keeps
scalar lane units until the ranking is resolved. A previous cycle-rounded
variant allowed either depth to recover the gap and scheduled at 891–893 cycles.

| Unrounded ranking | Four measured results in solver order |
| --- | --- |
| FLOW and arithmetic reserve | 887, 887, 887, 888 |
| Add scalar readiness and upstream handoffs | 884, 886, 884, 885 |

All eight native tapes have the same 878-cycle whole-work floor. The readiness
model's first choice matched the original program byte for byte. Its third
choice was a distinct 884-cycle program. Both passed strict vendored upstream
validation and the frozen-layout frame check. These results establish a
measured difference from changing the ranking on this graph. The estimated
readiness charge remains a heuristic for other choices or native settings,
and the best measured results tie the existing record.

The decision record preserves all native choices, calibration costs, held-out
errors, handoff edges, model scores, deterministic solver consumption and tape
hashes. Each CP-SAT proposal used one worker and at most 0.0044 deterministic
units in the final ablation. [Decision record](connected-address-readiness-decision.json)

## Reproduce

Run the original selector's `collect` phase to populate
`artifacts/connected-address-selection`. With this branch's release extension,
run the following phases under the build-slot wrapper. The calibration journals
are resumable.

```sh
prior=artifacts/connected-address-selection
out=artifacts/connected-address-readiness
for phase in calibrate twins rank evaluate; do
  uv run python scripts/build_slot.py run --slot any-build \
    --who connected-address-readiness --purpose "address readiness $phase" --minutes 12 -- \
    uv run python -m scripts.research.connected_address_congestion "$phase" \
      --prior "$prior" --out "$out" --rank-model handoff
done
```

Use `--rank-model rounded` with `rank` and `evaluate` to replay the earlier
ablated score and the six timing-derived twins. Evaluation always checks the
supplied paired control, effective native options, scheduled dataflow and both
simulated layouts for each proposal.
