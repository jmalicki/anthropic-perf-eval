//! Bound compulsory work after the first three cycles. A feasible source
//! schedule supplies both the Boolean choices and the exact startup issues.
//! Let W be selected arithmetic work, E the part issued at startup, and F
//! the selected FLOW work with a proved ten-cycle tail. For makespan M,
//!
//!   W - E <= C (M - WIDTH - 3) + terminal service
//!   F     <= flow_capacity (M - FLOW_TAIL).
//!
//! Minimize W - E + price * F in a relaxation. The same choices determine
//! work and startup credit. Only the rounded lower bound enters the source.

mod flow;
mod prefix;

use std::collections::{BTreeMap, HashSet};

use super::alt_groups::Expansion;
use super::fork_join::{clock, constant};
use super::makespan_rows::{pooled_windows::issue_bounds, EngineLoad, StaticPaths};
use super::op_times::OpTimes;
use super::terminal_store_bound::TerminalStoreBound;
use crate::types::{Engine, SsaOp, VLEN};
use cp_sat::builder::{BoolVar, CpModelBuilder, IntVar, LinearExpr};
use cp_sat::proto::{constraint_proto::Constraint, CpModelProto, CpSolverResponse, CpSolverStatus, SatParameters};

const WIDTH: i64 = 3;
const FLOW_TAIL: i64 = 10;
const MAX_WORK: f64 = 0.2;

#[derive(Default)]
pub(super) struct Cost {
    pub(super) deterministic: f64,
    pub(super) wall: f64,
}

impl Cost {
    pub(super) fn charge(&self, response: &mut CpSolverResponse, phases: Option<&mut super::window::IssueHintStats>) {
        response.deterministic_time += self.deterministic;
        response.wall_time += self.wall;
        if let Some(phases) = phases {
            phases.launch_time = self.deterministic;
        }
    }
}

struct Issue {
    clock: i32,
    guard: Option<i32>,
    engine: Engine,
    release: i64,
    weight: i64,
    capacity: i64,
}

fn literal(model: &mut CpModelBuilder, guards: &mut BTreeMap<i32, BoolVar>, lit: i32) -> BoolVar {
    let v = *guards.entry(lit.max(!lit)).or_insert_with(|| model.new_bool_var());
    if lit < 0 {
        !v
    } else {
        v
    }
}

// Copy Boolean relationships, including shared producer implications. A
// dropped constraint only enlarges the set over which we minimize.
fn choices(source: &CpModelProto, model: &mut CpModelBuilder, guards: &mut BTreeMap<i32, BoolVar>) {
    for row in &source.constraints {
        let mut remap = |lit| literal(model, guards, lit).index();
        let constraint = match &row.constraint {
            Some(Constraint::Linear(linear))
                if linear.vars.iter().all(|&i| i >= 0 && source.variables[i as usize].domain == [0, 1]) =>
            {
                let mut copy = linear.clone();
                copy.vars.iter_mut().for_each(|k| *k = remap(*k));
                Constraint::Linear(copy)
            }
            Some(c @ (Constraint::BoolOr(_) | Constraint::BoolAnd(_) | Constraint::ExactlyOne(_))) => {
                let mut copy = c.clone();
                if let Constraint::BoolOr(b) | Constraint::BoolAnd(b) | Constraint::ExactlyOne(b) = &mut copy {
                    b.literals.iter_mut().for_each(|k| *k = remap(*k));
                }
                copy
            }
            _ => continue,
        };
        let enforcement_literal = row.enforcement_literal.iter().copied().map(remap).collect();
        model.proto_mut().constraints.push(cp_sat::proto::ConstraintProto {
            constraint: Some(constraint),
            enforcement_literal,
            ..Default::default()
        });
    }
}

struct Projection {
    model: CpModelBuilder,
    capacity: i128,
    excluded: i128,
}

impl Projection {
    // A feasible incumbent can overstate compulsory work. Accept only a
    // proved integer minimum, and round up once, after combining resources.
    fn floor(&self, response: &CpSolverResponse) -> Option<i64> {
        if response.status() != CpSolverStatus::Optimal
            || response.best_objective_bound != response.objective_value
            || response.objective_value.fract() != 0.0
            || !(0.0..=(1u64 << 50) as f64).contains(&response.objective_value)
            || self.capacity <= 0
        {
            return None;
        }
        let required = response.objective_value as i128 + self.excluded;
        i64::try_from((required + self.capacity - 1) / self.capacity).ok()
    }

