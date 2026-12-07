"""Append checked FLOW projection bounds without fixing any native choices."""

import hashlib
import importlib.util
from pathlib import Path

from ortools.sat import cp_model_pb2

CERT = Path(__file__).resolve().parents[1] / "cpsat-lab-three-round-core/certificate.py"
spec = importlib.util.spec_from_file_location("native_flow_certificate", CERT)
certificate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(certificate)
MAX = (1 << 63) - 1


def row(proto, name, terms, lo, hi=MAX):
    target = proto.constraints.add(name=name).linear
    target.vars.extend(v for v, _ in terms)
    target.coeffs.extend(k for _, k in terms)
    target.domain.extend([lo, hi])


def augment(raw, variant):
    if variant not in ("five", "seven", "scalar"):
        raise ValueError("expected five, seven, or scalar")
    if hashlib.sha256(raw).hexdigest() != certificate.DIGEST:
        raise ValueError("unexpected native model")
    proto = cp_model_pb2.CpModelProto.FromString(raw)
    certificate.check_model(proto)
    index = {v.name: i for i, v in enumerate(proto.variables) if v.name}
    m = index["makespan"]
    pairs = [(index[f"select_choice_{a}"], index[f"select_choice_{b}"]) for a, b, _ in certificate.CHAINS]
    modes = [v for pair in pairs for v in pair]
    if len(set(modes)) != 8:
        raise ValueError("expected eight distinct Boolean modes")
    if variant == "scalar":
        row(proto, "summed_select_path_and_flow", [(m, 5)], 266)
    else:
        for (first, second, _), (x, y) in zip(certificate.CHAINS, pairs, strict=True):
            row(proto, f"select_pair_tail_{first}_{second}", [(m, 1), (x, -1), (y, -1)], 52)
        row(proto, "select_flow_before_drain", [(m, 1), *((v, 1) for v in modes)], 58)
    if variant == "seven":
        counts = [[], []]
        hint = dict(zip(proto.solution_hint.vars, proto.solution_hint.values, strict=True))
        for i, (x, y) in enumerate(pairs):
            for flip, (a, b) in enumerate(((x, y), (y, x))):
                # z <=> (a == 0 and b == 1)
                z = len(proto.variables)
                proto.variables.add(name=f"flow_type_{i}_{flip}", domain=[0, 1])
                row(proto, f"flow_type_not_{i}_{flip}", [(z, 1), (a, 1)], -(1 << 63), 1)
                row(proto, f"flow_type_yes_{i}_{flip}", [(z, 1), (b, -1)], -(1 << 63), 0)
                row(proto, f"flow_type_both_{i}_{flip}", [(z, 1), (a, 1), (b, -1)], 0)
                if a in hint and b in hint:
                    proto.solution_hint.vars.append(z)
                    proto.solution_hint.values.append(int(hint[a] == 0 and hint[b] == 1))
                counts[flip].append(z)
        for i, group in enumerate(counts):
            row(proto, f"flow_type_window_{i}", [(m, 1), *((z, -1) for z in group)], 52)
    return proto.SerializeToString(deterministic=True)
