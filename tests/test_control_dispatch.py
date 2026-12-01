import random
import pytest
import z3
import problem
from upstream.tests import frozen_problem
from solver.control_dispatch.switch import materialize, provider_alternatives, plan_and_materialize, validate_abi, coissue_independent_scalar_work

@pytest.mark.parametrize('module',[problem,frozen_problem])
@pytest.mark.parametrize('kind',['select','dispatch'])
@pytest.mark.parametrize('base',[0,11])
def test_all_switch_paths_and_relocation(module,kind,base):
    for k in range(4):
        for seed in range(4):
            rng=random.Random(seed); values=[rng.getrandbits(32) for _ in range(12)]
            a=materialize(kind,base); mem=[0]*30
            m=module.Machine(mem,[{}]*base+list(a.instructions),module.DebugInfo(scratch_map={}))
            s=m.cores[0].scratch;s[1]=k>>1;s[2]=k&1;s[3]=1;s[8:11]=[20,21,22];s[64:76]=values
            m.enable_pause=False;m.enable_debug=False;m.run()
            assert m.mem[20:23]==[values[4*i+k] for i in range(3)]
            assert m.cycle==a.path_cycles[k]==a.worst_cycles


def test_symbolic_path_equivalence_for_all_words():
    values=z3.BitVecs(' '.join('v'+str(i) for i in range(12)),32)
    b0,b1=z3.BitVecs('b0 b1',32);k=2*(b0&1)+(b1&1)
    for key in range(4):
        s=z3.Solver();s.add(k==key)
        for i in range(3):
            x=values[4*i:4*i+4]
            select=z3.If((b0&1)!=0,z3.If((b1&1)!=0,x[3],x[2]),z3.If((b1&1)!=0,x[1],x[0]))
            s.push();s.add(select!=x[key]);assert s.check()==z3.unsat;s.pop()


def test_invalid_relocation():
    with pytest.raises(ValueError): materialize('dispatch',2**32-1)
    with pytest.raises(ValueError): materialize('other')
    with pytest.raises(ValueError): materialize('dispatch',0.5)
    with pytest.raises(ValueError): materialize('dispatch',True)


@pytest.mark.parametrize('background,expected',[(0,'switch.dispatch'),(538,'switch.select')])
def test_joint_stage1_picks_both_real_encodings(background,expected):
    from solver.count_bounds import providers as api
    choices=provider_alternatives(api)
    instance=api.Problem(inputs=choices[0].inputs,demanded=choices[0].outputs,
                        providers=choices,baseline=('switch.select',),
                        background=api.Work(alu=background))
    result=api.solve(instance)
    assert result['status']=='OPTIMAL' and result['ties_complete']
    assert result['covers']==[(expected,)]
    selected,chosen=plan_and_materialize(api.Work(alu=background),7)
    assert selected['covers']==[(expected,)]
    assert chosen.worst_cycles==max(chosen.path_cycles)
    assert chosen.code_bundles==len(chosen.instructions)
    for module in (problem,frozen_problem):
        for key in range(4):
            mem=[0]*24
            m=module.Machine(mem,[{}]*7+list(chosen.instructions),module.DebugInfo(scratch_map={}))
            s=m.cores[0].scratch;s[1]=key>>1;s[2]=key&1;s[3]=1;s[8:11]=[20,21,22];s[64:76]=range(12)
            m.enable_debug=False;m.enable_pause=False;m.run()
            assert m.mem[20:23]==[key,4+key,8+key] and m.cycle==chosen.path_cycles[key]


def test_unknown_or_feasible_solver_keeps_validated_baseline(monkeypatch):
    from solver.count_bounds import providers as api
    for status in ('UNKNOWN','FEASIBLE'):
        monkeypatch.setattr(api,'solve',lambda problem: {'status':status,'covers':[('switch.dispatch',)]})
        result,choice=plan_and_materialize(api.Work())
        assert result['status']==status and choice.id=='select'


def test_abi_rejects_alias_bad_constant_and_out_of_range():
    scratch=[0]*76;scratch[3]=1;scratch[8:11]=[20,21,22]
    validate_abi(scratch,24)
    for bad in ([20,20,22],[20,21,24]):
        scratch[8:11]=bad
        with pytest.raises(ValueError):validate_abi(scratch,24)
    scratch[8:11]=[20,21,22];scratch[3]=2
    with pytest.raises(ValueError):validate_abi(scratch,24)


@pytest.mark.parametrize('module',[problem,frozen_problem])
def test_count_model_preference_is_not_a_scheduled_cycle_claim(module):
    from solver.count_bounds import providers as api
    # 538 real scalar instructions, serialized before the region as one fixed
    # feasible context. Other schedules may overlap them; no optimum is claimed.
    background=[]
    for start in range(0,538,12):
        background.append({'alu':[('+',100+j,0,0) for j in range(min(12,538-start))]})
    selection,_=plan_and_materialize(api.Work(alu=538),len(background))
    assert selection['covers']==[('switch.select',)]
    measured={}
    for kind in ('select','dispatch'):
        region=materialize(kind,len(background))
        m=module.Machine([0]*24,background+list(region.instructions),module.DebugInfo(scratch_map={}))
        s=m.cores[0].scratch;s[1]=1;s[2]=0;s[3]=1;s[8:11]=[20,21,22];s[64:76]=range(12)
        validate_abi(s,len(m.mem));m.enable_debug=False;m.enable_pause=False;m.run()
        assert m.mem[20:23]==[2,6,10]
        measured[kind]=m.cycle
    assert measured=={'select':56,'dispatch':53}


