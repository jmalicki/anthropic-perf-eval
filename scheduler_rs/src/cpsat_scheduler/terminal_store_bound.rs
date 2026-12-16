//! A whole-kernel floor from the joint arithmetic capacity and terminal stores.
//!
//! Use the projected head/tail clocks to count issue work between tick 1 and
//! makespan - 2, including the least work from each choice group. Certify the
//! last two ticks against the original CP-SAT rows. Each terminal vector must
//! lead to a distinct mandatory store, and each penultimate producer must
//! feed a terminal vector in every represented mode.
//!
//! In the last tick, only vectors feeding the final store tick fit. In the
//! preceding tick, a store in the preceding store tick accounts for at most
//! one terminal vector. A store in the final tick accounts for at most the
//! greater of one and its fan-in per lane: issuing a terminal lane then
//! excludes the corresponding lane of every parent in that tick.

use std::collections::{HashMap, HashSet};

use cp_sat::proto::{constraint_proto::Constraint, CpModelProto, LinearExpressionProto};

use crate::types::{Engine, SsaOp, VLEN};

use super::alt_groups::{AltVars, Expansion, Optional};
use super::makespan_rows::{min_work, OpClasses, RowEngine, StaticPaths};
use super::op_times::OpTimes;

pub(super) struct TerminalStoreBound {
    /// Exact issue interval indices covered by the terminal service proof.
    pub(super) claimed: HashSet<i32>,
    pub(super) lower: i64,
    pub(super) work: i128,
    pub(super) capacity: i128,
    pub(super) last: i128,
    pub(super) penultimate: i128,
    pub(super) terminals: usize,
    pub(super) parents: usize,
}

#[derive(Clone, Copy, PartialEq, Eq, Hash)]
struct Issue {
    clock: i32,
    guard: Option<i32>,
}

struct Resource {
    capacity: i128,
    issues: HashMap<Issue, i32>,
}

fn constant(expr: &LinearExpressionProto, value: i64) -> bool {
    expr.vars.is_empty() && expr.coeffs.is_empty() && expr.offset == value
}

fn resource(model: &CpModelProto, name: &str) -> Option<Resource> {
    let mut matching = model.constraints.iter().filter(|row| row.name == name);
    let Some(row) = matching.next() else {
        return Some(Resource { capacity: 0, issues: HashMap::new() });
    };
    let Constraint::Cumulative(cumulative) = row.constraint.as_ref()? else {
        return None;
    };
    let cap = cumulative.capacity.as_ref()?;
    if matching.next().is_some()
        || !row.enforcement_literal.is_empty()
        || cumulative.intervals.len() != cumulative.demands.len()
        || !constant(cap, cap.offset)
        || cap.offset <= 0
    {
        return None;
    }
    let mut issues = HashMap::new();
    for (&index, demand) in cumulative.intervals.iter().zip(&cumulative.demands) {
        let row = model.constraints.get(usize::try_from(index).ok()?)?;
        let Some(Constraint::Interval(interval)) = row.constraint.as_ref() else {
            return None;
        };
        let guard = match row.enforcement_literal.as_slice() {
            [] => None,
            [guard] => Some(*guard),
            _ => continue,
        };
        let (start, size, end) = (interval.start.as_ref()?, interval.size.as_ref()?, interval.end.as_ref()?);
        let [clock] = start.vars[..] else { continue };
        if start.coeffs == [1]
            && start.offset == 0
            && end.vars == [clock]
            && end.coeffs == [1]
            && end.offset == 1
            && constant(size, 1)
            && constant(demand, 1)
            && issues.insert(Issue { clock, guard }, index).is_some()
        {
            return None;
        }
    }
    Some(Resource { capacity: i128::from(cap.offset), issues })
}

#[derive(Clone, Copy)]
struct Vector {
    issue: i32,
    completion: i32,
    lanes: Option<[(i32, i32); VLEN]>,
}

impl Vector {
    fn recover(time: &OpTimes, alu: &Resource, valu: &Resource, claimed: &mut HashSet<i32>) -> Option<Self> {
        let issue = time.issue().index();
        let completion = time.completion().map_or(issue, |var| var.index());
        if let Some(&interval) = valu.issues.get(&Issue { clock: issue, guard: None }) {
            return claimed.insert(interval).then_some(Self { issue, completion, lanes: None });
        }
        let shift = time.shift()?.index();
        let mut lanes = [(0, shift); VLEN];
        if time.lanes().len() != VLEN {
            return None;
        }
        let interval = valu.issues.get(&Issue { clock: issue, guard: Some(!shift) })?;
        if !claimed.insert(*interval) {
            return None;
        }
        for (lane, var) in lanes.iter_mut().zip(time.lanes()) {
            lane.0 = var.index();
            let interval = alu.issues.get(&Issue { clock: lane.0, guard: Some(shift) })?;
            if !claimed.insert(*interval) {
                return None;
            }
        }
        Some(Self { issue, completion, lanes: Some(lanes) })
    }

