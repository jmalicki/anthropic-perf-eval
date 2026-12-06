//! Derive redundant FLOW service floors for each arm of an exactly-one group.

use cp_sat::proto::{constraint_proto::Constraint, CpModelProto};
use std::collections::{BTreeMap, BTreeSet, VecDeque};

use super::fork_join::{clock, constant};

#[derive(Clone, Debug)]
pub(super) struct Service {
    pub(super) lower: i64,
    pub(super) jobs: usize,
    pub(super) release: i128,
    pub(super) tail: i128,
}

type Graph = Vec<Vec<(usize, i128)>>;

fn coordinate(literal: i32) -> usize {
    (if literal >= 0 { literal } else { !literal }) as usize
}

fn truth(fixed: &[Option<i64>], literal: i32) -> Option<bool> {
    fixed.get(coordinate(literal)).copied().flatten().map(|v| v == i64::from(literal >= 0))
}

fn assume(fixed: &mut [Option<i64>], literal: i32) -> Option<bool> {
    let slot = fixed.get_mut(coordinate(literal))?;
    let value = i64::from(literal >= 0);
    match slot {
        Some(old) if *old != value => None,
        Some(_) => Some(false),
        None => {
            *slot = Some(value);
            Some(true)
        }
    }
}

fn active(fixed: &[Option<i64>], guards: &[i32]) -> bool {
    guards.iter().all(|&lit| truth(fixed, lit) == Some(true))
}

// Each arm proves its own compulsory intervals. A presence implication with an
// unknown antecedent establishes nothing, even if the hint schedules that op.
fn fixed_values(model: &CpModelProto, group: &[i32], chosen: i32) -> Option<Vec<Option<i64>>> {
    let mut fixed: Vec<_> = model
        .variables
        .iter()
        .map(|v| {
            let lo = *v.domain.first()?;
            (v.domain.last() == Some(&lo)).then_some(lo)
        })
        .collect();
    for &literal in group {
        assume(&mut fixed, if literal == chosen { literal } else { !literal })?;
    }
    loop {
        let mut changed = false;
        for row in &model.constraints {
            if !active(&fixed, &row.enforcement_literal) {
                continue;
            }
            match row.constraint.as_ref() {
                Some(Constraint::BoolOr(clause)) => {
                    let mut remaining = clause.literals.iter().copied().filter(|&l| truth(&fixed, l) != Some(false));
                    let only = remaining.next()?;
                    if remaining.next().is_none() {
                        changed |= assume(&mut fixed, only)?;
                    }
                }
                Some(Constraint::BoolAnd(clause)) => {
                    for &lit in &clause.literals {
                        changed |= assume(&mut fixed, lit)?;
                    }
                }
                _ => {}
            }
        }
        if !changed {
            return Some(fixed);
        }
    }
}

// Reduce a linear expression to target - source + offset. The special node at
// fixed.len() represents zero, so one-term rows supply lower or upper windows.
fn difference<'a>(
    parts: impl IntoIterator<Item = (&'a [i32], &'a [i64], i64, i128)>,
    fixed: &[Option<i64>],
) -> Option<(usize, usize, i128)> {
    let mut coefficients = BTreeMap::new();
    let mut bias = 0_i128;
    for (vars, coeffs, offset, sign) in parts {
        if vars.len() != coeffs.len() {
            return None;
        }
        bias = bias.checked_add(i128::from(offset) * sign)?;
        for (&var, &coeff) in vars.iter().zip(coeffs) {
            let var = usize::try_from(var).ok()?;
            let coeff = i128::from(coeff) * sign;
            if let Some(value) = *fixed.get(var)? {
                bias = bias.checked_add(coeff * i128::from(value))?;
            } else {
                let entry = coefficients.entry(var).or_insert(0_i128);
                *entry = entry.checked_add(coeff)?;
            }
        }
    }
    let zero = fixed.len();
    let (mut before, mut after) = (zero, zero);
    for (var, coefficient) in coefficients {
        match coefficient {
            -1 if before == zero => before = var,
            1 if after == zero => after = var,
            0 => (),
            _ => return None,
        }
    }
    (before != after).then_some((before, after, bias))
}

