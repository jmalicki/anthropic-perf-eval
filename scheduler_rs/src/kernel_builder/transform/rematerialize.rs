//! Offer one late use of a scalar broadcast a private recomputation when the
//! greedy allocation exceeded the whole-program scratch budget.

use super::graph::SsaGraph;
use super::pure_cse::supported;
use crate::cpsat_scheduler::alt_groups::{AltGroup, AltImpl, Expansion};
use crate::cpsat_scheduler::{MakespanRows, SsaCpsatConfig};
use crate::types::{Engine, Opcode, Operand, SsaOp, VReg};
use std::collections::{HashMap, HashSet};

fn plain(op: &SsaOp, value: VReg) -> bool {
    supported(op, value)
        && !op.live_out
        && op.earliest_issue.is_none()
        && op.mem_deps.is_empty()
        && op.vector_const_alternatives.is_none()
        && !op.packet_address_alternative
        && op.vselect_only_deps.is_empty()
        && op.fma_only_deps.is_empty()
}

/// The existing program is the sharing implementation. Propose at most one
/// split whose two direct readers straddle another vector definition. This
/// is a size/profitability filter, never an ordering requirement on a solution.
pub(crate) fn discover(ops: &[SsaOp], lanes: &HashMap<VReg, Vec<VReg>>, first_reg: u32) -> Option<AltGroup> {
    if ops.iter().any(|op| matches!(op.opcode, Opcode::Jump | Opcode::CondJump | Opcode::Halt)) {
        return None;
    }
    let graph = SsaGraph::new(ops, lanes);
    if !graph.redefined().is_empty() {
        return None;
    }
    let next_op = ops.iter().map(|op| op.id).max()?.checked_add(1)?;
    let clone_id = next_op.checked_add(1)?;
    let new_vector = VReg::vector(first_reg);
    let new_output = VReg::vector(first_reg.checked_add(1)?);
    let mut readers = HashMap::<VReg, Vec<usize>>::new();
    let mut fixed_order_sources = HashSet::new();
    let mut hidden_reads = HashSet::new();
    let mut vector_defs = vec![0usize];
    for (i, op) in ops.iter().enumerate() {
        for value in op.reads() {
            let uses = readers.entry(value).or_default();
            if uses.last() != Some(&i) {
                uses.push(i);
            }
        }
        fixed_order_sources.extend(
            op.dep_ids
                .iter()
                .copied()
                .filter(|id| !op.reads().any(|v| graph.def_op(v).is_some_and(|def| def.id == *id))),
        );
        fixed_order_sources.extend(op.vselect_only_deps.iter().chain(&op.fma_only_deps).copied());
        fixed_order_sources.extend(op.mem_deps.iter().map(|(id, _)| *id));
        hidden_reads.extend(op.delta_vreg);
        vector_defs.push(vector_defs[i] + usize::from(op.dest.is_some_and(|v| v.is_vector())));
    }
    let unaliased = |v| {
        graph.group_lanes(v).is_none()
            && graph.element_of(v).is_none()
            && !graph.is_kept_live(v)
            && !hidden_reads.contains(&v)
    };
    for (i, broadcast) in ops.iter().enumerate() {
        let Some(value) = broadcast.dest else { continue };
        if broadcast.opcode != Opcode::Vbroadcast || !plain(broadcast, value) || !unaliased(value) {
            continue;
        }
        let Some(scalar) = graph.broadcast_source(value) else { continue };
        let Some(def) = graph.def_op(scalar) else { continue };
        if !unaliased(scalar) || broadcast.dep_ids.len() != 1 || !broadcast.dep_ids.contains(&def.id) {
            continue;
        }
        let Some([early, late]) = readers.get(&value).map(Vec::as_slice) else {
            continue;
        };
        if *early <= i || vector_defs[*late] == vector_defs[early + 1] || !ops[*early].dep_ids.contains(&broadcast.id) {
            continue;
        }
        let reader = &ops[*late];
        let Some(out) = reader.dest else { continue };
        if reader.engine != Engine::Valu
            || !plain(reader, out)
            || reader.produces_constant.is_some()
            || !unaliased(out)
            || !reader.reads().any(|v| v == value)
            || !reader.dep_ids.contains(&broadcast.id)
        {
            continue;
        }
        // Outside consumers must follow the selected output by its VReg.
        // A pure ordering edge naming the old operation cannot be redirected.
        if !readers.contains_key(&out) || fixed_order_sources.contains(&reader.id) {
            continue;
        }
        let mut copy = broadcast.clone();
        copy.id = next_op;
        copy.cycle = -1;
        copy.dest = Some(new_vector);
        let mut use_copy = reader.clone();
        use_copy.id = clone_id;
        use_copy.cycle = -1;
        use_copy.dest = Some(new_output);
        use_copy.dep_ids.remove(&broadcast.id);
        use_copy.dep_ids.insert(next_op);
        for input in &mut use_copy.srcs {
            if input.as_vreg() == Some(value) {
                *input = Operand::VReg(new_vector);
            }
        }
        let group = AltGroup {
            inline_ops: vec![reader.id],
            outputs: vec![out],
            conditional_scratch_input: None,
            address_bindings: Vec::new(),
            implementations: vec![
                AltImpl { name: "share".into(), ops: Vec::new(), outputs: vec![out] },
                AltImpl { name: "rematerialize".into(), ops: vec![copy, use_copy], outputs: vec![new_output] },
            ],
        };
        // Run the native source contract once on the selected proposal. Other
        // optional producers could have independent instruction encodings.
        let roots = |op: &SsaOp| op.engine == Engine::Store || op.trace_id.is_some();
        let exp = Expansion::build(ops, std::slice::from_ref(&group), &roots, Some(lanes)).ok()?;
        if exp.optional[..ops.len()].iter().enumerate().any(|(j, o)| j != *late && o.is_some()) {
            return None;
        }
        return Some(group);
    }
    None
}

