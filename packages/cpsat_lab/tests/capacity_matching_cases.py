"""Check maximum-capacity assignment and residual supports independently."""

import unittest
from itertools import product

from cpsat_lab.capacity_matching import capacity_matching


def enumerate_maximum_assignments(domains, capacities):
    best_unmatched = len(domains)
    best_assignments = []
    for assignment in product(*[(*domain, None) for domain in domains]):
        unmatched = assignment.count(None)
        if unmatched > best_unmatched:
            continue
        if any(assignment.count(port) > capacity for port, capacity in enumerate(capacities)):
            continue
        if unmatched < best_unmatched:
            best_unmatched = unmatched
            best_assignments.clear()
        best_assignments.append(assignment)
    return best_unmatched, best_assignments


class CapacityMatchingCases(unittest.TestCase):
    def test_every_domain_and_capacity_for_up_to_three_jobs_and_ports(self):
        for ports in range(4):
            choices = [tuple(port for port in range(ports) if mask & (1 << port)) for mask in range(1 << ports)]
            for jobs in range(4):
                for domains in product(choices, repeat=jobs):
                    for capacities in product(range(3), repeat=ports):
                        with self.subTest(domains=domains, capacities=capacities):
                            expected, best = enumerate_maximum_assignments(domains, capacities)
                            result = capacity_matching(domains, capacities)
                            self.assertEqual(result.minimum_unmatched, expected)
                            cohort = result.deficient_jobs
                            self.assertEqual(cohort, tuple(sorted(set(cohort))))
                            self.assertTrue(all(0 <= job < jobs for job in cohort))
                            neighborhood = {port for job in cohort for port in domains[job]}
                            self.assertEqual(len(cohort) - sum(capacities[port] for port in neighborhood), expected)
                            supported = tuple({assignment[job] for assignment in best} for job in range(jobs))
                            self.assertEqual(result.supported_ports, tuple(choices - {None} for choices in supported))
                            self.assertEqual(result.can_be_unmatched, tuple(None in choices for choices in supported))

    def test_flexible_service_teams(self):
        result = capacity_matching([(0,), (0,), (0, 1), (1,)], [1, 2])
        self.assertEqual(result.minimum_unmatched, 1)
        self.assertEqual(result.deficient_jobs, (0, 1))
        self.assertEqual(result.supported_ports, ({0}, {0}, {1}, {1}))
        self.assertEqual(result.can_be_unmatched, (True, True, False, False))

    def test_zero_capacity_duplicates_and_large_capacity(self):
        result = capacity_matching([iter((0, 1, 1)), iter((0,)), iter(())], [0, 2**100])
        self.assertEqual(result.minimum_unmatched, 2)
        self.assertEqual(result.deficient_jobs, (1, 2))
        self.assertEqual(result.supported_ports, ({1}, set(), set()))
        self.assertEqual(result.can_be_unmatched, (False, True, True))

    def test_long_alternating_chain(self):
        ports = 1_500
        domains = [(0,), *((port - 1, port) for port in range(1, ports)), (ports - 1,)]
        result = capacity_matching(domains, [1] * ports)
        self.assertEqual(result.minimum_unmatched, 1)
        self.assertEqual(result.deficient_jobs, tuple(range(len(domains))))
        self.assertEqual(result.supported_ports, tuple(map(frozenset, domains)))
        self.assertTrue(all(result.can_be_unmatched))

    def test_invalid_indices_and_capacities(self):
        with self.assertRaisesRegex(ValueError, "nonnegative"):
            capacity_matching([], [-1])
        for port in (-1, 1):
            with self.assertRaisesRegex(ValueError, "port index"):
                capacity_matching([(port,)], [0])
