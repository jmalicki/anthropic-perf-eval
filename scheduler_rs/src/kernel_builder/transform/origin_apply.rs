//! Construct an unplaced candidate from a verified origin certificate.
use super::origin_delta::{verify_equations, Certificate};
use super::origin_metadata;
use super::surgery::{recompute_alternatives, Surgery};
use crate::kernel_builder::SsaProgram;
use crate::types::{Opcode, Operand, VReg, VecConstEncoding};
use std::collections::{HashMap, HashSet};

/// The source is left intact, including all its scheduling alternatives.
/// Unsupported or stale vector-constant offers cause refusal, not silent pruning.
pub(crate) fn propose(program: &SsaProgram, shape: (usize, usize), cert: &Certificate) -> Result<SsaProgram, String> {
    let selected: Vec<_> = cert.selected.iter().map(|(&id, &lane)| (id, lane)).collect();
    let literals: Vec<_> = cert.literals.iter().map(|(&id, &(old, new))| (id, old, new)).collect();
    let known = origin_metadata::check(program, shape, &selected, &literals)?;
    verify_equations(program, cert, &known)?;
    let initial = recompute_alternatives(&program.ops, program.zero_vreg.is_some(), |_| false);
    let foreign: Vec<_> =
        program.ops.iter().zip(&initial).map(|(op, expected)| op.const_alternatives != *expected).collect();
    if program.ops.iter().zip(&foreign).any(|(op, foreign)| *foreign && cert.literals.contains_key(&op.id)) {
        return Err("changed foreign constant choice needs an encoding proof".into());
    }
    let changed_tags: HashSet<_> = program
        .ops
        .iter()
        .filter_map(|op| {
            let shifts = cert.displacements.get(&op.id)?;
            let old = op.produces_constant?;
            shifts.iter().any(|d| *d != 0).then_some(old)
        })
        .collect();
    for op in &program.ops {
        if let Some(alternatives) = &op.vector_const_alternatives {
            let shifted = cert.displacements.get(&op.id).is_some_and(|v| v.iter().any(|d| *d != 0));
            if alternatives.iter().any(|alt| match alt {
                VecConstEncoding::Broadcast => false,
                VecConstEncoding::Ones => shifted,
                VecConstEncoding::Derive { operands, .. } => {
                    shifted || operands.iter().any(|v| changed_tags.contains(v))
                }
            }) {
                return Err(format!("vector constant alternative affected at {}", op.id));
            }
        }
    }
    let mut candidate = SsaProgram {
        ops: program.ops.clone(),
        vreg_def: program.vreg_def.clone(),
        vreg_count: program.vreg_count,
        const_alternatives: program.const_alternatives.clone(),
        zero_vreg: program.zero_vreg,
        vector_group_lanes: program.vector_group_lanes.clone(),
    };
    for op in &mut candidate.ops {
        if let Some(&(_, new)) = cert.literals.get(&op.id) {
            *op.srcs.last_mut().ok_or_else(|| format!("missing literal at {}", op.id))? = Operand::Imm(new);
        }
        if let (Some(old), Some(shifts)) = (op.produces_constant, cert.displacements.get(&op.id)) {
            if let Some(&first) = shifts.first().filter(|first| shifts.iter().all(|d| d == *first)) {
                if first != 0 {
                    op.produces_constant = Some((old as u32).wrapping_add(first) as i32 as i64);
                }
            } else {
                op.produces_constant = None;
            }
        }
        if let Some(&lane) = cert.selected.get(&op.id) {
            let owner = op.dest.ok_or_else(|| format!("missing selected destination {}", op.id))?;
            let aliases = candidate
                .vector_group_lanes
                .remove(&owner)
                .ok_or_else(|| format!("missing selected lanes {}", op.id))?;
            op.dest = Some(*aliases.get(lane).ok_or_else(|| format!("invalid selected lane {}", op.id))?);
            op.opcode = Opcode::Load;
        }
    }
    let alternatives = recompute_alternatives(&candidate.ops, candidate.zero_vreg.is_some(), |i| foreign[i]);
    for (op, alternatives) in candidate.ops.iter_mut().zip(alternatives) {
        if op.const_alternatives.is_some() {
            op.const_alternatives = alternatives;
        }
    }
    candidate.vreg_def =
        candidate.ops.iter().filter_map(|op| op.dest.map(|v| (v, op.id))).collect::<HashMap<VReg, usize>>();
    Surgery::check(&candidate)?;
    origin_metadata::check(&candidate, shape, &[], &[])?;
    Ok(candidate)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::kernel_builder::pipeline::{PipelineConfig, PipelineContext};
    use crate::kernel_builder::transform::interp;
    use crate::kernel_builder::SsaEmitContext;
    use crate::types::{MemLocation, MemRegion, VLEN};

    fn fixture() -> (SsaProgram, Certificate, usize, VReg) {
        let mut e = SsaEmitContext::new();
        let zero = e.reserve_zero_vreg();
        let header = e.emit_const_choice(6);
        e.set_next_mem_loc(MemLocation::word(MemRegion::Header, 6));
        let values = e.emit_load(header);
        let address = e.emit_add_imm(values, 8);
        e.set_next_mem_loc(MemLocation::block(MemRegion::Values, 8, VLEN as u32));
        let vector = e.emit_vload(address);
        let lanes = e.decompose_vector(vector);
        e.set_next_mem_loc(MemLocation::word(MemRegion::Values, 0));
        e.emit_store(values, lanes[7]);
        for (i, op) in e.ops.iter_mut().enumerate() {
            op.id = 3 * i + 1;
        }
        let definitions = e.ops.iter().filter_map(|op| op.dest.map(|v| (v, op.id))).collect();
        let program = SsaProgram {
            ops: e.ops,
            vreg_def: definitions,
            vreg_count: e.next_vreg_id,
            const_alternatives: e.const_alternatives,
            zero_vreg: Some(zero),
            vector_group_lanes: e.vector_group_lanes,
        };
        let literal = program.ops.iter().find(|op| op.dest == Some(address)).unwrap().id;
        let load = program.ops.iter().find(|op| op.dest == Some(vector)).unwrap().id;
        let mut cert = Certificate::default();
        for op in &program.ops {
            if let Some(dest) = op.dest {
                cert.displacements.insert(op.id, vec![0; if dest.is_vector() { VLEN } else { 1 }]);
            }
        }
        cert.displacements.insert(literal, vec![7]);
        cert.literals.insert(literal, (8, 15));
        cert.selected.insert(load, 7);
        (program, cert, load, lanes[7])
    }

    #[test]
    fn gapped_ids_apply_and_run_the_ordinary_greedy_pipeline() {
        let (program, cert, load, lane) = fixture();
        let candidate = propose(&program, (31, 16), &cert).unwrap();
        assert_eq!(program.ops.iter().find(|op| op.id == load).unwrap().opcode, Opcode::Vload);
        assert_eq!(candidate.ops.iter().find(|op| op.id == load).unwrap().opcode, Opcode::Load);
        assert_eq!(candidate.vreg_def.get(&lane), Some(&load));
        for header in [7usize, 8] {
            let mut memory: Vec<u32> = (0..header + 31 + 32).map(|x| x as u32).collect();
            memory[6] = (header + 31 + 16) as u32;
            let mut changed = memory.clone();
            interp::run(&program, &mut memory).unwrap();
            interp::run(&candidate, &mut changed).unwrap();
            assert_eq!(memory, changed);
        }
        let mut config = PipelineConfig::default();
        config.compiler.transform_n_nodes = Some(31);
        config.compiler.transform_batch_size = Some(16);
        let mut ctx = PipelineContext::new(program, config);
        ctx.run_unplaced_pipeline(false).unwrap();
        let mut invalid = cert.clone();
        invalid.selected.insert(load, 6);
        assert!(ctx.apply_origin_certificate(&invalid).is_err());
        assert_eq!(ctx.ops.iter().find(|op| op.id == load).unwrap().opcode, Opcode::Vload);
        ctx.apply_origin_certificate(&cert).unwrap();
        ctx.run_greedy_after_unplaced().unwrap();
        assert!(ctx.lowered_ops.is_some());
    }
}
