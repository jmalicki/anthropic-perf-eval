//! Cancel the same wordwise mask in both arms of an XOR. Keep any
//! intermediate that still has an independent reader.

use std::collections::BTreeMap;

use crate::kernel_builder::{pipeline::passes::transform::TransformOutcome, SsaProgram};
use crate::types::{Engine, Opcode, Operand, SsaOp, VReg};

use super::graph::SsaGraph;
use super::surgery::{Finished, Stamp, Surgery};
use super::temporary_memory::TemporaryMemory;
use super::values::MemoryLayout;

fn operands(op: &SsaOp) -> Option<[VReg; 2]> {
    if op.engine != Engine::Valu || op.opcode != Opcode::Xor || !op.dest.is_some_and(|dst| dst.is_vector()) {
        return None;
    }
    let [Operand::VReg(a), Operand::VReg(b)] = op.srcs.as_slice() else { return None };
    (a.is_vector() && b.is_vector()).then_some([*a, *b])
}

fn untimed(op: &SsaOp) -> bool {
    op.trace_id.is_none() && op.keep_live.is_none() && op.earliest_issue.is_none() && !op.live_out
}

#[derive(Clone, Copy)]
enum Residue {
    Vector(VReg),
    Broadcast(VReg),
}

fn broadcast_operand(op: &SsaOp) -> Option<VReg> {
    let [Operand::VReg(input)] = op.srcs.as_slice() else { return None };
    (op.engine == Engine::Valu && op.opcode == Opcode::Vbroadcast && input.is_scalar()).then_some(*input)
}

fn factors(graph: &SsaGraph, index: usize) -> Option<[(VReg, Residue); 2]> {
    let op = &graph.ops[index];
    if let Some(inputs) = operands(op) {
        let mask = |reg| graph.def_op(reg).and_then(broadcast_operand).unwrap_or(reg);
        return Some([(mask(inputs[0]), Residue::Vector(inputs[1])), (mask(inputs[1]), Residue::Vector(inputs[0]))]);
    }
    let source = graph.def_op(broadcast_operand(op)?)?;
    if source.engine != Engine::Alu || source.opcode != Opcode::Xor {
        return None;
    }
    let [Operand::VReg(a), Operand::VReg(b)] = source.srcs.as_slice() else { return None };
    (a.is_scalar() && b.is_scalar()).then_some([(*a, Residue::Broadcast(*b)), (*b, Residue::Broadcast(*a))])
}

fn cancellable(graph: &SsaGraph, i: usize) -> Option<[Residue; 2]> {
    let outer = &graph.ops[i];
    let [left, right] = operands(outer)?;
    if left == right || !untimed(outer) || graph.is_kept_live(outer.dest?) {
        return None;
    }
    let left_def = graph.def_index(left)?;
    let right_def = graph.def_index(right)?;
    let disposable = |index, reg| graph.readers(index) == [i] && !graph.is_kept_live(reg) && untimed(&graph.ops[index]);
    if !disposable(left_def, left) && !disposable(right_def, right) {
        return None;
    }
    for (mask, left) in factors(graph, left_def)? {
        for (other, right) in factors(graph, right_def)? {
            if mask == other && !matches!((left, right), (Residue::Broadcast(_), Residue::Broadcast(_))) {
                return Some([left, right]);
            }
        }
    }
    None
}

