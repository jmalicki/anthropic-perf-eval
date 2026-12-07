# Reusing live vector expressions for address setup

Three affine broadcast replacements preserve the **883-cycle** result of the native reserve plan with scalar address CSE. They remove seven SSA operations after dead-code elimination, reduce LOAD issues from 1,655 to 1,652, and reduce peak scratch from 1,243 to 1,227 words. Applying the broader recipe set removes 13 SSA operations but increases makespan to 884. The compiler experiment is reproduced by a detached patch.

## Catalog on the live SSA graph

The input is the measured native reserve tape with the [scalar address CSE pass](https://github.com/jmalicki/anthropic-perf-eval/pull/410) enabled. Its SSA export contains 11,997 operations. The miner starts with live vector definitions that have a live use and an exclusive pure input producer, so a one-instruction replacement can remove at least one other operation. A vector operand must be issued completely before the target and remain live through its issue tick on the original schedule. Direct masked packet-select results are excluded as complete-vector operands. Counts account for explicit scheduler dependency and choice-mode dependency rows in the export.

The catalog covers **1,976 target vectors and 273,435 target–live operand incidences** across all phases and rounds, including 378 eligible address and branch targets. It checks aliases, XOR, add, subtract, multiply, AND, OR, left and right shifts, multiply-add, and vector select. Multiply-add uses a lookup for the already-available addend after fixing the two factors. Vector select matches each arm on the lanes and samples where its predicate selects that arm. The samples use seeds 123 and 9241 on the frozen seven-word and local eight-word header layouts with zero initial indices and generated 30-bit tree and input values.

| Outcome | Count |
|---|---:|
| Matching sample recipes | 26 |
| Targets with sample matches | 12 |
| Recipes proved equal by eight-lane bit-vector checks | 20 |
| Additional equalities from the existing two-bit path identity | 2 |
| Other sample matches not proved | 4 |

The Z3 checker uses 50,000 deterministic resource units per query and tries depths 3, 6, and 10. It treats memory reads and truncated terms as unconstrained values. An UNSAT result therefore proves the equality for the retained term slice without a header address equality. SAT or UNKNOWN at a cutoff provides no proof about full-kernel equivalence. Two dynamic matches are the existing inverse of `two-bit-path`: for Boolean lanes `a` and `b`, `select(a, select(b, 3, 2), b) = 2*a + b`. The current compiler already exposes both forms. The two apparent one-select substitutions in R2 and R14, and the R9 XOR and OR alternatives to addition, have no proof in this catalog and were excluded from emission.

The exclusivity filter deliberately leaves out coordinated substitutions that only pay when several targets stop sharing an old producer. The catalog also leaves out values that would need to remain live longer than on the input schedule. Candidate counts describe this graph and grammar.

## Native compiler controls

The experiment derives recipes from def-use order and exact scalar affine expressions over existing SSA inputs. If two broadcast scalars differ only by a constant modulo 2³², a retained vector broadcast plus or minus an already-defined lane-uniform constant gives the replacement. An optional FMA uses two existing vector constants whose product gives the delta, with zero and ±1 factors excluded. The matcher also supports distributing a scalar binary operation over two existing broadcasts. No new constant loads, broadcasts, address facts, or memory assumptions are required by these identities.

The matcher only replaces a broadcast with a scalar producer owned exclusively by that broadcast in the live graph. Proposed vector operands already have a downstream reader, and each replacement retains its destination. The compiler applies all eligible matches for each selected recipe class. Its deterministic reserve scheduler, input and address plan, and all other compiler settings are shared across the five arms. Neither the search nor the matcher uses round or group IDs. SSA and engine totals are measured after compilation and sharing.

| Arm | Rewrites | Cycles | SSA ops | ALU | VALU | LOAD | FLOW | STORE | Arithmetic lanes | Peak scratch |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Matched control | 0 | 883 | 11,997 | 10,457 | 5,271 | 1,655 | 861 | 95 | 52,625 | 1,243 |
| All recipes | 6 | 884 | 11,984 | 10,418 | 5,275 | 1,649 | 861 | 95 | 52,618 | 1,208 |
| Binary only | 3 | 883 | 11,990 | 10,461 | 5,270 | 1,652 | 861 | 95 | 52,621 | 1,227 |
| FMA only | 4 | 883 | 11,989 | 10,445 | 5,272 | 1,651 | 861 | 95 | 52,621 | 1,255 |
| Two exclusive scalar operations | 1 | 883 | 11,994 | 10,471 | 5,269 | 1,655 | 860 | 95 | 52,623 | 1,218 |

The binary-only replacements reuse a live broadcast with a step of three in R5 and a live broadcast with a step of two in R9. The last arm applies only when a second scalar arithmetic producer also becomes dead. Its sole match is the R9 replacement. The all-recipes arm also derives three setup offsets in R3 from already available broadcasts and products of existing constants. The recipes reduce total arithmetic work and change the engine mix. The six-rewrite arm still takes an extra cycle after native scheduling.

Every measured tape passed symbolic native-to-SSA replay and both layouts in simulation. The binary-only and all-recipes tapes also passed frozen strict grading and the frame report. The full temporal SSA checker compared all 512 output words and the memory frame on both layouts and proved all four variants equal to the control without a Z3 query.

## Reproduction

Use an isolated checkout at `6febad70f3fa94a2e24af1e29f3b8112b5525282`, the exact address-CSE revision, and apply [compiler.patch](compiler.patch). Build the patched extension in release mode under a build slot. Use [the pinned 883 plan](../../studies/stage1-graded-883-plan.json) from the repository containing this report. From the historical checkout, run the scripts in this directory by absolute path. The native run belongs in a build slot and the bit-vector checks belong in S.

```sh
PYTHONPATH=. uv run python /path/to/native.py /path/to/stage1-graded-883-plan.json /path/to/output control recipe binary-only fma-only multi-scalar
PYTHONPATH=. uv run python /path/to/catalog.py /path/to/output/control.ssa.json /path/to/output/catalog.json --targets all --include-select
PYTHONPATH=. uv run python /path/to/prove.py /path/to/output/control.ssa.json /path/to/output/catalog.json /path/to/output/proven.json
scripts/check_upstream.sh --strict --kernel /path/to/output/binary-only.kernel.json
```

The compact instruction-list SHA-256 of the matched control is `2261e748017e846b967e74a3fb980325aeaec93b312baff3809828001f871e01`. The binary-only tape hashes to `15e603c34d76d87a5a0fb30c355d55367fc29e472be9c439b8e4d8cb2283b148`.
