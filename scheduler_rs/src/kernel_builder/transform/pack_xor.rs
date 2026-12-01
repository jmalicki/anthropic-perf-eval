//! Fuse scalar vector assembly with the XOR after a select.
//!
//! XOR distributes over a lane-wise select. This replaces identity copies with XORs
//! on the original scalar sources and gives the final select the old XOR destination.

use std::collections::{BTreeMap, HashSet};

use crate::types::{Engine, MemLocation, MemRegion, Opcode, Operand, SsaOp, VReg, VLEN};

use super::super::{pipeline::passes::transform::TransformOutcome, SsaProgram};
use super::graph::SsaGraph;
use super::memory_bank_select::{fixed_address, fixed_windows, select_site, Site, Window};
use super::route_produced_lanes::unpack;
use super::surgery::{Finished, Stamp, Surgery};
use super::temporary_memory::TemporaryMemory;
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

    fn bank_arms(self, edit: &mut Surgery, bank: BankArms) {
        let at = self.select.index;
        let stamp = Stamp::of(&edit.ops()[at]);
        let start = bank.window.location.word_range().0;
        // Both arms reuse one physical window. Memory SSA orders the first
        // reload before the second arm overwrites it.
        let addresses: Vec<_> = bank
            .pointers
            .iter()
            .enumerate()
            .map(|(i, pointer)| {
                pointer.unwrap_or_else(|| {
                    fixed_address(edit, at, bank.window.base, start + i as i64, &stamp)
                })
            })
            .collect();
        let mut select = edit.ops()[at].clone();
        for (arm, words) in self.arms.into_iter().enumerate() {
            if bank.mask & (1 << arm) == 0 {
                continue;
            }
            for (lane, (src, addr)) in words.into_iter().zip(&addresses).enumerate() {
                let mut store = SsaOp::new(
                    0,
                    Engine::Store,
                    Opcode::Store,
                    None,
                    vec![Operand::VReg(*addr), Operand::VReg(src)],
                );
                store.mem_loc = Some(MemLocation::word(
                    bank.window.location.region,
                    start + lane as i64,
                ));
                edit.insert_before(at, store, &stamp);
            }
            let result = edit.fresh(true);
            let mut load = SsaOp::new(
                0,
                Engine::Load,
                Opcode::Vload,
                Some(result),
                vec![Operand::VReg(addresses[0])],
            );
            load.mem_loc = Some(bank.window.location);
            edit.insert_before(at, load, &stamp);
            select.srcs[arm + 1] = Operand::VReg(result);
        }
        edit.insert_before(at, select, &stamp);
        edit.remove(at);
        // The original post-select XOR remains its unique consumer.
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

struct BankArms {
    window: Window,
    pointers: [Option<VReg>; VLEN],
    mask: u8,
}

/// Apply the first N compiler-discovered candidates per consumer round, in SSA order.
/// No prefix selects all matched sites. Untagged sites participate only in all-sites mode.
pub(crate) fn apply_pack_xor(
    program: SsaProgram,
    layout: MemoryLayout,
    prefix: Option<&[usize]>,
) -> Result<(SsaProgram, TransformOutcome), String> {
    apply_pack_xor_banks(program, layout, prefix, &[])
}

pub(crate) fn apply_pack_xor_banks(
    program: SsaProgram,
    layout: MemoryLayout,
    prefix: Option<&[usize]>,
    banks: &[(usize, usize, u8)],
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
    let memory = if banks.is_empty() {
        None
    } else {
        Some(
            TemporaryMemory::analyze_bounded(
                &program,
                layout.n_nodes.ok_or("banked arms need a known tree")? as usize,
                layout.batch_size as usize,
            )
            .map_err(|e| e.0)?,
        )
    };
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
    let mut matched = HashSet::new();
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
        let coordinate = graph.ops[xor]
            .region
            .as_ref()
            .and_then(|tag| Some((tag.round? as usize, tag.group? as usize)));
        let mask = coordinate.and_then(|point| {
            banks
                .iter()
                .find(|&&(r, g, _)| point == (r, g))
                .map(|row| row.2)
        });
        if let Some(mask) = mask {
            let at = site.select.index;
            let mut addresses = std::collections::HashMap::new();
            for v in graph.ops[..at]
                .iter()
                .filter_map(|op| op.dest)
                .filter(|v| v.is_scalar())
            {
                if let Some(a) = facts.address(&graph, v) {
                    addresses.insert((a.word, a.offset), v);
                }
            }
            let bank = fixed_windows(&graph, &facts, memory.as_ref().unwrap(), &layout, at)
                .map(|window| {
                    let word = if window.location.region == MemRegion::Indices {
                        layout.indices_word
                    } else {
                        layout.values_word
                    };
                    let start = window.location.word_range().0;
                    let pointers =
                        std::array::from_fn(|i| addresses.get(&(word, start + i as i64)).copied());
                    BankArms {
                        window,
                        pointers,
                        mask,
                    }
                })
                .max_by_key(|b| b.pointers.iter().flatten().count())
                .ok_or("no overwrite-covered window for selected child arms")?;
            if !matched.insert(coordinate.unwrap()) {
                return Err("ambiguous packet child site".into());
            }
            selected.push((site, Some(bank)));
            count.1 += 1;
        } else if prefix.is_none_or(|p| round.and_then(|r| p.get(r)).is_some_and(|&n| count.0 <= n))
        {
            selected.push((site, None));
            count.1 += 1;
        }
    }
    if matched.len() != banks.len() {
        return Err("selected child-arm site did not match exclusive lane packs".into());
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
    for (site, bank) in selected {
        if let Some(bank) = bank {
            site.bank_arms(&mut edit, bank);
        } else {
            site.lower(&mut edit);
        }
    }
    match edit.finish_or_refuse()? {
        Finished::Done(program, report) => {
            let copies = report
                .cascaded
                .iter()
                .filter(|(_, code, _)| *code == Opcode::Add)
                .count();
            let banked = matched.len();
            let summary = format!(
                "pack XOR: rewrote {sites} XOR/select pairs ({banked} banked) and removed {copies} copies; {catalog}"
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
        Finished::Refused(_, reason) if !banks.is_empty() => Err(reason),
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
    fn banked_child_arms_preserve_the_frame_and_pay_each_arm() {
        let spec = ProblemSpec {
            forest_height: 4,
            n_nodes: 31,
            rounds: 5,
            batch_size: 32,
            shallow_packet_groups: vec![4],
            index_form: IndexForm::Mirrored,
            ..Default::default()
        };
        let original = raw_program(&spec);
        let layout = MemoryLayout::problem_with_tree(spec.n_nodes, spec.batch_size);
        let stores = |p: &SsaProgram| p.ops.iter().filter(|o| o.opcode == Opcode::Store).count();
        for mask in [1u8, 2, 3] {
            let (trial, report) = apply_pack_xor_banks(
                clone_program(&original),
                layout.clone(),
                None,
                &[(4, 3, mask)],
            )
            .unwrap();
            assert!(report.summary.contains("(1 banked)"), "{}", report.summary);
            assert_eq!(
                stores(&trial),
                stores(&original) + VLEN * mask.count_ones() as usize
            );
            for seed in [1, 7, 12345] {
                let (mut expected, _, _) = memory(&spec, seed);
                let mut got = expected.clone();
                run(&original, &mut expected);
                run(&trial, &mut got);
                assert_eq!(got, expected);
            }
        }
        assert!(
            apply_pack_xor_banks(clone_program(&original), layout, None, &[(0, 0, 3)]).is_err()
        );
    }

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
