# Can both hash branches absorb the shared XOR?

The answer for the public 880 kernel's merged hash stages 2 and 3 is no, even if both FMAs may change both coefficients. An eight-bit certificate rules out the rewrite with an additional XOR mask and additive bias after the branches reconverge. A separate 32-bit check rules out four three-operation encodings of the preceding stages 0 and 1. These are exclusions for particular instruction families. They give no lower bound on other representations or kernel schedules.

## Target in machine code

Let `p = 4097*v + C0`, `x = p XOR (p >> 19)`, and `b = x XOR C1`. The merged stages return

```text
F(x) = (33*b + C2 + C3) XOR (16896*b + (C2 << 9)).
```

All word arithmetic wraps at 32 bits. The constants come from `problem.HASH_STAGES`. Stage 4 consumes this result as `9*F(x)+C4`. Testing a shared input and the recombined output allows errors in either FMA branch individually if the XOR cancels them.

A fresh capture of the documented, SHA-256-verified public builder has 880 bundles. Its issue-plan annotations match the captured slots by cycle, engine and opcode under `scripts.attribute_kernel_gap.reference_rows`. They identify 512 FMAs on each branch, and 392 VALU XORs plus 960 scalar ALU XORs for the stage-1 constant. The latter amount to 512 arithmetic equivalents before any rewrite. The shift and constant XOR both read `p`, so they can already run in parallel. Removing that XOR alone would free issue slots without shortening the logical dependency depth through this fork and join. The tested alternatives deliver zero of these equivalents. [Reference provenance and capture instructions](../REFERENCE_880_KERNEL.md)

The script matches the common input to both FMAs and checks their XOR consumer, coefficients and shared shift-XOR-mask ancestry in the symbolic machine trace. It found **4,096 distinct lane expressions in each capture**, equivalent to 512 eight-lane sites. The count uses distinct lane expressions after term interning. It is independent of the builder's round and group labels. [897 machine witness](897-witness/README.md)

## Finite certificates

Let `a,b,c,d,k,f` be arbitrary word constants, independent between slots. Test the candidate

```text
G(x) = ((a*x + b) XOR (c*x + d) XOR k) + f.
```

The shape with `k=f=0` is exactly two real machine FMAs and a word XOR. Allowing `k` and `f` enlarges the search. In particular, an additive bias can be compensated by changing the following affine addend. Reduction modulo a power of two commutes with all candidate operations and with the target downstream of `x`.

| Family | Low width | Inputs checked | Result |
|---|---:|---:|---|
| Free slopes, addends and output XOR mask, zero additive bias | 4 | All 16 | UNSAT |
| Free slopes, addends, output XOR mask and additive bias | 8 | All 256 | UNSAT |

The first 429 possible values of the first-round node XOR `v` already realize every low byte of `x`. All are legal even with the test generator's 30-bit bounds, by setting the root to zero. This also rules out a first-round exception based solely on those bounds. The proof concerns the generic expression and does not assume a distribution of nodes or values.

The later bounded instruction ledger closed the three-operation family even with an arbitrary odd-affine output decoder. A further check below allows an arbitrary XOR mask between the two-FMA reconvergence and the affine decoder. [Proof for all three-operation DAGs in the declared grammar](bounded-instruction-ledger.md)

## How many result bits does the consumer need?

The width changes the instruction-selection answer. Write the merged word as `F(x)`, where `x` is the unmasked shift-XOR. Its low ten bits equal `545*(x XOR 60) + 29` modulo 1024. This can be implemented with a mask XOR and one prepared-constant FMA. For any demanded width `w`, the same reasoning applies to `(a*y+b) XOR ((c*y+d) << s)` when `s >= w-1`. Only the top demanded bit can be set by the second branch. XOR with that bit equals addition modulo `2^w`, so the coefficients combine by ordinary modular arithmetic.

At eleven bits, there is **no** implementation of the form `h * (((a*x+b) XOR (c*x+d)) XOR k) + f` for any coefficients. Opposite output parities at zero and one force `h` odd. This includes paying for neither the extra mask nor the affine decoder in the cost model. The argument covers the full 32-bit output because reducing any proposed equality modulo 2048 preserves all the operations. The checker verifies that all 2,048 residues of the actual shift-XOR can occur with root zero and legal first-round inputs through 2,746.

