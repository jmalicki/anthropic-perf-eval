//! Prove liveness of loaded lanes separately from the full physical access.

use std::collections::{HashMap, HashSet};
use std::ops::Range;

use crate::kernel_builder::memory_deps::ObservedLoads;
use crate::kernel_builder::packet_select::PacketSelect;
use crate::types::{Opcode, SsaOp, VReg, VLEN};

use super::address_bounds::{valid_operand_kinds, AddressBounds};
use super::graph::SsaGraph;
use super::values::{reserved_zero_vector_equality, MemoryLayout, ValueFacts};

const FULL: u8 = u8::MAX;

struct Demand<'a> {
    groups: &'a HashMap<VReg, Vec<VReg>>,
    owners: HashMap<VReg, (VReg, usize)>,
    definitions: HashSet<VReg>,
    masks: HashMap<VReg, u8>,
}

impl Demand<'_> {
    fn add(&mut self, reg: VReg, mask: u8) {
        if mask == 0 {
            return;
        }
        if let Some(&(owner, lane)) = self.owners.get(&reg) {
            *self.masks.entry(owner).or_default() |= 1 << lane;
        } else if reg.is_vector() && !self.definitions.contains(&reg) {
            if let Some(lanes) = self.groups.get(&reg) {
                for (lane, i) in lanes.iter().copied().zip(0..) {
                    if mask & (1 << i) != 0 {
                        self.add(lane, 1);
                    }
                }
            }
        } else {
            *self.masks.entry(reg).or_default() |= if reg.is_scalar() { 1 } else { mask };
        }
    }

    fn visit(&mut self, op: &SsaOp) {
        for &reg in op.keep_live.iter().flatten() {
            self.add(reg, FULL);
        }
        let result_mask = op.dest.and_then(|v| self.masks.get(&v).copied()).unwrap_or(0);
        if op.opcode == Opcode::DemandedPacketSelect {
            if let Ok(select) = PacketSelect::parse(op) {
                let lanes = if select.parity == 0 { 0x55 } else { 0xaa };
                if result_mask & !lanes == 0 {
                    for (i, packet) in select.packets.into_iter().enumerate() {
                        if result_mask & (1 << select.packet_offset(i)) != 0 {
                            self.add(packet, if select.tail { 0xc0 } else { 0x03 });
                        }
                    }
                    self.add(select.predicate, result_mask);
                    return;
                }
            }
        }
        // Every other unfamiliar operation observes all its inputs, including
        // addresses of loads whose data is dead and operands of trapping ops.
        let lanewise = matches!(
            op.opcode,
            Opcode::Add
                | Opcode::Sub
                | Opcode::Mul
                | Opcode::And
                | Opcode::Or
                | Opcode::Xor
                | Opcode::Eq
                | Opcode::Ne
                | Opcode::Lt
                | Opcode::Le
                | Opcode::Gt
                | Opcode::Ge
                | Opcode::Vbroadcast
                | Opcode::MultiplyAdd
                | Opcode::Select
                | Opcode::Vselect
                | Opcode::SelectChoice
                | Opcode::AddImm
        );
        let mask = if lanewise && op.dest.is_some() { result_mask } else { FULL };
        for reg in op.reads().chain(op.delta_vreg) {
            self.add(reg, mask);
        }
    }
}

fn demanded_lanes(ops: &[SsaOp], groups: &HashMap<VReg, Vec<VReg>>) -> Option<HashMap<VReg, u8>> {
    let mut definitions = HashSet::new();
    if ops.iter().filter_map(|op| op.dest).any(|reg| !definitions.insert(reg)) {
        return None;
    }
    let mut owners = HashMap::new();
    for (&vector, lanes) in groups {
        if !vector.is_vector() || lanes.len() != VLEN || lanes.iter().any(|lane| !lane.is_scalar()) {
            return None;
        }
        if definitions.contains(&vector) {
            for (i, &lane) in lanes.iter().enumerate() {
                if definitions.contains(&lane) || owners.insert(lane, (vector, i)).is_some() {
                    return None;
                }
            }
        }
    }
    let mut demand = Demand { groups, owners, definitions, masks: HashMap::new() };
    for reg in ops.iter().filter(|op| op.live_out).filter_map(|op| op.dest) {
        demand.add(reg, FULL);
    }
    // The computation needs a producer-before-consumer graph. Check the
    // actual SSA owners instead of depending on already-pruned memory edges.
    let mut available = HashSet::new();
    for op in ops {
        for src in op.reads().chain(op.delta_vreg).chain(op.keep_live.iter().flatten().copied()) {
            let available_input = |reg| {
                let owner = demand.owners.get(&reg).map_or(reg, |(v, _)| *v);
                !demand.definitions.contains(&owner) || available.contains(&owner)
            };
            let ready = if src.is_vector() && !demand.definitions.contains(&src) {
                groups.get(&src).is_none_or(|lanes| lanes.iter().copied().all(available_input))
            } else {
                available_input(src)
            };
            if !ready {
                return None;
            }
        }
        available.extend(op.dest);
    }
    for op in ops.iter().rev() {
        demand.visit(op);
    }
    Some(demand.masks)
}

