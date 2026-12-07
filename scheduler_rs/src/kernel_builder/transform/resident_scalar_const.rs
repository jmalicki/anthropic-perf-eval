//! Offer a scalar sum of already-required, proved constant words.

use std::collections::{BTreeMap, HashMap, HashSet};

use crate::cpsat_scheduler::alt_groups::{AltGroup, AltImpl, Expansion};
use crate::kernel_builder::pipeline::PipelineContext;
use crate::kernel_builder::round_budget::ScratchAliases;
use crate::types::{ConstChoiceEncoding, ConstEncoding, Engine, Opcode, Operand, SsaOp, VReg, VLEN};

use super::graph::SsaGraph;
use super::pure_cse::supported;

fn literal(op: &SsaOp) -> Option<i64> {
    let (Engine::Load, Some(dest), [Operand::Imm(value)], Some(tag)) =
        (op.engine, op.dest, op.srcs.as_slice(), op.produces_constant)
    else {
        return None;
    };
    if !dest.is_scalar() || *value != tag {
        return None;
    }
    match (op.opcode, op.const_alternatives.as_deref()) {
        (Opcode::Const, None) => Some(tag),
        (Opcode::ConstChoice, Some([ConstEncoding::Load, ConstEncoding::AddImm { value }])) if *value == tag => {
            Some(tag)
        }
        _ => None,
    }
}

fn proven_word(op: &SsaOp, zero: VReg, value_of: impl Fn(VReg) -> Option<u32>) -> Option<u32> {
    if let Some(value) = literal(op) {
        return Some(value as u32);
    }
    let dest = op.dest?;
    if op.engine == Engine::Valu
        && op.opcode == Opcode::Eq
        && dest.is_vector()
        && op.srcs == [Operand::VReg(zero), Operand::VReg(zero)]
    {
        // Both physical operands read the same word in every lane.
        return Some(1);
    }
    if !supported(op, dest) || op.vector_const_alternatives.is_some() {
        return None;
    }
    match (op.opcode, op.srcs.as_slice()) {
        (Opcode::Vbroadcast, [Operand::VReg(src)]) => value_of(*src),
        (opcode, [Operand::VReg(left), Operand::VReg(right)]) => {
            let (left, right) = (value_of(*left)?, value_of(*right)?);
            match opcode {
                Opcode::Add => Some(left.wrapping_add(right)),
                Opcode::Sub => Some(left.wrapping_sub(right)),
                Opcode::Mul => Some(left.wrapping_mul(right)),
                Opcode::And => Some(left & right),
                Opcode::Or => Some(left | right),
                Opcode::Xor => Some(left ^ right),
                Opcode::Eq => Some(u32::from(left == right)),
                Opcode::Shl => Some(left.checked_shl(right).unwrap_or(0)),
                Opcode::Shr => Some(left.checked_shr(right).unwrap_or(0)),
                _ => None,
            }
        }
        _ => None,
    }
}

#[derive(Clone, Copy, Debug)]
struct Supplier {
    owner: VReg,
    op: usize,
    ready: i32,
}

fn reachable(from: usize, target: usize, graph: &HashMap<usize, &SsaOp>) -> bool {
    let mut pending = vec![from];
    let mut seen = HashSet::new();
    while let Some(id) = pending.pop() {
        if id == target {
            return true;
        }
        if seen.insert(id) {
            if let Some(op) = graph.get(&id) {
                pending.extend(op.dep_ids.iter().chain(&op.fma_only_deps).chain(&op.vselect_only_deps).copied());
            }
        }
    }
    false
}

fn arm(original: &SsaOp, id: usize, dest: VReg, engine: Engine, opcode: Opcode, srcs: Vec<Operand>) -> SsaOp {
    let mut op = original.clone();
    op.id = id;
    op.dest = Some(dest);
    op.engine = engine;
    op.opcode = opcode;
    op.srcs = srcs;
    op.const_alternatives = None;
    op
}