    fn build(
        source: &CpModelProto,
        loads: &[EngineLoad],
        times: &[OpTimes],
        paths: &StaticPaths,
        expansion: Option<&Expansion>,
        terminal: &TerminalStoreBound,
        price: i64,
    ) -> Option<Self> {
        let mut issues = Vec::new();
        let deadlines = flow::deadlines(times, paths, expansion);
        let bounds = issue_bounds(times, paths, source.variables.len());
        let flow_capacity = loads.iter().find(|l| l.engine == Engine::Flow)?.capacity;
        let flow_rate = i128::from(flow_capacity.checked_mul(price)?);
        let capacity = terminal.capacity + flow_rate;
        let excluded = terminal.capacity * i128::from(WIDTH + 3) - terminal.last - terminal.penultimate
            + flow_rate * i128::from(FLOW_TAIL);
        // EngineLoad holds the same unit intervals as the physical capacity
        // rows. LOAD also competes for the inputs of early arithmetic.
        for load in loads {
            for iv in &load.intervals {
                let row = &source.constraints[iv.0 as usize];
                let Some(Constraint::Interval(interval)) = &row.constraint else { return None };
                let start = clock(interval.start.as_ref(), 0, bounds.len())?;
                if !constant(interval.size.as_ref(), 1) || clock(interval.end.as_ref(), 1, bounds.len())? != start {
                    return None;
                }
                let guard = match row.enforcement_literal.as_slice() {
                    [] => None,
                    [lit] => Some(*lit),
                    _ => continue,
                };
                let (head, tail) = bounds[start];
                let release = head.max(source.variables[start].domain[0]);
                let charged = tail >= 3 || terminal.claimed.contains(&iv.0);
                let weight = match load.engine {
                    Engine::Alu if charged => 1,
                    Engine::Valu if charged => VLEN as i64,
                    Engine::Flow if deadlines.contains(&(start as i32)) => price,
                    _ => 0,
                };
                if weight > 0 || release < WIDTH {
                    issues.push(Issue {
                        clock: start as i32,
                        guard,
                        engine: load.engine,
                        release,
                        weight,
                        capacity: load.capacity,
                    });
                }
            }
        }
        let mut model = CpModelBuilder::default();
        let mut guards = BTreeMap::new();
        let early = prefix::project(source, &mut model, &mut guards, &issues)?;
        choices(source, &mut model, &mut guards);
        // Combine opposite literals before creating variables. In particular,
        // a shifted vector costs eight scalar issues or one vector issue.
        let mut fixed = 0;
        let mut terms = BTreeMap::<i32, i64>::new();
        let mut magnitude = 0i128;
        for i in &issues {
            // Each issue occurs at most once in the demand and WIDTH
            // times in the credit. Stay within exact f64 integer range.
            magnitude += i128::from(i.weight);
            if magnitude > (1 << 50) {
                return None;
            }
            match i.guard {
                None => fixed += i.weight,
                Some(k) if k < 0 => {
                    fixed += i.weight;
                    *terms.entry(!k).or_default() -= i.weight;
                }
                Some(k) => *terms.entry(k).or_default() += i.weight,
            }
        }
        let mut work = LinearExpr::from(fixed);
        for (k, c) in terms {
            if c != 0 {
                work += literal(&mut model, &mut guards, k) * c;
            }
        }
        for (issue, weight) in early {
            work -= issue * weight;
        }
        model.minimize(work);
        Some(Self { model, capacity, excluded })
    }
}

#[allow(clippy::too_many_arguments)]
pub(super) fn add(
    model: &mut CpModelBuilder,
    makespan: IntVar,
    loads: &[EngineLoad],
    ops: &[SsaOp],
    times: &[OpTimes],
    paths: &StaticPaths,
    expansion: Option<&Expansion>,
    terminal: &TerminalStoreBound,
    flow_weight: i64,
    params: &mut SatParameters,
    verbose: bool,
) -> Cost {
    let budget = params.max_deterministic_time.map_or(MAX_WORK, |d| (d * 0.1).min(MAX_WORK));
    let lower = model.proto().variables[makespan.index() as usize].domain[0];
    if lower < FLOW_TAIL || budget < 0.001 || ops.iter().map(|op| op.id).collect::<HashSet<_>>().len() != ops.len() {
        return Cost::default();
    }
    // Arithmetic alone is the tighter bottleneck on fixed programs. With
    // structural choices, include the opportunity cost of trading VALU for FLOW.
    let price = if expansion.is_some() { flow_weight } else { 0 };
    let Some(proof) = Projection::build(model.proto(), loads, times, paths, expansion, terminal, price) else {
        return Cost::default();
    };
    let settings = SatParameters {
        num_workers: Some(1),
        random_seed: Some(0),
        linearization_level: Some(2),
        max_deterministic_time: Some(budget),
        max_time_in_seconds: params.max_time_in_seconds,
        ..Default::default()
    };
    let response = proof.model.solve_with_parameters(&settings);
    let cost = Cost { deterministic: response.deterministic_time, wall: response.wall_time };
    params.max_deterministic_time = params.max_deterministic_time.map(|d| (d - cost.deterministic).max(0.0));
    params.max_time_in_seconds = params.max_time_in_seconds.map(|d| (d - cost.wall).max(0.0));
    if verbose {
        eprintln!(
            "  Launch projection: {:?}, objective {}, capacity {}, excluded {}, {:.9} deterministic units",
            response.status(),
            response.objective_value,
            proof.capacity,
            proof.excluded,
            cost.deterministic
        );
    }
    if let Some(bound) = proof.floor(&response).filter(|&b| b > lower.max(terminal.lower)) {
        let row = model.add_ge(makespan, bound);
        model.set_constraint_name(row, "makespan_ge_launch_service");
        if verbose {
            eprintln!("  Launch service bound: makespan >= {bound}");
        }
    }
    cost
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_a_proved_integer_minimum_can_raise_the_floor() {
        let proof = Projection { model: CpModelBuilder::default(), capacity: 60, excluded: 296 };
        let solve = |status: CpSolverStatus, value, bound| CpSolverResponse {
            status: status as i32,
            objective_value: value,
            best_objective_bound: bound,
            ..Default::default()
        };
        use CpSolverStatus::*;
        for status in [Unknown, Feasible, Infeasible, ModelInvalid] {
            assert_eq!(proof.floor(&solve(status, 125.0, 125.0)), None);
        }
        assert_eq!(proof.floor(&solve(Optimal, 125.0, 124.0)), None);
        assert_eq!(proof.floor(&solve(Optimal, 124.1, 124.1)), None);
        assert_eq!(proof.floor(&solve(Optimal, 124.0, 124.0)), Some(7));
        assert_eq!(proof.floor(&solve(Optimal, 125.0, 125.0)), Some(8));
    }
}
