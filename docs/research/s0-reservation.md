# Reserving scratch word 0 (s0)

**Verdict: keep the reservation.** It costs one word for the whole run. On the graded
895 that word sits outside the binding constraint: at the peak, 3 assignable words are
already free and an extra vector needs 8. A time-bound release (zero only until its last
reader, then an ordinary word) is the right design if it is ever needed. It pays a whole
vector only when a peak holds a multiple of 8 scalars and overshoots by exactly the zero
word. One recorded plan did that (`nogood-capped0`, natural peak 1,537). Per-lane release
of partly consumed vectors frees hundreds of words at the same peak, so it comes first.

Measured on the graded 895 tape and its scheduler JSON
(`artifacts/abi-native/graded.{kernel,ssa}.json`, sha256 `44c955eca6bc8945…` and
`72c05dce74b4e37e…`; scheduler `git_sha` 95ff557d228e) and on the cached public tapes.
Reproduce the counts with
`python -m scripts.research.scratch_zero_uses <kernel.json> ...`.

## 1. What is reserved and where

| Place | Rule | origin/main |
|---|---|---|
| Machine | All 1,536 words start at 0, not only word 0 | `problem.py:108`, `upstream/tests/frozen_problem.py:108` |
| Emission | `reserve_zero_vreg()` makes a VReg with no producer, fixed at address 0; `ctx.c[0]` is that VReg, so every scalar constant 0 is s0 | `kernel_builder/ssa_emit.rs:288-293`, `emit_ssa.rs:196-211` |
| Dependencies, DCE | Reads of the zero VReg get no RAW edge | `emit_ssa.rs:1297-1298`, `1439`, `1511` |
| Allocator | `start_addr = 1`; addresses are `1..budget`, so 1,535 are assignable. The zero VReg is live over `[0, max_cycle]` and counted in `peak_live`, which is checked against 1,536. Vectors go on an 8-word grid from `start_addr` (1, 9, 17, …), so 191 grid slots plus a 7-word tail | `address_assign.rs:62-63`, `125-133`, `164`, `601-610`, `1004-1009` |
| Greedy, greedy-only pipeline | `effective_scratch_budget` = 1,535; the zero word is not in the greedy's live count | `tick_tock_ssa/mod.rs:45-58`, `930-932`; docs/SCRATCH_CEILING_DIAGNOSIS.md:28 |
| Greedy hint for CP-SAT | `scratch_size` = 1,536, one word more than the CP-SAT model and the allocator hold for assignable values (a hint that uses it is repaired or rejected later) | `tick_tock_ssa/mod.rs:1071`; docs/RELAXED_SCRATCH_REFERENCE.md:52-57 |
| CP-SAT scratch cumulative | `cpsat_scratch_budget` = 1,535 | `kernel_builder/config.rs:1886-1900`, `tick_tock_ssa/mod.rs:1708` |
| Pools model | `min(budget, 1,535)` for `8·max_v + max_s` | `pipeline/mod.rs:283-295`, `address_assign.rs:153-157` |
| Dataflow replay | Kernel side: an unwritten word reads as 0 (`_Replay.read`). SSA side: the one undefined VReg is the constant 0 | `verification/kernel_dataflow.py:240-242`, `302-305`, `396-401` |

The replay already models all of scratch as zero-initialised, and it checks each word's
writer. Reusing address 0 after its last zero read would need no change there. Reading a
zero after the word was overwritten would be reported as a mismatch.

## 2. Uses of s0 in the 895

There are 24 reads, all in the first 133 cycles. Nothing writes word 0. Words 1,533 to
1,535 are never written either.