pub(crate) fn prove(
    ops: &[SsaOp],
    groups: &HashMap<VReg, Vec<VReg>>,
    zero: Option<VReg>,
    (nodes, batch): (usize, usize),
) -> ObservedLoads {
    let mut proof = ObservedLoads::default();
    if 8 + nodes as u128 + 2 * batch as u128 > 1u128 << 32
        || ops.iter().any(|op| {
            op.trace_id.is_some()
                || (!valid_operand_kinds(op) && !reserved_zero_vector_equality(op, zero))
                || matches!(op.opcode, Opcode::Jump | Opcode::CondJump | Opcode::Halt | Opcode::DebugPrint)
        })
        || zero.is_some_and(|zero| {
            !zero.is_scalar()
                || ops.iter().filter_map(|op| op.dest).any(|reg| reg.id == zero.id)
                || groups
                    .iter()
                    .any(|(owner, lanes)| owner.id == zero.id || lanes.iter().any(|lane| lane.id == zero.id))
        })
    {
        return proof;
    }
    let Some(demand) = demanded_lanes(ops, groups) else { return proof };
    let layout = MemoryLayout::problem_with_tree(nodes, batch);
    let graph = SsaGraph::new(ops, groups);
    if !super::constant_proofs::authentic_constant_words(&graph, zero) {
        return proof;
    }
    let facts = ValueFacts::compute(&graph, zero, &layout, &[]);
    let bounds = AddressBounds::compute(&graph, &facts, &layout);
    let footprint = |op: &SsaOp, width| -> Option<Range<i64>> {
        let reg = op.srcs.first()?.as_vreg()?;
        bounds.reg(reg)?.physical_access(&layout, width, &[7, 8])
    };
    // Header-derived address proofs rely on the original ABI offsets. No
    // possible writer may change them, including a temporary header borrow.
    for op in ops.iter().filter(|op| op.writes_memory()) {
        let width = if op.opcode == Opcode::Vstore { VLEN as i64 } else { 1 };
        let Some(words) = footprint(op, width).filter(|words| words.start >= -(nodes as i64)) else {
            return ObservedLoads::default();
        };
        proof.stores.insert(op.id, words);
    }
    for op in ops.iter().filter(|op| op.opcode == Opcode::Vload) {
        let Some(dest) = op.dest else { continue };
        let mask = demand.get(&dest).copied().unwrap_or(0);
        if mask != FULL {
            if let Some(full) = footprint(op, VLEN as i64) {
                let words = (0..VLEN)
                    .filter(|&lane| mask & (1 << lane) != 0)
                    .map(|lane| full.start + lane as i64..full.end - (VLEN - 1 - lane) as i64)
                    .collect();
                proof.loads.insert(op.id, words);
            }
        }
    }
    proof
}

#[cfg(test)]
mod tests {
    use std::sync::Arc;

    use super::*;
    use crate::kernel_builder::config::TransformKind;
    use crate::kernel_builder::memory_contract::benchmark::{self, BenchmarkRegions};
    use crate::kernel_builder::pipeline::{PipelineConfig, PipelineContext, StoreContract};
    use crate::kernel_builder::transform::{
        interp, tests::clone_program, tests_lowered_fixture::replay_lowered_fixture,
    };
    use crate::kernel_builder::{SsaEmitContext, SsaProgram};
    use crate::types::{MemEdgeKind, MemLocation, MemRegion, Operand};

    const REGIONS: BenchmarkRegions = BenchmarkRegions { n_nodes: 31, batch_size: 16 };

