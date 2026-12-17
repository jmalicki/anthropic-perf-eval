//! Sum the capacity inequalities for intervals known to issue in [head, M-tail).
//! Presence still comes from the actual issue interval, including signed guards.
//! No date or encoding is taken from the warm start.

use cp_sat::builder::{CpModelBuilder, IntVar, IntervalVar};
use cp_sat::proto::constraint_proto::Constraint;

use super::super::terminal_store_bound::TerminalStoreBound;
use super::{EngineLoad, OpTimes, StaticPaths};
use crate::types::{Engine, VLEN};

pub(in crate::cpsat_scheduler) fn issue_bounds(
    times: &[OpTimes],
    paths: &StaticPaths,
    variables: usize,
) -> Vec<(i64, i64)> {
    let mut bounds = vec![(0, 0); variables];
    for (i, time) in times.iter().enumerate() {
        let (head, tail) = (paths.head[i], paths.tail[i]);
        for clock in std::iter::once(time.issue()).chain(time.lanes().iter().copied()) {
            bounds[clock.index() as usize] = (head, tail);
        }
        // On this route the second issue is one tick after the first.
        if let Some(fma) = time.fma_cycle() {
            bounds[fma.index() as usize] = (head + 1, (tail - 1).max(0));
        }
    }
    bounds
}

fn inside(model: &CpModelBuilder, interval: IntervalVar, bounds: &[(i64, i64)], head: i64, tail: i64) -> bool {
    let Some(Constraint::Interval(iv)) = &model.proto().constraints[interval.0 as usize].constraint else {
        return false;
    };
    let Some(start) = &iv.start else { return false };
    let [clock] = start.vars[..] else { return false };
    if start.coeffs != [1] || start.offset != 0 || clock < 0 {
        return false;
    }
    let clock = clock as usize;
    // Shared subtractions have their own clock. Their domain can prove a
    // release date, but they cannot inherit an arbitrary consumer's paths.
    let (release, remaining) = bounds[clock];
    let earliest = model.proto().variables[clock].domain[0];
    release.max(earliest) >= head && remaining >= tail
}