pub(crate) fn offer(ctx: &mut PipelineContext, greedy_cycles: &[i32]) -> Result<usize, String> {
    let Some(zero) = ctx.zero_vreg else { return Ok(0) };
    if !ctx.alt_groups.is_empty()
        || ctx.ops.iter().any(|op| {
            op.live_out || matches!(op.opcode, Opcode::Jump | Opcode::CondJump | Opcode::Halt | Opcode::Barrier)
        })
    {
        return Ok(0);
    }
    let graph = SsaGraph::new(&ctx.ops, &ctx.vector_group_lanes);
    if !graph.redefined().is_empty()
        || graph.def_index(zero).is_some()
        || ctx.vector_group_lanes.values().any(|lanes| lanes.contains(&zero))
    {
        return Ok(0);
    }
    let aliases = ScratchAliases::new(&ctx.vector_group_lanes, |v| graph.def_index(*v).is_some());
    let by_id: HashMap<_, _> = ctx.ops.iter().map(|op| (op.id, op)).collect();
    let named_values: HashSet<_> = ctx
        .ops
        .iter()
        .flat_map(|op| op.const_alternatives.iter().flatten().flat_map(ConstEncoding::dependencies))
        .collect();
    let mut pinned = HashSet::new();
    for reader in &ctx.ops {
        let owner_id = |v| aliases.resolve_owned(v).into_iter().filter_map(|d| graph.def_op(d).map(|op| op.id));
        let direct: HashSet<_> = reader.reads().flat_map(owner_id).collect();
        pinned.extend(reader.dep_ids.iter().filter(|id| !direct.contains(id)).copied());
        pinned.extend(reader.fma_only_deps.iter().chain(&reader.vselect_only_deps).copied());
        pinned.extend(reader.mem_deps.iter().map(|&(id, _)| id));
        pinned
            .extend(reader.delta_vreg.into_iter().chain(reader.keep_live.iter().flatten().copied()).flat_map(owner_id));
    }
    let live = graph.live();
    let mut known = HashMap::from([(zero, 0)]);
    let mut suppliers: BTreeMap<u32, Vec<Supplier>> = BTreeMap::new();
    for (index, op) in ctx.ops.iter().enumerate() {
        let Some(dest) = op.dest else { continue };
        let readers: HashSet<_> = op
            .reads()
            .flat_map(|v| aliases.resolve_owned(v))
            .filter_map(|owner| graph.def_op(owner).map(|producer| producer.id))
            .collect();
        if op.dep_ids.iter().any(|id| !readers.contains(id))
            || !op.fma_only_deps.is_empty()
            || !op.vselect_only_deps.is_empty()
            || !op.mem_deps.is_empty()
            || op.trace_id.is_some()
            || op.mem_loc.is_some()
            || op.keep_live.is_some()
            || op.earliest_issue.is_some()
        {
            continue;
        }
        let Some(word) = proven_word(op, zero, |v| {
            let owner = graph.element_of(v).map_or(v, |(vector, _)| vector);
            known.get(&owner).copied()
        }) else {
            continue;
        };
        known.insert(dest, word);
        if live[index] && word != 0 {
            suppliers.entry(word).or_default().push(Supplier { owner: dest, op: op.id, ready: greedy_cycles[index] });
        }
    }
    for options in suppliers.values_mut() {
        options.sort_unstable_by_key(|s| (s.ready, s.owner.is_vector(), s.op));
    }

    let mut replacements = Vec::new();
    for (index, op) in ctx.ops.iter().enumerate() {
        let Some(word) = literal(op) else { continue };
        let dest = op.dest.unwrap();
        if op.opcode != Opcode::ConstChoice
            || !live[index]
            || named_values.contains(&word)
            || pinned.contains(&op.id)
            || graph.is_kept_live(dest)
            || ctx.vector_group_lanes.values().any(|lanes| lanes.contains(&dest))
            || op.trace_id.is_some()
            || op.keep_live.is_some()
            || op.symmetry_hint.is_some()
            || op.earliest_issue.is_some()
            || op.mem_loc.is_some()
            || !op.dep_ids.is_empty()
            || !op.mem_deps.is_empty()
            || !op.fma_only_deps.is_empty()
            || !op.vselect_only_deps.is_empty()
        {
            continue;
        }
        let target = word as u32;
        let first_supplier =
            |word: u32| suppliers.get(&word)?.iter().copied().find(|s| !reachable(s.op, op.id, &by_id));
        let pair = suppliers
            .range(..target)
            .filter_map(|(&left, _)| {
                let right = target - left;
                if right < left || right >= target {
                    return None;
                }
                Some((first_supplier(left)?, first_supplier(right)?))
            })
            .min_by_key(|(a, b)| (a.ready.max(b.ready), a.ready + b.ready, a.op, b.op));
        if let Some((a, b)) = pair {
            replacements.push((index, word, a, b));
        }
    }

    let old_count = ctx.vreg_count;
    let mut next = old_count;
    let mut lanes = ctx.vector_group_lanes.clone();
    let mut alias_defs = Vec::new();
    let mut group_sources = |supplier: Supplier| {
        if supplier.owner.is_scalar() {
            return supplier.owner;
        }
        lanes.entry(supplier.owner).or_insert_with(|| {
            let regs: Vec<_> = (0..VLEN).map(|i| VReg::scalar(next + i as u32)).collect();
            next += VLEN as u32;
            alias_defs.extend(regs.iter().map(|&lane| (lane, supplier.op)));
            regs
        })[0]
    };
    let mut sources = Vec::new();
    for &(_, _, a, b) in &replacements {
        sources.push((group_sources(a), group_sources(b)));
    }
    let mut ops = ctx.ops.clone();
    let mut groups = Vec::new();
    let mut next_id = by_id.keys().copied().max().map_or(0, |id| id + 1);
    for ((index, value, a, b), (left, right)) in replacements.into_iter().zip(sources) {
        let original = &ctx.ops[index];
        let opcode = match ctx.greedy_decisions.const_choice_encoding.get(&original.id) {
            Some(ConstChoiceEncoding::AddImm) => Opcode::AddImm,
            Some(ConstChoiceEncoding::AluDerive(_)) => continue,
            _ => Opcode::Const,
        };
        let arms = |code| match code {
            Opcode::AddImm => (Engine::Flow, vec![Operand::VReg(zero), Operand::Imm(value)]),
            _ => (Engine::Load, vec![Operand::Imm(value)]),
        };
        let switch = if opcode == Opcode::Const { Opcode::AddImm } else { Opcode::Const };
        let dest = original.dest.unwrap();
        let (engine, args) = arms(opcode);
        ops[index] = arm(original, original.id, dest, engine, opcode, args);
        let (engine, args) = arms(switch);
        let other = VReg::scalar(next);
        let derived = VReg::scalar(next + 1);
        next += 2;
        let other_op = arm(original, next_id, other, engine, switch, args);
        let mut sum = arm(
            original,
            next_id + 1,
            derived,
            Engine::Alu,
            Opcode::Add,
            vec![Operand::VReg(left), Operand::VReg(right)],
        );
        sum.dep_ids.extend([a.op, b.op]);
        next_id += 2;
        groups.push(AltGroup {
            conditional_scratch_input: None,
            inline_ops: vec![original.id],
            outputs: vec![dest],
            address_bindings: Vec::new(),
            implementations: vec![
                AltImpl { name: opcode.as_str().into(), ops: Vec::new(), outputs: vec![dest] },
                AltImpl { name: switch.as_str().into(), ops: vec![other_op], outputs: vec![other] },
                AltImpl { name: "resident-sum".into(), ops: vec![sum], outputs: vec![derived] },
            ],
        });
    }
    if groups.is_empty() {
        return Ok(0);
    }
    let root = |op: &SsaOp| op.engine == Engine::Store || op.trace_id.is_some();
    let expansion = Expansion::build(&ops, &groups, &root, Some(&lanes))?;
    if expansion
        .optional
        .iter()
        .zip(&expansion.ops)
        .any(|(presence, op)| presence.is_some() && ctx.greedy_decisions.shifted_ops.contains(&op.id))
    {
        return Ok(0);
    }
    let count = groups.len();
    ctx.ops = ops;
    ctx.vector_group_lanes = lanes;
    ctx.vreg_def.extend(alias_defs);
    ctx.vreg_count = next;
    ctx.alt_groups = groups;
    Ok(count)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::cpsat_scheduler::alt_groups::apply_resolution;
    use crate::cpsat_scheduler::{
        schedule_ssa_cpsat, CpsatObjective, CpsatStatus, CpsatTuning, SsaCpsatHints, SymmetryRows,
    };
    use crate::kernel_builder::config::ScratchModel;
    use crate::kernel_builder::pipeline::passes::{AssignAddressesPass, LowerToOpsPass};
    use crate::kernel_builder::pipeline::{CpSatPipelineConfig, PipelineConfig};
    use crate::kernel_builder::transform::{interp, tests_lowered_fixture::replay_lowered_fixture};
    use crate::kernel_builder::{SsaEmitContext, SsaProgram};
    use crate::types::{MemLocation, MemRegion};

    fn fixture() -> SsaProgram {
        let mut e = SsaEmitContext::new();
        let zero = e.reserve_zero_vreg();
        let target = e.emit_const_choice(2);
        let other = e.emit_const_choice(20);
        let zeros = e.emit_vbroadcast(zero);
        let ones = e.emit_valu(Opcode::Eq, zeros, zeros);
        let one = e.decompose_vector(ones)[0];
        for (block, address, offset, input_offset) in [(0, target, 2, 34), (1, other, 20, 45)] {
            let input_ptr = e.emit_const_choice(input_offset);
            e.set_next_mem_loc(MemLocation::block(MemRegion::Header, input_offset, VLEN as u32));
            let input = e.emit_vload(input_ptr);
            let input_words = e.decompose_vector(input);
            let (packet, lanes) = e.fresh_vector_group();
            for (lane, dest) in lanes.into_iter().enumerate() {
                if block * VLEN + lane < Engine::Alu.slot_limit() {
                    e.emit_alu_into(Opcode::Add, input_words[lane], one, dest);
                } else {
                    e.emit_alu_into(Opcode::Add, zero, zero, dest);
                }
            }
            e.set_next_mem_loc(MemLocation::block(MemRegion::Header, offset, VLEN as u32));
            e.emit_vstore(address, packet);
        }
        SsaProgram {
            ops: e.ops,
            vreg_def: e.vreg_def,
            vreg_count: e.next_vreg_id,
            const_alternatives: e.const_alternatives,
            zero_vreg: e.zero_vreg,
            vector_group_lanes: e.vector_group_lanes,
        }
    }

    #[test]
    fn declines_suppliers_with_a_separate_memory_order_edge() {
        let mut ctx = PipelineContext::new(fixture(), PipelineConfig::default());
        ctx.run_unplaced_pipeline(true).unwrap();
        let first_load = ctx.ops.iter().find(|op| op.opcode == Opcode::Vload).unwrap().id;
        ctx.ops.iter_mut().find(|op| op.opcode == Opcode::Eq).unwrap().dep_ids.insert(first_load);
        let hints: Vec<_> = ctx.ops.iter().map(|op| op.cycle).collect();
        assert_eq!(offer(&mut ctx, &hints).unwrap(), 0);
    }

    #[test]
    fn full_alu_issue_prefers_original_constant_port() {
        for (fixed, expected) in [(None, 4), (Some(2), 5), (Some(0), 4), (Some(1), 4)] {
            let mut config = PipelineConfig::default();
            config.compiler.enable_valu_shift = false;
            config.compiler.scratch_size = 64;
            config.compiler.scratch_model = ScratchModel::Pools;
            config.cpsat = Some(CpSatPipelineConfig {
                force_zero_gap: true,
                deterministic_time_limit: Some(0.5),
                tuning: CpsatTuning {
                    workers: 1,
                    random_seed: Some(0),
                    objective: CpsatObjective::Makespan,
                    greedy_alap_slack: None,
                    symmetry_rows: SymmetryRows::None,
                    ..Default::default()
                },
                ..Default::default()
            });
            let mut ctx = PipelineContext::new(fixture(), config);
            ctx.run_unplaced_pipeline(true).unwrap();
            let hints: Vec<_> = ctx.ops.iter().map(|op| op.cycle).collect();
            assert_eq!(offer(&mut ctx, &hints).unwrap(), 1);
            let mut result = schedule_ssa_cpsat(
                &ctx.ops,
                crate::cpsat_scheduler::SsaCpsatConfig {
                    scratch_pools: true,
                    verbose: false,
                    ..ctx.config.cpsat.as_ref().unwrap().to_full_kernel_config(63)
                },
                SsaCpsatHints {
                    vector_group_lanes: Some(&ctx.vector_group_lanes),
                    zero_reserved: true,
                    alt_groups: Some(&ctx.alt_groups),
                    fixed_alt_choices: fixed.as_ref().map(std::slice::from_ref),
                    ..Default::default()
                },
                None,
            )
            .unwrap()
            .unwrap();
            let resolution = result.alt_resolution.as_ref().unwrap();
            assert_eq!(result.status, CpsatStatus::Optimal);
            assert_eq!(result.makespan, expected);
            assert_eq!(result.lb_cycles, Some(expected));
            if let Some(fixed) = fixed {
                assert_eq!(resolution.chosen, [fixed]);
            } else {
                assert_ne!(resolution.chosen, [2]);
            }
            eprintln!(
                "resident const fixed={fixed:?} selected={:?} objective={expected} bound={:?} dt={}",
                resolution.chosen,
                result.lb_cycles,
                result.solve_stats.as_ref().unwrap().deterministic_time
            );
            apply_resolution(
                &mut ctx.ops,
                &mut ctx.vreg_def,
                &ctx.alt_groups,
                Some(&ctx.vector_group_lanes),
                &result.cycle_assignments,
                Some(resolution),
                &mut result.schedule_constraints,
                &mut Vec::new(),
            )
            .unwrap();
            ctx.final_metrics.cycles = result.makespan;
            ctx.compute_accounting();
            ctx.run_pass(&AssignAddressesPass).unwrap();
            ctx.run_pass(&LowerToOpsPass).unwrap();
            let lowered = ctx.lowered_ops.as_ref().unwrap();
            for header in [7, 8] {
                let mut actual: Vec<u32> = (0..64u32).map(|i| i.wrapping_mul(0x9e37_79b9)).collect();
                actual[4..7].copy_from_slice(&[header, header + 15, header + 31]);
                let mut expected = actual.clone();
                interp::run(&fixture(), &mut expected).unwrap();
                replay_lowered_fixture(lowered, &mut actual);
                assert_eq!(actual, expected);
            }
        }
    }
}
