//! Recover an unconditional makespan floor from two-select chains on unit-capacity FLOW.

use cp_sat::proto::{constraint_proto::Constraint, CpModelProto, LinearExpressionProto};
use std::collections::{BTreeMap, BTreeSet, VecDeque};

#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
struct ModeEdge {
    before: usize,
    after: usize,
    lag: i64,
    selector: usize,
}

#[derive(Clone, Copy)]
pub(super) struct FlowPairBound {
    pub(super) lower: i64,
    pub(super) pairs: usize,
    pub(super) path_floor: i128,
}

fn constant(expr: Option<&LinearExpressionProto>, value: i64) -> bool {
    expr.is_some_and(|e| e.vars.is_empty() && e.coeffs.is_empty() && e.offset == value)
}

fn variable(model: &CpModelProto, index: i32) -> Option<usize> {
    usize::try_from(index).ok().filter(|&i| i < model.variables.len())
}

fn boolean(model: &CpModelProto, index: usize) -> bool {
    model.variables[index].domain == [0, 1]
}

/// Locate distinct source intervals whose presence is exactly the complement of a mode.
fn flow_intervals(model: &CpModelProto) -> Option<BTreeMap<(usize, usize), usize>> {
    let mut rows = model.constraints.iter().filter(|row| row.name == "cumul_flow");
    let row = rows.next()?;
    if rows.next().is_some() || !row.enforcement_literal.is_empty() {
        return None;
    }
    let Constraint::Cumulative(flow) = row.constraint.as_ref()? else {
        return None;
    };
    if !constant(flow.capacity.as_ref(), 1) || flow.intervals.len() != flow.demands.len() {
        return None;
    }
    let mut seen = BTreeSet::new();
    let mut intervals = BTreeMap::new();
    for (&index, demand) in flow.intervals.iter().zip(&flow.demands) {
        let index = usize::try_from(index).ok()?;
        let row = model.constraints.get(index)?;
        if !seen.insert(index) {
            return None;
        }
        let (Some(Constraint::Interval(interval)), [presence]) = (&row.constraint, row.enforcement_literal.as_slice())
        else {
            continue;
        };
        if *presence >= 0 || !constant(Some(demand), 1) || !constant(interval.size.as_ref(), 1) {
            continue;
        }
        let (Some(start), Some(end)) = (&interval.start, &interval.end) else {
            continue;
        };
        let [clock] = start.vars[..] else {
            continue;
        };
        if start.coeffs != [1] || start.offset != 0 || end.vars != [clock] || end.coeffs != [1] || end.offset != 1 {
            continue;
        }
        let (Some(clock), Some(selector)) = (variable(model, clock), variable(model, !*presence)) else {
            continue;
        };
        if boolean(model, selector) {
            *intervals.entry((clock, selector)).or_insert(0) += 1;
        }
    }
    Some(intervals)
}

/// Propagate nonnegative differences backwards. A positive cycle cannot certify a tail.
fn tails(incoming: &[Vec<(usize, i64)>], target: usize) -> Option<Vec<Option<i128>>> {
    let mut distance = vec![None; incoming.len()];
    let mut depth = vec![0; incoming.len()];
    let mut queued = vec![false; incoming.len()];
    let mut pending = VecDeque::from([target]);
    distance[target] = Some(0);
    queued[target] = true;
    while let Some(after) = pending.pop_front() {
        queued[after] = false;
        for &(before, lag) in &incoming[after] {
            let candidate = distance[after].expect("queued clock has a tail") + i128::from(lag);
            if distance[before].is_some_and(|current| current >= candidate) {
                continue;
            }
            depth[before] = depth[after] + 1;
            if depth[before] >= incoming.len() {
                return None;
            }
            distance[before] = Some(candidate);
            if !queued[before] {
                pending.push_back(before);
                queued[before] = true;
            }
        }
    }
    Some(distance)
}

