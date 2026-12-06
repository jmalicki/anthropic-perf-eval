# Startup clocks forced by tight terminal STORE credit

At H882, let K count the optional FMA and shared-subtract vector issues and let
s₀ and s₁ count the eligible terminal stores at ticks 880 and 881. In each
branch satisfying `s₀ + 3s₁ = K + 3`, the source forces

| Source event | Required date |
| --- | ---: |
| LOAD `c1` | 0 |
| LOAD `c24` | 1 |
| VALU `c875` | 2 |
| Constant `c22` | At most 1 |
| VALU `c23` | At most 2 |
| Constant `c2` | At least 2 |
| LOAD `c3` | At least 3 |

The first two ticks use all four LOAD slots and both FLOW slots. Apart from
`c1`, every issue on those two engines serves a distinct one of the five
nonchain VALUs that issue by tick 2. The source also forces at least two of
`c35,c37,c38,c41,c42,c43,c44` to issue on ALU at tick 2. The result applies
to all six tight branches, including K=5 with two eligible stores on each
terminal tick. Store identities remain open.

## Why terminal counts constrain startup

The tight credit equality leaves at most three weighted vacancies over the
876 middle ticks. It also requires at least 71 compulsory lanes in ticks
0–2. Every counted VALU slot in the middle is therefore filled, including at
tick 3. No optional issue can start before tick 4. These premises come from
the existing source audit for the terminal staircase and weighted middle
vacancies. [Middle vacancy certificate](../native-proof-strength/middle-vacancies.md)

## Why c1 has to issue at tick 0

The five original chain vectors are `c10` through `c14`. The complementary
vector and eight-lane scalar arms of `c10`, `c11` and `c12` supply at most
24 weighted lanes through tick 2. The only other early vectors are eleven
broadcasts and three helpers. Each broadcast has its own original LOAD/FLOW
gate. All three helpers require `c1` at tick 0 to issue by tick 2.

- If `c1` issues at tick 1, it leaves five LOAD/FLOW slots through tick 1.
  Early broadcasts and the distinct binary address gate constants draw on
  these slots. The address work has at most three extra contributions,
  one from the common broadcast/address gate `c7115` and one each from the
  ALU arms of `c28` and `c50`. The independent `c3` fork uses two slots
  for `c2` and `c3` and contributes at most six ALU lanes. Exhausting these
  counts gives at most 67 weighted lanes by tick 2.
- If `c1` issues at tick 2 or later, the independent `c3` fork is the only
  possible nonchain scalar contribution by tick 2. Reaching 71 requires
  six broadcasts by tick 2 and all three early shift groups to contribute.
  The six distinct broadcast roots consume all LOAD/FLOW slots through
  tick 1. Tick 2 can prepare at most three more broadcast roots. With
  `c1` delayed, the three helpers and all 23 other late vector candidates
  miss tick 3. Of the chain, only `c13` and `c14` can still add a vector
  at tick 3. This yields at most five vectors where six are required.

## The remaining early LOAD/FLOW slots

With `c1` at tick 0, each nonchain VALU issued by tick 2 needs one of the
remaining five distinct LOAD/FLOW gates by tick 1. The three helper gates
are `c24`, `c2162` and `c28`. The guarded source lag rules out the ALU arm
of `c28` at tick 0, which is the date required for its helper `c7132` to
issue by tick 2.

For each compulsory nonchain ALU that could issue by tick 2, the checker
extracts LOAD/FLOW prerequisites from binary implications in the source
projection. It drops every prerequisite except LOAD/FLOW gates that do not
serve any of the fourteen nonchain vector candidates. This enlarges the
usable ALU set. For a candidate count of three to five early nonchain
vectors, there are at most two, one or zero additional gates left to
enumerate. With two or fewer early nonchain vectors, the 24-chain-lane bound
and 24 physical ALU slots in ticks 1–2 already give at most 64 lanes.

| Nonchain VALUs by tick 2 | Maximum other gates | Upper bound on lanes through tick 2 | Upper bound with c24 delayed |
| ---: | ---: | ---: | ---: |
| 3 | 2 | 64 | 57 |
| 4 | 1 | 70 | 63 |
| 5 | 0 | 76 | 69 |

Thus exactly five nonchain vectors issue by tick 2 and `c24` must issue at
tick 1, its source release. Its unique early vector is `c875`, which must
then issue at tick 2 so that `c24` serves one of the five gates. Since every
slot is accounted for, `c2` cannot issue by tick 1 and its dependent LOAD
`c3` cannot issue by tick 2.

All seven `c24`-dependent early ALUs also require `c22` by tick 1. With
five early nonchain vectors and zero other gates, omitting these ALUs leaves
at most 69 weighted lanes through tick 2. Hence at least two must issue
at tick 2. The original constant `c22` occupies another of the five gates,
so its unique early broadcast `c23` must issue by tick 2.

## Reproduce

The checker replays the prerequisites and gate enumeration without solver
search. Its JSON output matches the [source receipt](load-clocks.json).

```sh
python docs/research/native-k5-startup/load_clock_audit.py \
  docs/research/native-proof-strength/native-control.pb.gz
```
