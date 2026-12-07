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
    {"name": "red crate", "resource": "crane"},
    {"name": "blue crate", "resource": "crane"},
    {"name": "green crate", "resource": "crane"},
    {"name": "release shipment", "resource": "desk"}
  ],
  "edges": [
    ["red crate", "release shipment", 1],
    ["blue crate", "release shipment", 1],
    ["green crate", "release shipment", 1]
  ]
}
```

```sh
cpsat-lab endpoints shipment.json > proof.json
cpsat-lab endpoints shipment.json --verify proof.json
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