| Role | Count | Cycles | Cost without a permanent zero |
|---|---:|---|---|
| `add_imm d, s0, K` (ConstChoice on flow) | 14 | 0–16 | None, if the source is any word not yet written at that cycle (scratch starts zero). This adds a lifetime: the word's first writer must issue in the same cycle or later (WAR, latency 0). Otherwise each costs a `const` on the load engine, which binds the floor. |
| `+ d, x, s0` copies (2 init address aliases; 8 R7 packet-lane transposes, `ssa_emit.rs:1806-1809`, `1887`) | 10 | 2–132 | None: `| d, x, x` is the same ALU op with no zero operand. |
| vector zero / `vbroadcast` of s0 / select / pause | 0 | — | — |
| *Proposed (W2, PR #241):* `vload d, s0` at cycle 0, reading the memory header (memory address 0) in one load instead of three dependent steps; worth about 55 idle head lanes (conditional floor 894 → 893) | 0 today | 0 | None in any option. At cycle 0 **every** scratch word is still 0, so any word can be the pointer: the 864 uses word 26, the 865 and 880 use s0. A cycle-0 reader is the earliest possible reader, so a time-bound release keeps it for free (WAR latency 0: even a write to the pointer word in cycle 0 is allowed). |

The other 2 `add_imm`s read word 481, a constant derived from another. With the copies
rewritten, the last zero read is at cycle 16, far before the liveness peak at cycles
639–642.

## 3. What one word buys

- **895 peak.** The model curve peaks at 1,533 words, counting the zero word, at cycles
  639, 640 and 642. No cycle reaches 1,534; 7 cycles reach ≥ 1,500. The allocator uses
  addresses 1 to 1,532 with no fragmentation (`scratch_words_used` 1,532), so 3 words are
  free, and 4 would be without the reservation. A vector needs 8, so **no extra vector and
  no expected cycle**.
- **Steps of 8.** In this allocator a new vector needs 8 free words. Releasing s0 turns
  `8V + S ≤ 1,535` into `≤ 1,536`. That adds a vector only when the peak holds `S ≡ 0
  (mod 8)` scalars; otherwise it adds one scalar. Vector-only peaks sit at `1 + 8V`
  (1,489, 1,497, 1,505, 1,513, …, docs/SCRATCH_CEILING_DIAGNOSIS.md:37-40). For those, 192
  vectors means 1,537 with the zero word, over budget, and 1,536 without it, which fits.
  The one recorded case is `nogood-capped0`: natural peak 1,537, 1,099 cycles at 1,536 under
  the pressure policy, 1,050 at ≥ 1,700 (SCRATCH_CEILING_DIAGNOSIS.md:47-51). The same doc
  gets 1,049 within 1,536 words another way (`--greedy-budget-force stall`), so even there
  the word was not the only route.
- **Lane slack dwarfs it (sampled from the 895 tape).** Count each word from its write to
  its last read before the next write. Then at most 1,102 words are live in any cycle. At
  cycles 639–642 it is 1,048–1,086, and the grid blocks those words touch total 1,384–1,416.
  Of the vectors the model holds live at cycle 640, 77 have fewer than 8 lanes still to be
  read. The `[def, last read]` whole-vector intervals therefore carry over 100 words of
  slack at the peak, against one word for s0. This is a sample of one tape, not a proof
  about any allocator.
- No recorded build is rejected by address assignment for 1 to 8 words. The R7 bank-site
  proposals all projected 1,533 (docs/studies/stage1-r7-bank-sites.md).

## 4. Middle options

**A. Zero until T, then an ordinary word.** This is what the 864 does, below. It needs:

- Emission: write the copies as `x | x`, so the remaining readers are only ConstChoice
  `add_imm` alternatives.
- Liveness: the zero VReg's interval is `[0, last zero read]` instead of `[0, max_cycle]`
  (`address_assign.rs:601-610`), where the last read is taken over **every** reader of the zero
  VReg, including a `vload` whose address operand is the zero (W2's header vload), not only
  `add_imm`.
- Allocator: `start_addr = 0`, with the zero as a fixed VReg at address 0 whose occupancy
  is bounded in time. The fixed-word accounting (`address_assign.rs:1299-1335`) is
  time-agnostic today.
- Budgets: 1,536 everywhere. The greedy counts the zero as a live-in word until its last
  reader is placed. CP-SAT adds one scratch interval `[0, end]`, with `end ≥ cycle` of
  every enforced `add_imm` literal, to the 8b cumulative.
- Replay: no change.

"No precedence constraints" stays true at the schedule level. The zero becomes a live-in
value with a lifetime, and the coupling moves into the scratch budget. Grid slots become
0, 8, …, so 192 slots tile scratch exactly. The CP-SAT model changes, so the model-identity
and determinism pins move. Any test that assumes `start_addr = 1` needs updating
(`address_assign.rs` tests).

**B. Permanent zero at an allocator-chosen address.** This gains nothing: it still holds
one word all the time, and the allocator does not need alignment for correctness
(docs/ALLOCATION_CONJECTURES.md:31). It is only useful as the general form of A, a zero
source at any never-yet-written word.

## 5. Public kernels (cached tapes)

| Kernel | Zero use | Writes to word 0 | Notes |
|---|---|---:|---|
| 880 | Words 0–7 never written: a permanent zero **vector** (112 `vselect` operands). s0 is also a **memory pointer** for the whole run: header `vload d, s0` at cycle 0, then 11 more `vload`s (to cycle 860) and 10 scalar `store`s (cycles 9–846) at memory address 0, which it reuses as memory scratch over the header; 9 `add_imm` from s0 (cycles 0–13) | 0 | Reserves 8 words, not 1; the late pointer uses need a zero until cycle 860; 107 words never written |
| 864 | Header `vload 326, 26` at cycle 0 uses word 26 (unwritten until cycle 850) as the pointer, not s0. `add_imm 0, 26, K` in the same cycle overwrites s0. 13 `add_imm` read word 26 as their zero; 0–7 then serve as an ordinary vector register (513 `multiply_add` operands) | 7 | Option A with an allocator-chosen zero word; only 4 `const` loads (ours: 49) |
| 865 | Header `vload 18, s0` at cycle 0; s0 never written; 27 `x + s0` copies and 5 `add_imm`, all by cycle 15 | 0 | Same as ours plus the header pointer; 172 words never written |
| 861 | Word 0 is an ordinary register | 101 | The cached tape has 61,904 bundles and control flow |

None of them is short of scratch: the highest addresses written are 1,436, 1,300 and
1,369, and the 861 writes up to 1,535.

The cycle-0 header pointer does not need a reserved word (the 864 shows it). A zero
**memory pointer used late**, as in the 880 (memory address 0 as spill space until cycle
860), would extend option A's zero lifetime to that last use. We do not use memory 0 that
way. Overwriting the header is legal on the graded contract (the frozen upstream harness
checks only final values; the 880 passes it), but not under the strong frame contract
(header and tree preserved), which our native kernels currently also pass. Whether native
kernels may use graded-only techniques is an open policy question with the user.

## 6. Trigger to revisit

Do A when a plan's natural peak, counting the zero word, is exactly 1,537 (or within 8
words over) after the last zero read, with `S ≡ 0 (mod 8)` scalars at the peak, and
per-lane release has not already absorbed it. The symptom is address assignment or the
budget check rejecting a plan by 1 word, or a vector-only peak step of 1,537. Expected
gain: one vector at such a peak, and 0 cycles on the 895.