    fn program(lane: usize, store_first: bool, packet_offset: i64) -> (SsaProgram, usize, usize) {
        let mut emit = SsaEmitContext::new();
        emit.reserve_zero_vreg();
        emit.emit_const_force(1);
        let [indices, values] = [5, 6].map(|offset| {
            let reg = emit.emit_const_choice(offset);
            emit.set_next_mem_loc(MemLocation::word(MemRegion::Header, offset));
            emit.emit_load(reg)
        });
        let packet_addr = emit.emit_add_imm(values, packet_offset);
        let write_addr = emit.emit_add_imm(values, packet_offset + 1);
        let payload = emit.emit_const_choice(0x5152);
        let store = |e: &mut SsaEmitContext| {
            e.set_next_mem_loc(MemLocation::word(MemRegion::Values, packet_offset + 1));
            e.emit_store(write_addr, payload);
            e.ops.last().unwrap().id
        };
        let early = store_first.then(|| store(&mut emit));
        emit.set_next_mem_loc(MemLocation::block(MemRegion::Values, packet_offset, VLEN as u32));
        let packet = emit.emit_vload(packet_addr);
        let load_id = emit.ops.last().unwrap().id;
        let store_id = early.unwrap_or_else(|| store(&mut emit));
        let mask = emit.emit_vbroadcast(payload);
        let adjusted = emit.emit_valu(Opcode::Xor, packet, mask);
        let reaches_memory = emit.decompose_vector(adjusted)[lane];
        emit.set_next_mem_loc(MemLocation::word(MemRegion::Indices, 0));
        emit.emit_store(indices, reaches_memory);
        (
            SsaProgram {
                ops: emit.ops,
                vreg_def: emit.vreg_def,
                vreg_count: emit.next_vreg_id,
                const_alternatives: emit.const_alternatives,
                zero_vreg: emit.zero_vreg,
                vector_group_lanes: emit.vector_group_lanes,
            },
            load_id,
            store_id,
        )
    }

    fn context(program: SsaProgram, refined: bool) -> PipelineContext {
        let mut config = PipelineConfig::default();
        config.compiler.transform_n_nodes = Some(REGIONS.n_nodes);
        config.compiler.transform_batch_size = Some(REGIONS.batch_size);
        if refined {
            config.compiler.transforms.push(TransformKind::ObservedVloadLanes);
        }
        let mut context = PipelineContext::new(program, config);
        context.memory_contract =
            Some(StoreContract { contract: benchmark::frame_preserving(), regions: Arc::new(REGIONS) });
        context
    }

    #[test]
    fn only_unobserved_lanes_lose_raw_and_war_edges() {
        for store_first in [false, true] {
            for lane in [0, 1] {
                let (program, load, store) = program(lane, store_first, 0);
                let (source, target, kind) =
                    if store_first { (store, load, MemEdgeKind::Raw) } else { (load, store, MemEdgeKind::War) };
                for refined in [false, true] {
                    let mut ctx = context(clone_program(&program), refined);
                    ctx.run_greedy_pipeline(true).unwrap();
                    let endpoint = ctx.ops.iter().find(|op| op.id == target).unwrap();
                    assert_eq!(endpoint.mem_deps.contains(&(source, kind)), !refined || lane == 1);
                    let load_op = ctx.ops.iter().find(|op| op.id == load).unwrap();
                    assert_eq!(load_op.mem_loc.unwrap().width, VLEN as u32);
                    for header in [7, 8] {
                        let indices = header + REGIONS.n_nodes;
                        let values = indices + REGIONS.batch_size;
                        let mut input: Vec<_> = (0..values + REGIONS.batch_size)
                            .map(|word| (word as u32).wrapping_mul(0xC1A45513))
                            .collect();
                        input[4] = header as u32;
                        input[5] = indices as u32;
                        input[6] = values as u32;
                        let mut expected = input.clone();
                        interp::run(&program, &mut expected).unwrap();
                        replay_lowered_fixture(ctx.lowered_ops.as_ref().unwrap(), &mut input);
                        assert_eq!(input, expected);
                    }
                }
            }
        }
    }

