# Mode-dependent delays in the native compiler export

The archived full compiler model contains 1,280 select precedence constraints and 128 shared-subtraction constraints whose third variable encodes an instruction choice. A graph built solely from two-variable rows misses a dependency in each. CP-SAT receives the original three-variable constraints in every case.

In original row 237206, an active shared subtraction starts at least one tick after its producer. When the producer also chooses its select encoding, that delay grows to two ticks. The active-subtraction guard applies to both deductions. The [receipt](full.json) gives the signed conditions and clock names for this row and an unconditional select example.

From the repository root, run the following with the standalone package dependencies installed.

```sh
PYTHONPATH=packages/cpsat_lab python docs/research/cpsat-lab-clock-lags/study.py \
    docs/research/native-proof-strength/native-control.pb.gz
```

The script locates the compiler's issue and derived clocks by name, calls the [portable projection](../../../packages/cpsat_lab/docs/clock-lags.md), and groups derived edges by their original compiler constraint. The receipt counts distinct source constraints. It establishes coverage of these two source families. Solver effort requires a separate matched optimization comparison.
