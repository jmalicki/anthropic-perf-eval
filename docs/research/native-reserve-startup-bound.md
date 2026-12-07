# Native R16 reserve startup bound

The two [native R16 reserve exports](https://github.com/jmalicki/anthropic-perf-eval/pull/475) use the same CP-SAT model with different complete hints. The synchronous schedule uses 901 cycles, and the wavefront schedule supplies a verified 883-cycle upper bound. Counting startup and terminal issue together puts the optimum for this model in **882–883 scheduled cycles**.

## Counted arithmetic

The existing endpoint checker inventories mandatory arithmetic that must issue in cycles 1 through `H - 2` at makespan `H`. A scalar ALU issue contributes one lane, a VALU issue contributes eight, and a shiftable vector contributes eight in either its vector or scalar encoding. Other operations still consume resources. The checker finds 52,647 mandatory lanes and a capacity of 60 per interior cycle. The checker finds 32 terminal vector groups with distinct stores and 64 parent groups linked by mode-aware lane dependencies. With two stores per tick, at most 16 lanes can issue at `H - 2`. At `H - 3`, groups with stores at `H - 2` can contribute 16 lanes. For stores at `H - 1`, each terminal output lane can contribute itself or up to two corresponding parent lanes, adding at most 32 and giving a cap of 48.

The startup certificate copies the domains and applicable linear and Boolean constraints for resource issues that can start by tick 2. It retains their mode guards and includes tick 0 in the resource checks, so startup loads and other early issues still limit later work. Every full schedule satisfies the projection. The projection drops relations with variables outside its scope and omits constraints it does not represent. Asking for at least 83 counted lanes in ticks 1 and 2 is infeasible, so at most 82 counted lanes can issue in those ticks.

At `H = 881` there are 879 interior cycles. After applying the startup and terminal bounds their total capacity for counted work is

```text
60 × (879 − 4) + 82 + 48 + 16 = 52,646 < 52,647.
```

The same counting argument applies to lower horizons. The proof concerns the native R16 reserve graph from the packet study. At 882 cycles this counting obstruction is gone. A separate startup-only probe found a three-tick relaxation witness with 89 lanes, above the cap of 82 needed to exclude 882. The four-, five-, and six-tick probes were unknown at 4.00003, 4.00327, and 4.00064 deterministic units, respectively, against caps 142, 202, and 262. Finding a feasible 882-cycle native schedule remains open.

## Reproduce

Generate the two `r16-reserve` CP-SAT exports using the packet study, with the temporary baseline cleanup in [#484](https://github.com/jmalicki/anthropic-perf-eval/pull/484). Here `packet_evidence` points to the directory containing the compressed exports. Digests are SHA-256 of the uncompressed model protobufs, including the solution hints. Removing the hints gives the same digest for both models, `f70f72d480e5bd12236c7ee776c3b057df9cc1a925d2e6f3249883a26fd00da1`.

| Export | Raw SHA-256 |
| --- | --- |
| `r16-reserve-synchronous-cpsat.pb.gz` | `06579f74de0a9d618d840e91d5cf0391db8b0032ba657c9d4380ee77d22023e7` |
| `r16-reserve-wavefront-cpsat.pb.gz` | `5dbc36d7b940f1a62d1f2742e6d7c84c1073cd41186875243282dc2cfd5063d0` |

```sh
for policy in synchronous wavefront; do
  uv run --locked python scripts/build_slot.py run --slot S \
    --who reserve-prefix --purpose 'Check the native R16 startup projection' --minutes 4 -- \
    uv run --locked python -m scripts.research.native_prefix_certificate \
      "$packet_evidence/r16-reserve-${policy}-cpsat.pb.gz" --ticks 2 --cap 82 --dtime 5
done
```

Both packaged runs used OR-Tools 9.15.6755 and one worker at a configured budget of 5 deterministic units. The projection retained 189 source variables and used 1,473 constraints. Each run proved infeasibility in 3.53099 deterministic units and 88,526 branches. The checker reports a makespan floor only after that infeasibility proof.
