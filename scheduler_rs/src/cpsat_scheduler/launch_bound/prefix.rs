//! Boolean projection of the first few ticks. Every schedule maps to the assignment
//! `le[x][t] = (x <= t)` and `issued[i,t] = present[i] && start[i] == t`.
//! Keep the capacity limits and implications on ancestors of early issues.
//! Leaving out any other source constraint can only increase the launch credit.

use std::collections::BTreeMap;

use cp_sat::builder::{BoolVar, CpModelBuilder, LinearExpr};
use cp_sat::proto::{constraint_proto::Constraint, CpModelProto};

use super::{literal, Issue, WIDTH};
use crate::types::Engine;

/// The projection is optional. Skip it on graphs with unusually wide frontiers.
const MAX_CLOCKS: usize = 4096;
type Thresholds = [BoolVar; WIDTH as usize];

struct Edge<'a> {
    before: i32,
    lag: i64,
    guards: &'a [i32],
    choice: Option<i32>,
}

/// Keep both finite sides of x - y + k*b in [lo,hi], splitting a Boolean
/// offset into its two guarded differences. Dropping negative lags is safe.
fn predecessors(source: &CpModelProto) -> Option<Vec<Vec<Edge<'_>>>> {
    let mut edges = Vec::new();
    edges.resize_with(source.variables.len(), Vec::new);
    for row in &source.constraints {
        let Some(Constraint::Linear(lin)) = &row.constraint else { continue };
        if !(2..=3).contains(&lin.vars.len()) || lin.vars.len() != lin.coeffs.len() {
            continue;
        }
        let mut x = None;
        let mut y = None;
        let mut bit = None;
        for (&id, &k) in lin.vars.iter().zip(&lin.coeffs) {
            let domain = &source.variables.get(id as usize)?.domain;
            if lin.vars.len() == 3 && bit.is_none() && domain == &[0, 1] {
                bit = Some((id, k));
            } else if k == 1 {
                x = Some(id);
            } else if k == -1 {
                y = Some(id);
            }
        }
        let (Some(x), Some(y)) = (x, y) else { continue };
        if lin.vars.len() == 3 && bit.is_none() {
            continue;
        }
        let mut install = |after: i32, before: i32, lag: i64, choice| {
            let first = |i: i32| source.variables[i as usize].domain.first().copied().unwrap_or(-1);
            if lag >= 0 && first(before) >= 0 && (0..WIDTH).contains(&first(after)) {
                edges[after as usize].push(Edge { before, lag, guards: &row.enforcement_literal, choice });
            }
        };
        let lo = *lin.domain.first()?;
        let hi = *lin.domain.last()?;
        let mut arm = |choice, offset: i64| {
            install(x, y, lo.saturating_sub(offset), choice);
            install(y, x, offset.saturating_sub(hi), choice);
        };
        if let Some((b, k)) = bit {
            arm(Some(b), k);
            arm(Some(!b), 0);
        } else {
            arm(None, 0);
        }
    }
    Some(edges)
}

fn thresholds(
    index: i32,
    clocks: &mut BTreeMap<i32, Thresholds>,
    pending: &mut Vec<i32>,
    model: &mut CpModelBuilder,
) -> Option<Thresholds> {
    if let Some(&known) = clocks.get(&index) {
        return Some(known);
    }
    if clocks.len() >= MAX_CLOCKS {
        return None;
    }
    let le: Thresholds = std::array::from_fn(|_| model.new_bool_var());
    for pair in le.windows(2) {
        model.add_implication(pair[0], pair[1]);
    }
    clocks.insert(index, le);
    pending.push(index);
    Some(le)
}

