import gzip,json,hashlib
from pathlib import Path
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model
from scripts.research.coarse_issue_buckets import add_buckets
from scripts.research.cpsat_proto_ops import to_solver_model

raw=gzip.decompress(Path('docs/research/cpsat-lab-reduced/native-model.pb.gz').read_bytes())
solution=json.loads(gzip.decompress(Path('docs/research/cpsat-lab-reduced/native-97.solution.json.gz').read_bytes()))
print('source',hashlib.sha256(raw).hexdigest(),'assignment',len(solution),flush=True)
for arm in ('control','buckets'):
 p=cp_model_pb2.CpModelProto.FromString(raw)
 stats=add_buckets(p,8,96) if arm=='buckets' else {}
 p.ClearField('solution_hint');p.solution_hint.vars.extend(range(len(solution)));p.solution_hint.values.extend(solution)
 mindex=next(i for i,v in enumerate(p.variables) if v.name=='makespan')
 for mode in (['witness','target'] if arm=='buckets' else ['target']):
  q=cp_model_pb2.CpModelProto();q.CopyFrom(p)
  row=q.constraints.add().linear;row.vars.append(mindex);row.coeffs.append(1);row.domain.extend([-(1<<63),97 if mode=='witness' else 96])
  if mode=='witness':
   for i,v in enumerate(solution):
    row=q.constraints.add().linear;row.vars.append(i);row.coeffs.append(1);row.domain.extend([v,v])
  m=to_solver_model(q);err=m.validate()
  if err:raise ValueError(err)
  s=cp_model.CpSolver();s.parameters.num_workers=1;s.parameters.random_seed=0;s.parameters.interleave_search=True;s.parameters.randomize_search=True;s.parameters.linearization_level=2;s.parameters.cp_model_probing_level=2;s.parameters.max_deterministic_time=2;s.parameters.max_time_in_seconds=600
  status=s.status_name(s.solve(m));r=s.response_proto
  print(json.dumps({'arm':arm,'mode':mode,'stats':stats,'status':status,'bound':r.best_objective_bound,'objective':r.objective_value if status in ('OPTIMAL','FEASIBLE') else None,'deterministic_time':r.deterministic_time,'branches':r.num_branches,'conflicts':r.num_conflicts,'wall_seconds':r.wall_time,'budget':2,'backstop':600}),flush=True)
