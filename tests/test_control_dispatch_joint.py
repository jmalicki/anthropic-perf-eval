import itertools
import pytest
import problem
from upstream.tests import frozen_problem
from solver.control_dispatch import joint
from solver.count_bounds import providers as api


def count_floor(prob,cover):
    byid={p.id:p for p in prob.providers};rows=[byid[x].work.resources() for x in cover]
    values=[prob.background.resources()[i]+sum(r[i] for r in rows) for i in range(4)]
    return max((x+y-1)//y for x,y in zip(values,(60,2,2,1)))


@pytest.mark.parametrize('background',[api.Work(),api.Work(alu=538),api.Work(flow=7)])
def test_joint_macro_and_exhaustive_covers_agree(background):
    prob=joint.problem(background); cs=list(joint.covers())
    for cover in cs: api.validate_cover(prob,cover)
    optimum=min(count_floor(prob,c) for c in cs)
    ties={frozenset(c) for c in cs if count_floor(prob,c)==optimum}
    result=api.solve(prob,tie_limit=32)
    assert result['status']=='OPTIMAL' and result['objective']==optimum and result['ties_complete']
    assert {frozenset(c) for c in result['covers']}==ties


@pytest.mark.parametrize('module',[problem,frozen_problem])
def test_joint_real_lowering_all_covers_and_keys(module):
    results={}
    for cover in joint.covers():
        elapsed=[]
        for key in range(4):
            code=joint.materialize(cover,7)
            m=module.Machine([0]*32,[{}]*7+list(code),module.DebugInfo(scratch_map={}))
            s=m.cores[0].scratch;s[1]=key>>1;s[2]=key&1;s[3]=1
            s[8:11]=[20,21,22];s[16]=23;s[64:76]=range(12);s[80:84]=range(100,104)
            m.enable_pause=False;m.enable_debug=False;m.run()
            assert m.mem[20:24]==[key,4+key,8+key,100+key]
            elapsed.append(m.cycle)
        assert len(set(elapsed))==1
        results[cover]=elapsed[0]
    best=min(results.values())
    assert best==12
    assert any('user.0.dispatch.shared' in c and 'user.1.select.shared' in c for c,v in results.items() if v==best)
    assert any('key.shared' in c for c,v in results.items() if v==best)


def test_macro_then_micro_matches_exhaustive_fixed_calendar_oracle():
    prob=joint.problem();macro=api.solve(prob,tie_limit=32)
    assert macro['status']=='OPTIMAL' and macro['ties_complete'] and len(macro['covers'])==8
    times={}
    for cover in joint.covers():
        observed=[]
        for key in range(4):
            m=problem.Machine([0]*32,list(joint.materialize(cover)),problem.DebugInfo(scratch_map={}))
            s=m.cores[0].scratch;s[1]=key>>1;s[2]=key&1;s[3]=1
            s[8:11]=[20,21,22];s[16]=23;s[64:76]=range(12);s[80:84]=range(100,104)
            m.enable_pause=False;m.enable_debug=False;m.run()
            assert m.mem[20:24]==[key,4+key,8+key,100+key]
            observed.append(m.cycle)
        times[frozenset(cover)]=tuple(observed)
    model={frozenset(c):times[frozenset(c)] for c in macro['covers']}
    micro=joint.micro_choose(model)
    brute=min(max(cost) for cost in times.values())
    ties={c for c,cost in times.items() if max(cost)==brute}
    assert micro['status']=='OPTIMAL' and micro['best']==brute==12
    assert set(micro['covers'])==ties and len(ties)==2
    assert micro['bools']==8 and micro['path_rows']==4
    assert any('user.0.dispatch.shared' in c and 'user.1.select.shared' in c for c in ties)
    assert all('key.shared' in c for c in ties)


def test_joint_selected_payloads_are_equal_for_all_word_inputs():
    import z3
    x,y=z3.BitVecs('joint_x joint_y',32)
    payload=z3.BitVecs(' '.join('joint_v'+str(i) for i in range(16)),32)
    key=2*(x&1)+(y&1)
    for choice in range(4):
        solver=z3.Solver();solver.add(key==choice)
        for i in range(4):
            a,b,c,d=payload[4*i:4*i+4]
            tree=z3.If((x&1)!=0,z3.If((y&1)!=0,d,c),z3.If((y&1)!=0,b,a))
            solver.push();solver.add(tree!=payload[4*i+choice]);assert solver.check()==z3.unsat;solver.pop()
