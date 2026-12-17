//! Place mandatory unit issues first, then offer a source-checked complete hint to the free solve.
use super::fork_join::{clock, constant};
use super::window::IssueHintStats;
use cp_sat::builder::CpModelBuilder;
use cp_sat::proto::{
    constraint_proto::Constraint, ConstraintProto, CpModelProto, CpSolverResponse, CpSolverStatus,
    CumulativeConstraintProto, LinearConstraintProto, PartialVariableAssignment, SatParameters,
};
use std::collections::{BTreeMap, BTreeSet};
use std::time::Instant;

fn calendar(source: &CpModelProto) -> (CpModelBuilder, BTreeSet<usize>) {
    let mut calendar = CpModelBuilder::default();
    let m = calendar.proto_mut();
    m.variables.clone_from(&source.variables);
    let mut clocks = BTreeSet::new();
    let mut intervals = BTreeMap::new();
    for row in source.constraints.iter().filter(|c| c.enforcement_literal.is_empty()) {
        match &row.constraint {
            Some(Constraint::Linear(lin)) if matches!(lin.coeffs.as_slice(), [1] | [-1] | [1, -1] | [-1, 1]) => {
                m.constraints.push(row.clone());
            }
            Some(Constraint::Cumulative(c)) if c.capacity.as_ref().is_some_and(|e| e.vars.is_empty()) => {
                let mut kept = CumulativeConstraintProto { capacity: c.capacity.clone(), ..Default::default() };
                for (&index, demand) in c.intervals.iter().zip(&c.demands) {
                    let event = &source.constraints[index as usize];
                    let Some(Constraint::Interval(i)) = &event.constraint else { continue };
                    let Some(start) = clock(i.start.as_ref(), 0, m.variables.len()) else { continue };
                    if !event.enforcement_literal.is_empty()
                        || !constant(Some(demand), 1)
                        || !constant(i.size.as_ref(), 1)
                        || clock(i.end.as_ref(), 1, m.variables.len()) != Some(start)
                    {
                        continue;
                    }
                    clocks.insert(start);
                    let local = intervals.entry(index).or_insert_with(|| {
                        let next = m.constraints.len() as i32;
                        m.constraints.push(event.clone());
                        next
                    });
                    kept.intervals.push(*local);
                    kept.demands.push(demand.clone());
                }
                if !kept.intervals.is_empty() {
                    m.constraints
                        .push(ConstraintProto { constraint: Some(Constraint::Cumulative(kept)), ..Default::default() });
                }
            }
            _ => {}
        }
    }
    (calendar, clocks)
}

fn bound(m: &mut CpModelBuilder, var: i32, lower: i64, upper: i64) {
    m.proto_mut().constraints.push(ConstraintProto {
        constraint: Some(Constraint::Linear(LinearConstraintProto {
            vars: vec![var],
            coeffs: vec![1],
            domain: vec![lower, upper],
        })),
        ..Default::default()
    });
}

fn has_solution(r: &CpSolverResponse) -> bool {
    matches!(r.status(), CpSolverStatus::Optimal | CpSolverStatus::Feasible)
}

/// Only the source model's hint can change. Preparation's cutoff is private to its two probes.
pub(super) fn solve(
    source: &mut CpModelBuilder,
    goal: i32,
    target: Option<i64>,
    params: &SatParameters,
    verbose: bool,
) -> Result<(CpSolverResponse, IssueHintStats), String> {
    let total = params
        .max_deterministic_time
        .filter(|x| x.is_finite() && *x > 0.0)
        .ok_or("the issue hint stage requires a positive finite deterministic time limit")?;
    let started = Instant::now();
    let remaining_wall = || params.max_time_in_seconds.map(|limit| (limit - started.elapsed().as_secs_f64()).max(0.0));
    let (mut projected, clocks) = calendar(source.proto());
    if clocks.is_empty() {
        let mut settings = params.clone();
        settings.max_time_in_seconds = remaining_wall();
        let mut r = optimize_remaining(source, &mut settings, total);
        r.wall_time = started.elapsed().as_secs_f64();
        let stats = IssueHintStats {
            target,
            projection: "NoMandatoryIssues".into(),
            completion: None,
            launch_time: 0.0,
            projection_time: 0.0,
            completion_time: 0.0,
            final_time: r.deterministic_time,
            final_started: settings.max_time_in_seconds != Some(0.0),
        };
        return Ok((r, stats));
    }
    // Without an explicit target, let the source objective choose the calendar duration.
    if target.is_none() {
        projected.proto_mut().objective.clone_from(&source.proto().objective);
    }
    let mut consumed = 0.0;
    let mut attempt =
        |model: &mut CpModelBuilder, share: f64, cutoff: Option<i64>| -> Result<CpSolverResponse, String> {
            let allowance = (share * total).min(total - consumed);
            if allowance <= 0.0 || remaining_wall() == Some(0.0) {
                return Ok(CpSolverResponse::default());
            }
            if let Some(cutoff) = cutoff {
                bound(model, goal, i64::MIN, cutoff);
            }
            let settings = SatParameters {
                num_workers: Some(1),
                random_seed: Some(0),
                linearization_level: Some(2),
                max_deterministic_time: Some(allowance),
                max_time_in_seconds: remaining_wall(),
                ..Default::default()
            };
            let result = model.solve_with_parameters(&settings);
            consumed += result.deterministic_time;
            if result.status() == CpSolverStatus::ModelInvalid {
                return Err(format!("invalid issue hint probe: {}", result.solution_info));
            }
            Ok(result)
        };
    let proposal = attempt(&mut projected, 0.375, target)?;
    let target = target.or_else(|| has_solution(&proposal).then(|| proposal.solution[goal as usize]));
    let mut completed = None;
    if has_solution(&proposal) {
        let mut exact = CpModelBuilder::default();
        let e = exact.proto_mut();
        e.clone_from(source.proto());
        e.objective = None;
        e.solution_hint = None;
        for clock in clocks {
            let t = proposal.solution[clock];
            bound(&mut exact, clock as i32, t, t);
        }
        let candidate = attempt(&mut exact, 0.15, target)?;
        completed = Some(candidate.status());
        if has_solution(&candidate) {
            source.proto_mut().solution_hint = Some(PartialVariableAssignment {
                vars: (0..candidate.solution.len() as i32).collect(),
                values: candidate.solution,
            });
        }
    }
    if verbose {
        eprintln!(
            "  Issue hint: projection {:?}, completion {:?}, preparation {:.9} deterministic units",
            proposal.status(),
            completed,
            consumed
        );
    }
    let mut settings = params.clone();
    settings.max_time_in_seconds = remaining_wall();
    let mut final_result = optimize_remaining(source, &mut settings, total - consumed);
    let stats = IssueHintStats {
        target,
        projection: format!("{:?}", proposal.status()),
        completion: completed.map(|s| format!("{s:?}")),
        launch_time: 0.0,
        projection_time: proposal.deterministic_time,
        completion_time: consumed - proposal.deterministic_time,
        final_time: final_result.deterministic_time,
        final_started: total > consumed && settings.max_time_in_seconds != Some(0.0),
    };
    final_result.deterministic_time += consumed;
    final_result.wall_time = started.elapsed().as_secs_f64();
    Ok((final_result, stats))
}