/// Return the best recovered pair floor only when it exceeds the ordinary path floor.
pub(super) fn discover(model: &CpModelProto, makespan: i32) -> Option<FlowPairBound> {
    let target = variable(model, makespan)?;
    let objective = model.objective.as_ref()?;
    if !model.assumptions.is_empty()
        || model.floating_point_objective.is_some()
        || objective.vars != [makespan]
        || objective.coeffs != [1]
        || objective.scaling_factor != 1.0
        || objective.offset != 0.0
        || !objective.domain.is_empty()
    {
        return None;
    }
    let intervals = flow_intervals(model)?;
    if intervals.len() < 2 {
        return None;
    }
    let mut incoming = vec![Vec::new(); model.variables.len()];
    let mut aliases = BTreeMap::<usize, Vec<usize>>::new();
    let mut candidates = Vec::new();
    let mut unary_floor = i128::from(*model.variables[target].domain.first()?);
    for row in &model.constraints {
        let Some(Constraint::Linear(linear)) = row.constraint.as_ref() else {
            continue;
        };
        if !row.enforcement_literal.is_empty() || linear.vars.len() != linear.coeffs.len() {
            continue;
        }
        if let (true, Some(&lower)) = (linear.vars == [makespan] && linear.coeffs == [1], linear.domain.first()) {
            unary_floor = unary_floor.max(i128::from(lower));
        }
        let [lower, upper] = linear.domain[..] else {
            continue;
        };
        if !matches!(linear.vars.len(), 2 | 3) {
            continue;
        }
        let mut positive = None;
        let mut negatives = [None; 2];
        for (&index, &coefficient) in linear.vars.iter().zip(&linear.coeffs) {
            let index = variable(model, index)?;
            match coefficient {
                1 if positive.is_none() => positive = Some(index),
                -1 if negatives[0].is_none() => negatives[0] = Some(index),
                -1 if negatives[1].is_none() => negatives[1] = Some(index),
                _ => break,
            }
        }
        let (Some(after), [Some(first), second]) = (positive, negatives) else {
            continue;
        };
        if first == after || second.is_some_and(|v| v == first || v == after) {
            continue;
        }
        if let Some(second) = second {
            if upper == i64::MAX && lower >= 0 {
                candidates.push((after, first, second, lower));
            }
        } else if linear.vars.len() == 2 {
            if [lower, upper] == [0, 0] && boolean(model, first) && boolean(model, after) {
                aliases.entry(first).or_default().push(after);
                aliases.entry(after).or_default().push(first);
            }
            if upper == i64::MAX && lower >= 0 {
                incoming[after].push((first, lower));
            }
        }
    }

    let mut following = vec![Vec::new(); model.variables.len()];
    for (after, neg_a, neg_b, lag) in candidates {
        for (before, mode) in [(neg_a, neg_b), (neg_b, neg_a)] {
            if !boolean(model, mode) {
                continue;
            }
            let related = aliases.get(&mode).into_iter().flatten().copied();
            for selector in std::iter::once(mode).chain(related) {
                if intervals.get(&(before, selector)) == Some(&1) {
                    following[before].push(ModeEdge { before, after, lag, selector });
                    incoming[after].push((before, lag)); // Drop the nonnegative mode for the ordinary tail.
                }
            }
        }
    }

    let tails = tails(&incoming, target)?;
    let mut path_floor = unary_floor;
    for (v, tail) in model.variables.iter().zip(&tails) {
        if let Some(tail) = tail {
            path_floor = path_floor.max(i128::from(*v.domain.first()?) + tail);
        }
    }
    let mut groups = BTreeMap::<_, Vec<(ModeEdge, ModeEdge)>>::new();
    for first in following.iter().flatten() {
        for second in &following[first.after] {
            let indices = [first.before, second.before, first.selector, second.selector];
            if second.after == first.before || indices.into_iter().collect::<BTreeSet<_>>().len() != 4 {
                continue;
            }
            let Some(tail) = tails[second.after] else { continue };
            let release =
                (*model.variables[first.before].domain.first()?).min(*model.variables[second.before].domain.first()?);
            groups.entry((release, first.lag, second.lag, tail)).or_default().push((*first, *second));
        }
    }

    let mut best = None;
    for ((release, first_lag, second_lag, tail), mut pairs) in groups {
        pairs.sort_unstable();
        let mut used = BTreeSet::new();
        let mut count = 0;
        for (first, second) in pairs {
            let variables = [first.before, second.before, first.selector, second.selector];
            if variables.iter().all(|i| !used.contains(i)) {
                used.extend(variables);
                count += 1;
            }
        }
        // Every pair gives M >= release + first_lag + window_tail + x + y.
        // The 2n - sum(modes) complementary intervals must fit in the shared FLOW
        // window [release, M - window_tail]. Adding both inequalities cancels the modes.
        let n = count as i128;
        let window_tail = i128::from(second_lag) + tail;
        let release = i128::from(release);
        let numerator = n * (release + i128::from(first_lag) + window_tail) + 2 * n + release + window_tail - 1;
        let bound = -(-numerator).div_euclid(n + 1);
        if bound > path_floor {
            let lower = i64::try_from(bound).ok()?;
            if best.is_none_or(|current: FlowPairBound| (lower, count) > (current.lower, current.pairs)) {
                best = Some(FlowPairBound { lower, pairs: count, path_floor });
            }
        }
    }
    best
}
