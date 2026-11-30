//! Replace tree gathers at depths 8–10 with an in-tree window ending at the node.
//! For a mirrored index n and the last index L of its level, the window starts
//! at forest_p + (L - 7) - n. Lane 7 contains exactly the old load. This form
//! needs the header's tree pointer and works with either repository layout.
//! The scalar XOR writes directly into the original XOR result's vector lanes.

use std::collections::BTreeMap;

use crate::types::{Engine, MemLocation, MemOffset, MemRegion, Opcode, Operand, SsaOp, VReg, VLEN};

use super::super::SsaProgram;
use super::graph::SsaGraph;
use super::report::{counts_of, dce_counts, sub, RuleReport};
use super::select_bits::{level_last, BitForm, BitPaths};
use super::surgery::{Finished, Stamp, Surgery};
use super::values::{MemoryLayout, ValueFacts};

const RULE: &str = "fused-load-window";
const KIND: &str = "mirrored gather";
const LANE: usize = VLEN - 1;

struct Site {
    xor: usize,
    dest: VReg,
    other: VReg,
    loads: Vec<usize>,
    addr_op: usize,
    addr: VReg,
    addr_lanes: Vec<VReg>,
    index: VReg,
    base_op: usize,
    forest: VReg,
    last: i64,
    window: MemLocation,
}

fn operands(op: &SsaOp, engine: Engine, opcode: Opcode) -> Option<[VReg; 2]> {
    match op.srcs.as_slice() {
        [Operand::VReg(a), Operand::VReg(b)] if op.engine == engine && op.opcode == opcode => {
            Some([*a, *b])
        }
        _ => None,
    }
}

// Splitting the old result into lanes would change what an op-level trace records.
fn unobserved(op: &SsaOp) -> bool {
    op.trace_id.is_none() && op.keep_live.as_ref().map_or(true, Vec::is_empty)
}

fn match_gather(
    graph: &SsaGraph,
    values: &ValueFacts,
    paths: &BitPaths,
    layout: &MemoryLayout,
    xor: usize,
    gather: VReg,
    other: VReg,
) -> Option<Site> {
    let xor_op = &graph.ops[xor];
    let dest = xor_op.dest.filter(|v| v.is_vector())?;
    if gather == other
        || !other.is_vector()
        || !unobserved(xor_op)
        || [dest, other].into_iter().any(|v| {
            graph.group_lanes(v).is_some_and(|lanes| {
                lanes.len() != VLEN || lanes.iter().any(|lane| !lane.is_scalar())
            })
        })
        || graph.def_index(gather).is_some()
        || graph.is_kept_live(gather)
    {
        return None;
    }
    let gather_lanes = graph.group_lanes(gather).filter(|l| l.len() == VLEN)?;
    let loads: Vec<_> = gather_lanes
        .iter()
        .map(|&v| graph.def_index(v))
        .collect::<Option<_>>()?;
    let mut addr_lanes = Vec::with_capacity(VLEN);
    for &load_idx in &loads {
        let load = &graph.ops[load_idx];
        if load.engine != Engine::Load
            || load.opcode != Opcode::Load
            || !unobserved(load)
            || graph.readers(load_idx) != [xor]
            || !load
                .mem_loc
                .is_some_and(|m| m.region == MemRegion::Tree && m.width == 1)
        {
            return None;
        }
        let [Operand::VReg(addr_lane)] = load.srcs.as_slice() else {
            return None;
        };
        addr_lanes.push(*addr_lane);
    }

    let (addr, _) = graph.element_of(addr_lanes[0])?;
    let addr_op = graph.def_index(addr)?;
    let address = &graph.ops[addr_op];
    if graph.group_lanes(addr)? != addr_lanes
        || !unobserved(address)
        || graph.is_kept_live(addr)
        || graph.readers(addr_op).len() != VLEN
        || graph
            .readers(addr_op)
            .iter()
            .any(|reader| !loads.contains(reader))
    {
        return None;
    }
    let [base, index] = operands(address, Engine::Valu, Opcode::Sub)?;
    let BitForm::Pos(bits) = paths.form(graph, values, index)? else {
        return None;
    };
    let depth = bits.len();
    if !(8..=10).contains(&depth) {
        return None;
    }
    let last = level_last(depth);
    let first = (1_i64 << depth) - 1;
    let nodes = layout.n_nodes?;
    if first < LANE as i64 || last >= nodes {
        return None;
    }

    let base_scalar = graph.broadcast_source(base)?;
    let base_op = graph.def_index(base_scalar)?;
    let [a, b] = operands(&graph.ops[base_op], Engine::Alu, Opcode::Add)?;
    let forest = [a, b].into_iter().find(|&v| {
        values
            .address(graph, v)
            .is_some_and(|a| a.word == layout.tree_word && a.offset == 0)
    })?;
    let offset = if forest == a { b } else { a };
    if values.value(graph, offset)? != last {
        return None;
    }

    let window = MemLocation {
        region: MemRegion::Tree,
        offset: MemOffset::Range {
            lo: first - LANE as i64,
            hi: last + 1 - LANE as i64,
        },
        width: VLEN as u32,
    };
    Some(Site {
        xor,
        dest,
        other,
        loads,
        addr_op,
        addr,
        addr_lanes,
        index,
        base_op,
        forest,
        last,
        window,
    })
}