impl EngineLoad {
    #[allow(clippy::too_many_arguments)]
    pub(in crate::cpsat_scheduler) fn add_pooled_windows(
        loads: &[Self],
        model: &mut CpModelBuilder,
        makespan: IntVar,
        paths: &StaticPaths,
        times: &[OpTimes],
        width: i64,
        flow_weight: i64,
        terminal: Option<&TerminalStoreBound>,
    ) -> Result<(), String> {
        let bounds = issue_bounds(times, paths, model.proto().variables.len());
        let lower = model.proto().variables[makespan.index() as usize].domain[0];
        let alu = Self::lookup(loads, Engine::Alu)?;
        let valu = Self::lookup(loads, Engine::Valu)?;
        let flow = (flow_weight > 0).then(|| Self::lookup(loads, Engine::Flow)).transpose()?;
        let capacity = i128::from(alu.capacity) + VLEN as i128 * i128::from(valu.capacity);
        let offset = |loss: i128| i64::try_from(loss).map_err(|_| "pooled issue window exceeds integer range");
        let restrict = |model: &CpModelBuilder, load: &Self, head, tail, proof: Option<&TerminalStoreBound>| {
            let intervals = load.intervals.iter().copied().filter(|iv| {
                let tail = if proof.is_some_and(|p| p.claimed.contains(&iv.0)) { 1 } else { tail };
                inside(model, *iv, &bounds, head, tail)
            });
            Self::collect(model, load.engine, load.capacity, intervals, false)
        };
        let windows = [("startup", width, 0), ("drain", 0, width), ("both", width, width)]
            .into_iter()
            .map(|(name, head, tail)| (name, head, tail, None))
            .chain(terminal.map(|p| ("terminal", width, 3, Some(p))));
        for (side, head, tail, proof) in windows {
            // If the endpoints overlap, even zero compulsory work cannot
            // justify requiring M >= head + tail.
            if head > lower || tail > lower - head {
                continue;
            }
            let name = format!("pooled_issue_{side}");
            let a = restrict(model, alu, head, tail, proof);
            let v = restrict(model, valu, head, tail, proof);
            let arithmetic = [(&a, 1), (&v, VLEN as i64)];
            // Move the excluded capacity to the demand side. With a store
            // proof, only certified intervals can also use the two ticks
            // preceding the last tick, up to the proved service limits.
            let excluded = i128::from(head + tail);
            let loss = capacity * excluded - proof.map_or(0, |p| p.last + p.penultimate);
            Self::add_weighted_row(&arithmetic, offset(loss)?, model, makespan, &name)?;
            if let Some(flow) = flow {
                if proof.is_none() {
                    let f = restrict(model, flow, head, tail, None);
                    let mixed = [arithmetic[0], arithmetic[1], (&f, flow_weight)];
                    let flow_loss = excluded
                        * i128::from(
                            flow.capacity
                                .checked_mul(flow_weight)
                                .ok_or("pooled FLOW capacity exceeds integer range")?,
                        );
                    Self::add_weighted_row(
                        &mixed,
                        offset(loss + flow_loss)?,
                        model,
                        makespan,
                        &format!("{name}_flow"),
                    )?;
                }
                // FLOW can be busy from cycle zero even while arithmetic
                // is waiting for operands. Keep its full calendar as well.
                let mixed = [arithmetic[0], arithmetic[1], (flow, flow_weight)];
                Self::add_weighted_row(&mixed, offset(loss)?, model, makespan, &format!("{name}_full_flow"))?;
            }
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::cpsat_scheduler::config::{ConstChoiceMode, SelectChoiceMode};
    use crate::cpsat_scheduler::op_times::{create_op_variables, OpKinds, TimeDomains};
    use crate::types::{Opcode, SsaOp};

    #[test]
    fn counts_signed_routes_and_only_charges_issues_inside_each_window() {
        let mut model = CpModelBuilder::default();
        let ops = [
            SsaOp::new(0, Engine::Valu, Opcode::Add, None, vec![]),
            SsaOp::new(1, Engine::Flow, Opcode::SelectChoice, None, vec![]),
            SsaOp::new(2, Engine::Alu, Opcode::Add, None, vec![]),
            SsaOp::new(3, Engine::Flow, Opcode::Select, None, vec![]),
        ];
        let empty = Default::default();
        let vars = create_op_variables(
            &mut model,
            &ops,
            &TimeDomains { final_asap: &empty, final_alap: &empty, asap: &empty, alap: &empty, horizon: 6 },
            &OpKinds {
                shiftable_valu: &[0],
                eliminable_vbs: &[],
                const_choice_ops: &[],
                const_choice_n_way: &Default::default(),
                const_choice_mode: ConstChoiceMode::Optimize,
                select_choice_ops: &[1],
                select_choice_mode: SelectChoiceMode::Optimize,
                cse_groups: None,
            },
            false,
        );
        let times = &vars.times;
        let paths = StaticPaths { head: vec![1, 1, 1, 0], tail: vec![1, 2, 0, 1] };
        let shift = times[0].shift().unwrap();
        let fma = times[1].fma_chosen().unwrap();
        let mut alu = vec![model.new_fixed_size_interval_var(times[2].issue(), 1)];
        for &lane in times[0].lanes() {
            alu.push(model.new_optional_fixed_size_interval_var(lane, 1, shift));
        }
        let valu = [
            model.new_optional_fixed_size_interval_var(times[0].issue(), 1, !shift),
            model.new_optional_fixed_size_interval_var(times[1].fma_cycle().unwrap(), 1, fma),
        ];
        let flow = [
            model.new_optional_fixed_size_interval_var(times[1].issue(), 1, !fma),
            model.new_fixed_size_interval_var(times[3].issue(), 1),
        ];
        let loads = [
            EngineLoad::collect(&model, Engine::Alu, 8, alu, true),
            EngineLoad::collect(&model, Engine::Valu, 1, valu, true),
            EngineLoad::collect(&model, Engine::Flow, 1, flow, true),
        ];
        let span = model.new_int_var([(3, 6)]);
        let count = model.proto().constraints.len();
        EngineLoad::add_pooled_windows(&loads, &mut model, span, &paths, times, i64::MAX, 4, None).unwrap();
        assert_eq!(model.proto().constraints.len(), count);
        EngineLoad::add_pooled_windows(&loads, &mut model, span, &paths, times, 1, 4, None).unwrap();
        let check = |name: &str, required| {
            let row = model.proto().constraints.iter().find(|c| c.name == name).unwrap();
            let Some(Constraint::Linear(linear)) = &row.constraint else { panic!() };
            // The eight scalar lanes cancel the unshifted vector. The FMA
            // trades a FLOW slot for a VALU slot, costing four extra units.
            assert_eq!(linear.vars, [fma.index(), span.index()]);
            assert_eq!(linear.coeffs, [-4, 20]);
            assert_eq!(linear.domain, [required, i64::MAX]);
        };
        check("pooled_issue_startup_flow", 20 + 8 + 4 + 1);
        check("pooled_issue_drain_flow", 20 + 8 + 4 + 4);
        check("pooled_issue_both_flow", 40 + 8 + 4);
        check("pooled_issue_both_full_flow", 32 + 8 + 4 + 4);
        let start = model.proto().constraints.len();
        EngineLoad::add_pooled_windows(&loads, &mut model, span, &paths, times, 2, 0, None).unwrap();
        assert_eq!(model.proto().constraints.len(), start + 2, "overlapping pair must be skipped");
        let Some(Constraint::Linear(drain)) = &model.proto().constraints.last().unwrap().constraint else { panic!() };
        assert_eq!(drain.vars, [span.index()], "the second FMA issue is too late for tail 2");

        // Only the shiftable vector has a terminal-store certificate. The
        // FMA also has tail one, but is outside the proved service cap.
        let claimed = loads[0].intervals[1..].iter().chain(&valu[..1]).map(|iv| iv.0).collect();
        let proof = TerminalStoreBound {
            claimed,
            lower: 4,
            work: 8,
            capacity: 16,
            last: 8,
            penultimate: 16,
            terminals: 1,
            parents: 0,
        };
        let long_span = model.new_int_var([(4, 6)]);
        EngineLoad::add_pooled_windows(&loads, &mut model, long_span, &paths, times, 1, 0, Some(&proof)).unwrap();
        let last = model.proto().constraints.last().unwrap();
        assert_eq!(last.name, "pooled_issue_terminal");
        let Some(Constraint::Linear(terminal)) = &last.constraint else { panic!() };
        assert_eq!(terminal.vars, [long_span.index()]);
        assert_eq!(terminal.coeffs, [16]);
        assert_eq!(terminal.domain, [8 + 4 * 16 - 8 - 16, i64::MAX]);
    }
}
