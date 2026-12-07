# Native launch-priced service

A single linear row on the original clock and mode indices gives a launch deadline at each of the highest three counts of combined shifts and optional vector issues. Write `M` for makespan, `S` for shifts, `K` for optional vector issues, and `L` for the first mandatory LOAD clock `c1`.

```text
27M − 2S − 2K − 5L ≥ 21975
```

At M882 the row limits `S + K` to 919 at L0, 917 at L1, and 914 at L2. In particular, at M882 and K3, S915 forces L0. The full 883-cycle native incumbent passes the new row and every row in the full comparator.

## Price ceilings at launch and drain

Price a compulsory ALU issue at one and every VALU issue at four, including optional vectors. The source audit checks exact compulsory counts `3239 + 8S` and `6177 − S`. Including the K optional vectors, demand is `27947 + 4S + 4K`.

The startup proofs use the original makespan domain's upper endpoint, 12,027. They retain original mode encodings, implicated signed precedences, all five issue capacities and all actual vector starts in the window. Neither proof fixes S, K, or any individual source mode. Every native schedule restricts to an assignment in its respective startup projection.

| Launch condition | Width | Maximum `A + 4V` | Attaining ALU / VALU | Deterministic time |
| --- | ---: | ---: | ---: | ---: |
| `L ≥ 1` | 4 | 76 | 40 / 9 | 0.156699 |
| `L ≥ 2` | 5 | 100 | 48 / 13 | 0.676890 |

The [priced terminal frontier](priced-service.md) bounds the last three ticks by 40 at this price. The checker reconstructs its source arithmetic owners, date modes and 1,024 positive sibling paths. Optional vectors cannot issue in that drain. For a launch window of width w and maximum C, the remaining M−w−3 ticks provide at most 36 price units each. Thus `27947 + 4S + 4K ≤ C + 36(M−w−3) + 40`. Rounding over integer source counts gives `9M−S−K ≥ 7021` when L≥1 and `9M−S−K ≥ 7024` when L≥2.

## One affine row

Let `q = 9M−S−K−7019`. The [prior price row](priced-service.md) gives q≥0. The two startup certificates require q≥2 for L≥1 and q≥5 for L≥2. The [prior LOAD envelope](load-startup.md) supplies L≤2 at M882 and L≤M−879 throughout the original domain.

At M882 each possible launch tick satisfies `5L ≤ 2q+1`. At M≥883, L≤1 still satisfies `5L ≤ 2q+1+9(M−882)`. For L≥2, use `5L ≤ 5(M−879) ≤ 11+9(M−882)` and q≥5 to obtain the same inequality. Expanding q gives the emitted row. The prior [global arithmetic service row](global-service.md) excludes M≤881.

## Matched full-model query

The paired root probes both ask for M≤882, K=3 and S=915 with c1 free. They impose no individual optional-mode choices. The common comparator includes the original model, both global service rows, the scalar and joint price rows, the three first-issue rows, both new rows from the LOAD landmark study, and the three conditional-launch service rows with their exact launch channel. The candidate adds one linear constraint and zero variables. The comparator includes the two landmark rows independently of the four LOAD fan rows used in that study's matched setup.

| Arm | Reported c1 domain | Status | Branches | Deterministic time |
| --- | --- | --- | ---: | ---: |
| Certified comparator | [0,1] | UNKNOWN | 0 | 0.281442 |
| Comparator plus launch-priced row | [0,0] | UNKNOWN | 0 | 0.194600 |

Both arms reported M=[882,882] and S=[915,915]. The strengthened root closes the delayed first LOAD in this count query. [Matched receipt](joint-launch-drain-receipt.json) · [W4 maximizing assignment](joint-launch-l1-w4.bin.gz) · [W5 maximizing assignment](joint-launch-l2-w5.bin.gz)

## Replay

Run from the repository root in the project OR-Tools environment.

```sh
study=docs/research/native-proof-strength
scratch=$(mktemp -d)
export PYTHONPATH=packages/cpsat_lab:.
python -m scripts.build_slot run --slot S --who joint-launch-drain --minutes 5 \
  --purpose 'certify native launch-priced service and compare full root' -- \
  python "$study/joint_launch_drain.py" "$study/native-control.pb.gz" \
  --witness-dir "$scratch" > "$scratch/measurements.jsonl"
python "$study/joint_launch_drain.py" "$study/native-control.pb.gz" --replay-witnesses
```

The second command checks the archived maximizing assignments, verifies the full 883-cycle incumbent, and rebuilds both root inputs by digest without running another solve.
