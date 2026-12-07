# Native packet layout selection from ordinary input

On height 10, batch 256 and 16 rounds, the ordinary cached kernel takes
1,108 cycles. Adding the existing affine-address rewrite to the best linked
record layout takes 962 cycles.
The selector compares physically allocated calendars under the same native
greedy policy, with the ordinary emission as its first arm. Setup, memory
effects, and resolved issue bindings are included. Only the winning emission
uses the caller's final CP-SAT budget. A scratch allocation failure rejects
that trial and records the failure without exporting a diagnostic artifact.

The native packet-family emitter checks complete sibling visits, two- and
three-level descendant bands, full-width LOAD spans, and the shared Index
lease. The compiler separately checks which affine address carries each
layout allows. The full winner links D3 to D5 and D5 to the subsequent raw
gather, using runtime Tree and Index bases on both ABIs. It needs no
per-group plan, record coordinates, donor calendar, or bank ordinal.
The experiment searches child-first tables for all eligible groups, with or
without the existing bank rewrite and cleanup passes. Arbitrary record
layouts, per-group mixtures, and simultaneous scheduling across emissions
remain outside this experiment.

| Full emission | Cycles | Arithmetic lanes | LOAD | STORE | FLOW |
| --- | ---: | ---: | ---: | ---: | ---: |
| Ordinary shallow cache | 1108 | 56,792 | 2,131 | 32 | 723 |
| Three-level D5–D7 record | 999 | 57,316 | 1,649 | 60 | 851 |
| Same record, discovered bank | 987 | 56,363 | 1,683 | 1,084 | 851 |
| Linked siblings and descendants, discovered bank | 973 | 55,309 | 1,685 | 1,087 | 659 |
| Linked records with bank and cleanup | 968 | 55,258 | 1,656 | 1,087 | 654 |
| Linked records with early affine addresses | 962 | 54,780 | 1,661 | 1,087 | 751 |
| Typed pressure-planned control | 886 | 52,859 | 1,671 | 1,279 | 844 |

The 999 and 987 controls explicitly request 32 groups, depth 5's three-level
native packet family, and child-first records. The 987 control also runs
packet-grandchild-bank. It discovers all 32 bank sites after the record
exists. On ordinary gathers the transform finds zero structural matches.
The record saves 482 LOAD issues while arithmetic rises by 524 lanes.
Adding the bank costs 1,024 STOREs and 34 LOADs relative to the plain record
and retires 953 net arithmetic lanes.

The phase census binds every physical issue, including scalarized vector
lanes, to its native SSA owner. From 1108 to 886, branch arithmetic falls
by 2,544 lanes, the largest net tagged reduction. Branch multiply_add falls
from 384 to 66 issues while parity-AND work remains 3,584 lanes. The XOR
phase falls by 1,870 lanes while tree-access arithmetic rises by 592.
D6/R7 together save 1,341 arithmetic lanes and 469 LOADs and add 1,216 STOREs
and 127 FLOWs. D8 gives back 549 lanes. The ordinary three-level table
reduces LOAD demand while all 384 branch multiply_adds remain. Linking the
tables and raw pointer lowers this to 192. The remaining 126 branch FMAs
above the typed tape are all in the cold prefixes of the two sibling visits.
They occupy R1 (32), R2 (30), R12 (32), and R13 (32). The two retained raw
pointer-update rounds R8 and R9 match the typed tape exactly in this phase.
Running the affine packet-address pass before logical operands are lowered
finds all 32 terminal-sibling sites at R14, removes the 64 R12/R13 branch
FMAs, and replaces their early address work with 96 FLOW selections. R1/R2
rank still serves the first sibling-to-descendant link when the early pass
runs. The late installation of the proved address aliases makes the R3
address legal for a subsequent late matcher. Standalone fused-load-window
proves 96 sites and trades 96 vector XORs for 768 scalar XORs. It stays at
1108. Standalone two-bit-path saves 504 lanes, adds 128 FLOW issues, and
runs at 1115.

For h7/b256/r8, ordinary takes 596 cycles and the isolated three-level bank
takes 647. The automatic portfolio chooses sibling plus descendant records
without the bank, at 526. Two bank compositions are refused by the real
1,536-word allocator. With full Index output, an independent h4/b32/r5 build
keeps the original 98-cycle tape because none of the proposed Index leases
is legal.

The separate late matcher discovers exactly 32 R3 sites after the carried
addresses are installed. Applying existing address form b to those sites
retires 64 more branch FMAs and 512 net lanes from the affine 962 arm. It
adds 96 FLOW issues and raises the allocated peak from 1,459 to 1,491 words.
Its schedule takes 966 cycles. Existing form e keeps the rank, raises peak
to 1,499 and takes 963 cycles. The late diagnostic uses the current SSA
site census and no donor dates.

The affine 962 tape has 5,598 physical VALU issues, for a fixed-binding
capacity floor of 933 cycles. At the same requested two-unit budget, the
automatic and ordinary emitters return 962/915 and 1108/1087 respectively,
consuming 2.00208 and 2.00101 deterministic units. The 968 control without
the early affine pass returns 968/923 at 2.00273 deterministic units.
The 973 linked control without cleanup returns 973/924 at 2.00074
deterministic units. These native bounds allow binding changes within each
model. The separate 886 typed control uses another native model. Its
independently verified 882 bound is scoped to that model.

## Reproduction

Build the CP-SAT-enabled native module and put it and the checkout root on
PYTHONPATH. Run generate_ssa_kernel.py with --index-form mirrored
--select-bit-source path --merge-hash-stages --cached-select bits-flow
--execution-contract graded --memory-contract frame-preserving
--greedy-priority wavefront --greedy-barriers none --greedy-groups-in-flight 32
--greedy-stagger-cycles 9 --greedy-load-priority final-last
--pressure-inflation-threshold 0.95 --greedy-split-shift --use-greedy
--auto-packet-band. Omit the automatic flag for the ordinary control.

For the explicit three-level controls omit the automatic flag and add
--packet-groups 32 --packet-levels 3 --packet-layout child-first.
Add --transform packet-grandchild-bank for the bank. For the linked-bank
arm also add --shallow-packet-groups 32 32 --deep-pointer-mode window-flow
--packet-address-flow-bias --packet-address-reuse-prefix 0 0 0 0 0 32 0 0 32 0 0 0 0 0 0 0.
For matched search omit --use-greedy and add --cpsat-deterministic-time 2
--cpsat-workers 1 --cpsat-random-seed 0 --cpsat-probing-level 0
--cpsat-objective makespan --cpsat-makespan-rows floor --cpsat-greedy-bounds
policy-only --cpsat-split-shift-hint. The typed control is the exact compiler
entry witness documented in docs/research/native-arm-pressure at local
revision 01f6d4543bc1bfcb45fbe54efd72a2329a93c7cf. The ordinary arms
reproduce independently. To include the historical typed row in the census,
provide its archived artifacts.

Use --output-json and --save-kernel to produce ssa.json and kernel.json in
each arm's own directory. Pass those directories to census.py with --output
to reproduce counts, symbolic checks and physical replay. The existing
compact-child-record/induction.py script, run without --compact, independently
checks the ordinary 1108, linked 973, automatic 968, affine 962, and typed 886 ordered
SSAs against the reference recurrence. It covers 4,096 lane-rounds and
531,968 possible path histories per ABI, with symbolic node and input words.
It rejects protected-frame writes that change the final contents and unknown
address terms. Separate physical replays cover both ABIs on seeds 123 and
9241, with symbolic physical-to-SSA verification for both layouts.
