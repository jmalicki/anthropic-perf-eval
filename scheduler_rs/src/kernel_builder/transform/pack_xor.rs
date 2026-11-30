//! Fuse scalar vector assembly with the XOR after a select.
//!
//! XOR distributes over a lane-wise select. This replaces identity copies with XORs
//! on the original scalar sources and gives the final select the old XOR destination.

use std::collections::{BTreeMap, HashSet};

use crate::types::{Engine, Opcode, Operand, SsaOp, VReg, VLEN};

use super::super::{pipeline::passes::transform::TransformOutcome, SsaProgram};
use super::graph::SsaGraph;
use super::memory_bank_select::{select_site, Site};
use super::route_produced_lanes::unpack;
use super::surgery::{Finished, Stamp, Surgery};
use super::values::{MemoryLayout, ValueFacts};

struct PackXor {
    xor: usize,
    value: VReg,
    select: Site,
    arms: [Vec<VReg>; 2],
}

impl PackXor {
    fn find(graph: &SsaGraph, facts: &ValueFacts, xor: usize, zero: VReg) -> Option<Self> {
        let op = &graph.ops[xor];
        if op.opcode != Opcode::Xor
            || op.engine != Engine::Valu
            || op.trace_id.is_some()
            || op.keep_live.is_some()
        {
            return None;
        }
        op.dest.filter(|v| v.is_vector())?;
        let [Operand::VReg(a), Operand::VReg(b)] = op.srcs.as_slice() else {
            return None;
        };
        [(*a, *b), (*b, *a)]
            .into_iter()
            .find_map(|(value, selected)| {
                if !value.is_vector()
                    || value == selected
                    || graph.is_kept_live(selected)
                    || graph.group_lanes(value).is_some_and(|lanes| {
                        lanes.len() != VLEN || lanes.iter().any(|lane| !lane.is_scalar())
                    })
                {
                    return None;
                }
                let index = graph.def_index(selected)?;
                let select_op = &graph.ops[index];
                if graph.readers(index) != [xor]
                    || select_op.trace_id.is_some()
                    || select_op.keep_live.is_some()
                    || (select_op.opcode == Opcode::SelectChoice
                        && (select_op.engine != Engine::Flow
                            || !select_op.needs_subtraction
                            || select_op.delta_vreg.is_some()
                            || !select_op.sub_temp_vreg.is_some_and(|v| v.is_vector())))
                {
                    return None;
                }
                let select = select_site(graph, facts, index)?;
                // Def/use counts count the select only once, even if the condition
                // and both arms read the same lane. Require disjoint pack lanes.
                let mut lanes = HashSet::new();
                if let Some(condition_lanes) = graph.group_lanes(select.cond) {
                    lanes.extend(condition_lanes.iter().copied());
                }
                for arm in [select.when_true, select.when_false] {
                    if !graph
                        .group_lanes(arm)?
                        .iter()
                        .all(|&lane| lane.is_scalar() && lanes.insert(lane))
                    {
                        return None;
                    }
                }
                let arms = [
                    unpack(graph, select.when_true, index, zero)?,
                    unpack(graph, select.when_false, index, zero)?,
                ];
                Some(Self {
                    xor,
                    value,
                    select,
                    arms,
                })
            })
    }

    fn lower(self, edit: &mut Surgery) {
        let stamp = Stamp::of(&edit.ops()[self.xor]);
        let scalar_stamp = Stamp {
            symmetry_hint: None,
            ..stamp.clone()
        };
        let values = edit.vector_lanes(self.value);
        let inputs = self.arms.map(|arm| {
            let (pack, lanes) = edit.fresh_decomposed_vector();
            for ((lane, source), &value) in lanes.into_iter().zip(arm).zip(&values) {
                edit.insert_before(
                    self.xor,
                    SsaOp::new(
                        0,
                        Engine::Alu,
                        Opcode::Xor,
                        Some(lane),
                        vec![Operand::VReg(value), Operand::VReg(source)],
                    ),
                    &scalar_stamp,
                );
            }
            pack
        });
        // Preserve the select's flow/FMA alternatives, including its subtraction temporary.
        let mut select = edit.ops()[self.select.index].clone();
        select.dest = edit.ops()[self.xor].dest;
        select.srcs = [self.select.cond, inputs[0], inputs[1]]
            .into_iter()
            .map(Operand::VReg)
            .collect();
        edit.insert_before(self.xor, select, &stamp);
        edit.remove(self.select.index);
        edit.remove(self.xor);
    }
}

