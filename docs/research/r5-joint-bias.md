# Independent full-bias choices for R5 packet addresses

A two-bit index-backed packet address can use either the existing select followed by two vector FMAs or a three-select full-bias tree followed by one FMA. The `cpsat_packet_full_bias_choices` opt-in offers these as independent whole-kernel CP-SAT alternatives for structurally proved R5 sites. The original operations remain implementation zero and the original greedy schedule remains the fallback hint. The low bit must be proved to be masked by one, the intermediate results must have no other readers, and decomposed vector address outputs retain their scalar lane dependencies.

The full-bias alternative selects between each baseline bias and that bias plus the low-bit weight, then selects the high-bit arm and forms the address. It works modulo 2³² for each Boolean low bit. A single pair of shared vector additions supplies the extra biases if no matching vectors already exist; optional producers are active only when a selected implementation needs them. When existing broadcast values have proved equal one-base affine forms, the provider reuses them instead. The eight R5 groups already in full form in the graded 883 plan supply both needed biases. The provider offers the other 24 matching groups independently and adds no setup operations on this input. The tags identify candidates; the expression shape and Boolean condition justify each offer.

The following paired run used the native graded 883 plan with the same reserve override and solver settings as the [factored shallow-address experiment](https://github.com/jmalicki/anthropic-perf-eval/pull/512): OR-Tools 9.15.6755, one worker, seed 0, interleaved randomized search, linearization and probing level 2, and a configured four-unit deterministic budget. The consumed times below are the solver response values. The joint run enabled both the shallow offers and the new R5 offers, with no forced sites.

| Model | Offered shallow / R5 | Selected shallow / R5 | Incumbent | Lower bound | Consumed dtime |
| --- | ---: | ---: | ---: | ---: | ---: |
| Factored shallow control | 62 / 0 | 0 / 0 | 883 | 880 | 4.002351 |
| Shallow + R5 choices | 62 / 24 | 0 / 0 | 883 | 875 | 4.001055 |

Both returned `FEASIBLE`, exhausted their deterministic budget and emitted the same tape: 1,655 LOAD, 861 FLOW, 5,273 VALU, 10,471 ALU and 95 STORE issues. The original 883-cycle complete hint was accepted by the joint model. Its lower bound is a bound on the expanded model; it is not an attainable schedule. This single seed found no benefit from enabling the new choices. The emitted joint tape passed strict upstream correctness and both-layout memory-frame checks.

For a matched native run, build the extension and use `docs/studies/stage1-graded-883-plan.json`, the same reserve override and CP-SAT controls documented by #512, adding `cpsat_packet_full_bias_choices=True` to the joint arm. Keep `packet_address_full_bias_sites` at the plan's original eight R5 groups, and do not force the remaining sites. Use a solver slot, preserve the 883 greedy hint and report actual consumed deterministic work; a wall-clock backstop is an incomplete run.

## Reconciliation checkpoint

The current generic SSA prototype reuses the authenticated affine join
matcher from #686. Its late-first tree can run both low-bit selects before the
high-bit choice. The original input and the early-first tree remain available
under their original modes. Missing shifted vectors are separately charged
optional setup and shared by identical operand pairs.

In a reduced native fixture with two groups and absent palettes, all four
literal-fixed schedules passed native allocation and complete memory replay.
The incumbent and bound agree at 8, 10, 10 and 12 cycles for choices 00, 01, 10
and 11. The two added vector operations appear exactly once when any site
uses the late-first variant. They are absent when neither site uses it.

On the archived full source, the current shallow-only control reproduced
883/880 and the original tape. The expanded compilation currently declines
before model export when its generic matcher attempts to make tagged R9
broadcast op 7170 optional. The original scalar −1 and its vector broadcast
are distinct definitions. This checkpoint has no current expanded bound or
literal-fixed slice result.
