# Endpoint windows for unit-issue schedules

Use the endpoint diagnostic for a declared topologically ordered scheduling
DAG. Each job takes one tick and one slot from its named resource. The
declaration covers a fixed set of mandatory jobs. Every edge gives a
nonnegative minimum lag in ticks. The input horizon is the number of ticks,
with the first tick numbered zero.

```json
{
  "schema_version": 1,
  "horizon": 3,
  "resources": {"crane": 1, "desk": 1},
  "jobs": [
    {"name": "crate red", "resource": "crane"},
    {"name": "crate blue", "resource": "crane"},
    {"name": "crate green", "resource": "crane"},
    {"name": "release shipment", "resource": "desk"}
  ],
  "edges": [
    ["crate red", "release shipment", 1],
    ["crate blue", "release shipment", 1],
    ["crate green", "release shipment", 1]
  ]
}
```

```sh
cpsat-lab endpoints packages/cpsat_lab/examples/endpoint-warehouse.json > shipment-proof.json
cpsat-lab endpoints packages/cpsat_lab/examples/endpoint-warehouse.json --verify shipment-proof.json
```

From a repository checkout, use `python -m scripts.research.propagation_profile
endpoints` in place of `cpsat-lab endpoints`. The API exposes
`diagnose_endpoint_windows` and `replay_endpoint_certificate`.

The diagnostic tests earliest and latest candidate ticks by propagating a
tentative clock through its entire precedence cone. If an engine interval
overloads or another job's domain empties, that endpoint can be removed.
The proof binds the endpoint cuts to a canonical SHA-256 digest of the
declaration. Replay validates each cut using direct edge propagation and
physical slot counts. It reports the checked job windows, the job with an
empty domain when one exists, and the last witness with its resource and
affected job names.

Work is recorded separately as endpoint probes, job windows examined,
and proved cuts. The inspection limits are `--max-probes`,
`--max-probe-jobs`, and `--max-relaxations`. An inconclusive result can
include independently proved window reductions. Its windows describe
necessary conditions for a schedule. Feasibility needs a checked witness.

For compiler inputs, declare the actual issued operations and audited
dependences of the chosen arm. A model with alternative engines or absent
jobs must supply a projection that justifies every declared job and lag
under its stated selections. The certificate concerns the declaration and
horizon supplied to this command.

## Native compiler control

```sh
cpsat-lab endpoints packages/cpsat_lab/examples/endpoint-native-terminal.json > terminal-proof.json
cpsat-lab endpoints packages/cpsat_lab/examples/endpoint-native-terminal.json --verify terminal-proof.json
```

The declaration records the actual emitted operations from ticks
`[188,212)` of the ordinary height-6, batch-104, seven-round compiler
control in [PR #920](https://github.com/jmalicki/anthropic-perf-eval/pull/920).
The source tape charged 219 cycles and its instruction SHA-256 was
`7857d211d70743045f30406d154c06f070ee1213ac02fc79aaa62618369b635e`.
Its dual-ABI audit checked 325 conservative alias pairs per ABI. The
declaration contains 95 issued operations and 151 dependencies internal
to the chosen stage. The job suffix is the original physical issue
index. The instance fixes the emitted encodings and covers the stage
only.

The diagnostic's horizon-23 certificate takes 12 probes and examines
450 job windows. One cut rules out the LOAD named `load:load#3114` at
relative tick three. That candidate forces eight named LOADs into tick
17, which can serve two. The independently solved 24-cycle stage uses
the source issue clocks. Those clocks survive the horizon-24 endpoint
diagnostic, and re-emission preserves whole memory on four seeds per ABI.
