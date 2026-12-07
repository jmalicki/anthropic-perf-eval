# Cancel the initial common XOR mask

The ordinary 950 compiler output has 614 more weighted arithmetic lanes
than the typed 886, including 496 in branch, 590 in XOR, and 256 in
load_data. Tree-access arithmetic is 747 lower, and setup and untagged
differences account for the balance. These phases are charged from actual
issue owners, so the XOR column alone includes work some plans move into
tree access.

The 256 extra load_data lanes all apply the final hash constant C5 to
incoming Values before their first root mix. The other arm has the same
mask. The cached emitter computes that arm as a scalar XOR followed by
a broadcast, while it XORs the Values arm with a broadcast C5 in VALU.
The first mixed word is unchanged by cancelling both copies of C5.
Later wrap-root users still need their original masked root. The frozen
861 traces agree on both seeds. At R0 all 256 inputs and roots are unmasked
and the root has one broadcast supplier. At R11 all 256 use the paired
masked values, with the roots reaching three VSELECT issues.

The native cancel-xor-masks transform matches both vector/vector masks
and a scalar XOR beneath a broadcast. It uses exact SSA identity for the
shared mask, then reuses or materializes the unmasked scalar's broadcast.
It requires a disposable intermediate, so a shared masked value keeps
its independent readers. It rejects explicit issue, trace, and conditional
dependency constraints. The whole-program totality check on both ABIs
prevents the removed data dependence from releasing a committed write
ahead of a possible trap. The rewrite does not change any memory access.
The automatic packet-band chooser retains the regular emission as an
alternative.

| Paid shape | Original | Explicit raw-root flag | Typed cancellation |
| --- | ---: | ---: | ---: |
| Height 10, batch 256, 16 rounds | 950 | 936 | 936 |
| Height 4, batch 24, 6 rounds | 96 | 95 | 95 |

The ordinary packet portfolio also chooses 936 from the unplanned canonical
input. Its previous 950 arm remains available.

Both full controls change weighted arithmetic from 53,473 to
53,225 by removing 32 vector masks and paying one extra root broadcast.
The native placement rebinds one constant from FLOW to LOAD. All 1,633
VLOADs, one scalar memory LOAD, and 1,087 STORE issues stay fixed.
Peak live scratch drops from 1,458 to 1,378 words. The arithmetic floor of 888
for those selected recipes already excludes 886, even with arbitrary
scalarization. No full CP-SAT calendar search is needed to reach that
conclusion.

Run the ordinary native command from ../ordinary-layout-gap/README.md
with --auto-packet-band for discovery and greedy placement. For a forced
control take the linked shared-sink emission from
../canonical-packet-mix/README.md and prepend --transform cancel-xor-masks
to its transforms. For the explicit flag comparison use --raw-root-groups
32 in place of the added transform. The reduced controls use height 4,
batch 24, six rounds, the same greedy settings and the ordinary cached
emission, with no separate packet layout. Use --raw-root-groups 3 for the
flag control.

reference.py checks the executed pinned 861 without archiving its tape.
The sibling studies' census.py and induction.py check native lowering,
the protected frame on both ABIs, and the exact native reference recurrence. The
Rust regression tests cover both factor shapes, unequal masks, and the
wrap with its still-observed masked root. A separate mutation supplies
an out-of-bounds memory address and retains the original graph.


## Matched small native proof

Height 3, batch 16, and two rounds gives an independent exact comparison.
Use the matched two-unit native options from the layout study, and keep
the 32-group wavefront policy and default stage-selection modes.

| Arm | Incumbent / native bound | Deterministic work |
| --- | ---: | ---: |
| Original | 28 / 28 | 0.0475998 |
| Forced cancellation | 27 / 27 | 0.0385516 |
| Staged open | 27 / 27 | 0.0385516 |
| Original with the already-raw root | 27 / 27 | 0.0385321 |
| Staged open with the already-raw root | 27 / 27 | 0.0385321 |

Use --transform cancel-xor-masks for the forced arm and --auto-xor-masks
for staged open. The selector screens both complete native emissions,
then spends its deterministic CP-SAT budget on the chosen one.
The separate original and forced solves each prove their own optimum, so
27 is also the minimum over the two supported emissions of this fixture.
The bound comes from those independent proofs. With --raw-root-groups 2
there are zero eligible sites, the staged selector uses the original,
and the lowered instructions match the original-only control exactly.
All five tape/source pairs pass symbolic replay and checks on both ABIs
and both sample seeds.