pub(crate) fn apply(program: SsaProgram, layout: MemoryLayout) -> Result<(SsaProgram, TransformOutcome), String> {
    let unchanged = |program, reason: String| {
        let summary = format!("cancel XOR masks: {reason}");
        (program, TransformOutcome { sites: 0, summary, refused: Some(reason) })
    };
    if let Err(reason) = Surgery::check(&program) {
        return Ok(unchanged(program, reason));
    }
    if program.ops.iter().any(|op| {
        !op.vselect_only_deps.is_empty()
            || !op.fma_only_deps.is_empty()
            || op.earliest_issue.is_some()
            || op.trace_id.is_some()
            || op.engine == Engine::Debug
    }) {
        return Ok(unchanged(program, "explicit issue or trace constraints require the original graph".into()));
    }
    let graph = SsaGraph::new(&program.ops, &program.vector_group_lanes);
    let sites: Vec<_> = graph
        .live()
        .into_iter()
        .enumerate()
        .filter(|(_, live)| *live)
        .filter_map(|(i, _)| cancellable(&graph, i).map(|inputs| (i, inputs)))
        .collect();
    if sites.is_empty() {
        return Ok(unchanged(program, "no live common mask with an exclusive intermediate".into()));
    }
    let Some(nodes) = layout.n_nodes else {
        return Ok(unchanged(program, "needs the logical memory shape".into()));
    };
    // Removing the mask reader can release the XOR earlier than the mask's
    // upstream dependencies. A possible trap could expose a changed frame.
    if let Err(reason) = TemporaryMemory::check_totality(
        &program.ops,
        &program.vector_group_lanes,
        program.zero_vreg,
        nodes as usize,
        layout.batch_size as usize,
    ) {
        return Ok(unchanged(program, reason.0));
    }
    let count = sites.len();
    let mut rounds = BTreeMap::<_, usize>::new();
    let mut surgery = Surgery::new(program)?;
    for (index, inputs) in sites {
        let original = &surgery.ops()[index];
        let stamp = Stamp { symmetry_hint: None, ..Stamp::of(original) };
        *rounds.entry(original.source_info.as_ref().and_then(|source| source.round)).or_default() += 1;
        let dest = original.dest;
        let inputs = inputs.map(|residue| {
            Operand::VReg(match residue {
                Residue::Vector(value) => value,
                Residue::Broadcast(scalar) => surgery.broadcast(scalar, index - 1, &stamp),
            })
        });
        let xor = SsaOp::new(0, Engine::Valu, Opcode::Xor, dest, inputs.to_vec());
        surgery.insert_before(index, xor, &stamp);
        surgery.remove(index);
    }
    match surgery.finish_preserving_faults()? {
        Finished::Done(program, report) => {
            let summary = format!(
                "cancel XOR masks: {count} sites by source round {rounds:?}; {} cascaded",
                report.cascaded.len()
            );
            Ok((program, TransformOutcome { sites: count, summary, refused: None }))
        }
        Finished::Refused(program, reason) => Ok(unchanged(program, reason)),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::kernel_builder::config::{CachedSelect, IndexForm, ProblemSpec};
    use crate::kernel_builder::transform::tests::{clone_program, raw_program};
    use crate::kernel_builder::transform::tests_interp::{memory, run};

    #[test]
    fn common_root_masks_cancel_and_unequal_masks_remain() {
        let spec = ProblemSpec {
            forest_height: 4,
            n_nodes: 31,
            batch_size: 24,
            rounds: 6,
            values_only: true,
            index_form: IndexForm::Mirrored,
            ..Default::default()
        };
        let original = raw_program(&spec);
        let layout = MemoryLayout::problem_with_tree(31, 24);
        let (cancelled, report) = apply(clone_program(&original), layout.clone()).unwrap();
        assert_eq!(report.sites, 3, "{}", report.summary);
        for seed in [123, 9241] {
            let (mut expected, _, _) = memory(&spec, seed);
            let mut actual = expected.clone();
            run(&original, &mut expected);
            run(&cancelled, &mut actual);
            assert_eq!(expected, actual);
        }

        let mut different = clone_program(&original);
        let graph = SsaGraph::new(&different.ops, &different.vector_group_lanes);
        let top = (0..different.ops.len()).find(|&i| cancellable(&graph, i).is_some()).unwrap();
        let [left, right] = operands(&different.ops[top]).unwrap();
        let left = graph.def_index(left).unwrap();
        let right = graph.def_index(right).unwrap();
        let left_inputs = operands(&different.ops[left]).unwrap();
        let mut right_inputs = operands(&different.ops[right]).unwrap();
        let at = right_inputs.iter().position(|x| left_inputs.contains(x)).unwrap();
        right_inputs[at] = right_inputs[1 - at];
        different.ops[right].srcs = right_inputs.map(Operand::VReg).to_vec();
        let (_, report) = apply(different, layout).unwrap();
        assert_eq!(report.sites, 2, "{}", report.summary);
    }
    #[test]
    fn broadcast_of_masked_scalar_cancels_without_removing_wrap_root() {
        let spec = ProblemSpec {
            forest_height: 4,
            n_nodes: 31,
            batch_size: 24,
            rounds: 6,
            values_only: true,
            cached_select: CachedSelect::BitsFlow,
            index_form: IndexForm::Mirrored,
            ..Default::default()
        };
        let original = raw_program(&spec);
        let layout = MemoryLayout::problem_with_tree(31, 24);
        let (after, report) = apply(clone_program(&original), layout).unwrap();
        assert_eq!(report.sites, 3, "{}", report.summary);
        for seed in [123, 9241] {
            let (mut expected, _, _) = memory(&spec, seed);
            let mut actual = expected.clone();
            run(&original, &mut expected);
            run(&after, &mut actual);
            assert_eq!(expected, actual);
        }
    }
    #[test]
    fn an_unbounded_reader_retains_the_original_dependencies() {
        let spec = ProblemSpec {
            forest_height: 4,
            n_nodes: 31,
            batch_size: 24,
            rounds: 6,
            values_only: true,
            index_form: IndexForm::Mirrored,
            ..Default::default()
        };
        let mut program = raw_program(&spec);
        let index = program.ops.iter().position(|op| op.opcode == Opcode::Vload).unwrap();
        let pointer = VReg::scalar(program.vreg_count);
        program.vreg_count += 1;
        program.ops[index].srcs = vec![Operand::VReg(pointer)];
        let id = program.ops.iter().map(|op| op.id).max().unwrap() + 1;
        program
            .ops
            .insert(index, SsaOp::new(id, Engine::Load, Opcode::Const, Some(pointer), vec![Operand::Imm(100_000)]));
        program.vreg_def = program.ops.iter().enumerate().filter_map(|(i, op)| op.dest.map(|dst| (dst, i))).collect();
        let (_, report) = apply(program, MemoryLayout::problem_with_tree(31, 24)).unwrap();
        assert_eq!(report.sites, 0);
        assert!(report.summary.contains("out of bounds"), "{}", report.summary);
    }
}