fn paths(model: &CpModelProto, fixed: &[Option<i64>]) -> Option<(Graph, Graph)> {
    let n = fixed.len();
    let mut outgoing = vec![vec![]; n + 1];
    let mut incoming = vec![vec![]; n + 1];
    let mut edge = |u: usize, v: usize, lag| {
        outgoing[u].push((v, lag));
        incoming[v].push((u, lag));
    };
    for (i, var) in model.variables.iter().enumerate() {
        let low = fixed[i].unwrap_or(*var.domain.first()?);
        let high = fixed[i].unwrap_or(*var.domain.last()?);
        edge(n, i, i128::from(low));
        edge(i, n, -i128::from(high));
    }
    for row in &model.constraints {
        if !active(fixed, &row.enforcement_literal) {
            continue;
        }
        match row.constraint.as_ref() {
            Some(Constraint::Linear(expr)) => {
                if let Some((u, v, bias)) = difference([(expr.vars.as_slice(), expr.coeffs.as_slice(), 0, 1)], fixed) {
                    let lo = *expr.domain.first()?;
                    let hi = *expr.domain.last()?;
                    if lo != i64::MIN {
                        edge(u, v, i128::from(lo).checked_sub(bias)?);
                    }
                    if hi != i64::MAX {
                        edge(v, u, bias.checked_sub(i128::from(hi))?);
                    }
                }
            }
            Some(Constraint::LinMax(expr)) => {
                let target = expr.target.as_ref()?;
                for bound in &expr.exprs {
                    let terms = [
                        (target.vars.as_slice(), target.coeffs.as_slice(), target.offset, 1),
                        (bound.vars.as_slice(), bound.coeffs.as_slice(), bound.offset, -1),
                    ];
                    if let Some((u, v, bias)) = difference(terms, fixed) {
                        edge(u, v, bias.checked_neg()?);
                    }
                }
            }
            _ => {}
        }
    }
    Some((outgoing, incoming))
}

fn distances(graph: &Graph, origin: usize) -> Option<Vec<Option<i128>>> {
    let mut labels = vec![None::<i128>; graph.len()];
    let mut depth = vec![0; graph.len()];
    let mut queued = vec![false; graph.len()];
    let mut pending = VecDeque::from([origin]);
    labels[origin] = Some(0);
    queued[origin] = true;
    while let Some(u) = pending.pop_front() {
        queued[u] = false;
        for &(v, lag) in &graph[u] {
            let next = labels[u]?.checked_add(lag)?;
            if labels[v].is_some_and(|old| old >= next) {
                continue;
            }
            depth[v] = depth[u] + 1;
            if depth[v] >= graph.len() {
                return None;
            }
            labels[v] = Some(next);
            if !queued[v] {
                pending.push_back(v);
                queued[v] = true;
            }
        }
    }
    Some(labels)
}

fn best_window(mut windows: Vec<(i128, i128)>, capacity: usize) -> Option<Service> {
    windows.sort_unstable_by(|a, b| b.cmp(a));
    let mut tails = BTreeMap::new();
    let mut best = None::<Service>;
    for (i, &(release, tail)) in windows.iter().enumerate() {
        *tails.entry(tail).or_insert(0) += 1;
        if windows.get(i + 1).is_some_and(|next| next.0 == release) {
            continue;
        }
        let mut jobs = 0;
        for (&tail, count) in tails.iter().rev() {
            jobs += count;
            // Count available starts inclusively in [release, makespan - tail].
            let bound = release.checked_add(tail)?.checked_add(((jobs - 1) / capacity) as i128)?;
            if let Ok(lower) = i64::try_from(bound) {
                if best.as_ref().is_none_or(|b| (lower, jobs) > (b.lower, b.jobs)) {
                    best = Some(Service { lower, jobs, release, tail });
                }
            }
        }
    }
    best
}

