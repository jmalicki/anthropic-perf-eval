//! Validate the whole-program inputs to the native origin displacement proof.

use std::collections::{HashMap, HashSet};

use super::address_bounds::{valid_operand_kinds, AddressBounds};
use super::graph::SsaGraph;
use super::surgery::Surgery;
use super::values::{MemoryLayout, ValueFacts};
use crate::kernel_builder::SsaProgram;
use crate::types::{ConstEncoding, Engine, Opcode, Operand, SsaOp, VReg, VecConstEncoding, VLEN};

const HEADERS: &[i64] = &[7, 8];

fn operands_are_modeled(op: &SsaOp, zero: Option<VReg>) -> bool {
    valid_operand_kinds(op)
        || matches!(
            (op.engine, op.opcode, op.srcs.as_slice()),
            (Engine::Valu, Opcode::Eq, [Operand::VReg(a), Operand::VReg(b)])
                if a == b && Some(*a) == zero && op.dest.is_some_and(|dest| dest.is_vector())
        )
}

pub(super) fn known_words(graph: &SsaGraph, zero: Option<VReg>) -> Result<HashMap<VReg, u32>, String> {
    // Prove the ordinary instruction's value first. ConstChoice's immediate
    // is provisional until every alternative and every named supplier agree.
    let facts = ValueFacts::uniform_words(graph, zero);
    let mut known: HashMap<_, _> =
        graph.ops.iter().filter_map(|op| Some((op.dest?, facts.value(graph, op.dest?)? as u32))).collect();
    known.extend(zero.map(|reg| (reg, 0)));
    let mut first_scalar_tag = HashMap::new();
    let mut vectors = HashSet::new();

    for op in graph.ops {
        if let Some(value) = op.produces_constant {
            let Some(dest) = op.dest else {
                return Err(format!("op {} claims a constant without a destination", op.id));
            };
            if known.get(&dest) != Some(&(value as u32)) {
                return Err(format!("op {} has an unproved constant annotation", op.id));
            }
            first_scalar_tag.entry(value).or_insert((op.id, dest));
            if dest.is_vector() && op.opcode == Opcode::Vbroadcast {
                vectors.insert(value as u32);
            }
        }
        if op.opcode == Opcode::Vbroadcast {
            if let Some(value) = op.dest.and_then(|dest| known.get(&dest)) {
                vectors.insert(*value);
            }
        }
    }
    let mut proved = HashSet::new();
    for op in graph.ops {
        match (op.opcode, &op.const_alternatives) {
            (Opcode::ConstChoice, Some(options))
                if matches!(options.as_slice(), [ConstEncoding::Load, ConstEncoding::AddImm { .. }, rest @ ..]
                    if rest.iter().all(|option| option.alu_opcode().is_some())) =>
            {
                let Some(value) = op.dest.and_then(|reg| known.get(&reg)).copied() else {
                    return Err(format!("op {} has an unproved ConstChoice immediate", op.id));
                };
                for encoding in options {
                    let result = match *encoding {
                        ConstEncoding::Load => Some(value),
                        ConstEncoding::AddImm { value } if zero.is_some() => Some(value as u32),
                        ConstEncoding::Add { a_value, b_value } => Some((a_value as u32).wrapping_add(b_value as u32)),
                        ConstEncoding::Sub { a_value, b_value } => Some((a_value as u32).wrapping_sub(b_value as u32)),
                        ConstEncoding::Mul { a_value, b_value } => Some((a_value as u32).wrapping_mul(b_value as u32)),
                        ConstEncoding::Shift { base_value, shift_amount } if shift_amount < 32 => {
                            Some((base_value as u32) << shift_amount)
                        }
                        _ => None,
                    };
                    if result != Some(value)
                        || encoding.dependencies().iter().any(|x| {
                            !proved.contains(x) && !(*x == 0 && zero.is_some() && !first_scalar_tag.contains_key(x))
                        })
                    {
                        return Err(format!("op {} has an unproved scalar constant encoding", op.id));
                    }
                }
            }
            (Opcode::ConstChoice, _) | (_, Some(_)) => {
                return Err(format!("op {} has invalid scalar constant encoding metadata", op.id));
            }
            _ => {}
        }
        if let (Some(value), Some(dest)) = (op.produces_constant, op.dest) {
            if dest.is_scalar() && first_scalar_tag.get(&value) == Some(&(op.id, dest)) {
                proved.insert(value);
            }
        }
        if let Some(options) = &op.vector_const_alternatives {
            let value = op.dest.and_then(|reg| known.get(&reg)).copied();
            if op.opcode != Opcode::Vbroadcast || options.is_empty() || value.is_none() {
                return Err(format!("op {} has invalid vector constant encoding metadata", op.id));
            }
            for option in options {
                let result = match option {
                    VecConstEncoding::Broadcast => value,
                    VecConstEncoding::Ones if zero.is_some() => Some(1),
                    VecConstEncoding::Derive { opcode, operands }
                        if operands.iter().all(|op| vectors.contains(&(*op as u32))) =>
                    {
                        let words: Vec<_> = operands.iter().map(|word| *word as u32).collect();
                        match (*opcode, words.as_slice()) {
                            (Opcode::Add, [a, b]) => Some(a.wrapping_add(*b)),
                            (Opcode::Sub, [a, b]) => Some(a.wrapping_sub(*b)),
                            (Opcode::Mul, [a, b]) => Some(a.wrapping_mul(*b)),
                            (Opcode::MultiplyAdd, [a, b, c]) => Some(a.wrapping_mul(*b).wrapping_add(*c)),
                            _ => None,
                        }
                    }
                    _ => None,
                };
                if result != value {
                    return Err(format!("op {} has an unproved vector constant encoding", op.id));
                }
            }
        }
    }
    Ok(known)
}

