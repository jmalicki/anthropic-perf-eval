# Relating vector startup demand to instruction selection

A 14-tick compiler startup calendar issues 125 ALU instructions and 72 VALU instructions. Its 701 arithmetic lanes exceed the weighted requirement of 691 at a makespan of 882. Under the incumbent's mode choices, the complete kernel must issue 5,273 vector instructions. The 865 middle ticks can issue only 5,190, and the last three ticks can accommodate at most eight compulsory vector issues. This instruction mix therefore requires at least 75 startup vector issues. The 701-lane example misses by three. The [source-bound replay](startup-service.md) verifies all 195,642 constraints in the 14-tick startup projection. Feasibility through tick 881 remains open. The [complete original 883 hint and the two 882 projected calendars](README.md) have 69 startup vector issues and 904 vector-to-scalar shifts.

## What the weighted formulation exposed at the root

With makespan at most 882, the width-14 weighted inequality changed the root domain of total compulsory prefix work from [0, 5807] to [691, 5807]. The reported domains of all 12,027 original issue clocks and all 30,528 scalar-lane clocks were identical in the two arms. Adding a request for at most 690 prefix lanes made the candidate INFEASIBLE at the root in 0.00000013 deterministic units. The aligned reference stopped at the root unresolved in 0.443567 units. Both arms contained the same exact startup indicators. This isolates the aggregate deduction the row makes visible and the lack of individual clock pruning in this probe. [Paired root receipts](weighted-service-root.json)

## An inequality for the original optimizer

Let `S` count original vector-to-scalar instruction choices. Each shift trades one compulsory VALU issue for eight ALU issues. The compiler model needs exactly `6177 − S` compulsory VALU issues. Let `V` count the compulsory VALU issues actually scheduled in ticks 0–13. Let `D` be the previously certified upper allowance for compulsory arithmetic lanes in ticks 879–881, based on actual store placements. Finally, `K` counts the 128 distinct optional vector issues certified to lie entirely in ticks 14–878 when selected. The middle can serve six vector instructions per tick. Every complete schedule at makespan ≤882 therefore satisfies

```text
8(S + V − K) + D ≥ 8 × (6177 − 5190) = 7896.
```

Because `D ≤ 64`, this implies `S + V ≥ 979 + K`. At `V = 72`, at least 907 shifts are necessary even if no optional issue is selected and the drain earns all 64 lanes. Moving three more vector instructions to ALU is a necessary change *if those 72 vector starts are kept* and the old shift count is 904. This bound leaves the identities of the shifted instructions open. It does not establish that three extra shifts suffice.

The [emitter](vector_service.py) checks the original source and exact weighted model digests, counts the original compulsory vector intervals, and checks their negative guards algebraically against the source shift-count equality. It checks the original VALU capacity and verifies that each charged choice in the inherited width-14 inequality adds one distinct optional VALU issue. It reuses all 400 relevant existing prefix indicators. One integer count, its equality and the guarded vector inequality are the only additions to the weighted model. The 883 incumbent has a value of 69 for the new variable and keeps its original choices. [Construction receipt](vector-service.json)

In the full root probe at makespan ≤882 and at most 72 startup vector issues, the baseline allowed 885–918 total shifts. The vector inequality raised that range to **907–918**. It removed 22 of the 34 reported shift counts while preserving all original decisions. Both probes stopped at the root with zero branches and consumed 0.658488 and 0.657676 deterministic units respectively. [Matched root diagnostic](vector-service-root.json)

With the width-14 service artifact from the [weighted study](README.md), reproduce the construction and proof checks from the repository root. The optional diagnostic compares the same model and vector definitions with and without the last inequality under identical bounds of 882 cycles and 72 startup vectors.

```sh
study=docs/research/native-proof-strength
export PYTHONPATH=packages/cpsat_lab:.
python "$study/vector_service.py" "$study/native-control.pb.gz" "$scratch/service.pb"
python -m pytest -q tests/test_native_vector_prefix.py
python -m scripts.build_slot run --slot S --who vector-root --purpose 'project total shifts at V<=72' \
  --minutes 8 -- python "$study/vector_service.py" "$study/native-control.pb.gz" "$scratch/service.pb" --diagnose --budget 2
```