/// Apply the first N compiler-discovered candidates per consumer round, in SSA order.
/// No prefix selects all matched sites. Untagged sites participate only in all-sites mode.
pub(crate) fn apply_pack_xor(
    program: SsaProgram,
    layout: MemoryLayout,
    prefix: Option<&[usize]>,
) -> Result<(SsaProgram, TransformOutcome), String> {
    let unchanged = |program, reason: String| {
        let summary = format!("pack XOR: {reason}");
        (
            program,
            TransformOutcome {
                sites: 0,
                summary,
                refused: Some(reason),
            },
        )
    };
    if let Err(reason) = Surgery::check(&program) {
        return Ok(unchanged(program, reason));
    }
    let Some(zero) = program.zero_vreg else {
        return Ok(unchanged(
            program,
            "no reserved zero for identity copies".into(),
        ));
    };
    // The match assumes straight-line SSA and that ValueFacts interprets
    // logical operands, not physical scratch addresses in lifted programs.
    if program.ops.iter().any(|op| {
        matches!(op.opcode, Opcode::Jump | Opcode::CondJump)
            || ((matches!(op.engine, Engine::Alu | Engine::Valu)
                || matches!(op.opcode, Opcode::Vbroadcast | Opcode::MultiplyAdd))
                && op.srcs.iter().any(|src| src.as_vreg().is_none()))
    }) {
        return Ok(unchanged(
            program,
            "requires straight-line SSA with virtual arithmetic operands".into(),
        ));
    }
    let graph = SsaGraph::new(&program.ops, &program.vector_group_lanes);
    if !zero.is_scalar() || graph.def_index(zero).is_some() || graph.element_of(zero).is_some() {
        return Ok(unchanged(
            program,
            "identity copies require an unwritten scalar zero".into(),
        ));
    }
    let facts = ValueFacts::compute(&graph, Some(zero), &layout, &[]);
    let mut counts = BTreeMap::<Option<usize>, (usize, usize)>::new();
    let mut selected = Vec::new();
    for (xor, live) in graph.live().into_iter().enumerate() {
        if !live {
            continue;
        }
        let Some(site) = PackXor::find(&graph, &facts, xor, zero) else {
            continue;
        };
        let round = graph.ops[xor]
            .source_info
            .as_ref()
            .and_then(|source| source.round);
        let count = counts.entry(round).or_default();
        count.0 += 1;
        if prefix.is_none_or(|p| round.and_then(|r| p.get(r)).is_some_and(|&n| count.0 <= n)) {
            selected.push(site);
            count.1 += 1;
        }
    }
    let sites = selected.len();
    let catalog = format!("discovered/applied counts by round: {counts:?}");
    if sites == 0 {
        return Ok((
            program,
            TransformOutcome {
                sites,
                summary: catalog,
                refused: None,
            },
        ));
    }

    let original_vreg_count = program.vreg_count;
    let mut edit = Surgery::new(program)?;
    for site in selected {
        site.lower(&mut edit);
    }
    match edit.finish_or_refuse()? {
        Finished::Done(program, report) => {
            let copies = report
                .cascaded
                .iter()
                .filter(|(_, code, _)| *code == Opcode::Add)
                .count();
            let summary = format!(
                "pack XOR: rewrote {sites} XOR/select pairs and removed {copies} copies; {catalog}"
            );
            Ok((
                program,
                TransformOutcome {
                    sites,
                    summary,
                    refused: None,
                },
            ))
        }
        Finished::Refused(mut program, reason) => {
            program.vreg_count = original_vreg_count;
            Ok(unchanged(program, reason))
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::kernel_builder::config::{IndexForm, ProblemSpec};
    use crate::kernel_builder::transform::tests::{clone_program, raw_program};
    use crate::kernel_builder::transform::tests_interp::{memory, run};

    #[test]
    fn fuses_only_selected_exclusive_packs_and_preserves_the_image() {
        let spec = ProblemSpec {
            forest_height: 4,
            n_nodes: 31,
            rounds: 5,
            batch_size: 32,
            shallow_packet_groups: vec![4],
            index_form: IndexForm::Mirrored,
            ..Default::default()
        };
        let layout = MemoryLayout::problem_with_tree(spec.n_nodes, spec.batch_size);
        let original = raw_program(&spec);
        let apply =
            |prefix| apply_pack_xor(clone_program(&original), layout.clone(), prefix).unwrap();
        let (transformed, outcome) = apply(Some(&[0, 0, 0, 0, 2]));
        assert_eq!(outcome.sites, 2, "{}", outcome.summary);
        assert!(outcome.summary.contains("32 copies"), "{}", outcome.summary);
        let counts = |program: &SsaProgram, engine, opcode| {
            program
                .ops
                .iter()
                .filter(|op| op.engine == engine && op.opcode == opcode)
                .count()
        };
        assert_eq!(
            counts(&original, Engine::Valu, Opcode::Xor)
                - counts(&transformed, Engine::Valu, Opcode::Xor),
            2
        );
        assert_eq!(
            counts(&transformed, Engine::Alu, Opcode::Xor)
                - counts(&original, Engine::Alu, Opcode::Xor),
            2 * 2 * VLEN
        );
        for seed in [1, 7, 12345] {
            let (mut expected, _, _) = memory(&spec, seed);
            let mut got = expected.clone();
            run(&original, &mut expected);
            run(&transformed, &mut got);
            assert_eq!(got, expected, "seed {seed}");
        }

        let mut pinned = clone_program(&original);
        let graph = SsaGraph::new(&pinned.ops, &pinned.vector_group_lanes);
        let zero = pinned.zero_vreg.unwrap();
        let facts = ValueFacts::compute(&graph, Some(zero), &layout, &[]);
        let site = (0..pinned.ops.len())
            .find_map(|i| PackXor::find(&graph, &facts, i, zero))
            .unwrap();
        let mut self_xor = clone_program(&pinned);
        self_xor.ops[site.xor].srcs = vec![Operand::VReg(site.select.dest); 2];
        let (_, outcome) = apply_pack_xor(self_xor, layout.clone(), None).unwrap();
        assert_eq!(outcome.sites, 3, "{}", outcome.summary);
        pinned.ops.last_mut().unwrap().keep_live = Some(vec![site.select.when_true]);
        assert_eq!(apply(None).1.sites, 4);
        let (_, outcome) = apply_pack_xor(pinned, layout, None).unwrap();
        assert_eq!(outcome.sites, 3, "{}", outcome.summary);
    }
}
