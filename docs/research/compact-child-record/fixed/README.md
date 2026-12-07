# Fixed compact-child retiming

The paid compact-child tape has an 885-cycle optimum under its fixed physical instructions and scratch binding. The certificate unions memory ordering edges from the frozen7 and local8 layouts and uses the strict scratch dependencies. At makespan 884, 3,529 VALU instructions have earliest issue at or after tick 122 and latest issue at or before tick 709. The inclusive window has 3,528 VALU slots. The original 885-cycle schedule passes the same dependency and capacity checks.

Use the `--direct` build in the parent study to obtain `paid/kernel.json`. From the repository root, with the project dependencies available, run

```sh
PYTHONPATH=. python docs/research/compact-child-record/fixed/verify.py paid/kernel.json
```

The verifier pins the tape SHA-256, reconstructs both-layout dependencies, recounts the window, checks the source schedule, and runs the simulator's value and frame checks on both layouts. The window count needs no CP-SAT solve; the project uses its regular dependencies to lift the tape.

For the independent optimizer check, run

```sh
PYTHONPATH=. python -m scripts.reschedule_kernel paid/kernel.json \
  --both-headers --hint original --workers 1 \
  --cpsat-deterministic-time 2 --cpsat-mandatory-window-floor \
  --seeds 0 --save-kernel retimed.json --json fixed-result.json
```

The optimizer returned 885/885, OPTIMAL, after 0.011484202 deterministic units with zero engine shifts. The ordered instruction tape was identical to the input. Independent replay on seeds 123 and 9241 for each ABI checked exact whole-memory and written-address equality against the input tape. The fixed-graph certificate applies only to retiming the same instructions and scratch binding.
