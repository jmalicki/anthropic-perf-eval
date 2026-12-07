# Partial terminal scratch selection on the 883 plan

The graded plan already stages the three node fields of each shallow record. The terminal scratch selector now accepts a standalone packed record with this geometry as well as the legacy shallow packet. It reads the actual staged scalar fields and replaces eight packet VLOADs per selected group. Each selected group uses the ordinary child field in the following round, so its R15 strided-select site is removed. Other groups retain their original readout.

The baseline recompiles to the pinned 883-cycle digest. The physical tests preserve the Values result, the header and Tree, and the tested extra-room frame on both ABIs. Each admitted arm also passes native dataflow replay and 16 seeded full-u32 cases per ABI. For every selected cohort, both ABIs exercised all 16 parent-to-child edges.

| Groups | FMA leaves per group | Physical cycles | R14 VLOADs retired | All LOAD slots | FLOW slots | Added arithmetic lanes |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Original | 0 | 883 | 0 | 1,655 | 861 | 0 |
| 0–1 | 0 | 914 | 16 | 1,639 | 895 | 176 |
| 0–1 | 12 | 930 | 16 | 1,639 | 871 | 380 |
| 30–31 | 0 | 946 | 16 | 1,639 | 895 | 176 |
| 0–2 | 12 | 935 | 24 | 1,631 | 876 | 468 |
| 0–3 | 8 | 949 | 32 | 1,623 | 897 | 424 |
| 0–3 | 12 | 933 | 32 | 1,623 | 881 | 556 |
| 28–31 | 8 | 944 | 32 | 1,623 | 897 | 424 |
| 28–31 | 12 | 929 | 32 | 1,623 | 881 | 556 |

Arithmetic lanes count one per ALU slot and eight per VALU slot. All measured arms keep 95 STORE slots, 21 literal LOADs, and one scalar LOAD. The three-group arm with three FMA leaves reached a scratch placement failure under both tested in-flight settings. The matched baseline at either setting produces the same 883-cycle tape.

Two groups already retire 16 of the original semantic LOADs. The lower-FLOW test for those groups saves 24 FLOW slots relative to the all-select lowering and adds 204 arithmetic lanes. Its 871 FLOW slots alone require at least 11 further retirements to fit 860 cycles with the same issued operations. The test does not include the hypothetical dual-bank reloads.

Run with the native release extension through a build slot.

```sh
PYTHONPATH=. python -m scripts.build_slot run --slot any-build --who graded-terminal-scratch --purpose "measure native terminal scratch selection" --minutes 8 -- python docs/research/graded-terminal-scratch/measure.py
PYTHONPATH=. python -m scripts.build_slot run --slot any-build --who graded-terminal-scratch-fma --purpose "measure all-FMA terminal leaves" --minutes 8 -- python docs/research/graded-terminal-scratch/measure.py --max-fma
```

[Matched receipts](receipt.json) · [Prior legacy shallow-packet study](../r14-shared-packet-table.md) · [Pinned graded plan](../../studies/stage1-graded-883-plan.json)

## Early store banks and terminal scratch selection on the same full program

Using compiler revision `1db82057`, we compiled the [888-cycle plan](../../studies/stage1-graded-888-plan.json) with each combination of two existing choices. The early bank choice enables the original 32 grandchild sites and twelve child sites. The terminal choice replaces the last four groups' round-14 packet gathers with the existing scratch selector and twelve FMA leaves per group. All four arms use the same input program, other passes, and greedy scheduler settings. In this plan the banks route selected fields. The full four-pointer representation of the public 861 is a separate choice.

| Early banks | Terminal provider | Greedy cycles | R14 gathers | LOAD | STORE | FLOW | Arithmetic lanes | Pooled arithmetic floor | Peak scratch |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Off | Gathers | 907 | 256 | 1,621 | 63 | 860 | 54,066 | 902 | 1,349 |
| On | Gathers | 888 | 256 | 1,672 | 1,279 | 860 | 52,999 | 884 | 1,501 |
| Off | Scratch | 958 | 224 | 1,589 | 63 | 880 | 54,622 | 911 | 1,284 |
| On | Scratch | 952 | 224 | 1,640 | 1,279 | 880 | 53,555 | 893 | 1,472 |

Early routing saves 1,067 arithmetic lanes in either terminal arm, in exchange for 51 LOAD and 1,216 STORE issues. The terminal rewrite has the same instruction-work delta with either early representation. It frees 32 LOADs and costs 556 arithmetic lanes and 20 FLOW issues. With both choices enabled, hitting 860 requires retiring at least 1,955 arithmetic lanes and 20 FLOW issues even before accounting for dependencies. These are separate capacity requirements for the issued operations. Repacking alone cannot meet them. A different late-node producer or a representation that also eliminates the downstream address work would change the comparison.

