# Terminal service with native splat choices open

The ordinary full 883-cycle plan in [#768](https://github.com/jmalicki/anthropic-perf-eval/pull/768) has 124 Boolean select/FMA choices. Offering 20 splats changes the raw capacity floor from 878 to 875 and the native head/tail floor from 880 to 878. Both four-unit runs begin search at their respective head/tail floors and end with those bounds. Both retain the same 883-cycle tape. This plan uses the ordinary gather implementation. The [original terminal study](README.md) used the origin certificate and gather alternatives. [Matched splat receipt](splat-receipt.json)

The raw capacity floor minimizes demand separately on each engine. For a splat site this can count zero ALU issues from the inline arm and zero VALU issues from the shifted arm. The pooled head/tail floor sees the shared arithmetic work, but the shifted arm still costs fewer lanes. The native model therefore needs a bound over both arms.

The terminal checker can verify a subset of the work. It charges the core's common demand and conditional prices using their source-proved windows, then adds complete terminal vector groups whose minimum core charge is zero. Each added group uses actual VALU and ALU intervals and reaches one of 32 distinct mandatory STOREs, either directly or through a terminal vector. The checker enforces the mode-specific differences for both the vector and scalar lanes. It bounds the two terminal arithmetic ticks by 48 and 16 lanes. The original strict mode still requires the full inventory and identical prices across its bands.

On the open splat export, the core contains 51,767 lanes and the verified terminal groups contain 768 more. Three mandatory scalar issues remain outside the charged subset, as do nine optional copy issues from three splat arms whose core deadlines were unproved. The original checker declines this input. The subset certificate gives the following necessary inequality for the full model, with all 20 splat choices still open.

```text
60 M >= 52711 + 8 F + 5 I
```

Here `F` counts the 124 FMA alternatives and `I` counts inline broadcasts at the 17 splat sites with a verified core price. At 879 cycles, at most five of those 17 inline broadcasts can remain, even with no FMA alternatives. The unrestricted certified floor is **879**. The all-inline branch has a floor of **880**. The strict terminal checker independently gives **881** on the disabled control.

| Open model | Root lower bound | Incumbent / lower bound | Deterministic time used |
| --- | ---: | ---: | ---: |
| Original | 878 | 883 / 878 | 4.0017842726 |
| With the verified terminal row | 879 | 883 / 879 | 4.0001283763 |

The matched native runs use one worker, seed 0, interleaving and a four-unit deterministic budget. They accept the same complete feasible 883 hint and return identical full response vectors. These experiments leave feasibility at 879 and 880 open.

## Reproduce

Build the release extension from [the pinned #768 revision](https://github.com/jmalicki/anthropic-perf-eval/commit/b72fc9fb6b7c06890fbb6b0a493a00c0e3bc44de) against native OR-Tools 9.15.9999. Run the exporter from that checkout's root, with `STUDY` and `OUT` set to absolute paths to this study and a fresh output directory. The exporter records the original models and stops before solving.

```sh
PYTHONPATH=. uv run --locked python "$STUDY/export_splats.py" ordinary "$OUT/ordinary.pb"
PYTHONPATH=. uv run --locked python "$STUDY/export_splats.py" open "$OUT/open.pb"
```

From the proof checkout, verify the strict control and emit the reduced-charge proof. The receipt records both source digests and the digest of the strengthened open model.

```sh
export PYTHONPATH=.:packages/cpsat_lab
uv run --locked python "$STUDY/prove.py" "$OUT/ordinary.pb"
uv run --locked python "$STUDY/prove.py" "$OUT/open.pb" --count-verified-subset \
  --export "$OUT/open.terminal.pb"
```

Use native `sat_runner` under the shared solver lease on each of `open.pb` and `open.terminal.pb`. The logs give the presolve domains and the final deterministic time. An external stop makes the run incomplete at its consumed deterministic time.

```sh
params='random_seed:0 max_time_in_seconds:120 log_search_progress:true max_deterministic_time:4 cp_model_presolve:true linearization_level:2 randomize_search:true cp_model_probing_level:2 interleave_search:true absolute_gap_limit:0 num_workers:1'
for arm in open open.terminal; do
  status=0
  uv run --locked python -m scripts.build_slot run --slot S --who splat-terminal-replay \
    --purpose "Replay the native splat bound" --minutes 4 -- \
    sat_runner --input="$OUT/$arm.pb" --output="$OUT/$arm.response.pb" --params="$params" \
    > "$OUT/$arm.log" 2>&1 || status=$?
  case "$status" in 0|10) ;; *) exit "$status" ;; esac
done
```