pub(super) fn check(
    program: &SsaProgram,
    (nodes, batch): (usize, usize),
    selected: &[(usize, usize)],
    literals: &[(usize, i64, i64)],
) -> Result<HashMap<VReg, u32>, String> {
    Surgery::check(program)?;
    if 8 + nodes as u128 + 2 * batch as u128 > 1u128 << 32 {
        return Err("benchmark memory image exceeds address space".into());
    }
    let zero = program.zero_vreg;
    if zero.is_some_and(|z| {
        !z.is_scalar()
            || program.ops.iter().filter_map(|op| op.dest).any(|dest| dest.id == z.id)
            || program
                .vector_group_lanes
                .iter()
                .any(|(owner, lanes)| owner.id == z.id || lanes.iter().any(|lane| lane.id == z.id))
    }) {
        return Err("invalid reserved zero register".into());
    }
    if program.vector_group_lanes.iter().any(|(owner, lanes)| {
        !owner.is_vector()
            || lanes.len() != VLEN
            || !lanes.iter().all(VReg::is_scalar)
            || lanes.iter().collect::<HashSet<_>>().len() != VLEN
    }) {
        return Err("invalid vector group metadata".into());
    }
    let mut ops = HashMap::new();
    for op in &program.ops {
        if ops.insert(op.id, op).is_some()
            || !operands_are_modeled(op, zero)
            || op.trace_id.is_some()
            || op.vector_literal_splat.is_some()
            || op.parallel_mux_choice
            || op.engine == Engine::Debug
            || matches!(op.opcode, Opcode::Jump | Opcode::CondJump | Opcode::Halt | Opcode::Pause)
            || (op.is_memory_op() && op.mem_loc.is_none())
        {
            return Err(format!("op {} has unsupported operands, observer or memory metadata", op.id));
        }
    }
    let graph = SsaGraph::new(&program.ops, &program.vector_group_lanes);
    let mut widths = HashMap::new();
    let named_registers = zero
        .into_iter()
        .chain(program.ops.iter().flat_map(|op| {
            op.dest
                .into_iter()
                .chain(op.reads())
                .chain(op.keep_live.iter().flatten().copied())
                .chain(op.delta_vreg)
                .chain(op.sub_temp_vreg)
        }))
        .chain(
            program
                .vector_group_lanes
                .iter()
                .flat_map(|(&owner, lanes)| std::iter::once(owner).chain(lanes.iter().copied())),
        );
    for reg in named_registers {
        if widths.insert(reg.id, reg.is_vector()).is_some_and(|was_vector| was_vector != reg.is_vector()) {
            return Err(format!("VReg {} has both scalar and vector names", reg.id));
        }
    }
    let def_id = |reg| {
        graph
            .def_index(reg)
            .or_else(|| graph.element_of(reg).and_then(|(owner, _)| graph.def_index(owner)))
            .map(|index| program.ops[index].id)
    };
    if program.vreg_def.iter().any(|(&reg, &id)| def_id(reg) != Some(id))
        || program.ops.iter().any(|op| op.dest.is_some_and(|reg| program.vreg_def.get(&reg) != Some(&op.id)))
    {
        return Err("SSA definer metadata does not name the actual producer IDs".into());
    }
    let known = known_words(&graph, zero)?;
    let layout = MemoryLayout::problem_with_tree(nodes, batch);
    let facts = ValueFacts::compute(&graph, zero, &layout, &[]);
    let bounds = AddressBounds::compute(&graph, &facts, &layout);
    let footprint = |op: &SsaOp, width| {
        let pointer = op.srcs.first()?.as_vreg()?;
        bounds.reg(pointer)?.physical_access(&layout, width, HEADERS)
    };
    for op in program.ops.iter().filter(|op| op.writes_memory()) {
        let width = if op.opcode == Opcode::Vstore { VLEN as i64 } else { 1 };
        if !footprint(op, width).is_some_and(|words| words.start >= -(nodes as i64)) {
            return Err(format!("op {} may clobber a benchmark header pointer", op.id));
        }
    }
    let mut readers = HashSet::new();
    for op in &program.ops {
        for reg in op.reads().chain(op.delta_vreg).chain(op.keep_live.iter().flatten().copied()) {
            readers.insert(reg);
            if reg.is_vector() && graph.def_index(reg).is_none() {
                readers.extend(program.vector_group_lanes.get(&reg).into_iter().flatten().copied());
            }
        }
    }
    let mut sites = HashSet::new();
    for &(id, lane) in selected {
        let op = ops.get(&id).ok_or_else(|| format!("unknown selected VLOAD {id}"))?;
        let sole_lane = op.dest.is_some_and(|owner| {
            !readers.contains(&owner)
                && program.vector_group_lanes.get(&owner).is_some_and(|lanes| {
                    lanes.get(lane).is_some()
                        && lanes.iter().enumerate().all(|(i, word)| readers.contains(word) == (i == lane))
                })
        });
        if !sites.insert(id)
            || op.engine != Engine::Load
            || op.opcode != Opcode::Vload
            || op.live_out
            || !sole_lane
            || footprint(op, VLEN as i64).is_none()
        {
            return Err(format!("op {id} has no certified full-width VLOAD for lane {lane}"));
        }
    }
    let mut edited = HashSet::new();
    for &(id, old, new) in literals {
        let op = ops.get(&id).ok_or_else(|| format!("unknown literal edit {id}"))?;
        if !edited.insert(id)
            || !matches!(op.opcode, Opcode::Const | Opcode::ConstChoice | Opcode::AddImm)
            || op.srcs.last().and_then(Operand::as_imm) != Some(old)
            || old as u32 == new as u32
        {
            return Err(format!("op {id} has invalid literal edit"));
        }
    }
    Ok(known)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::kernel_builder::SsaEmitContext;
    use crate::types::{MemLocation, MemRegion};

    fn fixture(offset: i64) -> (SsaProgram, usize, usize) {
        let mut emit = SsaEmitContext::new();
        emit.reserve_zero_vreg();
        let header = emit.emit_const_choice(6);
        let header_id = emit.ops.last().unwrap().id;
        emit.set_next_mem_loc(MemLocation::word(MemRegion::Header, 6));
        let values = emit.emit_load(header);
        let address = emit.emit_add_imm(values, offset);
        emit.set_next_mem_loc(MemLocation::block(MemRegion::Values, offset, VLEN as u32));
        let packet = emit.emit_vload(address);
        let load_id = emit.ops.last().unwrap().id;
        let lanes = emit.decompose_vector(packet);
        emit.set_next_mem_loc(MemLocation::word(MemRegion::Values, 0));
        emit.emit_store(values, lanes[0]);
        let program = SsaProgram {
            ops: emit.ops,
            vreg_def: emit.vreg_def,
            vreg_count: emit.next_vreg_id,
            const_alternatives: emit.const_alternatives,
            zero_vreg: emit.zero_vreg,
            vector_group_lanes: emit.vector_group_lanes,
        };
        (program, load_id, header_id)
    }

    #[test]
    fn validates_original_window_even_when_the_selected_lane_is_in_bounds() {
        let (program, load, header) = fixture(8);
        assert!(check(&program, (31, 16), &[(load, 0)], &[(header, 6, 5)]).is_ok());
        assert!(check(&program, (31, 16), &[(load, 0)], &[(header, 5, 6)]).is_err());
        assert!(check(&program, (31, 16), &[(load, 1)], &[]).is_err());
        let (program, load, _) = fixture(9);
        assert!(check(&program, (31, 16), &[(load, 0)], &[]).unwrap_err().contains("full-width VLOAD"));
    }

    #[test]
    fn refuses_counterfeit_constant_encodings_before_using_the_header_pointer() {
        let (mut program, load, header) = fixture(8);
        let constant = program.ops.iter_mut().find(|op| op.id == header).unwrap();
        constant.const_alternatives = Some(vec![ConstEncoding::Load, ConstEncoding::AddImm { value: 5 }]);
        assert!(check(&program, (31, 16), &[(load, 0)], &[]).unwrap_err().contains("scalar constant encoding"));
    }

    #[test]
    fn refuses_self_supplying_and_misordered_scalar_menus() {
        let (mut program, load, header) = fixture(8);
        let position = program.ops.iter().position(|op| op.id == header).unwrap();
        for menu in [
            vec![
                ConstEncoding::Load,
                ConstEncoding::AddImm { value: 6 },
                ConstEncoding::Add { a_value: 6, b_value: 0 },
            ],
            vec![ConstEncoding::AddImm { value: 6 }, ConstEncoding::Load],
        ] {
            program.ops[position].const_alternatives = Some(menu);
            assert!(check(&program, (31, 16), &[(load, 0)], &[]).is_err());
        }
    }

    #[test]
    fn refuses_stale_producer_indices() {
        let (mut program, load, header) = fixture(8);
        let source = program.ops.iter_mut().find(|op| op.id == header).unwrap();
        source.id = 50;
        let dest = source.dest.unwrap();
        assert!(check(&program, (31, 16), &[(load, 0)], &[]).unwrap_err().contains("actual producer IDs"));
        program.vreg_def.insert(dest, 50);
        assert!(check(&program, (31, 16), &[(load, 0)], &[]).is_ok());
    }
}
