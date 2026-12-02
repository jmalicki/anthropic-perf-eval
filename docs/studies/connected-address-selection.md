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
Evaluation rebuilds the exact 884 control and validates each selected program.
