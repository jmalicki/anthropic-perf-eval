# CP-SAT choice for native packet banks

`--packet-grandchild-cpsat-choice` proposes checked reload allocations and
shared children before native lowering. The explicit reload cap bounds the
tested allocation catalogue, and every allocation covers the same grandchild
sites as the ordinary allocation. The selector models the shared child route.
Fixed plans can also select a dedicated child bank.

The native allocator constructs a palette for each considered cap. A child
is eligible when the matcher finds its packet arms, both assigned windows have
an available base when the child issues, and both have a checked lease with an
exact covering restore. A child literal requires its palette.

The fixed native SSA supplies the baseline engine work for each palette,
including shared reload and discard address setup. A child replaces the scalar
XOR arms with one vector XOR, shares a routing selector, and adds sixteen stores
and a reload. CP-SAT prices these changes jointly against scalar ALU, combined
arithmetic, LOAD, STORE and FLOW capacity. It minimizes projected issue pressure,
then arithmetic work, then favors the seed's sites on ties.

## Unrestricted policy and measured selection

The unrestricted solve can choose more children and more source-order routing
overlap than the seed. It supplies its best projected choice and a profile
optimized for each remaining child count. These profiles give the compiler
different resource tradeoffs to evaluate. They are a shortlist of exact plans,
and the projection alone cannot certify a schedule or a scratch allocation.

The normal Python compiler entry point evaluates the seed and each distinct
profile with the requested scheduler and allocator. A scratch-budget or
contiguous-window allocation failure records a refusal for that exact reload
cap and child set under those settings.
The compiler considers the remaining profiles without changing their bounds.
It returns the fastest allocated schedule among the trials and keeps the seed
on ties. A different compiler error surfaces to the caller. A full CP-SAT
build spends its configured solver budget separately on each trial.
Per-op shift constraints and solver certificates need the fixed winning
plan so their op IDs and certified graph match the actual build.

The schedule's `run_options.packet_bank_selection` records the exact trials,
allocation results, and winning settings. The enclosing run options contain
the fixed winning cap and sites so a replay uses only that plan. The native
binding's emit-only graph exposes the projected portfolio before trials.

## Measured graded portfolio

A 16-round, batch-256 graded build used the one-reload-bank 889 plan's access
layout and build options, before its final address-form specialization. The
selector produced profiles for zero through 32 children in 0.000011210
deterministic CP-SAT time. The allocator accepted the two-child seed and the
zero- and one-child profiles. It found no contiguous 14-word scratch window
for each of the 30 other tried plans. Those failures apply to the exact site
sets tested.

All three allocated profiles took 894 cycles. The compiler retained the seed
with 1,519 allocated scratch words. The recorded fixed choices reproduced
the instruction tape, and the winning tape passed symbolic dataflow and
reference simulation for seeds 123 and 9241.

## Optional seed envelope

Use `--packet-grandchild-cpsat-seed-bounded` with the selector to request the
earlier policy. It limits the child count and overlapping routing vectors in
source order to those of the seed. The intervals run from each child selector
to the parent bank route. This option applies one projected choice and sends
it through the usual compiler checks.

In the original bounded study, the graded 889 seed at stagger 10 supplied a
two-child envelope and 16 words of source-order overlap. Four palettes covered
the same 32 grandchild sites. The selector chose one reload window and child
sites `[6, 1]` and `[6, 2]`, yielding the 889-cycle, 1,429-word witness. That
kernel passed symbolic replay, both simulator layouts, and strict upstream
checks. Its fixed settings reproduced its instruction tape byte-for-byte.
