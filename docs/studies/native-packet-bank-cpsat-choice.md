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
different resource tradeoffs to evaluate. Native builds check the schedule
and scratch allocation for each exact plan on the shortlist.

The normal Python compiler entry point evaluates the seed and each distinct
profile with the requested scheduler and allocator. A scratch-budget or
contiguous-window allocation failure records a refusal for that exact reload
cap and child set under those settings. Speculative scratch refusals keep the
caller's existing diagnostic schedule intact. The compiler considers the remaining profiles without changing their bounds.
It returns the fastest allocated schedule among the trials and keeps the seed
on ties. A different compiler error surfaces to the caller. A full CP-SAT
build spends its configured solver budget separately on each trial.
Per-op shift constraints and solver certificates need the fixed winning
plan so their op IDs and certified graph match the actual build.

The schedule's `run_options.packet_bank_selection` records the exact trials,
allocation results, and winning settings. The enclosing run options contain
the fixed winning cap and sites so a replay uses only that plan. The native
binding's emit-only graph exposes the projected portfolio before trials.

## Measured portfolios

The 16-round, batch-256 graded experiment first resolved all 30 saved address
forms from the one-reload-bank 889 plan. The fixed control matched its saved
instruction and kernel digests. The selector produced profiles from zero
through 32 children in 0.000011210 deterministic CP-SAT time. It evaluated
33 distinct exact plans, including the seed.

| Children | Scratch allocation | Cycles |
| --- | --- | ---: |
| 2 (seed) | Allocated | 889 |
| 1 | Allocated | 889 |
| 0 | Allocated | 890 |
| 3–32 | No contiguous 14-word window for any of the 30 exact profiles tried | |

The compiler retained the tied seed with 1,429 peak live scratch words.
The winner matched the saved instruction digest and its fixed replay. Symbolic
dataflow, both simulator layouts, and the strict upstream checks passed.

Before the final address forms were resolved, all three allocated profiles on
the same access layout took 894 cycles. The allocator accepted the seed
and zero- and one-child profiles and reported the same 14-word refusal for
each of the other 30 tested plans.

An independent eight-round, batch-256 run capped at two reload banks allocated
all six profiles it tried. It retained the two-bank, two-child seed at 993
scheduled cycles. A one-bank, three-child profile took 1,029 cycles, and a
one-bank, four-child profile took 1,038 cycles. The recorded fixed choices
replayed the seed's instructions. [Eight-round fixture](../../tests/test_packet_grandchild_bank_sites.py)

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

## Reconciliation with the current compiler

The portfolio uses the fixed emitter for each palette, including mixed
register and memory payload routes and scalar-assembled pointer packs. Lease
validation starts at the first actual parent reader. The projection credits the raw child’s private scalar ADD copies.
When a later packet LOAD overwrites a source, the emitter can retain an ADD
or create a capture, reducing the projected saving. The measured trials
include these costs. A child with XOR arms also pays the selected vector XOR. Only the four-store-per-lane parent reuses the child's address
select. The other parents consume the route in the child itself, so the
source-order overlap projection charges one local issue position.

The unrestricted portfolio keeps trial graphs and schedules in private files.
To export a CP-SAT model, collect a window probe, replay solver coordinates
or request a deadlock dump, use the selected fixed cap and child sites. The
portfolio rejects these graph-specific diagnostics before starting discovery.