pub(super) fn project(
    source: &CpModelProto,
    model: &mut CpModelBuilder,
    guards: &mut BTreeMap<i32, BoolVar>,
    issues: &[Issue],
) -> Option<Vec<(BoolVar, i64)>> {
    let mut clocks = BTreeMap::new();
    let mut pending = Vec::new();
    let mut bins = BTreeMap::new();
    let mut credit = Vec::new();
    for issue in issues.iter().filter(|i| i.release < WIDTH) {
        if issue.release < 0 || *source.variables.get(issue.clock as usize)?.domain.first()? < 0 {
            return None;
        }
        let le = thresholds(issue.clock, &mut clocks, &mut pending, model)?;
        let present = issue.guard.map(|g| literal(model, guards, g));
        if issue.release > 0 {
            let row = model.add_eq(le[issue.release as usize - 1], 0);
            if let Some(g) = present {
                model.only_enforce_if(row, [g]);
            }
        }
        for t in issue.release as usize..WIDTH as usize {
            let at = model.new_bool_var();
            let mut reverse = vec![at];
            for term in [Some(le[t]), (t > 0).then(|| !le[t - 1]), present].into_iter().flatten() {
                model.add_implication(at, term);
                reverse.push(!term);
            }
            model.add_or(reverse);
            let (cap, terms) = bins.entry((issue.engine as u8, t)).or_insert((issue.capacity, Vec::new()));
            if *cap != issue.capacity {
                return None;
            }
            terms.push(at);
            // FLOW gets its entire startup calendar in the parent capacity inequality.
            if issue.weight > 0 && matches!(issue.engine, Engine::Alu | Engine::Valu) {
                credit.push((at, issue.weight));
            }
        }
    }
    for (cap, terms) in bins.into_values() {
        if terms.len() as i64 > cap {
            model.add_le(terms.into_iter().fold(LinearExpr::default(), |sum, at| sum + at), cap);
        }
    }
    let edges = predecessors(source)?;
    while let Some(x) = pending.pop() {
        let le = clocks[&x];
        for edge in &edges[x as usize] {
            let lower = *source.variables[edge.before as usize].domain.first()?;
            // Under the source guards, x <= t and x >= y + lag imply y <= t - lag.
            // A deadline below y's domain forbids that combination outright.
            for (t, &by_t) in le.iter().enumerate() {
                let deadline = t as i64 - edge.lag;
                let mut clause = vec![!by_t];
                if deadline >= lower {
                    let pred = thresholds(edge.before, &mut clocks, &mut pending, model)?;
                    clause.push(pred[deadline as usize]);
                }
                for g in edge.guards.iter().copied().chain(edge.choice) {
                    clause.push(!literal(model, guards, g));
                }
                model.add_or(clause);
            }
        }
    }
    Some(credit)
}

#[cfg(test)]
mod tests {
    use super::*;
    use cp_sat::proto::{CpSolverStatus, SatParameters};

    #[test]
    fn load_contention_limits_early_arithmetic_only_under_the_active_lag() {
        let mut source = CpModelBuilder::default();
        let [u, v, a, b] = std::array::from_fn(|_| source.new_int_var([(0, 6)]));
        let skip = source.new_bool_var();
        let late = source.new_bool_var();
        let disable = source.new_bool_var();
        source.add_ge(a, LinearExpr::from(u) + 2);
        // Use the upper side of a difference, a choice offset, and two signed guards.
        let lag = source.add_le(LinearExpr::from(v) + late + 1, b);
        source.only_enforce_if(lag, [!skip, !disable]);
        let load = |clock| Issue { clock, guard: None, engine: Engine::Load, release: 0, weight: 0, capacity: 1 };
        let vector = |clock, guard| Issue { clock, guard, engine: Engine::Valu, release: 0, weight: 8, capacity: 2 };
        let issues =
            [load(u.index()), load(v.index()), vector(a.index(), None), vector(b.index(), Some(!skip.index()))];
        let params = SatParameters { num_workers: Some(1), max_deterministic_time: Some(0.1), ..Default::default() };
        // Each result is attainable. Two two-tick lags need both loads on tick 0.
        // With one one-tick lag the second load fits on tick 1.
        for (absent, delayed, disabled, expected) in [(0, 1, 0, 8), (0, 0, 0, 16), (0, 1, 1, 16), (1, 0, 0, 8)] {
            let mut model = CpModelBuilder::default();
            let mut guards = BTreeMap::new();
            let credit = project(source.proto(), &mut model, &mut guards, &issues).unwrap();
            for (input, value) in [(skip, absent), (late, delayed), (disable, disabled)] {
                model.add_eq(guards[&input.index()], value);
            }
            model.maximize(credit.into_iter().map(|(at, weight)| at * weight).collect::<LinearExpr>());
            let response = model.solve_with_parameters(&params);
            assert_eq!(response.status(), CpSolverStatus::Optimal);
            assert_eq!(response.objective_value, f64::from(expected));
        }
    }

    #[test]
    fn priced_flow_uses_capacity_but_gets_no_arithmetic_credit() {
        let mut source = CpModelBuilder::default();
        let flow = |clock| Issue { clock, guard: None, engine: Engine::Flow, release: 2, weight: 4, capacity: 1 };
        let issues = [flow(source.new_int_var([(2, 5)]).index()), flow(source.new_int_var([(2, 5)]).index())];
        let mut model = CpModelBuilder::default();
        let credit = project(source.proto(), &mut model, &mut BTreeMap::new(), &issues).unwrap();
        assert!(credit.is_empty());
        assert!(model.proto().constraints.iter().any(|row| {
            matches!(&row.constraint, Some(Constraint::Linear(lin)) if lin.vars.len() == 2 && lin.coeffs == [1, 1] && lin.domain.last() == Some(&1))
        }));
    }

    #[test]
    fn an_unsupported_issue_clock_abandons_the_projection() {
        let mut source = CpModelBuilder::default();
        let x = source.new_int_var([(-1, 3)]);
        let issue = Issue { clock: x.index(), guard: None, engine: Engine::Alu, release: -1, weight: 1, capacity: 1 };
        let mut model = CpModelBuilder::default();
        assert!(project(source.proto(), &mut model, &mut BTreeMap::new(), &[issue]).is_none());
    }
}