fn op(engine: Engine, opcode: Opcode, dest: VReg, srcs: &[VReg]) -> SsaOp {
    SsaOp::new(
        0,
        engine,
        opcode,
        Some(dest),
        srcs.iter().copied().map(Operand::VReg).collect(),
    )
}

/// Apply the deterministic window alternative at every qualifying live gather.
pub fn apply_fused_load_window(
    program: SsaProgram,
    layout: MemoryLayout,
) -> Result<(SsaProgram, RuleReport), String> {
    let mut report = RuleReport {
        rule: RULE,
        ..Default::default()
    };
    if let Err(e) = Surgery::check(&program) {
        report.refused = Some(e);
        return Ok((program, report));
    }
    let sites = {
        let graph = SsaGraph::new(&program.ops, &program.vector_group_lanes);
        let values = ValueFacts::compute(&graph, program.zero_vreg, &layout, &[]);
        let paths = BitPaths::compute(&graph, &values, &layout, &[]);
        let live = graph.live();
        graph
            .ops
            .iter()
            .enumerate()
            .filter_map(|(i, x)| {
                if !live[i] {
                    return None;
                }
                let [a, b] = operands(x, Engine::Valu, Opcode::Xor)?;
                // A scalar XOR reads the same lane of either operand.
                match_gather(&graph, &values, &paths, &layout, i, a, b)
                    .or_else(|| match_gather(&graph, &values, &paths, &layout, i, b, a))
            })
            .collect::<Vec<_>>()
    };
    if sites.is_empty() {
        return Ok((program, report));
    }

    let before = dce_counts(&program);
    let mut surgery = Surgery::new(program)?;
    let mut shifted_bases = BTreeMap::new();
    for site in sites {
        let base_stamp = Stamp::of(&surgery.ops()[site.base_op]);
        let base = *shifted_bases.entry(site.base_op).or_insert_with(|| {
            let offset = surgery.constant(site.last - LANE as i64, site.base_op, &Stamp::default());
            let scalar = surgery.fresh(false);
            surgery.insert_after(
                site.base_op,
                op(Engine::Alu, Opcode::Add, scalar, &[site.forest, offset]),
                &base_stamp,
            );
            surgery.broadcast(scalar, site.base_op, &Stamp::default())
        });

        let old_ops = site.loads.iter().copied().chain([site.addr_op, site.xor]);
        let old_counts = counts_of(old_ops.map(|i| &surgery.ops()[i]));
        let mut new_ops = Vec::with_capacity(2 * VLEN + 1);
        let addr = op(Engine::Valu, Opcode::Sub, site.addr, &[base, site.index]);
        let addr_stamp = Stamp::of(&surgery.ops()[site.addr_op]);
        surgery.insert_before(site.addr_op, addr.clone(), &addr_stamp);
        surgery.remove(site.addr_op);
        new_ops.push(addr);

        let dest = surgery.lanes_of(site.dest);
        let other = surgery.lanes_of(site.other);
        let xor_stamp = Stamp::of(&surgery.ops()[site.xor]);
        for (lane, load_idx) in site.loads.into_iter().enumerate() {
            let window = surgery.fresh(true);
            let word = surgery.lanes_of(window)[LANE];
            let mut load = op(
                Engine::Load,
                Opcode::Vload,
                window,
                &[site.addr_lanes[lane]],
            );
            load.mem_loc = Some(site.window);
            let load_stamp = Stamp::of(&surgery.ops()[load_idx]);
            surgery.insert_before(load_idx, load.clone(), &load_stamp);
            surgery.remove(load_idx);
            new_ops.push(load);

            let xor = op(Engine::Alu, Opcode::Xor, dest[lane], &[other[lane], word]);
            surgery.insert_before(site.xor, xor.clone(), &xor_stamp);
            new_ops.push(xor);
        }
        surgery.remove(site.xor);
        *report.sites.entry(KIND).or_default() += 1;
        if let (Ok(old), Ok(new)) = (old_counts, counts_of(&new_ops)) {
            *report
                .site_classes
                .entry((KIND, sub(&new, &old)))
                .or_default() += 1;
        }
    }

    match surgery.finish_or_refuse()? {
        Finished::Done(program, edits) => {
            report.surgery = edits;
            match (before, dce_counts(&program)) {
                (Ok(before), Ok(after)) => report.close(&before, &after),
                (Err(e), _) | (_, Err(e)) => report.cost_error = Some(e),
            }
            Ok((program, report))
        }
        Finished::Refused(program, why) => {
            report.refused = Some(why);
            Ok((program, report))
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::kernel_builder::config::{IndexForm, ProblemSpec};
    use crate::kernel_builder::transform::tests::raw_program;
    use crate::kernel_builder::transform::tests_interp::outputs;

    fn spec(values_only: bool) -> ProblemSpec {
        ProblemSpec {
            forest_height: 8,
            n_nodes: 511,
            rounds: 9,
            batch_size: 8,
            index_form: IndexForm::Mirrored,
            reassociate_gather_xor: true,
            values_only,
            ..Default::default()
        }
    }

    #[test]
    fn fuses_last_level_and_preserves_both_output_contracts() {
        for values_only in [false, true] {
            let spec = spec(values_only);
            let layout = MemoryLayout::problem_with_tree(spec.n_nodes, spec.batch_size);
            let (output, report) = apply_fused_load_window(raw_program(&spec), layout).unwrap();
            assert!(report.refused.is_none(), "{}", report.summary());
            assert_eq!(report.n_sites(), 1, "{}", report.summary());

            let windows: Vec<_> = output
                .ops
                .iter()
                .filter(|op| op.opcode == Opcode::Vload)
                .filter_map(|op| {
                    op.mem_loc
                        .filter(|m| m.region == MemRegion::Tree)
                        .map(|m| m.word_range())
                })
                .collect();
            assert_eq!(windows.iter().filter(|&&w| w == (248, 511)).count(), VLEN);
            for (actual, expected) in outputs(&output, &spec, &[1, 9, 27, 88, 1027]) {
                assert_eq!(actual.1, expected.1);
                if !values_only {
                    assert_eq!(actual.0, expected.0);
                }
            }

            let (_, second) = apply_fused_load_window(output, layout).unwrap();
            assert_eq!(second.n_sites(), 0);
        }
    }

    #[test]
    fn leaves_unproved_layouts_and_shared_or_observed_loads_unchanged() {
        let spec = spec(false);
        let layout = MemoryLayout::problem_with_tree(spec.n_nodes, spec.batch_size);

        let mut spec_short = spec.clone();
        spec_short.rounds = 8;
        let (_, report) = apply_fused_load_window(raw_program(&spec_short), layout).unwrap();
        assert_eq!(report.n_sites(), 0);

        let (_, report) =
            apply_fused_load_window(raw_program(&spec), MemoryLayout::problem_with_tree(510, 8))
                .unwrap();
        assert_eq!(report.n_sites(), 0);
        let (_, report) =
            apply_fused_load_window(raw_program(&spec), MemoryLayout::problem(8)).unwrap();
        assert_eq!(report.n_sites(), 0);

        let mut permuted = raw_program(&spec);
        let tree_loads: Vec<_> = permuted
            .ops
            .iter()
            .enumerate()
            .rev()
            .filter(|(_, op)| {
                op.opcode == Opcode::Load && op.mem_loc.is_some_and(|m| m.region == MemRegion::Tree)
            })
            .take(2)
            .map(|(i, _)| i)
            .collect();
        let addr = permuted.ops[tree_loads[0]].srcs[0].clone();
        permuted.ops[tree_loads[0]].srcs[0] = permuted.ops[tree_loads[1]].srcs[0].clone();
        permuted.ops[tree_loads[1]].srcs[0] = addr;
        let (_, report) = apply_fused_load_window(permuted, layout).unwrap();
        assert_eq!(report.n_sites(), 0);

        for trace in [false, true] {
            let mut p = raw_program(&spec);
            let i = p
                .ops
                .iter()
                .rposition(|op| {
                    op.opcode == Opcode::Load
                        && op.mem_loc.is_some_and(|m| m.region == MemRegion::Tree)
                })
                .unwrap();
            if trace {
                p.ops[i].trace_id = Some("observe-tree-word".into());
            } else {
                let v = p.ops[i].dest;
                p.ops.last_mut().unwrap().keep_live = Some(v.into_iter().collect());
            }
            let (q, report) = apply_fused_load_window(p, layout).unwrap();
            assert_eq!(report.n_sites(), 0);
            assert_eq!(q.ops[i].trace_id.is_some(), trace);
        }
    }
}