Two checks agree. Exhaustive coefficient lifting over all input residues leaves 8,192 canonical candidates at ten bits and zero at eleven. The two branch slopes must have opposite parity and can be swapped. Complementing either branch or the mask complements the encoded output and is absorbable by the decoder. Toggling a coefficient's top bit toggles the output's top bit either on every input or on odd inputs. Both are odd-affine output changes at that width. Each lift restores every possible previous top bit before testing the next width. A separate Z3 check uses no coefficient symmetry and considers 48 legal residues. It solves for the inverse decoder, imposing `((a*x+b) XOR (c*x+d) XOR k) = u*F(x)+v` with odd `u`; every multiplication now has a known operand for each example.

The ordinary hash cannot use the ten-bit shortcut even if its only requested output were the next branch. With root zero, legal inputs 170 and 177 both have middle residue 292. Their final hash parities are respectively zero and one. A consumer would need a proof of narrow demand, or a separately costed implementation for its other observations. On the full 883-cycle canonical SSA export, all 4,096 lanes of the merged middle feed whole-word consumers. The backwards demand analysis found no eligible site among 12,288 live XOR lanes fed by an FMA. [Native SSA census and reproduction](hash-bit-demand.md) [Reproducer](../../scripts/research/hash_masked_fanout.py) · [Coefficient lift](../../scripts/research/hash_affine_families.py)

```sh
uv run python -m scripts.research.hash_masked_fanout
```

## Four omitted affine FMA shapes

The T1/T2 enumerator at `54995c8d:scripts/research/hash_fusion/shapes.py` skips every multiply-add with more than one constant operand. The form `m*x+b` usually requires both a multiply and an add if split, and the machine encodes it in one VALU slot with prepared constants. The earlier results therefore apply to the enumerated shapes and time limits. The earlier cross-stage report searches other boundaries; it does not check the reconverging pair above.

For T1, write `P(v) = (4097*v+C0) XOR ((4097*v+C0) >> 19) XOR C1`. With arbitrary 32-bit `m,b`, define `A(v)=m*v+b`. Each row below uses one affine FMA, one logical right shift and one XOR.

| Three-instruction output | Shift classes ruled out |
|---|---:|
| `A(v) XOR (A(v) >> s)` | 33/33 |
| `A(v XOR (v >> s))` | 33/33 |
| `v XOR (A(v) >> s)` | 33/33 |
| `A(v) XOR (v >> s)` | 33/33 |

For each row and shift class, Z3 checks all free coefficients against the same 19 legal 30-bit inputs. Every system is UNSAT. A contradiction on that subset excludes an all-input implementation. The frozen ISA returns zero for shifts of 32 or greater, covered by the final class. The result leaves other three-operation topologies, nonconstant shifts, alternative output representations and other opcodes open.

## An open six-operation suffix

A high-upside synthesis target begins at the already masked word and ends at the lazy full hash. The current suffix takes two affine FMAs, their XOR, one more affine FMA, a right shift and a final XOR. Seek an equivalent five-slot circuit, or four slots as a stretch. Search actual machine operations including a prepared-constant affine FMA and division, remainder or ceiling division by a nonzero constant. At sites where the branch is live, account for extracting it, the critical path to it and all full-word consumers. An output represented differently needs a costed conversion or a proved use by the consumer.

Finite-width tests now exclude several common-fold prefixes and any polynomial shifted branch in an all-word split fold with a low-bit-preserving unshifted branch. [Subsequent suffix certificates](hash-suffix-pruning.md)

One fewer arithmetic equivalent per group-round could remove 512 equivalents, or about 68 cycles of fully occupied arithmetic capacity. Two could remove 1,024 equivalents. The 880 program's 1,724 load issues alone require 862 cycles, so keeping its loads would limit the elapsed gain to 18 cycles. An 800-cycle target needs at least 124 fewer loads *as well as* sufficient arithmetic capacity. A lookup needing one scalar load per lane for each group-round would add 4,096 loads. A credible candidate must avoid that charge, respect the separate VALU capacity and pass all-word equivalence before scheduling. No shorter suffix has been demonstrated here.

## Stage 1 scope and reproduction

A compiler can apply these exclusions to an SSA match on the actual operator graph and constants, independently of round and group. Reuse requires both branch-input relations, their reconvergence and the specified output convention. A different mask, slope, domain restricted by other proven facts, or another consumer requires a new certificate. The scripts add no emission policy.

```sh
uv run python -m scripts.study_hash_fanout \
  --kernel docs/research/897-witness/kernel.json.gz \
  --kernel "$PUBLIC_CAPTURE"
```

Omit the public argument if the 880 capture is unavailable. Running without either kernel checks the finite certificates alone. One matching change in some other graph would still need exact input/output equivalence, resource charges for constants and a scheduled witness. [Machine definition](../../upstream/tests/frozen_problem.py)
