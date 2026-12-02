# Solver-selected connected packet addresses

The selector opens the native two-bit address carries of the connected packet
program. Both arms use the compiler, memory layout, other address forms and greedy
settings of the [native 884 control](stage1-graded-884-plan.json). The compiler
enumerates eligible sites with the predicate that validates explicit requests.
Every eligible site gets a choice between a narrow carry and a full two-bit bias.

A narrow carry issues two vector FMAs and a FLOW select. The full form issues one
vector FMA and three FLOW selects. Shared bias lowering can change constant loads,
ALU instructions, vector broadcasts and FLOW instructions. The collector measures
all joint combinations of off, partial and all-active rounds. Within each profile
it subtracts the selected address bodies from actual issued work and records the
remaining work. These residues include round setup, CSE and cross-round sharing.

The optimizer represents each site as a typed demanded packet-address port. It
links each round's setup state to the number of selected full forms. One profile
then supplies the charged background and setup work for that selection. All-narrow
is a feasible cover. The experiment compares ranking pooled work first and ranking
estimated local FLOW pressure first. Local pressure uses the original packet-load
windows to estimate where the two extra FLOW operations would compete. It ranks
proposals without forbidding any legal site.

The reduced oracle fixes all but two discovered sites per active round to BASIC.
It builds every remaining cover and independently checks the modeled optimum
against the best actual work floor of those native programs. The full solve opens
every discovered site. A cap on equal-ranked proposals limits the number re-emitted
for measurement. The pooled and window scores are ranking models for full-size
choices, whose measured cycles come from rebuilding and replaying the programs.

## Reduced optimum and setup calibration

The compiler discovered 64 sites, with 32 at depth five and 32 at depth seven.
The reduced run exhaustively emitted 16 covers. CP-SAT proved a work floor of 879
and picked a cover whose emitted program attained that minimum. The oracle and
both full-size rankings used one worker. The configured budget was 10
deterministic units per solve, with 0.0001074 consumed for the reduced solve and
coverage audit.

Activating a proper subset of either round by itself added 18 pooled arithmetic
lanes, one LOAD and one FLOW slot to its address body work. Activating proper
subsets of both added 36 pooled arithmetic lanes, one LOAD and one FLOW slot.
STORE demand stayed at 95. Native lowering moved one issue between LOAD and FLOW
in eight reduced covers relative to the representative profile. The profile
kept the same pooled arithmetic floor and the certified reduced optimum.

## Full-size native replay

The control reproduced the 884-cycle tape byte for byte. Each proposal was
re-emitted at 16 rounds, 256 items and height 10 with the same compiler and
greedy settings. A comparison of recorded native options verified that only
the selected two-bit sites differed.

| Ranking | Full forms per depth | Modeled floor | Native cycles | Pooled arithmetic lanes | LOAD | STORE | FLOW |
| --- | --- | ---: | --- | ---: | ---: | ---: | ---: |
| Pinned control | D5 × 8 | — | 884 | 52,674 | 1,656 | 95 | 860 |
| Pooled work first | D7 × 16 | 877 | 886, 886, 886, 888 | 52,610 | 1,656 | 95 | 876 |
| Local FLOW first | D5 × 7 and D7 × 1 | 879 | 885, 885, 885 | 52,692 | 1,656 | 95 | 860 |
| Local FLOW first | D7 × 1 | 879 | 886 | 52,730 | 1,656 | 95 | 846 |

CP-SAT proved both ranking objectives optimal. Pooled-first consumed 0.009088
deterministic units across its solve, coverage audit and ties. FLOW-first
consumed 0.004264. Each ranking reached the four-cover cap with additional
equal-ranked covers unresolved. The best selected program took one cycle more
than the control. The 877 work floor was attained by the native work counts of
each pooled-first proposal. Those proposals still scheduled at 886–888 cycles. No full-size cycle optimum was established.

All nine tapes passed scheduled dataflow, seeded simulation on both layouts
and the strict vendored correctness and speed tests. All nine passed the
frozen-layout frame check. The archived [decision record](connected-address-selection-decision.json)
contains the eligible sites, fitted setup charges, 16 oracle outcomes, exact
choice lists, counts and tape hashes.

## Reproduce

Use the release scheduler built from this branch. Run each phase in its own build
slot and keep the output directory between phases.

```sh
seed=docs/studies/stage1-graded-884-plan.json
for phase in collect solve evaluate; do
  uv run python scripts/build_slot.py run --slot any-build \
    --who connected-address-select --purpose "connected address $phase" --minutes 12 -- \
    uv run python -m scripts.research.connected_address_selection "$phase" \
      --seed "$seed" --out artifacts/connected-address-selection
done
```

The collector saves compiler discovery, native setup probes and the reduced
oracle. The solver saves its deterministic work record and the full site lists.
Evaluation rebuilds the exact 884 control, checks effective options, replays the
scheduled dataflow and simulates seeded inputs on both layouts. Each emitted tape
can also be run through the strict vendored upstream suite.

```sh
dir=artifacts/connected-address-selection
for tape in "$dir/control.kernel.json" "$dir"/pick-*.kernel.json; do
  uv run python scripts/build_slot.py run --slot any-build \
    --who connected-address-check --purpose "strict upstream replay" --minutes 6 -- \
    uv run python scripts/test_slot.py -- ./scripts/check_upstream.sh --strict --kernel "$tape"
done
```
