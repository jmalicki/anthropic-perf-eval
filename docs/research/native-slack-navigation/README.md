# Navigate the native vector-work slack

The exact [two-row native model](../native-proof-strength/global-service.md) exposes the unrestricted inequality `6M + S - K >= 6197`, where `M` is makespan, `S` is shifted-vector count and `K` is the sum of all 323 original optional FMA/shared-subtract literals. This experiment appends exact coordinates

```text
K = sum(original optional literals)
q = 6M + S - K - 6197,  q >= 0.
```

The source row already proves `q >= 0`; bounds on `M`, `S`, and the Boolean modes give `q <= 69781`. Every original assignment extends uniquely, including the 883-cycle hint, which has `K=0` and `q=5`. No source modes, clock domains, or makespans are fixed by these definitions. The interpretation `q=0` means that the aggregate vector service inequality is tight; it means no unaccounted middle vacancy only if the endpoint allowances used to derive that inequality also saturate.

The H=882 comparison retains the original makespan objective and hint and appends the same cap in all arms. `raw` is the checked two-row model; `coords` adds the two coordinates with ordinary solver search; `fixed` adds them and requests `FIXED_SEARCH` with `q` then `K` split toward their minimum values. The fixed-search arm preserves the three original native decision strategies after those two priorities and sets `instantiate_all_variables=true` so OR-Tools can complete remaining variables. This is a deliberate change to the entire search policy; presolve may substitute or remove the named coordinates, so the presence of these priorities alone does not establish that a particular coordinate was actually branched on. No W4 frontier cut or other extra restriction is used. Each arm uses one worker, seed zero and the same four-unit deterministic budget, with a 1,200-second wall-clock backstop.

The source two-row export SHA-256 is `402f122fb34bb4265325059e72d8b5540af86cd4affa47e6def7d10c14e858d6`; it is reproducible from the original proto and the source-bound certificate in the linked study. Construct the model and run one arm at a time under slot S:

```sh
python scripts/build_slot.py run --slot S --who native-slack-raw \
  --purpose 'full native H882 decision' --minutes 5 -- \
  env PYTHONPATH=. python docs/research/native-slack-navigation/study.py "$two_row_proto" \
  --arm raw --cutoff --budget 4 --output "$new_candidate_path"
```

Repeat with `--arm coords` and `--arm fixed`, supplying a fresh output path each time. Omit `--cutoff` for a matched unrestricted optimization. Any returned cutoff candidate is verified against every original two-row source constraint before it is written; a wall-clock interruption is incomplete at the consumed deterministic time. The structural tests check the exact extension, unique hint, source reconstruction and preservation of the original decision strategies.

## H=882 decision

All three arms completed their four-unit deterministic budgets with `UNKNOWN`, no incumbent and reported lower bound 882. Raw used 4.001187712 units; both coordinate arms used 4.001187718. Each recorded 8,719 branches, seven conflicts and 13,516 LP iterations. The raw and ordinary-coordinate settings are identical; the fixed arm changes `search_branching` and requests the priority described above. This comparison shows no measured improvement at the sampled budget. The identical counts are consistent with the coordinates being removed or otherwise not changing the explored search, but they do not establish the reason. No arm proves the 882 decision infeasible. [Cutoff receipt](cutoff-receipt.json)