    #[test]
    fn refuses_counterfeit_recipe_and_named_supplier() {
        use crate::types::ConstEncoding;

        let (program, _, _) = program(0, true, 0);
        let valid = prove(&program.ops, &program.vector_group_lanes, program.zero_vreg, (31, 16));
        assert!(!valid.loads.is_empty());

        let mut counterfeit = clone_program(&program);
        let header = counterfeit.ops.iter_mut().find(|op| op.produces_constant == Some(6)).unwrap();
        header.const_alternatives = Some(vec![ConstEncoding::Load, ConstEncoding::AddImm { value: 5 }]);
        assert!(prove(&counterfeit.ops, &counterfeit.vector_group_lanes, counterfeit.zero_vreg, (31, 16))
            .loads
            .is_empty());

        let mut valid_recipe = clone_program(&program);
        let header = valid_recipe.ops.iter_mut().find(|op| op.produces_constant == Some(6)).unwrap();
        header.const_alternatives = Some(vec![
            ConstEncoding::Load,
            ConstEncoding::AddImm { value: 6 },
            ConstEncoding::Add { a_value: 5, b_value: 1 },
        ]);
        let proves = |program: &SsaProgram| {
            !prove(&program.ops, &program.vector_group_lanes, program.zero_vreg, (31, 16)).loads.is_empty()
        };
        assert!(proves(&valid_recipe));
        let mut shuffled = clone_program(&valid_recipe);
        let header = shuffled.ops.iter_mut().find(|op| op.produces_constant == Some(6)).unwrap();
        header.const_alternatives.as_mut().unwrap().swap(1, 2);
        assert!(!proves(&shuffled));

        let mut tampered = clone_program(&valid_recipe);
        let supplier = tampered.ops.iter().position(|op| op.produces_constant == Some(1)).unwrap();
        let mut counterfeit_supplier = tampered.ops[supplier].clone();
        counterfeit_supplier.id = tampered.ops.iter().map(|op| op.id).max().unwrap() + 1;
        counterfeit_supplier.dest = Some(VReg::scalar(tampered.vreg_count));
        counterfeit_supplier.srcs = vec![Operand::Imm(0x5152)];
        tampered.ops.insert(supplier, counterfeit_supplier);
        assert!(!proves(&tampered));
    }

    #[test]
    fn observed_loads_leave_both_store_order_policies_independent() {
        let (mut program, load, store) = program(0, true, 0);
        let position = program.ops.iter().position(|op| op.id == store).unwrap();
        let mut duplicate = program.ops[position].clone();
        duplicate.id = program.ops.iter().map(|op| op.id).max().unwrap() + 1;
        let later = duplicate.id;
        program.ops.insert(position + 1, duplicate);
        for ties in [false, true] {
            for refined in [false, true] {
                let mut ctx = context(clone_program(&program), refined);
                ctx.config.compiler.allow_ordered_store_ties = ties;
                ctx.run_unplaced_pipeline(false).unwrap();
                let edges = |id| &ctx.ops.iter().find(|op| op.id == id).unwrap().mem_deps;
                let kind = if ties { MemEdgeKind::OrderedWaw } else { MemEdgeKind::Waw };
                assert!(edges(later).contains(&(store, kind)));
                assert_eq!(edges(load).contains(&(later, MemEdgeKind::Raw)), !refined);
            }
        }
    }

    #[cfg(feature = "cpsat")]
    #[test]
    fn retains_raw_when_late_choices_can_change_lane_readers() {
        for mode in ["fixed", "loaded-address", "cursor-mask", "parallel-mux", "rematerialize"] {
            let (mut program, load, store) = program(0, true, 0);
            if mode == "parallel-mux" {
                // The proposal bit is consumed by the later scheduler pass.
                program.ops.iter_mut().find(|op| op.opcode == Opcode::Xor).unwrap().parallel_mux_choice = true;
            }
            let mut ctx = context(program, true);
            let mut cp = crate::kernel_builder::pipeline::CpSatPipelineConfig::default();
            cp.tuning.loaded_address_field_choice = mode == "loaded-address";
            cp.tuning.cursor_mask_choice = mode == "cursor-mask";
            ctx.config.compiler.enable_valu_shift = mode != "rematerialize";
            ctx.config.cpsat = Some(cp);
            ctx.run_unplaced_pipeline(false).unwrap();
            let load = ctx.ops.iter().find(|op| op.id == load).unwrap();
            assert_eq!(load.mem_deps.contains(&(store, MemEdgeKind::Raw)), mode != "fixed", "{mode}");
        }
    }

    #[test]
    fn preserves_wide_live_outs_and_unproved_accesses() {
        let problem = (REGIONS.n_nodes, REGIONS.batch_size);
        let (mut exposed, id, _) = program(0, false, 0);
        exposed.ops.iter_mut().find(|op| op.id == id).unwrap().live_out = true;
        assert!(!prove(&exposed.ops, &exposed.vector_group_lanes, exposed.zero_vreg, problem).loads.contains_key(&id));

        // Lane zero is legal but the full hardware access extends past Values.
        let (outside, id, _) = program(0, false, REGIONS.batch_size as i64 - 4);
        assert!(!prove(&outside.ops, &outside.vector_group_lanes, outside.zero_vreg, problem).loads.contains_key(&id));
    }
}