    fn precedes(self, child: Self, rows: &Differences) -> bool {
        if !rows.after(child.issue, self.completion, 1, None) {
            return false;
        }
        let Some(child_lanes) = child.lanes else {
            return true;
        };
        child_lanes.into_iter().enumerate().all(|(index, (lane, shift))| {
            if rows.after(lane, self.completion, 1, Some(shift)) {
                return true;
            }
            let Some(parent_lanes) = self.lanes else {
                return false;
            };
            let (parent, parent_shift) = parent_lanes[index];
            rows.after(lane, parent, 1, Some(parent_shift)) && rows.after(lane, self.issue, 1, Some(!parent_shift))
        })
    }

    fn covered(self, rows: &Differences) -> bool {
        rows.after(self.completion, self.issue, 0, None)
            && self.lanes.is_none_or(|lanes| {
                lanes.into_iter().all(|(lane, shift)| rows.after(self.completion, lane, 0, Some(shift)))
            })
    }
}

struct Differences(HashMap<i32, HashMap<Issue, i64>>);

impl Differences {
    fn collect(model: &CpModelProto, relevant: &HashSet<i32>) -> Self {
        let mut result = Self(HashMap::new());
        for row in &model.constraints {
            let (guard, Some(Constraint::Linear(linear))) = (row.enforcement_literal.as_slice(), &row.constraint)
            else {
                continue;
            };
            let guard = match guard {
                [] => None,
                [guard] => Some(*guard),
                _ => continue,
            };
            let [a, b] = linear.vars[..] else { continue };
            let (after, before) = match linear.coeffs.as_slice() {
                [1, -1] => (a, b),
                [-1, 1] => (b, a),
                _ => continue,
            };
            if after == before || !relevant.contains(&after) || !relevant.contains(&before) {
                continue;
            }
            if let Some(&lower) = linear.domain.first() {
                result.insert(after, before, guard, lower);
            }
            if let Some(lower) = linear.domain.last().and_then(|upper| upper.checked_neg()) {
                result.insert(before, after, guard, lower);
            }
        }
        result
    }

    fn insert(&mut self, after: i32, before: i32, guard: Option<i32>, lag: i64) {
        let value = self.0.entry(before).or_default().entry(Issue { clock: after, guard }).or_insert(lag);
        *value = (*value).max(lag);
    }

    fn after(&self, after: i32, before: i32, lag: i64, guard: Option<i32>) -> bool {
        if after == before {
            return lag <= 0;
        }
        self.0.get(&before).is_some_and(|next| {
            [None, guard]
                .into_iter()
                .any(|guard| next.get(&Issue { clock: after, guard }).is_some_and(|&lower| lower >= lag))
        })
    }

    fn successors(&self, before: i32, lag: i64) -> impl Iterator<Item = i32> + '_ {
        self.0
            .get(&before)
            .into_iter()
            .flatten()
            .filter_map(move |(issue, &lower)| (issue.guard.is_none() && lower >= lag).then_some(issue.clock))
    }
}

