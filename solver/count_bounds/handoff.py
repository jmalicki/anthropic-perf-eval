"""Verified Stage 1 facts and nonbinding core hints for a fresh Stage 2 instance.

The envelope is an integrity/scope record, not a portable proof object: before
using restrictions, the consumer revalidates the incumbent and reruns the
existing count-bounds endpoint solves on the fresh instance. Typed-provider
bindings are advisory and must be derived by an application adapter.
"""
from __future__ import annotations

import copy
import hashlib
import json

from ortools.sat.python import cp_model

from . import bounds, stage1, stage2
from .instance import check_format, site_id
from .validate import validate


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'),
                                     ensure_ascii=True, allow_nan=False).encode()).hexdigest()


def instance_digest(inst):
    # The source-format digest may be a hash of raw bytes rather than canonical
    # JSON. Bind actual instance content, not its caller-supplied annotation.
    return digest({k: v for k, v in inst.items() if k not in ('_sha256', '_source_schedule')})


def lower_bound(inst, *, time_limit=10.0, det_time=5.0):
    model, h = stage1.build(inst)
    model.Minimize(h['M'])
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_time_in_seconds = time_limit
    solver.parameters.max_deterministic_time = det_time
    status = solver.Solve(model)
    return {'status': solver.StatusName(status),
            'value': int(solver.Value(h['M'])) if status == cp_model.OPTIMAL else None}


def classify(inst, restrictions, hints):
    by_site = {site_id(s): s for s in inst['sites']}
    excluded = restrictions.get('fix_not', {})
    if set(hints) - set(by_site):
        raise ValueError('hint names an unknown site')
    result = {}
    for sid, site in by_site.items():
        allowed = sorted(set(site['alts']) - set(excluded.get(sid, [])))
        if not allowed:
            raise ValueError('proved restrictions empty a site domain')
        hint = hints.get(sid)
        if hint is not None and hint not in site['alts']:
            raise ValueError('hint names an unknown encoding')
        result[sid] = {'proof_fixed': allowed[0] if len(allowed) == 1 else None,
                       'allowed_by_site_proof': allowed,
                       'proposed_hint': hint,
                       'adjustable': len(allowed) > 1}
    return result


def create(inst, incumbent, graph, interface, *, provider_selection, bindings,
           time_limit=10.0, det_time=5.0):
    """Produce the handoff from an already materialised, replayed incumbent.

    `bindings` maps selected typed provider IDs to site/encoding hints; it does
    not assert that those alternatives implement the interface. The caller must
    establish that separately. `graph` and `interface` must come from the fresh
    producer, not from untrusted envelope metadata.
    """
    check_format(inst)
    if not isinstance(graph, dict) or not graph or not isinstance(interface, dict) or not interface:
        raise ValueError('fresh graph and interface must be nonempty objects')
    if not isinstance(provider_selection, list) or any(not isinstance(p, str) or not p for p in provider_selection) or len(set(provider_selection)) != len(provider_selection):
        raise ValueError('provider selection must be a unique list')
    if set(provider_selection) != set(bindings):
        raise ValueError('bindings must match selected providers')
    hints = {}
    for provider in provider_selection:
        for sid, enc in bindings[provider].items():
            if sid in hints and hints[sid] != enc:
                raise ValueError('conflicting provider bindings')
            hints[sid] = enc
    if not validate(inst, incumbent)['ok']:
        raise ValueError('invalid incumbent')
    fresh = copy.deepcopy(inst)
    fresh['_sha256'] = instance_digest(inst)
    cert = bounds.derive(fresh, schedule=incumbent, time_limit=time_limit, det_time=det_time,
                         schedule_source='handoff incumbent')
    if cert['U'] is None or 'contradiction' in cert:
        raise ValueError('no valid bound certificate')
    lb = lower_bound(fresh, time_limit=time_limit, det_time=det_time)
    if lb['value'] is not None and lb['value'] > cert['U']:
        raise ValueError('relaxation lower bound contradicts incumbent')
    states = classify(fresh, cert['restrictions'], hints)
    return {'schema': 'count-bounds-handoff/1', 'instance_sha256': instance_digest(inst),
            'graph_sha256': digest(graph), 'interface_sha256': digest(interface),
            'incumbent_sha256': digest(incumbent), 'certificate': cert,
            'lower_bound': lb, 'upper_bound': cert['U'], 'provider_selection': provider_selection,
            'bindings': bindings, 'sites': states}


