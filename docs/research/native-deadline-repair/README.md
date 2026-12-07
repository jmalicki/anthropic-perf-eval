# LOAD and FLOW pressure in a native H126 repair

The [verified 127-cycle native incumbent](../native-load-order-repair/README.md) has a LOAD and FLOW obstruction when its active issue clocks stay within one tick of their incumbent dates. At H126, source timing propagation and saturated resource windows force **46 FLOW issues into ticks 13–57**, with room for 45. The same certificate holds with only 140 of the 1,412 issue clocks restricted to that radius and the incumbent's implementation choices fixed.

The independent checker first closes guarded source timing differences within the selected implementation. It then propagates saturated cumulative windows through the source rows. Fifty LOAD saturation steps and eight FLOW steps lead to the overload. All counted optional issues have presence determined by the selected implementation or a source singleton. [Exact timing and capacity receipt](timing.json.gz)

| H126 neighborhood or ablation | Solver outcome |
|---|---|
| Fixed incumbent implementations, radius 1 | Infeasible in presolve |
| Open implementations, radius 1 around incumbent active issues | Infeasible in presolve |
| Radius 1 with LOAD capacity removed | Feasible in the relaxation |
| Radius 1 with FLOW capacity and matching no-overlap removed | Feasible in the relaxation |
| Radius 1 with VALU capacity removed | Infeasible |
| Radius 1 with scratch capacity removed | Infeasible |
| Fixed incumbent implementations, radii 2, 4, and 8 | Unknown at one deterministic unit each |

The relaxation checks isolate LOAD and FLOW as a coupled obstruction in the one-tick neighborhood. Separately, retaining just the incumbent's chosen per-lane VALU order gives a 127 bound from timing differences. Retaining LOAD plus FLOW lane orders or ALU plus FLOW lane orders also gives that bound. The full source allows changes to those orders.

The targeted repair used the LOAD-relaxed assignment as a soft hint and reinstated all native constraints. It widened the 140 supporting clocks to four ticks on either side of the incumbent and kept the one-tick radius for other active clocks. CP-SAT proved that wider neighborhood infeasible. Simple timing and saturation propagation stabilizes there, leaving the cause of this second infeasibility unresolved. Native H126 with unrestricted issue dates remains open.

The principal radius series consumed 3.001260353 deterministic units. The recorded ablations consumed 0.086500365 units. LOAD-relaxed hint generation and the subsequent full repair together consumed 0.066417522 units. The [budget receipt](budget.json) charges the repeated ablation and presolve checks, giving 3.240679204 total. All CP-SAT runs used one worker and seed 0. The timing certificate uses no solver.

## Reproduce

Run from the repository root in the project Python environment. Use the shared solver lease for the solver commands. Each command takes the complete source assignment and derives the target from its makespan.

```sh
export PYTHONPATH=packages/cpsat_lab:.
study=docs/research/native-deadline-repair
source_model=docs/research/late-bit-affine-join/open.pb.gz
incumbent=docs/research/native-load-order-repair/assignments.json.gz
python "$study/diagnose.py" "$source_model" "$incumbent"
python "$study/repair.py" "$source_model" "$incumbent"
python "$study/ablation.py" "$source_model" "$incumbent"
python "$study/targeted.py" "$source_model" "$incumbent"
```

[Radius runs](radius.jsonl) · [Resource ablations](ablation.jsonl) · [Targeted repair](targeted.jsonl)
