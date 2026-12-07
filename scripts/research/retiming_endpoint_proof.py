"""Repository adapter for bounded fixed-instruction endpoint proofs."""

from packages.cpsat_lab.cpsat_lab import endpoint_windows
from scripts.kernel_lift import CAP

# Preserve the historical engine traversal and deterministic probe receipts.
_CAPACITIES = {engine: CAP[engine] for engine in ("load", "flow", "store", "valu", "alu")}


def supported(graph):
    return endpoint_windows.supported(graph, _CAPACITIES)


def weighted_paths(graph, **limits):
    return endpoint_windows.weighted_paths(graph, _CAPACITIES, **limits)


def prune_endpoints(graph, low, high, **limits):
    return endpoint_windows.prune_endpoints(graph, low, high, _CAPACITIES, **limits)


def verify_endpoint_proof(graph, horizon, steps, conflict):
    endpoint_windows.verify_endpoint_proof(graph, horizon, steps, conflict, _CAPACITIES)
