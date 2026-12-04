# Sorted-lane channeling in the native CP-SAT model

The control is the full height-10, batch-256, 16-round [reserve plan](../studies/stage1-graded-883-plan.json), exported with free lanes, the pure makespan objective and the 883-cycle greedy hint. Its protobuf has 71,133 variables and 345,127 constraints. Instruction 901 at model index 884 is the round-zero vector XOR of load 89 (index 72) and broadcast 892 (index 875). Its result is read by the hash FMA with ID 933 at index 916.

- One bit `shift_884` controls nine unit intervals. The VALU interval at proto row 32198 uses `c884` when the bit is false. The eight ALU intervals at rows 32200 through 32214 use the respective `alu_c884_i` when it is true. They feed `cumul_valu` and `cumul_alu`, respectively. [Optional engine intervals and lane dependencies](../../scheduler_rs/src/cpsat_scheduler/model.rs)
- Sixteen rows require those eight lane clocks to follow both operands, including when the lanes are inactive. The issue clock has its own precedence, and `completion_c884` bounds the issue clock and every lane. The FMA at index 916 waits for that completion. The scratch end for input vector 137 also uses the completion clock. [Lane and completion definitions](../../scheduler_rs/src/cpsat_scheduler/op_times.rs)
- The result vector 1505 has an eight-word scratch interval beginning at `shifted_dest_start_884`. That start equals `c884` in VALU mode and is constrained to be no later than every lane. Its lifetime ends at `c916 + 1`. Rows 257775 and 257776 give the same size equality because the scheduler and the Rust interval builder both emit it. [Scratch intervals](../../scheduler_rs/src/cpsat_scheduler/model.rs)

The pinned Rust `cp_sat` dependency constructs fixed-size intervals by calling its general constructor with `end = start + size`. Its explicit interval-binding equation then reduces to `start - start = 0`. There are 42,914 such equations in the free export, including one before each interval above. The native solver log independently reports removing 42,914 trivial equations in presolve. That count measures model construction overhead. The optional intervals themselves continue to constrain the engines.

## Removing implied rows with sorted lanes

In both experiment arms add the same unconditional order `a0 <= ... <= a7`. A uniform lower bound on eight lane clocks follows from the same lower bound on lane 0. A completion bound on all lanes follows from the same bound on lane 7. The same proof covers inactive clocks because lane order is unconditional and each removed row has the same guard and bound as its retained witness. An active producer-to-consumer lane dependency compares two lane clocks, so the prototype keeps all such rows.

| Rows | Sorted | Sorted, compressed | Removed |
| --- | ---: | ---: | ---: |
| Uniform lane dependency | 61,024 | 7,628 | 53,396 |
| Lane-to-completion | 30,528 | 3,816 | 26,712 |
| Scratch-start-to-lane | 30,528 | 3,816 | 26,712 |
| All constraints | 371,839 | 265,019 | 106,820 |

The [prototype](../../scripts/research/lane_row_compression.py) verifies the unconditional lane-order chain and the exact retained row for every deletion. It removes a row only when its linear domain is one contiguous lower-bounded interval ending at `INT64_MAX`: sorted lanes do not preserve a domain with holes. For example, lane values `[0,1,1,1,1,1,1,1]` and a zero producer satisfy the lane-zero row with domain `{0} ∪ [2, INT64_MAX]` but violate the lane-one row. On the native protobuf identified below, the tightened checker finds exactly the same 106,820 deleted row indices as before (53,396 dependency, 26,712 completion, 26,712 scratch); that comparison does not depend on solver timing. Both sorted models admit identical clock and selector assignments, including inactive variables, with identical objective and resource intervals. The [small exhaustive check](../../tests/lane_row_compression_cases.py) exercises both mode values, differing guards, and an active per-lane dependency. A distinct question is whether sorting alone preserves a projected schedule from the original free model. The existing [lane-model proof](../CPSAT_LANE_MODEL.md) covers the implemented symmetric lane rows under its stated premises. This compression does not rely on those premises about real lane interchangeability and compares only models with identical sorting constraints.

## Matched solve

Both arms used OR-Tools 9.15.6755, one worker, seed 0, and a target of four deterministic units. Both returned `FEASIBLE` with the same complete 883-cycle hint as incumbent, global bound 880, zero conflicts, and solution fingerprint `f985dc208a5acdeb`.

| Arm | Presolved rows | Deterministic time | Branches | Integer propagations | LP iterations |
| --- | ---: | ---: | ---: | ---: | ---: |
| Sorted | 308,871 | 4.001883 | 8,910 | 8,056,880 | 18,689 |
| Sorted, compressed | 202,947 | 4.001103 | 9,122 | 8,012,729 | 18207 |

The compressed arm kept 70,549 presolved variables and removed about one third of the presolved rows. The solver made slightly fewer integer propagations and took more branches. The bound and incumbent stayed the same at this budget.

## Reproduce

Export the native 883 reserve plan as a binary CP-SAT protobuf with `CPSAT_EXPORT_MODEL`. For this control use the settings below along with the pinned plan's original build options and its incumbent address forms.

```python
options = plan["build_options"] | dict(
    rounds=16, batch_size=256, forest_height=10, use_greedy=False,
    enable_eliminate_vbroadcast=False, cpsat_split_shift_hint=True,
    cpsat_greedy_bounds="policy-only", cpsat_greedy_alap_slack="none",
    cpsat_symmetry_rows="none", cpsat_makespan_rows="floor",
    cpsat_objective="makespan", cpsat_deterministic_time=4,
    cpsat_time_limit=180, cpsat_workers=1, cpsat_interleave=True,
    cpsat_random_seed=0,
    address_forms={
        f"r3.g{i}": form for i, form in enumerate(plan["incumbent"]["address_encoding"])
    },
)
build_kernel_with_args(emission_plan=expand_plan(plan, 16, 32, 10), **options)
```

The export reports compiler revision `4ea2e53cb046`. The measured control protobuf SHA-256 is `2ba06456f1b1cc7217983e36f183c998bd617aa3e7bc210967681ce3330603a7`. This command creates both arms and compares them with the same one-worker deterministic budget per arm.

```sh
python -m scripts.research.lane_row_compression model.pb paired --deterministic-time 4
```

Both arms retain the same hint. The measured effects of row deletion can include changes to presolve, propagation and branching even though the feasible clock assignments are identical.
