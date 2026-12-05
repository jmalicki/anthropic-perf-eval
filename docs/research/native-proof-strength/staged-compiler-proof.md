# Finding and proving the optimum from the ordinary compiler hint

This experiment asks whether the scheduler can both find and prove the optimum on one invocation of the research driver. The inputs are the compiler's scheduling graph, its original hint, and one deterministic work budget. The driver never reads an archived optimal assignment. Each graph carries the original instruction choices, dependencies, resource limits, scratch constraints and objective throughout.

Two reusable compiler analyses supply different information.

- When two optional instruction groups jointly overload a short resource window, their selection bits imply a minimum span between two program clocks. The search model includes those affine consequences. [Optional resource windows](optional-windows.md)
- When a set of mandatory unit issues on one engine is released no earlier than `r` and due no later than `M − d`, capacity `c` implies `M ≥ r + d − 1 + ceil(n/c)`. The driver scans every engine with mandatory issues, using the source dependency graph, and retains the strongest bound. [Mandatory issue windows](mandatory-issue-window.md)

The **joint** arm puts both deductions in CP-SAT and solves the original makespan objective. The **staged** arm uses the certified bound as a stopping target while CP-SAT searches with the optional-group inequalities. If that search returns a feasible assignment meeting the bound, the driver replays the assignment on the original graph. With any remaining budget, it runs CP-SAT on the original objective with the certified floor and that newly found assignment as its hint. If the search already proved optimality, the driver skips the second solve. If the search exhausts its allowance, its incumbent and the strongest proved lower bound are reported separately.

Both arms start with the same compiler hint. One worker, the same seed, zero gap tolerances, and eight deterministic units apply to each pair. The staged arm charges the first solver's actual deterministic consumption against the second solver's allowance. Timing in the receipt covers CP-SAT work; the static certificate scan and witness replay are outside that measure. Every returned schedule passes replay on the original source model. [Driver](staged_compiler_proof.py) · [Machine-readable results](staged-compiler-proof.json)

## Results

| Compiler graph | Seed | Joint incumbent / bound | Staged incumbent / bound | Joint deterministic units | Staged deterministic units |
| --- | ---: | ---: | ---: | ---: | ---: |
| Five rounds, batch 32 | 0 | 80 / 79 | **79 / 79** | 8.000332 | **3.092584** |
| Five rounds, batch 32 | 1 | 134 / 79 | 134 / 79 | 8.000154 | 8.000087 |
| Three rounds, batch 16, sorted | 0 | 53 / 53 | 53 / 53 | 0.019888 | 0.019888 |
| Three rounds, batch 16, sorted | 1 | 53 / 53 | 53 / 53 | 0.018488 | 0.018488 |

On the five-round export, 32 compulsory LOADs certify a floor of 79. At seed zero, starting from the 134-cycle hint, the search with 20 optional-group rows produced schedules of 134, 80 and 79 cycles in sequence. It returned after 3.078229 deterministic units with an internal best bound of 67. CP-SAT then received the discovered assignment and the proved LOAD floor. It returned `OPTIMAL` at 79 in 0.014354 additional units and zero branches. In the matched joint model the lower bound was already 79 and the best schedule found was 80. Seed one exposes the remaining weakness. Both arms retained the 134-cycle schedule. The staged lower bound of 79 comes from the independent certificate; its search solver reported 67. The eight-unit target was a limit on total solver work per arm; the small overshoots are recorded in the receipt.

On the three-round export, the strongest mandatory-window floor was 52 from STORE capacity. The graph had 28 optional-group rows and a 63-cycle original hint. The first solver found and proved 53 at both seeds. Both arms reported the same deterministic work for a given seed. These two graphs come from the same compiler workload family. They demonstrate one end-to-end closure and a transfer control, while cross-workload performance remains open.

## Ordinary compiler export

The existing scheduler option `--cpsat-makespan-rows floor` already emits the independently certified five-round bound. The stock compiler's `none` mode reproduced the original source bytes. Its `floor` export appended exactly one unguarded constraint on the original makespan and had SHA-256 `72d0021bf3a528dd083b70916c25d3eaae3a7fd2c9a52d4e4af5f29dcaf82a32`. The driver checked that removing the appended row recovered the entire source proto. This includes every original mode, constraint, objective and hint.

We repeated both seeds using the actual compiler export for the proof stage and appended the optional-group rows to that export for the joint arm. The results were again 79/79 staged versus 80/79 joint at seed zero, and 134/79 in both arms at seed one. The independent certificate explains a bound the existing compiler already knows how to express. The improvement at seed zero came from how the compiler's proof and search models exchanged a newly found schedule. [Stock export run](staged-compiler-proof-native.json)

After the run, replacing the stock floor model's hint with the previously lowered 79-cycle assignment reconstructed the exact verification input hash `49978f876f4bb0ab4a3860decf8152e9a550e60d7edfb2c2b0d5abdb769c2242`. Because the serialized hint contains all 3,338 coordinates, this ties the newly discovered schedule to the compiler's existing physical tape and replay. The archived witness was used only for this retrospective identity check. [Physical lowering and replay](optional-windows.md#reduced-compiler-objective)

## Compiler scope

The experiment changes the representation and use of scheduling constraints after the program graph has been selected. It leaves the set of instruction choices unchanged between arms. A bound over this graph covers exactly those choices. If an earlier SSA transformation introduces new legal alternatives, its output needs its own proof that the bound still holds. The compiler can carry a verified schedule forward as a hint whenever it replays on the receiving model. [Compiler stages](../../ARCHITECTURE.md) · [Count relaxation and exact scheduling](../general_decomposition_method.md)

## Reproduce

```sh
study=docs/research/native-proof-strength
python -m scripts.build_slot run --slot S --who staged-proof --purpose "Measure both unrestricted formulations" --minutes 4 -- \
  env PYTHONPATH=packages/cpsat_lab:. python "$study/staged_compiler_proof.py" new-results.json
```

To exercise the production path, export the five-round program with the source recipe and the additional `--cpsat-makespan-rows floor` option. Pass `--case native --floor-model path/to/floor.pb` to the driver. [Native export recipe](../cpsat-lab-reduced/README.md)