def verify(inst, incumbent, graph, interface, envelope, *, provider_selection, bindings,
           time_limit=10.0, det_time=5.0):
    """Re-prove all authority-bearing fields against the fresh producer input."""
    expected = create(inst, incumbent, graph, interface,
                      provider_selection=provider_selection, bindings=bindings,
                      time_limit=time_limit, det_time=det_time)
    supplied = copy.deepcopy(envelope)
    for record in (expected, supplied):
        record['certificate'].pop('wall', None)
    if supplied != expected:
        raise ValueError('stale, mismatched or unproved handoff')
    return expected


def consume(inst, incumbent, graph, interface, envelope, *, provider_selection, bindings,
            time_limit=10.0, det_time=5.0):
    """Re-prove the envelope and give its proposed encodings as nonbinding CP-SAT hints."""
    expected = verify(inst, incumbent, graph, interface, envelope, provider_selection=provider_selection,
                      bindings=bindings, time_limit=time_limit, det_time=det_time)
    cert = expected['certificate']
    built = stage2.build(inst, branch=cert['restrictions'], upper=cert['U'])
    for sid, state in expected['sites'].items():
        hint = state['proposed_hint']
        if hint is not None:
            lit = built.enc[sid][hint]
            if lit is not True:
                built.model.AddHint(lit, 1)
    result = stage2.run(built, inst, time_limit=time_limit, det_time=det_time)
    if result.get('schedule') is not None and not result['validation']['ok']:
        raise ValueError('Stage 2 returned an invalid witness')
    result['handoff'] = {'instance_sha256': expected['instance_sha256'],
                         'graph_sha256': expected['graph_sha256'],
                         'interface_sha256': expected['interface_sha256'],
                         'lower_bound': expected['lower_bound'], 'upper_bound': expected['upper_bound'],
                         'hinted_sites': {sid: state['proposed_hint'] for sid, state in expected['sites'].items()
                                          if state['proposed_hint'] is not None}}
    return result


def check_materialization(graph, interface, envelope, scheduler, encoding):
    """Check a compiler lowering after the handoff was separately consumed.

    This checks the existing materialiser contract, not semantic equivalence or
    memory safety. The caller must still run the application replay/proof.
    """
    from pathlib import Path
    from .replay import implements
    if digest(graph) != envelope['graph_sha256'] or digest(interface) != envelope['interface_sha256']:
        raise ValueError('stale graph or interface at materialization')
    built = scheduler if isinstance(scheduler, dict) else json.loads(Path(scheduler).read_text())
    if any(form in ('a', 'b', 'c') for form in encoding.values()):
        raise ValueError('address-form graph changes require a verified graph-correspondence adapter')
    def structure(document):
        ops = document.get('ssa_ops')
        if not isinstance(ops, list):
            raise ValueError('missing SSA graph')
        records = [{k: v for k, v in op.items() if k != 'cycle'} for op in ops]
        ids = [op.get('id') for op in records]
        if len(set(ids)) != len(ids) or any(i is None for i in ids):
            raise ValueError('missing or duplicate SSA IDs')
        return sorted(records, key=lambda op: op['id'])
    if (structure(graph) != structure(built) or any(graph.get(k) != built.get(k)
            for k in ('vector_group_lanes', 'vreg_count'))):
        raise ValueError('materialized full SSA graph differs in structure or ordered operands')
    return implements(built, encoding, require_all=True, source=graph)


def replay_materialized(inst, incumbent, graph, interface, envelope, solution, kernel_path, scheduler_path,
                        *, provider_selection, bindings, time_limit=10.0, det_time=5.0):
    """Revalidate a Stage 2 witness, its compiler lowering, and both simulator layouts.

    Abstract makespan bounds and the observed simulator cycle count are distinct
    metrics. A caller must derive `interface` from the actual adapter; this
    function does not prove arbitrary provider semantics or memory effects.
    """
    from .replay import replay
    proof = verify(inst, incumbent, graph, interface, envelope, provider_selection=provider_selection,
                   bindings=bindings, time_limit=time_limit, det_time=det_time)
    schedule = solution.get('schedule')
    if not schedule or not validate(inst, schedule, solution.get('value'))['ok']:
        raise ValueError('invalid Stage 2 witness')
    if solution.get('value') is None or solution['value'] > proof['upper_bound']:
        raise ValueError('Stage 2 witness exceeds certified cutoff')
    encoding = schedule['encoding']
    bounds.check_contains(proof['certificate'], encoding)
    matched = check_materialization(graph, interface, proof, scheduler_path, encoding)
    executed = replay(kernel_path, scheduler_path)
    return {'instance_sha256': proof['instance_sha256'], 'graph_sha256': proof['graph_sha256'],
            'interface_sha256': proof['interface_sha256'], 'lower_bound': proof['lower_bound'],
            'upper_bound': proof['upper_bound'], 'abstract_makespan': solution['value'],
            'materialization': matched, 'replay': executed}
