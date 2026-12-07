# Release-zero shift choice at the K=5 endpoints

At H882 with five optional vector issues, the native release-zero choice `shift_10`
uses its vector arm when the total shift count is 910 and its eight-scalar arm
when the total is 914. The four-tick projection proves the two necessary bounds

```text
A4 ≤ 34 + 8*shift_10
V4 ≤ 14 − shift_10
```

Here A4 and V4 count compulsory issues in ticks 0–3, using the
[weighted-work convention](../native-w4-service-frontier/README.md).
The proof uses the H882 source projection and leaves every other encoding
choice free. It rules out `(shift_10,V4) = (0,12)` once `A4+8V4 ≥ 131`,
and rules out `(1,14)` at any weighted service level. The bounds pin the
original compiler bit at the two endpoints while leaving both of those
full-schedule feasibility questions open.

## Scalar count

The source has eight compulsory ALU lanes guarded by `shift_10`, and these
are the only compulsory ALUs available before tick 1. The remaining compulsory
ALU choices that can issue by tick 1 are eight `shift_11` lanes and eleven
address operations. Each address operation requires the original LOAD
`c1` and a distinct constant to issue at tick 0. With one of the two LOAD
slots used by `c1`, these constants have one LOAD and one FLOW slot available.
The only two address constants with an ALU arm, `c28` and `c50`, have
a guarded one-tick lag from `c0` on those arms. Their ALU arms therefore
cannot issue at tick 0. At most two of the address operations can issue at
tick 1. The two remaining ticks can contribute at most 24 compulsory ALUs.

## Vector count

The source identifies five chain vectors `c10`–`c14`. At most
`3 − shift_10` can issue by tick 2 and at most `5 − shift_10` by tick 3.
The 14 other vectors available by tick 2 each require a distinct LOAD or FLOW
clock by tick 1, with one possible ALU encoding for `c28`. The
`c7132` vector needs `c28` at tick 0 to issue by tick 2. The guarded
lag from `c0` rules out that ALU encoding at tick 0.

- With `c1` at tick 0, the 14 vectors compete for at most five LOAD and FLOW
  slots after reserving one of the six slots for `c1`. This gives at most
  `8 − shift_10` vectors by tick 2. Tick 3 adds at most six.
- With `c1` after tick 0, 23 more vector candidates cannot issue by tick 3.
  Each has a projected three-tick precedence path from `c1`. The remaining
  14 nonchain vectors draw on nine LOAD and FLOW slots through tick 2.
  The only possible exception uses the ALU arm of `c28` for `c7132`.
  If it does, the two-tick path from `c1` to `c7132` consumes one of
  those same nine slots. This gives at most nine nonchain vectors and
  `5 − shift_10` chain vectors through tick 3.

The checker uses the native guarded source lag for each of the two ALU
exclusions, locates the corresponding projected binary clauses, and checks
the vector prerequisites by reachability through projected implications.

## Consequences at H882

The K=5 weighted-work requirements give `A4 + 8V4 ≥ 131`. At most 42
compulsory ALUs fit the proved source bound, so at least 12 vectors are
required. The [terminal ancestry result](https://github.com/jmalicki/anthropic-perf-eval/pull/568)
gives `S − X = 924 − V4` and `0 ≤ X ≤ 2`, with X counting shifted terminal
groups. The source therefore forces `V4 = 14, X = 0` at S=910 and
`V4 = 12, X = 2` at S=914. Combining the two endpoint implications
with the existing `910 ≤ S ≤ 914` gives

```text
910 + shift_10 ≤ S ≤ 913 + shift_10
```

The [81 archived K=5 startup assignments](k5-witnesses.md) replay against their
complete projection. At V4=12 all 27 use the scalar arm, and at V4=14 all
27 use the vector arm. At V4=13, 15 use the vector arm and 12 use the scalar
arm. Nine archived startup assignments at each endpoint also meet its
necessary total ALU requirement. At S=914, the six terminal vectors leave room for
at most 16 terminal ALUs, so startup must supply at least
`3239 + 8*914 + T2 − 875*12 − 16 = 35 + T2` scalar issues. At S=910, eight
terminal vectors exhaust the drain budget, so startup must supply at least
`3239 + 8*910 + T2 − 875*12 = 19 + T2`. Here T2 counts selected ternary ALU
encodings across the schedule. The checker adds an encoding to the startup
ALU tally only when its projected issue flag is true in ticks 0–3. For
example, the mode tuple (LOAD, ALU, LOAD) issues `c50` at tick 2, giving
total startup ALU counts of 36 at V4=12 and 20 at V4=14. Each selected
ternary ALU outside this window would use middle capacity in an extension
because its source deadline precedes the drain. The middle and terminal
calendars remain unverified for these startup assignments.

## Reproduce

The checker rebuilds the source projection and replays all archived cases.
It uses no solver search.

```sh
study=docs/research/native-w4-mode-ceilings
uv run python "$study/k5_release_choice.py" \
  docs/research/native-proof-strength/native-control.pb.gz \
  "$study/k5-repaired-cases.jsonl.gz"
```

The emitted JSON should match [the archived certificate](k5-release-choice.json).
