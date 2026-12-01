# Independent warm fragment compilation

These programs are built from the semantic interfaces below using native scalar, vector, load and flow instructions. The generator and CP-SAT model consume no donor tape, instruction identifiers, timing, or score. The warm semantic interface came from the reducer, and its fixed-DAG result was disclosed before the warm run.

All runs use VLEN 8 and the same 1,536-word hardware scratch limit. The full issue profile is 12/6/2/2/1 and the half profile is 6/3/1/1/1 in ALU/VALU/LOAD/STORE/FLOW order. Instructions read old scratch and commit at the end of their bundle. Cycles start at the first bundle with the declared inputs ready and end when every live-out has committed.

## Warm four-packet comparison

The logical lanes are the four even lanes of the originating group, in order. Scratch starts with four u32 states `S[i]`, four Boolean predicates `B[i]`, and four pointers `P[i]`. Every pointer names a readable eight-word window in immutable memory. Offsets 0, 1, and 2 contain the left child, right child, and parent word. The other five words can have arbitrary values. Windows can overlap or alias. The observable scratch results for each lane are `X[i] = S[i] ^ mem[P[i]+2]` and `C[i] = mem[P[i]+B[i]]`. Scratch outside the ports is dead. The benchmark charges four packet loads, XORs, and child selection. The setup that produced the pointers, states, bits, and packet contents is outside this boundary.

| Program | Full cycles (CP lower bound) | Full issues | Half cycles (CP lower bound) | Half issues |
| --- | ---: | --- | ---: | --- |
| Original donor encodings, retimed | 5 (5) | 4/0/4/0/1 | 5 (5) | 4/0/4/0/1 |
| Generated, with scalar FLOW selection forced | 5 (5) | 4/0/4/0/4 | 5 (5) | 4/0/4/0/4 |
| Generated, with both scalar select forms | **4 (4)** | 10/0/4/0/2 | **5 (5)** | 4/0/4/0/4 |

The donor calendar bound is for its fixed nine-instruction dependency graph. The generated bound is for four native packet loads and per-lane typed choices. A per-lane FLOW `select` can immediately consume a packet. Given the Boolean proof, the ALU lowering `left + B * (right - left)` is exact modulo 2³². At full capacity, the solver used arithmetic on early packets and FLOW selects on later packets, bypassing the requirement to finish preparing all lanes of a vector select together. Its full-capacity schedule issues more instructions and finishes one cycle earlier. At half capacity, the fourth packet load and a dependent output already take five cycles, which the all-FLOW selection attains. The reproduced compiler operation is a **demanded-lane select choice** that exposes independent scalar selects and an arithmetic alternative for Boolean predicates.

The direct comparison was replayed under free placement and three stride-two conventions. A free placement uses distinct virtual blocks. A second placement writes the donor's actual stride-two input and output ports, with no moves, adapters, or changes to the calendar. The donor's internal packet slot layout and source scratch hazards do not govern the new program under these ports and dead-frame semantics. A third placement gives every port a distinct seven-word scratch span with stride two, reserves address zero, and fits within 39 addresses by recycling words after their last reads. The matched compact variant pins both programs to exactly the same addresses for all five ABI ports within that budget. Its 39-word donor layout consists of a 15-word packet and state block, separate eight-word predicate and child blocks, and the pointers and XOR outputs interleaved within the final eight-word block. The source's 39 distinct touched words give a matching lower bound on injective compaction. Changed donor aliasing and lifetime reuse could use a different capacity. The generated program can reuse address zero in this pinned arrangement because no operation reads the architectural zero.

| Generated layout | Full extent / touched / peak live | Half extent / touched / peak live |
| --- | --- | --- |
| Donor's exact port addresses, new internal allocation | 921 / 56 / 18 | 921 / 52 / 14 |
| Compact, five distinct stride-two ports, 39-word cap | 39 / 33 / 18 | 39 / 28 / 14 |
| Matched compact addresses, 39-word cap | 39 / 34 / 18 | 39 / 28 / 14 |

Extent is largest physically touched address plus one, touched counts distinct physical words across execution, and peak live counts needed values at bundle boundaries including live-ins and live-outs. Peak live excludes the dead tails of packet loads. The placement still includes every physically written tail word for overwrite checks. A failed compact placement applies to the fixed issued calendar offered to the allocator.

Each chosen program passed 4,096 independent simulator replays per profile, covering all predicate patterns and disjoint, identical, and overlapping packet windows. One fixture with predicates `[0,1,0,1]` returns `X=[2894254683,4065978975,1586864003,178658454]` and `C=[1654615998,1739178872,1537810351,3246154361]`. The JSON output includes its full input records.

## Warm D5→D6 bank route

Scratch starts with eight independent u32 deferred hash words `H` and two eight-word vectors of child values `L` and `R` in the required XOR encoding. Each lane produces `X[i] = H[i] ^ ((H[i]&1) ? R[i] : L[i])`. The live-in vectors are supplied warm, and parity extraction, constant materialization and selection are charged. The route offers either a native `vselect` or FMA with a delta vector that can be computed while materializing the parity mask.

The separate handoff form adds a ready scalar bank origin `B` and ready eight-word cover vector `Q`. Given a valid selected memory window, it writes `Q` into the eight words starting at `B-1+(H[0]&1)`. It exposes both the scratch result and the final memory image. All other memory words must retain their entry values. Neither case reads memory. No initial bank construction, child-word construction, or cover-word construction is charged.

| Program | Full cycles (CP lower bound) | Full issues | Half cycles (CP lower bound) | Half issues |
| --- | ---: | --- | ---: | --- |
| Scratch route | 5 (5) | 8/4/1/0/0 | 5 (5) | 0/5/1/0/0 |
| Scratch route and direct cover | 5 (5) | 10/4/1/1/1 | 5 (5) | 2/5/1/1/1 |

These are bounds and witnesses for the semantic preparation above. The bank reducer exposes derived setup and can leave other temporary memory words changed, so the direct-cover full-frame result has no timing comparison against that donor. Each witness passed 4,096 simulator replays per profile with both outcomes of the first predicate. The seeded XOR output is `[1523507630,519745115,2778763220,150364465,2211480134,3727430228,267237683,15272317]`.

## Reproduction

Run from the repository root with OR-Tools installed.

```sh
python -m scripts.research.blind_reduced_kernel --benchmark warm-packet --scratch-budget 39 --workers 1 --cases 4096 --emit-program
python -m scripts.research.blind_reduced_kernel --benchmark bank-handoff --workers 1 --cases 4096
python -m pytest -q tests/test_blind_reduced_kernel.py
```

Use `--stride-two` for a fixed canonical set of five strided ports. The Python entry point also accepts a caller-pinned layout via `warm_layout`. To reproduce the matched compact addresses, pass `layout=warm_layout(pointer=31, state=8, predicate=15, parent_xor=32, child=23)` and `scratch_budget=39` to `run`. Layout is applied after issue solving. Reproduce the FLOW-only warm ablation by fixing each `child_0` through `child_3` to `select` through the Python entry point's `final_forms` argument.

The solver models readiness by scratch word, chooses instruction alternatives jointly with resource calendars, and omits unneeded producer choices. The allocator and simulator separately check physical scratch, resources, memory footprint, and semantic outputs. Bounds are for the listed lowering families. Issue counts and scratch statistics describe individual witnesses. A parallel solve can return a different program with the same optimal cycle count.
