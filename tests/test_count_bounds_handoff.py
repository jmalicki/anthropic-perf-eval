import copy

import pytest

from solver.count_bounds import handoff, stage2
from solver.count_bounds.instance import INSTANCE_DIR, load


def example():
    inst = load(INSTANCE_DIR / 'adv_tie_at_U.json')
    incumbent = stage2.solve(inst, time_limit=5, det_time=5)['schedule']
    graph = {'ssa_ops': [{'id': 1, 'opcode': 'select'}], 'emission': 'fresh'}
    interface = {'inputs': [{'key': 'x', 'kind': 'word'}],
                 'outputs': [{'key': 'v', 'kind': 'word'}], 'memory_effect': 'none'}
    providers, bindings = ['typed-provider-b'], {'typed-provider-b': {'P': 'b'}}
    return inst, incumbent, graph, interface, providers, bindings


def build(args):
    inst, incumbent, graph, interface, providers, bindings = args
    return handoff.create(inst, incumbent, graph, interface, provider_selection=providers, bindings=bindings)


def run(args, env):
    inst, incumbent, graph, interface, providers, bindings = args
    return handoff.consume(inst, incumbent, graph, interface, env,
                           provider_selection=providers, bindings=bindings)


def test_core_hint_is_nonbinding_and_every_optimal_tie_survives():
    args = example(); inst = args[0]; env = build(args)
    assert env['sites']['Q']['proof_fixed'] == 'a'
    assert env['sites']['P'] == {'proof_fixed': None, 'allowed_by_site_proof': ['a', 'b'],
                                 'proposed_hint': 'b', 'adjustable': True}
    assert env['lower_bound']['value'] == env['upper_bound'] == 3
    unrestricted = stage2.optimal_choice_set(inst)
    restricted = stage2.optimal_choice_set(inst, branch=env['certificate']['restrictions'])
    assert unrestricted[0] == restricted[0] == 3
    assert {tuple(sorted(x.items())) for x in unrestricted[1]} == {tuple(sorted(x.items())) for x in restricted[1]}
    assert len(unrestricted[1]) == 2
    chosen = run(args, env)
    assert chosen['status'] == 'OPTIMAL' and chosen['value'] == 3 and chosen['validation']['ok']
    assert chosen['handoff']['hinted_sites'] == {'P': 'b'}


def test_tampered_certificate_graph_interface_core_and_incumbent_rejected():
    args = example(); env = build(args)
    forged = copy.deepcopy(env); forged['certificate']['restrictions'] = {}
    with pytest.raises(ValueError, match='stale'):
        run(args, forged)
    forged = copy.deepcopy(env); forged['lower_bound']['value'] = 999
    with pytest.raises(ValueError, match='stale'):
        run(args, forged)
    for index, replacement in [(2, {'ssa_ops': [], 'emission': 'changed'}),
                               (3, {'inputs': [], 'outputs': [], 'memory_effect': 'changed'}),
                               (4, ['different-provider'])]:
        changed = list(args); changed[index] = replacement
        with pytest.raises(ValueError):
            run(changed, env)
    changed = list(args); changed[1] = copy.deepcopy(args[1]); changed[1]['ops'].pop(next(iter(changed[1]['ops'])))
    with pytest.raises(ValueError, match='invalid incumbent'):
        run(changed, env)


def test_unproved_results_do_not_turn_into_fixes():
    args = example(); inst, incumbent, graph, interface, providers, bindings = args
    env = handoff.create(inst, incumbent, graph, interface, provider_selection=providers,
                         bindings=bindings, det_time=0)
    assert env['lower_bound']['value'] is None
    assert env['certificate']['restrictions'] == {}
    assert all(site['proof_fixed'] is None for site in env['sites'].values())
    forged = copy.deepcopy(env)
    forged['certificate']['endpoints'][next(iter(forged['certificate']['endpoints']))]['min']['proved'] = 9
    with pytest.raises(ValueError, match='stale'):
        handoff.consume(inst, incumbent, graph, interface, forged,
                        provider_selection=providers, bindings=bindings, det_time=0)


def test_replay_requires_verified_selection_and_propagates_bound_scope(monkeypatch):
    from solver.count_bounds import replay
    args = example(); env = build(args); solution = run(args, env)
    calls = []
    def implements(scheduler, encoding, *, require_all, source):
        calls.append(('implements', scheduler, encoding, require_all, source))
        return {'checked': sorted(encoding), 'unchecked': []}
    def replay_kernel(kernel, scheduler):
        calls.append(('replay', kernel, scheduler))
        return {'cycles': 10, 'dataflow': 'PROVED'}
    monkeypatch.setattr(replay, 'implements', implements)
    monkeypatch.setattr(replay, 'replay', replay_kernel)
    result = handoff.replay_materialized(*args[:4], env, solution, 'kernel.json', 'schedule.json',
                                         provider_selection=args[4], bindings=args[5])
    assert [c[0] for c in calls] == ['implements', 'replay']
    assert calls[0][2] == solution['schedule']['encoding'] and calls[0][3] is True
    assert result['abstract_makespan'] == 3 and result['replay']['cycles'] == 10
    assert result['graph_sha256'] == env['graph_sha256']
    bad = copy.deepcopy(solution); bad['schedule']['ops'].pop(next(iter(bad['schedule']['ops'])))
    with pytest.raises(ValueError, match='invalid Stage 2 witness'):
        handoff.replay_materialized(*args[:4], env, bad, 'kernel.json', 'schedule.json',
                                    provider_selection=args[4], bindings=args[5])
    assert len(calls) == 2
