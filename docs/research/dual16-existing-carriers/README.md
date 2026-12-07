# Reusing existing R7 address operands

The dual16 887-cycle tape issues 52,120 arithmetic lanes, 1,715 LOAD,
860 FLOW and 541 STORE. It has 620 pooled arithmetic lane slots left at
879 if issue dates are completely free. Its fixed scalar count leaves
52 ALU slots and its FLOW count leaves 19 slots. These are totals, so
they do not establish a shorter calendar.

All 32 R7 groups use one final multiply-add to form the exact D7 VLOAD
pointer. The same value supplies the R9 address add. Sixteen groups
use a second multiply-add to form the high anchor, and the other
sixteen use a VSELECT of two bank reloads. With the original encodings,
if `A` is the earlier anchor, the exact pointer is
`P7 = A − 4*(2*b5 + b6)`. Each of the two branch bits decides between
independent tree words.

## Existing operand search

The checker records every scratch word version in 48 complete executions per
ABI. It requires all four bit combinations to occur in every lane. For each
R7 lane it checks every original word definition that precedes the final
address issue, including overwritten versions. It treats independent scalar
retention and repacking as free. The scan considers:

- An exact replacement for the final pointer, including its actual later
  use by R9.
- An independent exact replacement for the selected high anchor.
- A scalar word that can supply the full two-bit displacement after an
  arbitrary uniform wrapping affine map. The addend of that map could be
  incorporated into the earlier anchor for free in this test.

There are no candidates in any category on either header. The scan checks
8,865,280 pairs of lane and prior word version on each ABI. Each rejected
pair has a concrete counterexample among the input executions. A proposed
operand must be the same static producer across inputs. The test does not
search combinations of different dynamic operands or schedules moving a
later producer before the address issue. [Dual16 receipt](r7-receipt.json)

The optimistic retirement credit of one free combined digit would have
been one eight-lane high-anchor FMA at each of sixteen groups. The actual
graph has zero such groups. The earlier [paid extra anchors](../dual16-anchor-supply/README.md)
removed 66 lanes and ran in 889 cycles. The [complete-pointer
oracle](../r7-setup-closure/README.md) credits up to 416 lanes including
otherwise private address helpers and optimistic bank retirement. Even
that grant leaves 52,120 − 416 = 51,704 lanes, 104 above 860 capacity,
before paying for the replacement. It does not exclude 879.

## Bypassing the low parity word

All 256 normalized low-bit words are used only by the final address
FMA. A true fusion with their producer could therefore remove up to
256 arithmetic lanes, before changing any bank or address setup.
A direct FMA with the entire lazy D6 output cannot realize that fusion. For one controlled D6 tree node, prepare original programs
with lazy outputs 76, 78 and 77. The depth-6 node is after the earlier
decision, so this change holds the high anchor constant. Every lane
physically makes the same pointer for 76 and 78, and that pointer minus
four for 77. Each changed tree word remains within the benchmark
generator's 30-bit range. Both machines produce all expected final Values and
preserve the protected frame in each case.

An affine dependence on the entire hash word would therefore require
`2*c = 0 (mod 2^32)` and `c = -4 (mod 2^32)`. More generally the
nonzero slope allowed by the first constraint is `2^31`, so a
nontrivial displacement between any two in-bounds words cannot use
this lowering. This leaves explicit predicates, wider expression
graphs and different memory representations open. The earlier
[paired sibling carrier](../r7-sibling-carrier/README.md) and
[late-observer variants](../r7-sibling-carrier/late-observer.md) price
changes in that latter class. They cover different operands and are
already more expensive in their matched controls.

```sh
PYTHONPATH=. python docs/research/dual16-existing-carriers/measure.py
```

## Startup arithmetic on the packed 880

This experiment rewrites the [published packed physical
880](../packed-pooled-880/README.md) and regenerates its schedule and
allocation. It is a diagnostic machine-tape pass, with no change to the
ordinary native compiler or its inputs. The packed 880 tape has exactly
two arithmetic instructions with a partially live vector result. They are issued together at tick 1.
Their only consumed lanes add the same product of the header round
count and height to the Indices and Values bases. The replacement
computes the product once in scalar scratch and adds each base.
It needs three ALU issues in place of two VALU issues, removes 13
arithmetic lanes (52,622 → 52,609), and leaves LOAD, FLOW and STORE
counts unchanged. The matcher uses reaching scratch definitions. It
rejects overlap between any operand and a source-bundle write, so the
added bundles still read the original operand versions. The serial
construction's complete memory is symbolically equal to the packed
source on both headers.

The old 879-cycle price certificate remains valid for the transformed
instructions. Its priced arithmetic interval starts at tick 3. Removing
two VALU issues at tick 1 changes the total but cannot guarantee lower
demand in that interval. With arbitrary scratch names, no main-memory
ordering and independent binary lane clocks, the new graph still
needs 52,517 priced units against capacity 52,512. Retaining the
memory ordering gives 52,530. Retaining both scratch and memory
ordering gives 52,534. These are three checked lower bounds on the
changed graph. They do not use the old instruction identities as a
certificate for the new program.

The stock pooled allocator rebuilt the changed instructions at
**880 cycles** with 983 live scratch words and 145,981 checked
reaching reads. No clocks from another program were imported.
The new tape preserves the complete written-address set and final
values from the original on each ABI. For these changed operations
and the checked scalarization family, the 879 bound and 880
witness close the makespan. The win is lower arithmetic at the same
cycles, with stronger evidence about where arithmetic has to
disappear to affect 879. [Executable 880 tape](sparse-880.json.gz) ·
[Packed receipt](sparse-fma-receipt.json)

```sh
PYTHONPATH=. python docs/research/dual16-existing-carriers/sparse_fma.py /tmp/sparse-fma-placement
```