fn optimize_remaining(source: &CpModelBuilder, settings: &mut SatParameters, remaining: f64) -> CpSolverResponse {
    if remaining <= 0.0 || settings.max_time_in_seconds == Some(0.0) {
        // No original optimization ran, so no objective value or proof is available.
        return CpSolverResponse::default();
    }
    settings.max_deterministic_time = Some(remaining);
    source.solve_with_parameters(settings)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn optional_issue() -> (CpModelBuilder, i32) {
        let mut source = CpModelBuilder::default();
        let first = source.new_int_var([(0, 1)]);
        let second = source.new_int_var([(0, 1)]);
        let active = source.new_bool_var();
        let goal = source.new_int_var([(1, 2)]);
        let a = source.new_fixed_size_interval_var(first, 1);
        let b = source.new_optional_fixed_size_interval_var(second, 1, active);
        source.add_cumulative([a, b], [1, 1], 1);
        source.add_eq(active, 1);
        source.add_ge(goal, cp_sat::builder::LinearExpr::from(first) + 1);
        let row = source.add_ge(goal, cp_sat::builder::LinearExpr::from(second) + 1);
        source.only_enforce_if(row, [active]);
        source.minimize(goal);
        source.add_hint(goal, 2);
        (source, goal.index())
    }

    #[test]
    fn issue_stage_completed_and_rejected_hints_preserve_original_problem() {
        for target in [1, 2] {
            let (mut source, goal) = optional_issue();
            let mut original = source.proto().clone();
            let settings =
                SatParameters { num_workers: Some(1), max_deterministic_time: Some(0.1), ..Default::default() };
            let (mut r, mut stats) = solve(&mut source, goal, Some(target), &settings, false).unwrap();
            let cost = super::super::launch_bound::Cost { deterministic: 0.012, wall: 0.1 };
            cost.charge(&mut r, Some(&mut stats));
            let total = stats.launch_time + stats.projection_time + stats.completion_time + stats.final_time;
            assert_eq!(stats.launch_time, cost.deterministic);
            assert!((total - r.deterministic_time).abs() < 1e-10);
            assert_eq!(stats.completion.as_deref(), Some(if target == 2 { "Optimal" } else { "Infeasible" }));
            assert!(stats.final_started);
            assert_eq!(r.status(), CpSolverStatus::Optimal);
            assert_eq!((r.objective_value, r.best_objective_bound), (2.0, 2.0));
            if target == 2 {
                let hint = source.proto().solution_hint.as_ref().unwrap();
                assert_eq!(hint.vars.len(), original.variables.len());
                original.solution_hint = Some(hint.clone());
            }
            assert_eq!(source.proto(), &original);
        }
    }

    #[test]
    fn issue_stage_empty_calendar_obeys_exhausted_wall_backstop() {
        let mut source = CpModelBuilder::default();
        let goal = source.new_int_var([(1, 2)]);
        source.minimize(goal);
        let settings =
            SatParameters { max_deterministic_time: Some(0.1), max_time_in_seconds: Some(0.0), ..Default::default() };
        let (result, phases) = solve(&mut source, goal.index(), None, &settings, false).unwrap();
        assert_eq!(phases.projection, "NoMandatoryIssues");
        assert!(!phases.final_started);
        assert_eq!(result.status(), CpSolverStatus::Unknown);
        assert_eq!(result.deterministic_time, 0.0);
    }

    #[test]
    fn issue_stage_exhaustion_returns_no_original_solver_claim() {
        let (source, _) = optional_issue();
        for remaining in [0.0, -0.001] {
            let r = optimize_remaining(&source, &mut SatParameters::default(), remaining);
            assert_eq!(r.status(), CpSolverStatus::Unknown);
            assert!(r.solution.is_empty());
            assert_eq!(r.deterministic_time, 0.0);
        }
    }
}
