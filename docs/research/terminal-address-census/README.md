# Terminal addresses and hash-tail reassociation

The 861 reference and the 887-cycle dual16 control both execute 256 terminal address FMA lanes in 32 VALU issues. Four full frozen7 replays bind every R9 and R10 node XOR to the addressed entry Tree word, using seeds 123 and 9241 for each tape. The reference uses a scalar R10 LOAD and computes true R9 parity before the FMA. Dual16 uses a VLOAD, keeps lazy hash parity and selects a biased FMA addend. The change from 864 to 855 in the opaque-address relaxation grants FMA results that the reference itself computes.

Let `B` be the tree base, `i_r` be the logical heap index in round `r`, `q=i_9-4*i_7-3` and `t=i_10-2*i_9-1`.

| Issued path | Reference on frozen7 | Dual16 |
|---|---|---|
| R9 start | `(1029+q)-(1022-4*i_7)=i_9+4` | `(B+1535+4*i_7)+(-1539+q)=B+i_9-7` |
| R9 address arithmetic | 72 scalar and 23 vector subtract issues | 32 vector add issues |
| R9 palette | 96 VSELECT issues | 96 VSELECT issues |
| R9 demanded payload | Lane 3 | Lane 7 |
| R10 parity projection | 8 scalar and 31 vector AND issues | 128 scalar and 16 vector AND issues |
| R10 FMA | `2*A9+t` | `2*A9+select(1-t,8-B,9-B)` |
| R10 bias select | None | 32 VSELECT issues |
| R10 demanded load | Scalar LOAD | VLOAD lane 7 |

