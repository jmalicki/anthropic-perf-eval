# Capacitated assignment and choice supports

`capacity_matching(domains, capacities)` assigns the maximum number of unit jobs to ports. Each job uses one unit of capacity from at most one port in its domain. Port indices start at zero. Capacities are nonnegative integers. Repeated port indices in a domain count once, and a job with an empty domain stays unmatched.

The returned `CapacityMatching` describes this assignment object and its maximum-cardinality matchings.

| Field | Meaning |
| --- | --- |
| `minimum_unmatched` | Number of jobs left unmatched in every maximum matching. |
| `deficient_jobs` | A tuple of job indices in the source side of the residual minimum cut. For this cohort `J`, the difference between `len(J)` and the total capacity of the union of its original domains equals `minimum_unmatched`. |
| `supported_ports` | For each job, the set of ports that can serve that job in at least one maximum matching. |
| `can_be_unmatched` | For each job, whether a maximum matching exists that leaves it out. |

Each reported choice has its own witness matching. A combination of choices still needs a joint feasibility check. When domains and capacities relax a larger model, the deficiency lower-bounds its unmatched jobs. The support filter applies to solutions attaining the maximum matching cardinality. Additional timing, precedence, or compatibility constraints can alter which choices occur in the larger model.

## Flexible service teams

An electrical team can take one job and a mechanical team can take two. Jobs 0 and 1 require an electrician, job 2 can go to either team, and job 3 requires a mechanic.

```python
from cpsat_lab.capacity_matching import capacity_matching

result = capacity_matching([(0,), (0,), (0, 1), (1,)], [1, 2])
assert result.minimum_unmatched == 1
assert result.deficient_jobs == (0, 1)
assert result.supported_ports == ({0}, {0}, {1}, {1})
assert result.can_be_unmatched == (True, True, False, False)
```

The first two jobs compete for one electrical slot. Either can be left out. To serve three jobs, the flexible job must go to the mechanical team alongside job 3.

## Proof method

The network gives source-to-job arcs capacity one, port-to-sink arcs the port capacity, and each job-to-port arc a capacity larger than the number of jobs. A minimum cut can cut every source-to-job arc at total cost equal to the number of jobs. Therefore it keeps the whole neighborhood of every source-side job on the source side. Subtracting the cut capacity from the number of jobs gives the cohort's Hall deficiency.

The difference of any two maximum flows is a residual circulation. Sending a unit around a residual cycle preserves the maximum flow value. An unused job-to-port arc can gain flow exactly when its endpoints lie in the same residual strongly connected component. For a matched job to stay unmatched, its reverse arc to the source must lie on such a cycle. The implementation uses one maximum flow and linear residual passes. The support argument follows [Régin, *Generalized Arc Consistency for Global Cardinality Constraint*, AAAI 1996](https://aaai.org/Papers/AAAI/1996/AAAI96-031.pdf).