pub(super) fn discover(
    model: &CpModelProto,
    makespan: i32,
    max_cycle: i32,
    ops: &[SsaOp],
    times: &[OpTimes],
    paths: &StaticPaths,
    classes: &OpClasses<'_>,
    alternatives: Option<(&Expansion, &AltVars)>,
) -> Option<TerminalStoreBound> {
    let valu = resource(model, "cumul_valu")?;
    let alu = resource(model, "cumul_alu")?;
    let store = resource(model, "cumul_store")?;
    let width = VLEN as i128;
    let capacity = width * valu.capacity + alu.capacity;
    if store.capacity <= 0 || capacity <= width * store.capacity {
        return None;
    }

    let mut claimed = HashSet::new();
    let mut terminals = Vec::new();
    let mut parents = Vec::new();
    let mut work = 0;
    let mut arm_work = alternatives
        .map_or_else(Vec::new, |(_, vars)| vars.u.iter().map(|arms| vec![0; arms.len()]).collect::<Vec<_>>());
    for (i, (op, time)) in ops.iter().zip(times).enumerate() {
        let tail = paths.tail[i];
        if paths.head[i] < 1 || tail < 1 {
            continue;
        }
        let demand = i128::from(min_work(ops, i, RowEngine::Joint, classes));
        if demand == 0 {
            continue;
        }
        let owner = alternatives.and_then(|(exp, _)| exp.optional[i].as_ref());
        if matches!(owner, Some(Optional::Producer { .. })) {
            continue;
        }
        let clock = time.issue().index();
        if tail <= 2 && (owner.is_some() || op.engine != Engine::Valu) {
            // Any unaccounted shallow arithmetic would invalidate the service cap.
            return None;
        }
        if op.engine == Engine::Valu && owner.is_none() {
            let vector = Vector::recover(time, &alu, &valu, &mut claimed)?;
            match tail {
                1 => terminals.push(vector),
                2 => parents.push(vector),
                _ => {}
            }
        } else {
            let guard = alternatives.and_then(|(_, vars)| vars.presence[i]).map(|var| var.index());
            let resource = if op.engine == Engine::Alu { &alu } else { &valu };
            let interval = resource.issues.get(&Issue { clock, guard })?;
            if !claimed.insert(*interval) {
                return None;
            }
        }
        match owner {
            Some(Optional::Impl { g, k }) => arm_work[*g][*k] += demand,
            _ => work += demand,
        }
    }
    work += arm_work.iter().filter_map(|arms| arms.iter().min()).sum::<i128>();
    if work <= capacity || terminals.is_empty() {
        return None;
    }

    let mut relevant = HashSet::from([makespan, max_cycle]);
    let stores: HashSet<i32> =
        store.issues.keys().filter_map(|issue| issue.guard.is_none().then_some(issue.clock)).collect();
    relevant.extend(&stores);
    for vector in terminals.iter().chain(&parents) {
        relevant.extend([vector.issue, vector.completion]);
        relevant.extend(vector.lanes.into_iter().flatten().map(|(lane, _)| lane));
    }
    let rows = Differences::collect(model, &relevant);
    if !rows.after(makespan, max_cycle, 1, None) {
        return None;
    }
    let mut used_stores = HashSet::new();
    let mut terminal_indices = HashMap::new();
    for (index, &vector) in terminals.iter().enumerate() {
        let mut successors = rows
            .successors(vector.completion, 1)
            .filter(|&clock| stores.contains(&clock) && rows.after(max_cycle, clock, 0, None));
        let store_clock = successors.next()?;
        if successors.next().is_some()
            || !vector.covered(&rows)
            || !used_stores.insert(store_clock)
            || terminal_indices.insert(vector.issue, index).is_some()
        {
            return None;
        }
    }
    let mut fan_in = vec![0; terminals.len()];
    for &parent in &parents {
        let mut consumers =
            rows.successors(parent.completion, 1).filter_map(|clock| terminal_indices.get(&clock).copied());
        let index = consumers.next()?;
        if consumers.next().is_some() || !parent.covered(&rows) || !parent.precedes(terminals[index], &rows) {
            return None;
        }
        fan_in[index] += 1;
    }

    let last = capacity.min(width * store.capacity);
    let max_fan_in = fan_in.into_iter().max()?.max(1);
    let penultimate = capacity.min(width * store.capacity * (1 + max_fan_in));
    let ordinary = 2 + (work + capacity - 1) / capacity;
    let loss = (capacity - last) + (capacity - penultimate);
    let lower = i64::try_from(2 + (work + loss + capacity - 1) / capacity).ok()?;
    (i128::from(lower) > ordinary).then_some(TerminalStoreBound {
        claimed,
        lower,
        work,
        capacity,
        last,
        penultimate,
        terminals: terminals.len(),
        parents: parents.len(),
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::kernel_builder::emit_ssa::{compute_ssa_dependencies, SsaEmitContext};
    use crate::types::Opcode;
    use cp_sat::builder::{CpModelBuilder, LinearExpr};

    use super::super::config::{ConstChoiceMode, CpsatLaneModel, SelectChoiceMode, ValuShiftMode};
    use super::super::makespan_rows::projected_paths;
    use super::super::op_times::{create_op_variables, OpKinds, TimeDomains};

    fn two_store_chains(shared_store: bool, broken_lane: bool) -> Option<TerminalStoreBound> {
        let mut emit = SsaEmitContext::new();
        let addr = emit.emit_const(0);
        let value = emit.emit_vload(addr);
        let mut terminals = Vec::new();
        for _ in 0..2 {
            let a = emit.emit_valu(Opcode::Add, value, value);
            let b = emit.emit_valu(Opcode::Sub, value, value);
            terminals.push(emit.emit_valu(Opcode::Xor, a, b));
        }
        // The negative control redirects one terminal to the same store clock
        // as the other in the model. Keep the SSA paths identical.
        for (index, &terminal) in terminals.iter().enumerate() {
            emit.emit_vstore_imm(((index + 1) * VLEN) as i64, terminal);
        }
        let defs = std::mem::take(&mut emit.vreg_def);
        compute_ssa_dependencies(&mut emit.ops, &defs, emit.zero_vreg, None);
        let ops = &emit.ops;
        let shiftable: Vec<_> = (0..ops.len()).filter(|&idx| ops[idx].engine == Engine::Valu).collect();
        let ready = ops.iter().map(|op| (op.id, 0)).collect();
        let latest = ops.iter().map(|op| (op.id, 8)).collect();
        let mut model = CpModelBuilder::default();
        let vars = create_op_variables(
            &mut model,
            ops,
            &TimeDomains { final_asap: &ready, final_alap: &latest, asap: &ready, alap: &latest, horizon: 9 },
            &OpKinds {
                shiftable_valu: &shiftable,
                eliminable_vbs: &[],
                const_choice_ops: &[],
                const_choice_n_way: &Default::default(),
                const_choice_mode: ConstChoiceMode::Optimize,
                select_choice_ops: &[],
                select_choice_mode: SelectChoiceMode::Optimize,
                cse_groups: None,
            },
            false,
        );
        let times = &vars.times;
        let makespan = model.new_int_var([(1, 9)]);
        let max_cycle = model.new_int_var([(0, 8)]);
        model.add_eq(makespan, LinearExpr::from(max_cycle) + 1);
        let by_id: HashMap<_, _> = ops.iter().enumerate().map(|(i, op)| (op.id, i)).collect();
        let store_indices: Vec<_> = (0..ops.len()).filter(|&i| ops[i].engine == Engine::Store).collect();
        let mut valu = Vec::new();
        let mut alu = Vec::new();
        let mut store = Vec::new();
        for (i, op) in ops.iter().enumerate() {
            let time = &times[i];
            let issue_idx = if shared_store && op.engine == Engine::Store { store_indices[0] } else { i };
            model.add_ge(max_cycle, time.exec_end());
            for id in &op.dep_ids {
                let predecessor = &times[by_id[id]];
                model.add_ge(times[issue_idx].issue(), predecessor.visible());
                for (lane, &clock) in time.lanes().iter().enumerate() {
                    for ready in predecessor.lane_ready(lane, false) {
                        if broken_lane && lane == 0 && ready.label == "on" {
                            continue;
                        }
                        let row = model.add_ge(clock, ready.value);
                        if let Some(when) = ready.when {
                            model.only_enforce_if(row, [when]);
                        }
                    }
                }
            }
            if let Some(shift) = time.shift() {
                time.add_shift_invariants(&mut model, i, ValuShiftMode::Optimize, CpsatLaneModel::Free);
                valu.push(model.new_optional_fixed_size_interval_var(time.issue(), 1, !shift));
                for &lane in time.lanes() {
                    alu.push(model.new_optional_fixed_size_interval_var(lane, 1, shift));
                }
            }
            if op.engine == Engine::Store {
                store.push(model.new_fixed_size_interval_var(time.issue(), 1));
            }
        }
        for (name, intervals, cap) in [("cumul_valu", valu, 3), ("cumul_alu", alu, 8), ("cumul_store", store, 1)] {
            let demands = vec![1; intervals.len()];
            let row = model.add_cumulative(intervals, demands, cap);
            model.set_constraint_name(row, name);
        }
        let empty = HashSet::new();
        let paths = projected_paths(ops, None, &empty, &empty).unwrap();
        let classes = OpClasses { shiftable: &shiftable.into_iter().collect(), eliminable_vbs: &empty };
        discover(model.proto(), makespan.index(), max_cycle.index(), ops, times, &paths, &classes, None)
    }

    #[test]
    fn caps_terminal_work_in_both_modes() {
        let bound = two_store_chains(false, false).expect("two checked store chains");
        assert_eq!((bound.work, bound.capacity, bound.last, bound.penultimate), (48, 32, 8, 24));
        assert_eq!((bound.terminals, bound.parents, bound.lower), (2, 4, 5));
    }

    #[test]
    fn requires_distinct_stores() {
        assert!(two_store_chains(true, false).is_none());
    }

    #[test]
    fn requires_each_mode_aware_lane_link() {
        assert!(two_store_chains(false, true).is_none());
    }
}