@pytest.mark.parametrize('module',[problem,frozen_problem])
def test_movable_independent_background_is_coissued_on_every_path(module):
    class CountMachine(module.Machine):
        def __init__(self,*args,**kwargs):
            super().__init__(*args,**kwargs);self.background_ops=0
        def step(self,bundle,core):
            self.background_ops+=sum(800<=slot[1]<1338 for slot in bundle.get('alu',()))
            return super().step(bundle,core)
    for kind,expected in (('select',45),('dispatch',46)):
        code=coissue_independent_scalar_work(kind,538)
        for key in range(4):
            m=CountMachine([0]*24,list(code),module.DebugInfo(scratch_map={}))
            s=m.cores[0].scratch;s[1]=key>>1;s[2]=key&1;s[3]=1;s[8:11]=[20,21,22];s[64:76]=range(12)
            inputs=[(0x1234567+17*i)&0xffffffff for i in range(538)]
            s[200:738]=inputs
            validate_abi(s,len(m.mem));m.enable_debug=False;m.enable_pause=False;m.run()
            assert m.mem[20:23]==[key,4+key,8+key]
            assert m.cycle==expected and m.background_ops==538
            assert s[800:1338]==[(x+1)&0xffffffff for x in inputs]


def test_ir_candidate_discovery_preserves_vector_lane_liveness():
    from scripts.research.discover_jump_candidates import discover
    def v(i): return {'VReg':{'id':i,'width':'vector'}}
    data={'ssa_ops':[{'id':1,'engine':'flow','opcode':'vselect','dest':'v10_v','srcs':[v(2),v(3),v(4)]},
                     {'id':2,'engine':'flow','opcode':'vselect','dest':'v11_v','srcs':[v(2),v(3),v(4)]},
                     {'id':3,'engine':'valu','opcode':'+','dest':'v12_v','srcs':[v(10),v(11)]}]}
    assert discover(data)[0]['retained_for_partial_key']==2

@pytest.mark.parametrize('module',[problem,frozen_problem])
def test_correlated_cfg_worst_path_is_not_sum_of_independent_maxima(module):
    from solver.control_dispatch.paths import Case, summarize, correlated_example
    code,cases=correlated_example()
    one=summarize(((0,),(1,)),(Case((0,),(2,)),Case((1,),(5,))))
    assert one['path_cycles']=={(0,):2,(1,):5} and one['worst_case']==5
    bound=summarize(((0,),(1,)),cases)
    assert len(code)==12 and bound['path_cycles']=={(0,):7,(1,):7}
    assert bound['worst_case']==7 and bound['independent_stage_maxima']==10
    for key in (0,1):
        m=module.Machine([],list(code),module.DebugInfo(scratch_map={}))
        m.cores[0].scratch[1]=key;m.cores[0].scratch[3]=1
        m.enable_debug=False;m.enable_pause=False;m.run()
        assert m.cycle==bound['path_cycles'][(key,)] and m.cores[0].scratch[100]==5
    with pytest.raises(ValueError):summarize(((0,),(1,)),(Case((0,),(2,5)),))


def test_correlated_path_envelope_exports_actual_work():
    from dataclasses import dataclass
    from types import SimpleNamespace
    from solver.control_dispatch.paths import correlated_envelope
    from solver.count_bounds.providers import Work
    @dataclass(frozen=True)
    class Scenario:
        id: str
        providers: tuple
    @dataclass(frozen=True)
    class PathEnvelope:
        scenarios: tuple
        complete: bool
        unresolved: tuple
    env=correlated_envelope(SimpleNamespace(Work=Work,Scenario=Scenario,PathEnvelope=PathEnvelope))
    assert env.complete and not env.unresolved
    assert [(s.id,[(p,w.alu,w.flow) for p,w in s.providers]) for s in env.scenarios]==[
        ('key.0',[('branch.0',1,2),('branch.1',4,2)]),
        ('key.1',[('branch.0',4,2),('branch.1',1,2)])]


def test_correlated_envelope_integrates_with_path_aware_core_when_present():
    from solver.control_dispatch.paths import correlated_envelope
    from solver.count_bounds import providers as api
    if not hasattr(api,'PathEnvelope'):
        pytest.skip('path-aware provider API is a separate dependency')
    source,mid,out=(api.Port(name,'value') for name in ('source','mid','out'))
    a=api.Provider('branch.0',(source,),(mid,),api.Work(alu=4,flow=2))
    b=api.Provider('branch.1',(mid,),(out,),api.Work(alu=4,flow=2))
    problem=api.Problem((source,),(out,),(a,b),('branch.0','branch.1'))
    result=api.solve(problem,paths=correlated_envelope(api))
    assert result['status']=='OPTIMAL' and result['objective']==4
    assert result['path_coverage_complete'] and set(result['modeled_paths'])=={'key.0','key.1'}
