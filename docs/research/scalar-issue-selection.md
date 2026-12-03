# Joint scalar issue selection after allocation

The generator's opt-in `--scalar-issue-dtime` pass chooses scalar instruction forms and issue ticks together after scratch allocation. For example, it can move a literal-producing FLOW instruction to LOAD and use the freed FLOW slot for a scalar ALU addition. A sequential ALU-to-FLOW pass cannot make that change when the original FLOW slot is occupied. The default generator path is unchanged.

The pass offers an immediate add for addition with a proved constant operand or subtraction of a proved constant. It offers a LOAD literal for an ALU instruction or immediate add with a proved literal result. Each literal must have the same value under the seven- and eight-word headers. Alternatives keep the physical destination and either retain or remove original scratch reads. The solve retains the lifted dependencies from both headers, including zero-lag anti-dependencies, and prices each form against the actual capacity of its chosen engine and tick.

The original encodings and times are a complete feasible hint in each block. The objective first removes ALU slots, then limits instruction changes and retiming. The radius defaults to one tick and blocks to 64 ticks. Moves are confined to a block and to ticks already occupied by the source. A block keeps its input when no improved incumbent is available at the deterministic budget or when the solve stops early. The pass also keeps the original tape if the symbolic slot budget is too small for complete replay, or if replay cannot establish the same final memory and set of written words under both layouts. The proof recognizes subtraction by a literal and equivalent wrapped immediate addition.

The generator runs the solver in a separate process, preserves standalone entry and exit pauses, and scores the final instruction tape. The scheduler JSON and its bounds describe the native SSA schedule. With both physical postpasses enabled, operand sharing runs first, and both stage digests are recorded in the scheduler and final kernel provenance.

## Matched tapes

These full height-10, batch-256, 16-round runs use one solver worker, a radius of one, 64-tick blocks and 0.5 deterministic units per eligible block. Replays checked the expected output and protected memory under both headers at seeds 123 and 9241.

| Source | CP-SAT status and deterministic units | ALU | VALU | LOAD | FLOW | STORE | Source → output cycles |
| --- | --- | ---: | ---: | ---: | ---: | ---: | --- |
| [Pinned 881 physical tape](881-constant-issue/README.md) | FEASIBLE, 0.500011 | 10,505 → 10,501 | 5,266 | 1,651 → 1,652 | 856 → 859 | 95 | 881 → 881 |
| [Native reserve tape](native-reserve-shift.md) | OPTIMAL, 0.003930 | 10,471 | 5,273 | 1,655 | 861 | 95 | 883 → 883 |

On the first tape four ALU operations moved to FLOW and one FLOW operation moved to LOAD. Forty-one instructions changed issue ticks. The selected instruction digest is `86f495eb8ca58cd5798ae43671aaea76fdc511741d81e44906fd1be9b59f0c2d`. The solver returned a feasible improvement to the block objective. On the second tape the bounded model proved zero improvement to that objective, preserving the source digest `4e516339101725ec6fa7b4a3c2cc04078d66dafed8fa561fd97e6b31813f612b`. Both tapes kept their cycle counts.

```sh
uv run python scripts/build_slot.py run --slot S --who scalar-issue-881 \
    --purpose 'select scalar issue forms on the pinned 881 tape' --minutes 5 -- \
    uv run python -m scripts.research.scalar_issue_selection \
    docs/research/881-constant-issue/kernel.json.gz --deterministic-time 0.5 \
    --out /tmp/scalar-issue-881.kernel.json
scripts/check_upstream.sh --strict --kernel /tmp/scalar-issue-881.kernel.json
```

The standalone command also accepts the [exported native tape](native-reserve-shift.md). Its JSON report includes the CP-SAT stop and consumed deterministic time per block. The small radius-zero regression exercises the joint exchange with no movement. The proof-budget regression checks that the input survives when candidate verification cannot finish.