The reference R9 subtract uses the loaded round-7 coordinate observed in the [loaded-pointer census](../loaded-pointer-cohorts/README.md). The R9 and R10 payloads in both tapes reach from their original Tree locations. The closest logical R9 parent and R10 child are 512 words apart, so an eight-word load cannot cover both without a changed memory representation. The guarded terminal study already recovers the direct parity FMA with a different lane on each ABI. [Dual16 coordinate rewrite](https://github.com/jmalicki/anthropic-perf-eval/blob/975b8a45/docs/research/dual16-terminal-coordinate/README.md)

## Matching the reference's hash dependency

Let `A` be the last R9 hash FMA and `K` the final XOR constant. The reference obtains the true hash as `(A ^ K) ^ (A >> 16)`. Dual16 computes `L=A ^ (A >> 16)` for lazy parity and `L ^ K` as a separate true-state restore. The original dual16 lane has exactly two users of `L`, the old parity mask and the restore. The restore feeds the following raw-node XOR. After the guarded address rewrite binds parity to the true state, the lazy XOR becomes sole-use. Moving the mask to its input gives two paths from `A`, one to the right shift and one to the mask XOR. The second XOR still computes the same word. Both programs retain the shift, mask, two XORs, parity and terminal FMA.

The prototype recognizes whole scratch definition versions across mixed ALU/VALU issue groups. It requires the rotated inner output to have only the outer XOR as reader, verifies that the right shift reads the same `A`, and accepts scalar constants or broadcasts of constants as masks. A vector inner issue rotates only if all eight outputs participate. The pass preserves all original definitions, result consumers and issue widths, introducing no copies. The original dual16 tape matches zero lanes with its lazy-parity reader in place. The pass matches 256 lanes across 151 outer issues on each guarded arm. The normal pooled allocator may subsequently rebalance engine placement.

The terminal latency test extracts native shift, XOR, parity, address FMA, load and payload-mix issues for one native group per distinct issue mix. Entering operands outside each extraction are ready, and surrounding scratch liveness and schedule are outside the model. Each CP-SAT arm uses one worker, seed zero and 0.5 deterministic seconds. All 33 solves close at their optimum in under 0.002 deterministic seconds each. Total consumed deterministic time for original, forced and open was 0.00464, 0.00727 and 0.00794 seconds. Nine mixes change from 11 ticks to 10 when forced, and the open model chooses the rotation. Two ALU-heavy mixes stay at 11 and the open model keeps the original dependency. The gain sits in a real source dependence while whole-program scheduling remains a separate question.

| Guarded dual16 body before dispatch | Original #710 | Forced reassociation |
|---|---:|---:|
| Pooled ordinal cycles, both ABIs | 894 | 894 |
| ALU | 10,568 | 10,536 |
| VALU | 5,193 | 5,197 |
| LOAD | 1,715 | 1,715 |
| FLOW | 828 | 828 |
| STORE | 541 | 541 |
| ALU + 8 × VALU | 52,112 | 52,112 |
| Peak live scratch words after pooled placement | 1,349 | 1,366 |

Whole-program forced rotation leaves each specialized body at 894 and increases live scratch at the calibrated placement. The shared 170-bundle prefix has no free FLOW port. The composition coissues the ALU test at tick 1 and inserts one conditional branch at the end of that prefix. The resulting image runs in 895 cycles on all nine seeds on each ABI, against 894 for the original guarded tape and 887 for the unguarded control. Both rotated paths cost 52,113 arithmetic lanes, 1,715 LOADs and 541 STOREs, with 829 FLOW issues on ABI7 or 830 on ABI8. The initial greedy scratch allocation needed an area-first ordering to fit under the guard's reserved word. The unchanged ordinal proposal policy then recolored and retimed it under the checked memory frontier while reserving one scratch word for dispatch. The guarded run accounts for any inserted branch and rejoin issues.

A reusable SSA choice can start from the binary XOR machinery in `transform/critical_path.rs`. Match the exact same-SSA shift operand and XOR value, require no other holder or reader of the inner XOR and keep the outer result's identity. Offer the original and the rotated operand dependencies over the same ops. Reject or charge any copy for vector-group lane incompatibility and maintain peak liveness in selection. The existing gather-XOR rule recognizes a different pattern. The final-output prototype in `scripts/research/endpoint_fill.py` recognizes a shift-tail association for a physical store slice. This calibration supplies a terminal gather consumer and a matched pressure comparison.

## Reproduce

Run from the repository root. The external reference file is the local pinned artifact from the loaded-pointer census. The native file is the checked pooled dual16 archive.

```sh
export PYTHONPATH=.:docs/research/loaded-pointer-cohorts:docs/research/packet-recoding-proof
TAPE=docs/research/interleaved-pooled-retiming/dual16-887.json.gz
python -O docs/research/terminal-address-census/audit.py /path/to/861.kernel.json "$TAPE"
```

Use the same three helper checkouts and environment documented in the guarded dual16 study for the physical and CP runs. Set `DUAL16_GUARD` to the directory containing `rewrite.py`, `receipt.json`, and `guarded-894.json.gz` from exact revision `975b8a454f018900b642fe54ea38bb4e7a869203`. The physical run authenticates their archived bytes, independently replays the guarded 894 control on both ABIs, and verifies the reconstructed 887 control and its metadata against the same pinned receipt. An optional `--control-tape` accepts the prior ordinal kernel only if it matches that trusted record and passes fresh Machine replay. Put the guarded study's interleaved-pooled-retiming and scatter-alias-retiming directories and the compact-frontier source-frame directory on `PYTHONPATH`. The first command uses the shared solver slot.

```sh
python scripts/build_slot.py run --slot S --who terminal-xor-census \
  --purpose 'matched terminal XOR DAG controls' --minutes 8 -- \
  python docs/research/terminal-address-census/replay.py "$DUAL16_GUARD/rewrite.py" "$TAPE"
python docs/research/terminal-address-census/replay.py "$DUAL16_GUARD/rewrite.py" "$TAPE" --out "$OUT"
```

[Reduced CP receipt](mechanism-receipt.json) · [Physical replay receipt](physical-receipt.json) · [Guarded rotated tape](guarded-895.json.gz)
