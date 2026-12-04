# Five-choice service through the final ten ticks

At makespan 882, the branch with five optional vector issues must fit 52,695 weighted lanes. There are 52,560 slots between its three-tick startup and drain. With startup at most 74 and drain credit at most 64, at most three lanes of endpoint or middle capacity can go unused in total. A missing vector issue costs eight lanes. Every middle tick must therefore use six counted vectors, including the final seven middle ticks examined here. All optional vector issues have source deadlines at or before tick 846, so only compulsory work counts in the retained suffix.

A reverse projection with all STORE identities, issue clocks and original Boolean modes open admits the following calendar. The final STORE owners in this witness are 12023 and 12024 at tick 880, and 12025 and 12026 at tick 881.

| Tick | 872 | 873 | 874 | 875 | 876 | 877 | 878 | 879 | 880 | 881 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Core ALU | 12 | 12 | 12 | 12 | 12 | 12 | 9 | 0 | 0 | 0 |
| Core VALU | 6 | 6 | 6 | 6 | 6 | 6 | 6 | 6 | 2 | 0 |

The middle work is 417 out of 420 lanes, and the actual drain work is 64. Four FMA choices and their shared CSE mode give K=5. The terminal shift count X is zero. The original shift-sum equality can attain S=910, 911 or 912 by completing omitted shift bits. Only the projected clocks, represented modes and resource rows have been checked. Coupling the remaining schedule to a compatible startup remains open.

The constructive seed starts from the archived advance-542 assignment. It delays one earlier STORE and three of its scalar predecessors, uses the newly available middle capacity for three more ALUs at tick 878, and changes source options whose vector issue lies outside the retained suffix. Each compressed assignment is replayed against its exact projected proto. The ten-tick projection checks 134,500 rows. A separate five-tick solve with all original choices free found X=2 in 1.099027 deterministic units, with 117 of 120 middle lanes and 64 actual drain lanes. The data therefore also distinguish an eight-vector drain from a drain using equivalent scalar work.

From the repository root, the following command checks the ten-tick result without running search.

```sh
study=docs/research/native-suffix-projection
python "$study/k5_reverse.py" docs/research/native-proof-strength/native-control.pb.gz --width 10 --replay "$study/k5-reverse-w10-direct-witness.json.gz"
```

A second ten-tick assignment fills all 420 middle slots and all 64 drain lanes, with the same terminal owners, zero terminal shifts and five optional choices. It delays six scalar predecessors alongside STORE c12013 and six more scalar lanes from tick 877 to 878. Ticks 872 through 878 then each contain 12 ALU and six VALU issues. This removes the three vacancies in the first witness, allowing all three global slack lanes to occur outside the retained window. The full projection was replayed and required no solver search. Use k5-reverse-w10-zero-witness.json.gz with --replay or k5-reverse-zero-seed.json with --seed-values and --direct-seed to reproduce it.