/// Each returned arm uses only its guaranteed presence facts. Callers may
/// add the common minimum only after every arm in the exact partition proved.
pub(super) fn discover(model: &CpModelProto, makespan: i32, group: &[i32]) -> Vec<Option<Service>> {
    let evaluate = |chosen| {
        let n = model.variables.len();
        let makespan = usize::try_from(makespan).ok().filter(|&idx| idx < n)?;
        let fixed = fixed_values(model, group, chosen)?;
        let (outgoing, incoming) = paths(model, &fixed)?;
        let releases = distances(&outgoing, n)?;
        let tails = distances(&incoming, makespan)?;
        let mut best = None::<Service>;
        for row in model.constraints.iter().filter(|r| r.name == "cumul_flow" && r.enforcement_literal.is_empty()) {
            let Some(Constraint::Cumulative(flow)) = row.constraint.as_ref() else { continue };
            let cap = flow.capacity.as_ref()?;
            let capacity = usize::try_from(cap.offset).ok()?;
            if capacity == 0
                || !constant(Some(cap), cap.offset)
                || flow.intervals.len() != flow.demands.len()
                || flow.demands.iter().any(|d| !constant(Some(d), d.offset) || d.offset < 0)
            {
                continue;
            }
            let mut seen = BTreeSet::new();
            let windows = flow
                .intervals
                .iter()
                .zip(&flow.demands)
                .filter_map(|(&id, demand)| {
                    if !constant(Some(demand), 1) || !seen.insert(id) {
                        return None;
                    }
                    let row = model.constraints.get(usize::try_from(id).ok()?)?;
                    if !active(&fixed, &row.enforcement_literal) {
                        return None;
                    }
                    let Constraint::Interval(job) = row.constraint.as_ref()? else { return None };
                    let start = clock(job.start.as_ref(), 0, n)?;
                    if !constant(job.size.as_ref(), 1) || clock(job.end.as_ref(), 1, n) != Some(start) {
                        return None;
                    }
                    Some((releases[start]?, tails[start]?))
                })
                .collect();
            let window = best_window(windows, capacity);
            if let Some(w) = window.filter(|b| best.as_ref().is_none_or(|old| b.lower > old.lower)) {
                best = Some(w);
            }
        }
        best
    };
    group.iter().copied().map(evaluate).collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    use cp_sat::proto::{
        BoolArgumentProto, ConstraintProto, CumulativeConstraintProto, IntegerVariableProto, IntervalConstraintProto,
        LinearConstraintProto, LinearExpressionProto,
    };

    #[test]
    fn service_counts_only_an_arm_implied_interval_and_uses_its_active_tail() {
        let mut model = CpModelProto {
            variables: [vec![0, 1], vec![0, 1], vec![0, 1], vec![2, 20], vec![2, 20], vec![0, 24]]
                .into_iter()
                .map(|domain| IntegerVariableProto { domain, ..Default::default() })
                .collect(),
            ..Default::default()
        };
        let mut append = |guard, constraint| {
            let index = model.constraints.len() as i32;
            model.constraints.push(ConstraintProto {
                enforcement_literal: guard,
                constraint: Some(constraint),
                ..Default::default()
            });
            index
        };
        append(vec![0], Constraint::BoolOr(BoolArgumentProto { literals: vec![2] }));
        append(vec![1], Constraint::BoolOr(BoolArgumentProto { literals: vec![!2] }));
        let one = || LinearExpressionProto { offset: 1, ..Default::default() };
        let mut intervals = Vec::new();
        for (start, guard) in [(3, vec![]), (4, vec![2])] {
            append(
                guard.clone(),
                Constraint::Linear(LinearConstraintProto {
                    vars: vec![5, start],
                    coeffs: vec![1, -1],
                    domain: vec![3, i64::MAX],
                }),
            );
            let expr = |offset| LinearExpressionProto { vars: vec![start], coeffs: vec![1], offset };
            intervals.push(append(
                guard,
                Constraint::Interval(IntervalConstraintProto {
                    start: Some(expr(0)),
                    size: Some(one()),
                    end: Some(expr(1)),
                }),
            ));
        }
        let resource = append(
            vec![],
            Constraint::Cumulative(CumulativeConstraintProto {
                capacity: Some(one()),
                intervals,
                demands: vec![one(), one()],
            }),
        );
        model.constraints[resource as usize].name = "cumul_flow".into();
        let result: Vec<_> = discover(&model, 5, &[0, 1])
            .into_iter()
            .map(|arm| arm.map(|b| (b.lower, b.jobs, b.release, b.tail)))
            .collect();
        assert_eq!(result, [Some((6, 2, 2, 3)), Some((5, 1, 2, 3))]);
    }
}