The original banked tape reproduced its pinned digest. Each arm passed physical-to-SSA checking and sixteen full input replays on each header layout, checking all final Values and the protected frame. Both scratch arms exercised all sixteen parent-to-child edges per layout. The [receipt](joint-banks.json) records the instruction digests and engine counts. From the repository root, the driver writes the four tapes and the comparison to the given directory.

```sh
PYTHONPATH=. python docs/research/graded-terminal-scratch/joint_banks.py "$STUDY_DIR/tapes"
```

### Fixed-instruction CP-SAT rescheduling

For each tape we kept the emitted instruction forms and scratch addresses and constructed the union of physical memory dependencies for the two supported header layouts. The original calendar supplies a feasible upper bound. All four retimings use one worker, the source calendar as the hint, and a requested budget of eight deterministic units.

Two-sided capacity windows give an independent lower bound. For a proposed horizon, the checker derives each instruction's earliest issue and latest issue from the precedence graph. If a vector instruction's whole issue window fits inside an interval, it must consume one of the six VALU slots per tick there. Each row below contains one more compulsory instruction than the interval can accommodate.

| Early banks | Terminal provider | Excluded horizon | Inclusive tick interval | Compulsory VALU issues | VALU slots | Certified lower bound |
|---|---|---:|---:|---:|---:|---:|
| Off | Gathers | 906 | 214–717 | 3,025 | 3,024 | 907 |
| On | Gathers | 887 | 181–643 | 2,779 | 2,778 | 888 |
| Off | Scratch | 956 | 25–892 | 5,209 | 5,208 | 957 |
| On | Scratch | 951 | 417–886 | 2,821 | 2,820 | 952 |

With the ordinary one-sided floor, CP-SAT returned 888/887, 952/950, 907/905 and 958/954 (incumbent/bound, in the order banked gathers, banked scratch, unbanked gathers, unbanked scratch). The corresponding consumed deterministic times were 8.667, 13.537, 8.636 and 10.694. The solver can overshoot its requested deterministic budget. Enabling the existing two-sided window bound on the 888 graph changed the solver result to **888/888, zero branches, 0.010839 deterministic units**, with the same original calendar as the hint. The one-sided run took 9,077 branches. The deterministic measurements cover solver work after external graph construction and window calculation. [Matched runs and verified tape digests](joint-retiming.json)

For the unbanked scratch arm, a separate certificate also excludes 957. At that horizon two VALU windows have four free slots apiece, and each has five instructions that can escape only to the right. The resulting precedence bounds force six FLOW issues into ticks 897–901, which have five slots. This proves the fourth physical optimum at 958. [Near-tight window rule, independent checker and certificate](https://github.com/jmalicki/anthropic-perf-eval/pull/860)

Across these four fixed physical graphs the optimum is 888. Changing the instruction set, scratch bindings or lowering changes the proof scope. The [wider native model](../../studies/dedicated-child-bank-888.md) can change instruction forms and scratch placement. On the banked scratch arm, a complete feasible assignment from the native model lowered to **921 cycles** (tape digest `89cba0b2936e6ca81db87d229d3caee4a068dc1225e96cba74edf582b5d96bac`). The source has 5,523 VALU and 9,371 ALU issues. The native tape uses 5,490 VALU and 9,635 ALU issues with fresh scratch placement. The 53,555 pooled lanes and LOAD, STORE, and FLOW counts match. Native lowering checked the supplied assignment, and the tape passed symbolic checking and frozen/local replay on seeds 123 and 9241. The 921 result is a feasible hint whose optimality remains open.

```sh
for tape in "$STUDY_DIR"/tapes/banks-?-terminal-?.json; do
  arm=${tape%.json}
  python -m scripts.reschedule_kernel "$tape" --both-headers --workers 1 --hint original \
    --cpsat-deterministic-time 8 --seeds 0 --save-kernel "$arm-retimed.json" --json "$arm-cpsat.json" -q
done
python -m scripts.reschedule_kernel "$STUDY_DIR/tapes/banks-1-terminal-0.json" \
  --both-headers --workers 1 --hint original --cpsat-deterministic-time 8 --cpsat-mandatory-window-floor \
  --seeds 0 --save-kernel "$STUDY_DIR/tapes/strong-retimed.json" --json "$STUDY_DIR/tapes/strong-cpsat.json" -q
PYTHONPATH=. python docs/research/graded-terminal-scratch/check_joint.py "$STUDY_DIR/tapes" \
  --solves --strengthened --output "$STUDY_DIR/verified.json"
```

The last command verifies the certificates against a fresh graph and checks the retimed programs against the reference and protected frame on both headers.
