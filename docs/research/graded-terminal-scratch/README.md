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