/// A later pressure-triggered opportunity cannot be ruled out before scheduling
/// under these settings.
pub(crate) fn eligible_mode(scratch_budget: usize, enable_valu_shift: bool, makespan_rows: MakespanRows) -> bool {
    scratch_budget > 0
        && !enable_valu_shift
        && matches!(
            makespan_rows,
            MakespanRows::Auto | MakespanRows::None | MakespanRows::Floor | MakespanRows::EngineLoad
        )
}

/// Called only for whole programs without section boundaries or existing CSE
/// groups. Inline instructions must retain every originally enabled encoding.
pub(crate) fn offer(
    ops: &[SsaOp],
    lanes: &HashMap<VReg, Vec<VReg>>,
    count: &mut u32,
    groups: &mut Vec<AltGroup>,
    config: &SsaCpsatConfig,
    pressure: bool,
) {
    if !pressure
        || !groups.is_empty()
        || !eligible_mode(config.scratch_budget, config.enable_valu_shift, config.tuning.makespan_rows)
    {
        return;
    }
    let Some(next) = count.checked_add(2) else { return };
    if let Some(group) = discover(ops, lanes, *count) {
        *count = next;
        groups.push(group);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::kernel_builder::{emit_ssa::compute_ssa_dependencies, SsaEmitContext};

    #[test]
    fn emitted_broadcast_gap_offers_only_a_direct_late_reader() {
        let mut emit = SsaEmitContext::new();
        let address = emit.reserve_zero_vreg();
        let scalar = emit.emit_load(address);
        let broadcast = emit.emit_vbroadcast(scalar);
        emit.emit_vstore(address, broadcast);
        let other = emit.emit_vload(address);
        let sum = emit.emit_valu(Opcode::Xor, other, broadcast);
        emit.emit_vstore(address, sum);
        compute_ssa_dependencies(&mut emit.ops, &emit.vreg_def, emit.zero_vreg, Some(&emit.vector_group_lanes));
        let group = discover(&emit.ops, &emit.vector_group_lanes, emit.next_vreg_id).expect("emitted broadcast split");
        assert_eq!(group.outputs, [sum]);
        let alt = &group.implementations[1].ops;
        assert_eq!(alt[0].srcs, [Operand::VReg(scalar)]);
        assert_eq!(alt[1].srcs, [Operand::VReg(other), Operand::VReg(alt[0].dest.unwrap())]);
        let mut groups = Vec::new();
        let mut next = emit.next_vreg_id;
        let config = SsaCpsatConfig::default();
        offer(&emit.ops, &emit.vector_group_lanes, &mut next, &mut groups, &config, false);
        assert!(groups.is_empty());
        assert_eq!(next, emit.next_vreg_id);
        let shiftable = SsaCpsatConfig { enable_valu_shift: true, ..Default::default() };
        offer(&emit.ops, &emit.vector_group_lanes, &mut next, &mut groups, &shiftable, true);
        assert!(groups.is_empty(), "inline shifting remains available");
        assert_eq!(next, emit.next_vreg_id);
        let consumer = emit.ops.iter().find(|o| o.dest == Some(sum)).unwrap().id;
        let mut non_value_order = emit.ops.clone();
        let mut fence = SsaOp::new(consumer + 100, Engine::Flow, Opcode::Pause, None, Vec::new());
        fence.dep_ids.insert(consumer);
        non_value_order.push(fence);
        assert!(discover(&non_value_order, &emit.vector_group_lanes, emit.next_vreg_id).is_none());
        let reader = emit.ops.iter_mut().find(|o| o.dest == Some(sum)).unwrap();
        reader.trace_id = Some("observable".into());
        assert!(discover(&emit.ops, &emit.vector_group_lanes, emit.next_vreg_id).is_none());
    }
    #[test]
    fn stock_whole_program_discovery_control() {
        use crate::kernel_builder::{KernelConfig, SsaTickTockKernelBuilder};
        let mut program = SsaTickTockKernelBuilder::new(KernelConfig::new(4, 31, 16, 3)).build();
        compute_ssa_dependencies(
            &mut program.ops,
            &program.vreg_def,
            program.zero_vreg,
            Some(&program.vector_group_lanes),
        );
        let proposal = discover(&program.ops, &program.vector_group_lanes, program.vreg_count)
            .expect("a direct broadcast reuse in the generated program");
        assert_eq!(proposal.implementations[1].ops[0].opcode, Opcode::Vbroadcast);
        eprintln!(
            "stock height4/batch16/rounds3: {} SSA operations, proposal={:?}",
            program.ops.len(),
            proposal.inline_ops
        );
    }
}
