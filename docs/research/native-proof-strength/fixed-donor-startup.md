# Startup projection for the fixed 905-shift donor

The archived 883-cycle mode tuple activates 5,273 compulsory VALU issues. At H882, tick 0 through 3 provides at most 14 compulsory VALUs, ticks 4 through 878 have 5,250 VALU slots, and the fixed-mode paths to terminal STORE owners admit at most eight drain VALUs. The resulting 5,272-slot bound excludes that tuple at H882.

Changing original mode `shift_878` and the original shift count to 905 preserves the complete 883 assignment. Direct replay checks every original row under that two-entry change. At H882, the donor retains 5,272 compulsory VALU issues and activates zero optional VALU modes. Every bound in the preceding slot calculation must therefore be tight.

The fixed-mode projections retain active original unit issues on ALU, VALU, LOAD, FLOW and STORE and strengthen the original signed precedences with source choice lags. A source digest and model digest bind each receipt. At W4, the donor attains 14 compulsory VALUs and three compulsory ALUs. The 14 VALUs issue in four counts of 1, 1, 6 and 6. A complete Boolean assignment and its exact original issue dates replay against every projected row.

The W7 test allows all W4 assignments of this donor. It requires exactly 14 VALUs in ticks 0 through 3 and exactly six in each of ticks 4, 5 and 6. An independent fixed-mode owner audit bounds weighted drain work by 64. The eight necessary drain VALUs consume all 64 lanes, leaving zero core ALU slots in the drain. Thus 10,479 core ALUs and 10,464 possible core ALU slots from tick 7 to the drain require at least 15 core ALUs in W7.

The W7 projection is feasible after 1.033906 deterministic time units. Its VALU counts are 1, 2, 5, 6, 6, 6 and 6, and its core ALU counts are 0, 0, 3, 2, 4, 2 and 4. The witness passes complete projection replay and attains exactly 15 core ALUs. The coupled calendar replay proves this particular seven-tick issue set cannot extend to H882. See the [next-tick availability test](../native-boundary-transfer/README.md).

Run from the repository root with the project Python environment. Replay uses the locally archived source and checks the complete saved projection assignment without solver search.

```sh
export PYTHONPATH=packages/cpsat_lab:.
proof=docs/research/native-proof-strength
python "$proof/fixed_donor_startup.py" --width 4 --replay "$proof/donor-w4-witness.json.gz"
python "$proof/fixed_donor_startup.py" --width 7 --replay "$proof/donor-w7-witness.json.gz"
```

For either bounded feasibility decision, omit `--replay` and use the project solver slot. These projections retain the named timing and capacity premises while leaving other source constraints outside their scope.
