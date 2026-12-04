# Native VALU order antecedents

The fixed-order 883-cycle certificate in
[joint-flow-order.json](../native-proof-strength/joint-flow-order.json)
originally uses 690 VALU lane comparisons. A 0–1 shortest path reduces this to
218 comparisons and 1,073 source rows. It starts at the original domain bound
`c1228 >= 12`. The source verifier independently checks each signed difference
against its original unconditional linear row. Substitution is restricted to
singleton domains. All non-singleton mode, scratch and timing choices remain
free, subject to the explicit date comparisons. The shortest-path result is
specific to incumbent-tight VALU comparisons, incumbent-tight unconditional
linear rows and incumbent-tight variable domain bounds.

Below 883 cycles, at least one of those 218 strictly ordered clock pairs must
tie or reverse. The optional export adds this implication as a Boolean OR
over one-way date witnesses and a makespan escape. Every original assignment
extends to the added witnesses. The exporter also replays the original 883
hint with its extension.

Both joint FLOW partial calendars already open this particular path. The
542-clock calendar opens `c10954 < c11084`. The 177-clock calendar also opens
`c11764 < c11768`. Other anchored paths survive either single comparison
removal, while neither calendar retains a whole anchored path in this graph.
A minimum graph cut has six startup comparisons at ticks 5–13. Removing them
eliminates this family of certificates. This does not say an improvement has
to break one of those particular six pairs. Paths outside the extracted
graph and other original restrictions are outside this diagnostic.

From the repository root, run the study with the project OR-Tools environment.

```sh
PYTHONPATH=docs/research/native-proof-strength:. python \
  docs/research/native-order-antecedents/study.py \
  docs/research/native-proof-strength/native-control.pb.gz
```

Pass `--out PATH` to write the augmented binary model. The receipt pins the
original export digest and the selected path digest.
