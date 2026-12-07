# Schedule shared constant producers together

The existing vector constant pass chooses one fixed recipe for each of nine uniform words. Its choice variant only offers a derivation when all supporting values already have their own live broadcasts. The shared DAG option builds a portfolio across an entire startup region and lets one native solve decide which recipes and intermediate instructions to issue.

For each width, the pass finds exact words in live SSA producers. It enumerates direct recipes and paths with one newly computed arithmetic helper. Each helper must serve at least two distinct requested words. The portfolio retains up to four helper values per width, ranked by distinct target count. Each value has one canonical helper expression and each target retains independent final opcodes. Later targets can also use exact earlier SSA outputs. The supported arithmetic is wrapping addition, subtraction and multiplication, bitwise XOR, AND and OR, and left and right shifts. The independent encoding alternatives remain available. The synthesized one root, when needed, costs one physical comparison.

A helper is an ordinary native producer guarded by the disjunction of the alternatives that read it. When two targets choose it, there is one physical issue and one live scratch interval through both uses. When neither chooses it, there is no issue or allocated result. Scalar and vector producers use their respective ports. The pass checks every incoming scalar constant recipe before relying on its tag. It keeps the earlier mandatory scratch and memory effects, shared CSE definitions, shift choices, eligible broadcast elimination and named constant dependencies. [Native materialization parent](https://github.com/jmalicki/anthropic-perf-eval/pull/785)

A literal-backed vector broadcast can keep its original issue path or derive the vector from an existing exact vector value. When the scalar of an exclusive broadcast has only LOAD and FLOW encodings, the pass can put both scalar and vector operations in the original arm, add the other literal port as a fallback arm, and let a derivation omit both original operations. The hint's selected literal port defines the original arm. A scalar with another reader, a named constant-encoding use, an explicit choice restriction or more complex encodings retains its original producer. Forced literal modes also retain the original pseudo-constant. Forced ALU mode excludes the new vector arithmetic recipes.

## Paid controls

Each reduced fixture stores the exact words to addresses 29 and 31. Whole-memory replay checks three unrelated input images for every arm. The warm case has independent original arithmetic chains for the two targets. The cold control has nearer explicit literal operands and one scalar ALU slot per tick. The forced shared arm selects one helper and consumer recipes that depend only on existing entry literals and that helper. The materialized program contains that producer exactly once.

| Case | Mode | Cycles / bound | ALU issues | Total issues | Deterministic work |
| --- | --- | ---: | ---: | ---: | ---: |
| Warm | Original | 5 / 5 | 4 | 12 | 0.0001770294 |
| Warm | Forced shared | 4 / 4 | 3 | 11 | 0.0000207249 |
| Warm | Open | 3 / 3 | 1 | 10 | 0.0086791289 |
| Cold | Original | 4 / 4 | 2 | 10 | 0.0006980969 |
| Cold | Forced shared | 5 / 5 | 3 | 11 | 0.0000409602 |
| Cold | Open | 3 / 3 | 1 | 10 | 0.0051375014 |

All six solves use one worker, seed 0 and a requested 0.25 deterministic units. The open solutions select other mixtures. The forced warm result measures the effect of the shared intermediate. The forced cold result shows when the extra shared issue delays a consumer.

The ordinary height-4, batch-16, three-round calibration proves a native makespan of 53 cycles with and without the option. Each emitted tape runs in 55 cycles including its two pause bundles. Both pass native all-input dataflow and reference and frame replay on both ABI layouts. On the reconciled
parent, the matched arms consumed 0.0812168 and 0.226291 deterministic
units. Excluding the two pause instructions, the open arm issues two
fewer ALU operations, two more LOADs and one more FLOW operation. Its
VALU and STORE counts match the original arm.

## Full 883 control

The full graded plan with the default shifts and no separate Boolean FMA offers admits two groups. One offers direct vector arithmetic to supply 4. The other can replace the literal LOAD/FLOW and VBROADCAST of 16,896 with the exact vector operation `33 << 9`, using the earlier SSA vectors. The original and open calendars both return **883 / 880** at requested deterministic time 4. They consume 4.00109 and 4.00016 units respectively. The open solution chooses the original implementation in both groups. The physical tapes are byte-identical at ordered instruction SHA-256 `4e516339101725ec6fa7b4a3c2cc04078d66dafed8fa561fd97e6b31813f612b`. Each issues 10,471 ALU, 5,273 VALU, 1,655 LOAD, 861 FLOW and 95 STORE, including the LOAD of 16,896 at tick 4. Complete symbolic memory checks and eight reference and frame replays pass. [Fixed-calendar reference witness](https://github.com/jmalicki/anthropic-perf-eval/pull/791)

A separate forced check fixes the 16,896 derivation, the other group to its original arm, the original binary encoding decisions and body clocks at or after tick 24. With the horizon fixed to 883, CP-SAT finds a feasible assignment at 0.0121642 deterministic units. Native replay checks all 71,181 coordinates against the exact open model, SHA-256 `b9d2468095b39b7cbc5a2c3633b88a0b44627476955c3f27705f2e02a896de89`, then lowers the shift at tick 5. The result issues 1,654 LOADs. ALU, VALU, FLOW and STORE totals match the original. The complete symbolic memory check and eight full reference and frame replays pass. The forced tape's ordered instruction SHA-256 is `af83fcad8a18164812ee408ab629b8e57eab21fd1b3be6fb7acd67333437915b`.

On merged main at `32c03f3c`, the native backend exported the same full
open model byte-for-byte. It checked all 71,181 coordinates of the archived
forced assignment and emitted the same 883-cycle tape. The new build also
reproduced all six reduced solver rows and both 53-cycle calibration results.
Symbolic lowering and eight reference and frame replays of each compiled tape
passed on the two ABI layouts. The transitive-order test from the parent now
also exercises the shared-DAG offer path.

## Reproduce

Build the native extension with local OR-Tools available. Run the reduced model tests under solver slot S.

```sh
uv run --locked python -m scripts.build_slot run --slot S --who constant-dag \
  --purpose 'Compare native shared constant producers' --minutes 5 -- \
  cargo test --manifest-path scheduler_rs/Cargo.toml --locked --features cpsat \
  constant_dag -- --include-ignored --nocapture --test-threads=1
```

The normal compiler option is `--cpsat-shared-constant-dag`. It defaults off. The ordinary calibration uses `--rounds 3 --forest-height 4 --batch-size 16 --no-valu-shift --cpsat-deterministic-time 0.25 --cpsat-workers 1 --cpsat-random-seed 0 --cpsat-symmetry-rows none --cpsat-objective makespan`.
