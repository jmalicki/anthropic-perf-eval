//! Redundant capacity lags from unconditional unit jobs on three-edge paths.
//!
//! If n distinct compulsory unit jobs on a capacity-C cumulative all satisfy
//! p + 1 <= start and start + 2 <= q, then q - p >= 2 + ceil(n/C).
//! Only source rows and intervals already in the model are used; guarded rows,
//! guarded intervals and non-unit jobs never support the proof.

use cp_sat::proto::{
    constraint_proto::Constraint, ConstraintProto, CpModelProto, LinearConstraintProto, LinearExpressionProto,
};
use std::collections::{BTreeMap, BTreeSet};

pub(super) fn constant(expr: Option<&LinearExpressionProto>, value: i64) -> bool {
    expr.is_some_and(|e| e.vars.is_empty() && e.coeffs.is_empty() && e.offset == value)
}

pub(super) fn clock(expr: Option<&LinearExpressionProto>, offset: i64, n: usize) -> Option<usize> {
    let e = expr?;
    if e.coeffs != [1] || e.offset != offset || e.vars.len() != 1 {
        return None;
    }
    usize::try_from(e.vars[0]).ok().filter(|&i| i < n)
}

/// Append only lags supported by the input. Returns the number appended.
pub(super) fn discover(model: &CpModelProto) -> Vec<ConstraintProto> {
    let n = model.variables.len();
    let mut outgoing = vec![BTreeSet::<usize>::new(); n];
    let mut incoming = vec![BTreeSet::<usize>::new(); n];
    let mut direct = BTreeMap::<(usize, usize), i64>::new();
    for row in &model.constraints {
        if !row.enforcement_literal.is_empty() {
            continue;
        }
        let Some(Constraint::Linear(linear)) = &row.constraint else {
            continue;
        };
        let ([a, b], [lo, hi]) = (linear.vars.as_slice(), linear.domain.as_slice()) else {
            continue;
        };
        let (Ok(a), Ok(b)) = (usize::try_from(*a), usize::try_from(*b)) else {
            continue;
        };
        if a >= n || b >= n || a == b || lo > hi {
            continue;
        }
        let (positive, negative) = match linear.coeffs.as_slice() {
            [1, -1] => (a, b),
            [-1, 1] => (b, a),
            _ => continue,
        };
        for (from, to, lag) in [(negative, positive, *lo), (positive, negative, hi.saturating_neg())] {
            if lag < 1 {
                continue;
            }
            outgoing[from].insert(to);
            incoming[to].insert(from);
            direct.entry((from, to)).and_modify(|v| *v = (*v).max(lag)).or_insert(lag);
        }
    }

    let mut rows = BTreeMap::<(usize, usize), i64>::new();
    for row in &model.constraints {
        if !row.enforcement_literal.is_empty() {
            continue;
        }
        let Some(Constraint::Cumulative(cumulative)) = &row.constraint else {
            continue;
        };
        let Some(capacity) = cumulative.capacity.as_ref().filter(|e| e.vars.is_empty() && e.coeffs.is_empty()) else {
            continue;
        };
        let Ok(capacity) = usize::try_from(capacity.offset) else {
            continue;
        };
        if capacity == 0 || cumulative.intervals.len() != cumulative.demands.len() {
            continue;
        }
        // Nonnegative fixed demands make omitting every uncounted task a relaxation.
        if cumulative.demands.iter().any(|d| !d.vars.is_empty() || !d.coeffs.is_empty() || d.offset < 0) {
            continue;
        }
        let mut clocks = BTreeSet::new();
        for (&index, demand) in cumulative.intervals.iter().zip(&cumulative.demands) {
            if !constant(Some(demand), 1) {
                continue;
            }
            let Some(interval_row) = usize::try_from(index).ok().and_then(|i| model.constraints.get(i)) else {
                continue;
            };
            if !interval_row.enforcement_literal.is_empty() {
                continue;
            }
            let Some(Constraint::Interval(interval)) = &interval_row.constraint else {
                continue;
            };
            if !constant(interval.size.as_ref(), 1) {
                continue;
            }
            let Some(start) = clock(interval.start.as_ref(), 0, n) else {
                continue;
            };
            if clock(interval.end.as_ref(), 1, n) != Some(start) {
                continue;
            }
            clocks.insert(start);
        }
        let mut forks = BTreeMap::<(usize, usize), BTreeSet<usize>>::new();
        for load in clocks {
            for &producer in &incoming[load] {
                for &middle in &outgoing[load] {
                    for &join in &outgoing[middle] {
                        if producer != join {
                            forks.entry((producer, join)).or_default().insert(load);
                        }
                    }
                }
            }
        }
        for ((producer, join), jobs) in forks {
            if jobs.len() <= capacity {
                continue;
            }
            let Some(ticks) = jobs.len().checked_add(capacity - 1).map(|v| v / capacity) else {
                continue;
            };
            let Ok(lag) = i64::try_from(ticks).map(|v| v.saturating_add(2)) else {
                continue;
            };
            if direct.get(&(producer, join)).is_some_and(|&old| old >= lag) {
                continue;
            }
            rows.entry((producer, join)).and_modify(|v| *v = (*v).max(lag)).or_insert(lag);
        }
    }
    // Positive-lag edges form a DAG in every feasible model.  When they do,
    // discard candidates already implied by an existing unconditional path.
    // A cyclic graph is left unfiltered; every emitted capacity row is still valid.
    let mut indegree: Vec<usize> = incoming.iter().map(BTreeSet::len).collect();
    let mut ready: Vec<usize> = (0..n).filter(|&i| indegree[i] == 0).collect();
    let mut order = Vec::with_capacity(n);
    while let Some(node) = ready.pop() {
        order.push(node);
        for &next in &outgoing[node] {
            indegree[next] -= 1;
            if indegree[next] == 0 {
                ready.push(next);
            }
        }
    }
    if order.len() == n {
        let sources: BTreeSet<_> = rows.keys().map(|&(source, _)| source).collect();
        for source in sources {
            let mut distance = vec![None::<i128>; n];
            distance[source] = Some(0);
            for &node in &order {
                let Some(current) = distance[node] else { continue };
                for &next in &outgoing[node] {
                    let candidate = current + i128::from(direct[&(node, next)]);
                    if distance[next].is_none_or(|old| candidate > old) {
                        distance[next] = Some(candidate);
                    }
                }
            }
            rows.retain(|&(from, to), lag| {
                from != source || distance[to].is_none_or(|existing| existing < i128::from(*lag))
            });
        }
    }
    rows.into_iter()
        .map(|((producer, join), lag)| ConstraintProto {
            name: format!("mandatory_fork_join_{}_{}", producer, join),
            constraint: Some(Constraint::Linear(LinearConstraintProto {
                vars: vec![join as i32, producer as i32],
                coeffs: vec![1, -1],
                domain: vec![lag, i64::MAX],
            })),
            ..Default::default()
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    use cp_sat::proto::{CumulativeConstraintProto, IntegerVariableProto, IntervalConstraintProto};

    fn expr(var: i32, offset: i64) -> LinearExpressionProto {
        LinearExpressionProto { vars: vec![var], coeffs: vec![1], offset }
    }
    fn constant_expr(value: i64) -> LinearExpressionProto {
        LinearExpressionProto { offset: value, ..Default::default() }
    }
    fn edge(model: &mut CpModelProto, a: i32, b: i32, reverse: bool, guard: bool) {
        model.constraints.push(ConstraintProto {
            enforcement_literal: if guard { vec![19] } else { vec![] },
            constraint: Some(Constraint::Linear(LinearConstraintProto {
                vars: vec![a, b],
                coeffs: vec![1, -1],
                domain: if reverse { vec![i64::MIN, -1] } else { vec![1, i64::MAX] },
            })),
            ..Default::default()
        });
    }
    fn fixture(count: usize, optional: bool, guard_edge: bool) -> CpModelProto {
        let mut model = CpModelProto {
            variables: vec![IntegerVariableProto { domain: vec![0, 100], ..Default::default() }; 20],
            ..Default::default()
        };
        let mut interval_indices = Vec::new();
        for i in 0..count {
            let load = 2 + i as i32;
            let mid = 10 + i as i32;
            // load - p >= 1, mid - load >= 1, join - mid >= 1
            edge(&mut model, load, 0, false, false);
            edge(&mut model, load, mid, true, guard_edge && i == 0);
            edge(&mut model, 1, mid, false, false);
            interval_indices.push(model.constraints.len() as i32);
            model.constraints.push(ConstraintProto {
                enforcement_literal: if optional && i == 0 { vec![19] } else { vec![] },
                constraint: Some(Constraint::Interval(IntervalConstraintProto {
                    start: Some(expr(load, 0)),
                    size: Some(constant_expr(1)),
                    end: Some(expr(load, 1)),
                })),
                ..Default::default()
            });
        }
        model.constraints.push(ConstraintProto {
            constraint: Some(Constraint::Cumulative(CumulativeConstraintProto {
                capacity: Some(constant_expr(2)),
                intervals: interval_indices,
                demands: vec![constant_expr(1); count],
            })),
            ..Default::default()
        });
        model
    }

    #[test]
    fn detects_fork_and_ignores_duplicate_guarded_and_optional_paths() {
        let mut original = fixture(5, false, false);
        // A duplicate path cannot create an extra compulsory job.
        edge(&mut original, 2, 0, false, false);
        let rows = discover(&original);
        assert_eq!(rows.len(), 1);
        let Some(Constraint::Linear(row)) = &rows[0].constraint else { panic!("expected linear row") };
        assert_eq!(row.vars, [1, 0]);
        assert_eq!(row.coeffs, [1, -1]);
        assert_eq!(row.domain, [5, i64::MAX]);
        // An existing unconditional five-tick path makes the row redundant.
        edge(&mut original, 18, 0, false, false);
        original.constraints.push(ConstraintProto {
            constraint: Some(Constraint::Linear(LinearConstraintProto {
                vars: vec![1, 18],
                coeffs: vec![1, -1],
                domain: vec![4, i64::MAX],
            })),
            ..Default::default()
        });
        assert!(discover(&original).is_empty());
        assert!(discover(&fixture(2, false, false)).is_empty());
        assert!(discover(&fixture(3, true, false)).is_empty());
        assert!(discover(&fixture(3, false, true)).is_empty());
        let mut nonunit = fixture(3, false, false);
        let interval = nonunit
            .constraints
            .iter_mut()
            .find_map(|row| match &mut row.constraint {
                Some(Constraint::Interval(interval)) => Some(interval),
                _ => None,
            })
            .unwrap();
        interval.size.as_mut().unwrap().offset = 2;
        assert!(discover(&nonunit).is_empty());
        let mut optional_capacity = fixture(3, false, false);
        optional_capacity.constraints.last_mut().unwrap().enforcement_literal.push(19);
        assert!(discover(&optional_capacity).is_empty());
    }
}
