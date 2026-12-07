# Preserving packet data across a scratch-pressure peak

The seven-field program can retain its raw Tree data in 1,536 scratch words, with **zero raw payload reconstructions**. This removes 176 scalar XORs and 58 LOAD issues from the previous physical program. Deterministic compaction of the new program takes 1,761 cycles. The previous program takes 1,594. [Seven-field control](README.md)

| Whole program | ALU | VALU | LOAD | FLOW | STORE | ALU + 8 VALU |
|---|---:|---:|---:|---:|---:|---:|
| Recover 22 raw packs from packet memory | 10,705 | 5,158 | 1,789 | 923 | 1,714 | 51,969 |
| Preserve raw data, recover 14 addresses | 10,529 | 5,158 | 1,731 | 886 | 1,713 | 51,793 |

## Fixed-date capacity certificate

Each original restore reads two separately managed quantities. The eight-word data vector equals the original Tree contents. Its scalar address equals the header's Tree base plus a known offset. Keeping either quantity alive costs scratch. The 36 recoverable data vectors have proven copies in packet memory, with a known XOR mask per word. Recovering an address requires one FLOW add-immediate once the common Tree base is present.

At the original issue dates, the live count peaks at 1,574 words. The checker follows each source scratch definition and its last use outside its restore. For each overloaded half-tick it computes the relief from removing eligible data and address uses. Every overloaded half-tick yields the same coefficients. The strongest right-hand side gives **8P + A ≥ 38**, where P counts recovered data packs among the 36 and A counts recovered addresses among the 42. This cover grants free scratch for recovery temporaries and relaxes contiguous register placement.

With only P available, CP-SAT proves a minimum of five packs. With only A available, it proves a minimum of 38 addresses. Minimizing P and then A gives zero packs and 38 addresses. Each run used one worker, a 0.1 deterministic-unit limit and 0.00000001 measured deterministic units. The 78 source identities and exact objective bounds are recorded in [the cut receipt](restore-cut.json).

## Changing which values cross the phase boundary

1. **Check existing memory first.** At the final restore of Tree words 375 through 382, all eight destination words still have their original identities. The restore can disappear. At offsets 367 through 374, only the first word needs restoring. A scalar STORE suffices. Both proofs check incoming memory and source data on both ABIs, including overlapping writes in the same bundle. These changes reduce the peak to 1,558.
2. **Postpone pure producers.** The scheduler moves arithmetic, selects, immediate address operations and literal loads toward their users in available engine slots. Every original memory access stays at its source tick. A separate trace checks each scratch operand's reaching issue and lane, including simultaneous reads and writes. Moving 8,487 pure issues reduces the peak to 1,399.
3. **Choose what to recreate.** Fourteen restore addresses are recreated at their uses, with two LOADs for the shared Tree base. The raw data stays in scratch. This gives a 1,385-word logical peak. Contiguous vector registers still constrain physical placement. The existing allocator fits the complete program in 1,536 words and an independent trace verifies all 147,211 physical scratch reads. Fourteen is a constructive upper bound for the tested allocator and source order.

Both protected-memory proofs pass, as do all complete output comparisons on seeds 1, 67, 123 and 9241 with each original Machine. The code and measurements apply to the pinned whole program. The reusable scheduling decision is to price a value, its address and any already-equivalent destination separately before choosing a spill or a recomputation. [Physical replay](phase-replay.json)

The unchanged arithmetic graph still exceeds 860 × 60 by 193 lanes. Even granting all 64 midpoint calculations for free leaves 129 lanes to remove upstream. The physical program also exceeds the 860-cycle budget by 26 FLOW issues and 11 LOADs. Moving issues or changing register colors alone cannot cross those counting bounds.

Run the two checks from the repository root. The physical replay uses deterministic, solver-free passes. The cover script needs the project environment with OR-Tools.

```sh
export PYTHONPATH=.:docs/research/scatter-packet-consumers:docs/research/native-lease:docs/research/ssa-gather-fields:docs/research/d7-edge-readout:scripts/research
python docs/research/temporal-seven-field/phase_replay.py
python docs/research/temporal-seven-field/restore_cut.py
```
