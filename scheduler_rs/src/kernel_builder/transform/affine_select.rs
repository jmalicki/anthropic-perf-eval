//! Offer arithmetic for a two-predicate select over common-base affine arms.

use std::collections::HashSet;

use crate::cpsat_scheduler::alt_groups::{AltGroup, AltImpl, Expansion};
use crate::kernel_builder::emit_ssa::compute_ssa_dependencies;
use crate::kernel_builder::pipeline::PipelineContext;
use crate::types::{ConstEncoding, Engine, Opcode, Operand, SsaOp, VReg, VLEN};

use super::address_bounds::AddressBounds;
use super::graph::SsaGraph;
use super::route_produced_lanes::unpack;
use super::values::{MemoryLayout, ValueFacts};

fn plain(op: &SsaOp) -> bool {
    op.trace_id.is_none()
        && op.keep_live.is_none()
        && op.delta_vreg.is_none()
        && op.sub_temp_vreg.is_none()
        && op.select_choice_parent.is_none()
        && op.symmetry_hint.is_none()
        && op.earliest_issue.is_none()
        && !op.live_out
        && op.vector_const_alternatives.is_none()
        && op.const_alternatives.is_none()
        && op.produces_constant.is_none()
        && !op.packet_address_alternative
        && op.mem_loc.is_none()
        && op.mem_deps.is_empty()
        && op.vselect_only_deps.is_empty()
        && op.fma_only_deps.is_empty()
}

fn select(op: &SsaOp) -> Option<[VReg; 3]> {
    let [Operand::VReg(cond), Operand::VReg(yes), Operand::VReg(no)] = op.srcs.as_slice() else { return None };
    (op.engine == Engine::Flow
        && op.opcode == Opcode::Vselect
        && plain(op)
        && op.dest.is_some_and(|v| v.is_vector())
        && [cond, yes, no].iter().all(|v| v.is_vector()))
    .then_some([*cond, *yes, *no])
}

/// Retain each original tree, offering two FMAs only when both weights are
/// already live, unconditional, pure vector constants. All new ops are priced.
pub(crate) fn offer(ctx: &mut PipelineContext, first_vreg: u32) -> Result<usize, String> {
    offer_inner(ctx, first_vreg, None)
}

/// Also attempt a source-proved loaded-packet arm; unsupported cases retain
/// the original tree. The layout is the actual compiler problem shape.
pub(crate) fn offer_with_loaded(
    ctx: &mut PipelineContext,
    first_vreg: u32,
    nodes: usize,
    batch: usize,
) -> Result<usize, String> {
    offer_inner(ctx, first_vreg, Some(MemoryLayout::problem_with_tree(nodes, batch)))
}

fn offer_inner(
    ctx: &mut PipelineContext,
    first_vreg: u32,
    loaded_layout: Option<MemoryLayout>,
) -> Result<usize, String> {
    if !ctx.alt_groups.is_empty() {
        return Err("affine select cannot mix with other alternative groups".into());
    }
    if ctx.ops.iter().any(|op| matches!(op.opcode, Opcode::Jump | Opcode::CondJump | Opcode::Halt)) {
        return Ok(0);
    }
    let graph = SsaGraph::new(&ctx.ops, &ctx.vector_group_lanes);
    if !graph.redefined().is_empty() {
        return Ok(0);
    }
    if ctx.zero_vreg.is_none() {
        return Ok(0);
    }
    if ctx.zero_vreg.is_some_and(|z| {
        !z.is_scalar()
            || graph.def_index(z).is_some()
            || ctx.vector_group_lanes.iter().any(|(v, lanes)| *v == z || lanes.contains(&z))
    }) {
        return Ok(0);
    }
    let facts = ValueFacts::compute(&graph, ctx.zero_vreg, &MemoryLayout::problem(0), &[]);
    let loaded_facts = loaded_layout.as_ref().map(|layout| ValueFacts::compute(&graph, ctx.zero_vreg, layout, &[]));
    let loaded_bounds = loaded_layout
        .as_ref()
        .zip(loaded_facts.as_ref())
        .map(|(layout, facts)| AddressBounds::compute(&graph, facts, layout));
    let known = |v| facts.value(&graph, v).filter(|_| !facts.relies_on_assumption(&graph, v)).map(|v| v as u32);
    let mut ordered = HashSet::new();
    for (i, op) in ctx.ops.iter().enumerate() {
        let values: HashSet<_> = graph.producers(i).into_iter().map(|p| ctx.ops[p].id).collect();
        if op.dep_ids.iter().any(|d| !values.contains(d)) {
            ordered.insert(op.id);
        }
        ordered.extend(op.dep_ids.iter().copied().filter(|d| !values.contains(d)));
        ordered.extend(op.vselect_only_deps.iter().chain(&op.fma_only_deps).copied());
        ordered.extend(op.mem_deps.iter().map(|(d, _)| *d));
    }
    // Only constant/broadcast ancestry with no observations can become an
    // extra dependency in an alternate, including when already live elsewhere.
    let pure_constant = |v: VReg| {
        let Some(root) = graph.def_index(v) else { return false };
        let mut stack = vec![root];
        let mut seen = HashSet::new();
        while let Some(i) = stack.pop() {
            if !seen.insert(i) {
                continue;
            }
            let op = &ctx.ops[i];
            let shape = match (op.engine, op.opcode, op.dest, op.srcs.as_slice()) {
                (Engine::Load, Opcode::Const | Opcode::ConstChoice, Some(d), [Operand::Imm(_)]) => d.is_scalar(),
                (Engine::Valu, Opcode::Vbroadcast, Some(d), [Operand::VReg(s)]) => d.is_vector() && s.is_scalar(),
                _ => false,
            };
            if !shape {
                return false;
            }
            let mut checked = op.clone();
            if checked.produces_constant.is_some_and(|word| known(checked.dest.unwrap_or(v)) != Some(word as u32)) {
                return false;
            }
            checked.produces_constant = None;
            if checked.opcode == Opcode::ConstChoice {
                let [Operand::Imm(literal)] = checked.srcs.as_slice() else { return false };
                let expected = *literal as u32;
                let valid = checked.const_alternatives.as_ref().is_some_and(|encodings| {
                    !encodings.is_empty()
                        && encodings.iter().all(|enc| match enc {
                            ConstEncoding::Load => true,
                            ConstEncoding::AddImm { value } => *value as u32 == expected,
                            // Derived encodings name suppliers by value; proving their
                            // entire selected supplier chains is a separate obligation.
                            _ => false,
                        })
                });
                if !valid {
                    return false;
                }
                checked.const_alternatives = None;
            }
            if !plain(&checked)
                || ordered.contains(&op.id)
                || op.is_memory_op()
                || matches!(op.opcode, Opcode::Div | Opcode::Mod | Opcode::Cdiv | Opcode::SelectChoice)
                || known(op.dest.unwrap_or(v)).is_none()
            {
                return false;
            }
            stack.extend(graph.producers(i));
        }
        true
    };
    let bit = |v: VReg| {
        (known(v).is_some_and(|value| value <= 1) && pure_constant(v))
            || graph.def_op(v).is_some_and(|op| {
                op.engine == Engine::Valu
                    && match (op.opcode, op.srcs.as_slice()) {
                        (Opcode::And, [Operand::VReg(a), Operand::VReg(b)]) => {
                            a.is_vector()
                                && b.is_vector()
                                && ((known(*a) == Some(1) && pure_constant(*a))
                                    || (known(*b) == Some(1) && pure_constant(*b)))
                        }
                        (Opcode::Eq | Opcode::Lt, [Operand::VReg(a), Operand::VReg(b)]) => {
                            a.is_vector() && b.is_vector()
                        }
                        _ => false,
                    }
            })
    };
    let mut next_reg = ctx.vreg_count.max(first_vreg);
    let mut next_op = ctx.ops.iter().map(|o| o.id).max().unwrap_or(0).checked_add(1).ok_or("op id overflow")?;
    let limit = ctx.ops.len().checked_mul(2).ok_or("op count overflow")?;
    next_op.checked_add(limit).ok_or("op id overflow")?;
    next_reg.checked_add(u32::try_from(limit).map_err(|_| "vreg count overflow")?).ok_or("vreg id overflow")?;
    let mut defs = ctx.vreg_def.clone();
    let mut groups = Vec::new();
    let mut used = HashSet::new();
    for (at, root) in ctx.ops.iter().enumerate() {
        let Some([q, yes, no]) = select(root) else { continue };
        if !graph.is_live(at) || ordered.contains(&root.id) {
            continue;
        }
        let Some(ni) = graph.def_index(no) else { continue };
        let Some(yi) = graph.def_index(yes) else { continue };
        if ni == yi || ni >= at || yi >= at || graph.readers(ni) != [at] || graph.readers(yi) != [at] {
            continue;
        }
        let Some([p0, a10, a00]) = select(&ctx.ops[ni]) else { continue };
        let Some([p1, a11, a01]) = select(&ctx.ops[yi]) else { continue };
        if p0 != p1
            || !bit(p0)
            || !bit(q)
            || [ni, yi].into_iter().any(|i| ordered.contains(&ctx.ops[i].id) || used.contains(&ctx.ops[i].id))
            || used.contains(&root.id)
        {
            continue;
        }
        let arm = |v: VReg| -> Option<(VReg, u32)> {
            let op = graph.def_op(v)?;
            let [Operand::VReg(a), Operand::VReg(b)] = op.srcs.as_slice() else { return None };
            if op.engine != Engine::Valu
                || op.opcode != Opcode::Add
                || !plain(op)
                || ordered.contains(&op.id)
                || !a.is_vector()
                || !b.is_vector()
            {
                return None;
            }
            [(a, b), (b, a)].into_iter().find_map(|(base, k)| {
                if pure_constant(*k) {
                    known(*k).map(|word| (*base, word))
                } else {
                    None
                }
            })
        };
        let direct = || {
            let (base, k00) = arm(a00)?;
            let (b10, k10) = arm(a10)?;
            let (b01, k01) = arm(a01)?;
            let (b11, k11) = arm(a11)?;
            if [b10, b01, b11] != [base; 3] || k11.wrapping_sub(k01) != k10.wrapping_sub(k00) {
                return None;
            }
            Some([k10.wrapping_sub(k00), k01.wrapping_sub(k00)])
        };
        let loaded = || {
            let bounds = loaded_bounds.as_ref()?;
            let zero = ctx.zero_vreg?;
            // Facts used by address and stored-value provenance can traverse
            // any defined vector, not just the final packet.  A scalar lane
            // must identify exactly one physical writer throughout that graph.
            let mut defined_lanes = HashSet::new();
            for (owner, lanes) in &ctx.vector_group_lanes {
                if graph.def_index(*owner).is_some()
                    && (lanes.len() != VLEN
                        || lanes
                            .iter()
                            .any(|v| !v.is_scalar() || graph.def_index(*v).is_some() || !defined_lanes.insert(*v)))
                {
                    return None;
                }
            }
            let arms = [a00, a10, a01, a11];
            let copies: Vec<_> =
                arms.iter().map(|&v| graph.group_lanes(v).map(|lanes| lanes.to_vec())).collect::<Option<_>>()?;
            for lane in copies.iter().flatten() {
                let op = graph.def_op(*lane)?;
                if !plain(op) || ordered.contains(&op.id) {
                    return None;
                }
            }
            let payloads = [
                unpack(&graph, a00, ni, zero)?,
                unpack(&graph, a10, ni, zero)?,
                unpack(&graph, a01, yi, zero)?,
                unpack(&graph, a11, yi, zero)?,
            ];
            let mut common: Option<[u32; 2]> = None;
            for lane in 0..VLEN {
                let sources: Vec<_> = payloads
                    .iter()
                    .map(|values| {
                        let v = values[lane];
                        let owners: Vec<_> = ctx
                            .vector_group_lanes
                            .iter()
                            .filter(|(owner, _)| graph.def_index(**owner).is_some())
                            .flat_map(|(owner, lanes)| {
                                lanes
                                    .iter()
                                    .enumerate()
                                    .filter(move |(_, lane)| **lane == v)
                                    .map(move |(index, _)| (*owner, index))
                            })
                            .collect();
                        if graph.def_index(v).is_some() || owners.len() != 1 {
                            None
                        } else {
                            Some(owners[0])
                        }
                    })
                    .collect::<Option<_>>()?;
                let packet = sources[0].0;
                if sources.iter().any(|(owner, _)| *owner != packet) {
                    return None;
                }
                let lanes = graph.group_lanes(packet)?;
                if lanes.len() != VLEN || lanes.iter().copied().collect::<HashSet<_>>().len() != VLEN {
                    return None;
                }
                let index = graph.def_index(packet)?;
                let d0 = bounds.loaded_fields_difference(index, sources[0].1, sources[1].1, Some(zero))?;
                let d1 = bounds.loaded_fields_difference(index, sources[0].1, sources[2].1, Some(zero))?;
                let d2 = bounds.loaded_fields_difference(index, sources[0].1, sources[3].1, Some(zero))?;
                if d2 != d0.wrapping_add(d1) || common.is_some_and(|pair| pair != [d0, d1]) {
                    return None;
                }
                common = Some([d0, d1]);
            }
            common
        };
        let Some(weights) = direct().or_else(loaded) else { continue };
        let find_weight = |value| {
            ctx.ops[..at].iter().enumerate().find_map(|(i, op)| {
                let v = op.dest?;
                (v.is_vector() && graph.is_live(i) && known(v) == Some(value) && pure_constant(v)).then_some(v)
            })
        };
        let Some(w0) = find_weight(weights[0]) else { continue };
        let Some(w1) = find_weight(weights[1]) else { continue };
        let dest = root.dest.unwrap();
        if [dest, yes, no].iter().any(|v| {
            graph.is_kept_live(*v)
                || ctx.vector_group_lanes.contains_key(v)
                || ctx.vector_group_lanes.values().any(|lanes| lanes.contains(v))
        }) {
            continue;
        }
        let mut make = |args: [VReg; 3]| {
            let reg = VReg::vector(next_reg);
            let mut op = SsaOp::new(
                next_op,
                Engine::Valu,
                Opcode::MultiplyAdd,
                Some(reg),
                args.into_iter().map(Operand::VReg).collect(),
            );
            op.source = root.source;
            op.source_info = root.source_info.clone();
            op.region = root.region;
            op.var_type = root.var_type;
            defs.insert(reg, next_op);
            next_reg += 1;
            next_op += 1;
            (reg, op)
        };
        let (tmp, first) = make([p0, w0, a00]);
        let (result, second) = make([q, w1, tmp]);
        groups.push(AltGroup {
            inline_ops: vec![ctx.ops[ni].id, ctx.ops[yi].id, root.id],
            outputs: vec![dest],
            address_bindings: Vec::new(),
            implementations: vec![
                AltImpl { name: "select-tree".into(), ops: Vec::new(), outputs: vec![dest] },
                AltImpl { name: "affine-select".into(), ops: vec![first, second], outputs: vec![result] },
            ],
        });
        used.extend([ctx.ops[ni].id, ctx.ops[yi].id, root.id]);
    }
    if groups.is_empty() {
        return Ok(0);
    }
    let mut templates: Vec<_> = groups.iter_mut().flat_map(|g| g.implementations[1].ops.drain(..)).collect();
    compute_ssa_dependencies(&mut templates, &defs, ctx.zero_vreg, Some(&ctx.vector_group_lanes));
    for (group, chunk) in groups.iter_mut().zip(templates.chunks_exact(2)) {
        group.implementations[1].ops.extend_from_slice(chunk);
    }
    let roots = |op: &SsaOp| op.engine == Engine::Store || op.trace_id.is_some();
    let expansion = Expansion::build(&ctx.ops, &groups, &roots, Some(&ctx.vector_group_lanes))?;
    if expansion.optional.iter().zip(&expansion.ops).any(|(presence, op)| {
        presence.is_some()
            && (op.is_memory_op()
                || matches!(op.opcode, Opcode::Div | Opcode::Mod | Opcode::Cdiv)
                || op.live_out
                || op.earliest_issue.is_some()
                || op.symmetry_hint.is_some()
                || op.keep_live.is_some()
                || op.delta_vreg.is_some()
                || op.sub_temp_vreg.is_some()
                || op.select_choice_parent.is_some()
                || op.vector_const_alternatives.is_some()
                || op.produces_constant.is_some()
                || op.packet_address_alternative
                || !op.mem_deps.is_empty()
                || !op.vselect_only_deps.is_empty()
                || !op.fma_only_deps.is_empty()
                || ordered.contains(&op.id)
                || ctx.greedy_decisions.shifted_ops.contains(&op.id)
                || (ctx.config.compiler.enable_valu_shift && op.engine == Engine::Valu && op.opcode.can_shift_to_alu()))
    }) {
        return Err("affine select would make an effect or instruction choice optional".into());
    }
    ctx.vreg_def = defs;
    ctx.vreg_count = next_reg;
    let count = groups.len();
    ctx.alt_groups.extend(groups);
    Ok(count)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::kernel_builder::pipeline::PipelineConfig;
    use crate::kernel_builder::{SsaEmitContext, SsaProgram};

    fn loaded_fixture(bad_row: bool) -> PipelineContext {
        use crate::types::{MemLocation, MemRegion};
        let mut e = SsaEmitContext::new();
        let zero = e.reserve_zero_vreg();
        let header = e.emit_const_choice(5);
        let index = e.emit_load(header);
        e.ops.last_mut().unwrap().mem_loc = Some(MemLocation::word(MemRegion::Header, 5));
        let values_header = e.emit_const_choice(6);
        let values = e.emit_load(values_header);
        e.ops.last_mut().unwrap().mem_loc = Some(MemLocation::word(MemRegion::Header, 6));
        let mut fields = Vec::new();
        for offset in [64, 68, 72, if bad_row { 77 } else { 76 }, 64, 64, 64, 64] {
            let k = e.emit_const_choice(offset);
            fields.push(e.emit_alu(Opcode::Add, index, k));
        }
        let table = e.fresh_vector();
        e.vector_group_lanes.insert(table, fields);
        e.emit_vstore(index, table);
        e.ops.last_mut().unwrap().mem_loc = Some(MemLocation::block(MemRegion::Indices, 0, VLEN as u32));
        let packet = e.emit_vload(index);
        e.ops.last_mut().unwrap().mem_loc = Some(MemLocation::block(MemRegion::Indices, 0, VLEN as u32));
        let packet_lanes = e.decompose_vector(packet);
        let mut arms = Vec::new();
        for &field in &packet_lanes[..4] {
            let (pack, lanes) = e.fresh_vector_group();
            for lane in lanes {
                e.emit_alu_into(Opcode::Add, field, zero, lane);
            }
            arms.push(pack);
        }
        let raw = e.emit_vload(values);
        e.ops.last_mut().unwrap().mem_loc = Some(MemLocation::block(MemRegion::Values, 0, VLEN as u32));
        let one = e.emit_const_choice(1);
        let one = e.emit_vbroadcast(one);
        let p = e.emit_valu(Opcode::And, raw, one);
        let shifted = e.emit_valu(Opcode::Shr, raw, one);
        let q = e.emit_valu(Opcode::And, shifted, one);
        for (offset, value) in [(100, 4), (108, 8)] {
            let c = e.emit_const_choice(value);
            let v = e.emit_vbroadcast(c);
            let k = e.emit_const_choice(offset);
            let address = e.emit_alu(Opcode::Add, index, k);
            e.emit_vstore(address, v);
            e.ops.last_mut().unwrap().mem_loc = Some(MemLocation::block(MemRegion::Indices, offset, VLEN as u32));
        }
        let low = e.emit_vselect(p, arms[1], arms[0]);
        let high = e.emit_vselect(p, arms[3], arms[2]);
        let result = e.emit_vselect(q, high, low);
        let k = e.emit_const_choice(120);
        let address = e.emit_alu(Opcode::Add, index, k);
        e.emit_vstore(address, result);
        e.ops.last_mut().unwrap().mem_loc = Some(MemLocation::block(MemRegion::Indices, 120, VLEN as u32));
        // The fixture declares direct constant encodings; production inputs
        // keep and validate their full original encoding sets.
        for op in &mut e.ops {
            if let Some(encodings) = &mut op.const_alternatives {
                encodings.retain(|c| matches!(c, ConstEncoding::Load | ConstEncoding::AddImm { .. }));
            }
        }
        compute_ssa_dependencies(&mut e.ops, &e.vreg_def, e.zero_vreg, Some(&e.vector_group_lanes));
        crate::kernel_builder::memory_deps::materialize_memory_dependencies(&mut e.ops).unwrap();
        let mut config = PipelineConfig::default();
        config.compiler.enable_valu_shift = false;
        PipelineContext::new(
            SsaProgram {
                ops: e.ops,
                vreg_def: e.vreg_def,
                vreg_count: e.next_vreg_id,
                const_alternatives: e.const_alternatives,
                zero_vreg: e.zero_vreg,
                vector_group_lanes: e.vector_group_lanes,
            },
            config,
        )
    }

    #[test]
    fn loaded_packet_difference_offers_only_proved_relation() {
        let mut good = loaded_fixture(false);
        assert_eq!(offer_with_loaded(&mut good, 0, 2047, 256).unwrap(), 1);
        assert_eq!(good.alt_groups.len(), 1);
        let mut bad = loaded_fixture(true);
        assert_eq!(offer_with_loaded(&mut bad, 0, 2047, 256).unwrap(), 0);
        assert!(bad.alt_groups.is_empty());
        let mut without_full_order = loaded_fixture(false);
        let packet = without_full_order
            .ops
            .iter_mut()
            .find(|op| {
                op.opcode == Opcode::Vload && op.mem_loc.is_some_and(|m| m.region == crate::types::MemRegion::Indices)
            })
            .unwrap();
        packet.mem_deps.clear();
        assert_eq!(offer_with_loaded(&mut without_full_order, 0, 2047, 256).unwrap(), 0);
    }

    #[test]
    fn loaded_packet_requires_unambiguous_defined_lane_ownership() {
        use crate::types::MemRegion;
        let find = |ctx: &PipelineContext, region| {
            ctx.ops
                .iter()
                .find(|op| op.opcode == Opcode::Vload && op.mem_loc.is_some_and(|m| m.region == region))
                .unwrap()
                .dest
                .unwrap()
        };
        let mut duplicate = loaded_fixture(false);
        let packet = find(&duplicate, MemRegion::Indices);
        let lanes = duplicate.vector_group_lanes.get_mut(&packet).unwrap();
        lanes[6] = lanes[1];
        assert_eq!(offer_with_loaded(&mut duplicate, 0, 2047, 256).unwrap(), 0);

        let mut multiple = loaded_fixture(false);
        let packet = find(&multiple, MemRegion::Indices);
        let other = find(&multiple, MemRegion::Values);
        let lanes = multiple.vector_group_lanes[&packet].clone();
        multiple.vector_group_lanes.insert(other, lanes);
        assert_eq!(offer_with_loaded(&mut multiple, 0, 2047, 256).unwrap(), 0);

        // A different defined vector can feed provenance indirectly; the
        // final packet itself remains uniquely owned in this case.
        let mut upstream = loaded_fixture(false);
        let other = find(&upstream, MemRegion::Values);
        let mut lanes: Vec<_> = (0..VLEN).map(|i| VReg::scalar(upstream.vreg_count + i as u32)).collect();
        upstream.vreg_count += VLEN as u32;
        lanes[6] = lanes[1];
        upstream.vector_group_lanes.insert(other, lanes);
        assert_eq!(offer_with_loaded(&mut upstream, 0, 2047, 256).unwrap(), 0);

        let mut readonly = loaded_fixture(false);
        let packet = find(&readonly, MemRegion::Indices);
        let lanes = readonly.vector_group_lanes[&packet].clone();
        let assembled = VReg::vector(readonly.vreg_count);
        readonly.vreg_count += 1;
        readonly.vector_group_lanes.insert(assembled, lanes);
        assert_eq!(offer_with_loaded(&mut readonly, 0, 2047, 256).unwrap(), 1);
    }

    #[test]
    fn loaded_packet_both_implementations_replay_full_memory() {
        use crate::cpsat_scheduler::alt_groups::{resolve, AltResolution, Expansion, Optional};
        use crate::kernel_builder::transform::interp;
        let mut ctx = loaded_fixture(false);
        assert_eq!(offer_with_loaded(&mut ctx, 0, 2047, 256).unwrap(), 1);
        let roots = |op: &SsaOp| op.engine == Engine::Store || op.trace_id.is_some();
        let exp = Expansion::build(&ctx.ops, &ctx.alt_groups, &roots, Some(&ctx.vector_group_lanes)).unwrap();
        let cycles = vec![0; exp.ops.len()];
        let program = |chosen| {
            let mut present: Vec<_> = exp
                .optional
                .iter()
                .map(|o| match o {
                    None => true,
                    Some(Optional::Impl { k, .. }) => *k == chosen,
                    Some(Optional::Producer { .. }) => false,
                })
                .collect();
            loop {
                let mut changed = false;
                for (i, op) in exp.optional.iter().enumerate() {
                    if let Some(Optional::Producer { readers }) = op {
                        if !present[i] && readers.iter().any(|&r| present[r]) {
                            present[i] = true;
                            changed = true;
                        }
                    }
                }
                if !changed {
                    break;
                }
            }
            let absent_producers = exp
                .optional
                .iter()
                .enumerate()
                .filter_map(|(i, o)| (matches!(o, Some(Optional::Producer { .. })) && !present[i]).then_some(i))
                .collect();
            SsaProgram {
                ops: resolve(&exp, &cycles, &AltResolution { chosen: vec![chosen], absent_producers }).unwrap(),
                vreg_def: std::collections::HashMap::new(),
                vreg_count: ctx.vreg_count,
                const_alternatives: Vec::new(),
                zero_vreg: ctx.zero_vreg,
                vector_group_lanes: ctx.vector_group_lanes.clone(),
            }
        };
        for header in [7usize, 8] {
            for seed in [0u32, 1, u32::MAX] {
                let mut a: Vec<_> =
                    (0..(header + 2047 + 512)).map(|i| seed.wrapping_add((i as u32).wrapping_mul(7919))).collect();
                a[5] = (header + 2047) as u32;
                a[6] = (header + 2047 + 256) as u32;
                let mut b = a.clone();
                interp::run(&program(0), &mut a).unwrap();
                interp::run(&program(1), &mut b).unwrap();
                assert_eq!(a, b);
            }
        }
    }

    #[cfg(feature = "cpsat")]
    #[test]
    fn loaded_packet_original_forced_and_open_are_matched() {
        use crate::cpsat_scheduler::{
            schedule_ssa_cpsat, ConstChoiceMode, CpsatObjective, CpsatStatus, CpsatTuning, SelectChoiceMode,
            SsaCpsatConfig, SsaCpsatHints,
        };
        use std::io::Write;
        let mut ctx = loaded_fixture(false);
        assert_eq!(offer_with_loaded(&mut ctx, 0, 2047, 256).unwrap(), 1);
        let mut outcomes = Vec::new();
        for fixed in [Some(0usize), Some(1), None] {
            let choice = fixed.map(|v| vec![v]);
            let result = schedule_ssa_cpsat(
                &ctx.ops,
                SsaCpsatConfig {
                    const_choice_mode: ConstChoiceMode::ForceLoad,
                    select_choice_mode: SelectChoiceMode::ForceVselect,
                    enable_valu_shift: false,
                    deterministic_time_limit: Some(2.0),
                    tuning: CpsatTuning {
                        workers: 1,
                        random_seed: Some(0),
                        objective: CpsatObjective::Makespan,
                        ..Default::default()
                    },
                    ..Default::default()
                },
                SsaCpsatHints {
                    alt_groups: Some(&ctx.alt_groups),
                    fixed_alt_choices: choice.as_deref(),
                    vector_group_lanes: Some(&ctx.vector_group_lanes),
                    zero_reserved: true,
                    ..Default::default()
                },
                None,
            )
            .unwrap()
            .unwrap();
            assert_eq!(result.status, CpsatStatus::Optimal);
            assert_eq!(result.lb_cycles, Some(result.makespan));
            writeln!(
                std::io::stderr().lock(),
                "loaded-affine fixed={fixed:?} objective={} bound={:?} stats={:?}",
                result.makespan,
                result.lb_cycles,
                result.solve_stats
            )
            .unwrap();
            outcomes.push(result.makespan);
        }
        assert_eq!(outcomes[2], outcomes[0].min(outcomes[1]));
    }
    use std::collections::HashMap;

    fn fixture(non_affine: bool, bit_mask: i64, pressure: bool) -> PipelineContext {
        let mut e = SsaEmitContext::new();
        let zero = e.reserve_zero_vreg();
        let input = e.emit_vload(zero);
        let c1 = e.emit_const_choice(bit_mask);
        let c1 = e.emit_vbroadcast(c1);
        let p = e.emit_valu(Opcode::And, input, c1);
        let shifted = e.emit_valu(Opcode::Shr, input, c1);
        let q = e.emit_valu(Opcode::And, shifted, c1);
        let mut arms = Vec::new();
        for (j, value) in [0, 4, 8, if non_affine { 13 } else { 12 }].into_iter().enumerate() {
            let c = e.emit_const_choice(value);
            let v = e.emit_vbroadcast(c);
            let address = e.emit_const_choice((8 * (j + 1)) as i64);
            e.emit_vstore(address, v); // Retain each real constant producer.
            let arm = e.emit_valu(Opcode::Add, input, v);
            if pressure {
                // Independent readers keep all original arm computations live.
                let address = e.emit_const_choice((96 + 8 * j) as i64);
                e.emit_vstore(address, arm);
            }
            arms.push(arm);
        }
        let no = e.emit_vselect(p, arms[1], arms[0]);
        let yes = e.emit_vselect(p, arms[3], arms[2]);
        let result = e.emit_vselect(q, yes, no);
        let mut observed = result;
        if pressure {
            // Independent mandatory VALU streams compete with the arithmetic
            // implementation while the original selects use FLOW. A separate
            // result chain makes delayed selection visible in the objective.
            for stream in 0..6 {
                let factor = e.emit_const_choice(stream + 2);
                let factor = e.emit_vbroadcast(factor);
                let mut value = input;
                for _ in 0..8 {
                    value = e.emit_fma(value, factor, input);
                }
                // Every stream's long continuation consumes the selected value.
                // The original FLOW tree can overlap the first VALU phase;
                // the affine choice must compete for those same issue slots.
                for _ in 0..12 {
                    value = e.emit_fma(value, factor, result);
                }
                let address = e.emit_const_choice(48 + 8 * stream);
                e.emit_vstore(address, value);
            }
            for _ in 0..12 {
                observed = e.emit_fma(observed, c1, input);
            }
        }
        let out = e.emit_const_choice(40);
        e.emit_vstore(out, observed);
        // This fixture deliberately models only self-contained const choices.
        // Do not silently drop encodings from production programs.
        for op in &mut e.ops {
            if let Some(encodings) = &mut op.const_alternatives {
                encodings.retain(|e| matches!(e, ConstEncoding::Load | ConstEncoding::AddImm { .. }));
            }
        }
        compute_ssa_dependencies(&mut e.ops, &e.vreg_def, e.zero_vreg, Some(&e.vector_group_lanes));
        let mut config = PipelineConfig::default();
        config.compiler.enable_valu_shift = false;
        PipelineContext::new(
            SsaProgram {
                ops: e.ops,
                vreg_def: e.vreg_def,
                vreg_count: e.next_vreg_id,
                const_alternatives: e.const_alternatives,
                zero_vreg: e.zero_vreg,
                vector_group_lanes: e.vector_group_lanes,
            },
            config,
        )
    }

    #[test]
    fn offers_only_proven_affine_boolean_tree() {
        let mut ctx = fixture(false, 1, false);
        assert_eq!(offer(&mut ctx, 0).unwrap(), 1);
        assert_eq!(ctx.alt_groups[0].inline_ops.len(), 3);
        assert_eq!(ctx.alt_groups[0].implementations[1].ops.len(), 2);
        assert_eq!(offer(&mut fixture(true, 1, false), 0).unwrap(), 0);
        assert_eq!(offer(&mut fixture(false, 3, false), 0).unwrap(), 0);
        let mut no_zero = fixture(false, 1, false);
        no_zero.zero_vreg = None;
        assert_eq!(offer(&mut no_zero, 0).unwrap(), 0);
        let mut malformed = fixture(false, 1, false);
        let four = malformed
            .ops
            .iter_mut()
            .find(|op| op.opcode == Opcode::ConstChoice && op.srcs == [Operand::Imm(4)])
            .unwrap();
        four.const_alternatives.as_mut().unwrap().push(ConstEncoding::AddImm { value: 5 });
        assert_eq!(offer(&mut malformed, 0).unwrap(), 0);
        let mut malformed_mask = fixture(false, 1, false);
        let one = malformed_mask
            .ops
            .iter_mut()
            .find(|op| op.opcode == Opcode::ConstChoice && op.srcs == [Operand::Imm(1)])
            .unwrap();
        one.const_alternatives.as_mut().unwrap().push(ConstEncoding::Add { a_value: 3, b_value: 3 });
        assert_eq!(offer(&mut malformed_mask, 0).unwrap(), 0);
        let mut ordered = fixture(false, 1, false);
        let store = ordered.ops.iter().find(|op| op.engine == Engine::Store).unwrap().id;
        let root = ordered.ops.iter_mut().rev().find(|op| op.opcode == Opcode::Vselect).unwrap();
        root.dep_ids.insert(store);
        assert_eq!(offer(&mut ordered, 0).unwrap(), 0);
    }

    #[test]
    fn both_arms_preserve_full_memory() {
        use crate::cpsat_scheduler::alt_groups::{resolve, AltResolution, Optional};
        use crate::kernel_builder::transform::interp;
        for pressure in [false, true] {
            let mut ctx = fixture(false, 1, pressure);
            assert_eq!(offer(&mut ctx, 0).unwrap(), 1);
            let roots = |op: &SsaOp| op.engine == Engine::Store || op.trace_id.is_some();
            let expansion = Expansion::build(&ctx.ops, &ctx.alt_groups, &roots, Some(&ctx.vector_group_lanes)).unwrap();
            let cycles = vec![0; expansion.ops.len()];
            let program = |chosen| {
                let mut present: Vec<_> = expansion
                    .optional
                    .iter()
                    .map(|o| match o {
                        None => true,
                        Some(Optional::Impl { k, .. }) => *k == chosen,
                        Some(Optional::Producer { .. }) => false,
                    })
                    .collect();
                loop {
                    let mut changed = false;
                    for (i, op) in expansion.optional.iter().enumerate() {
                        if let Some(Optional::Producer { readers }) = op {
                            if !present[i] && readers.iter().any(|&r| present[r]) {
                                present[i] = true;
                                changed = true;
                            }
                        }
                    }
                    if !changed {
                        break;
                    }
                }
                let absent_producers = expansion
                    .optional
                    .iter()
                    .enumerate()
                    .filter_map(|(i, o)| (matches!(o, Some(Optional::Producer { .. })) && !present[i]).then_some(i))
                    .collect::<std::collections::BTreeSet<_>>();
                if chosen == 1 && !pressure {
                    assert!(absent_producers.len() >= 3);
                }
                SsaProgram {
                    ops: resolve(
                        &expansion,
                        &cycles,
                        &AltResolution { chosen: vec![chosen], absent_producers, ..Default::default() },
                    )
                    .unwrap(),
                    vreg_def: HashMap::new(),
                    vreg_count: ctx.vreg_count,
                    const_alternatives: Vec::new(),
                    zero_vreg: ctx.zero_vreg,
                    vector_group_lanes: ctx.vector_group_lanes.clone(),
                }
            };
            for seed in [0u32, 1, 0x80000000, u32::MAX] {
                let mut a: Vec<_> = (0..128).map(|i| seed.wrapping_add(i * 7919)).collect();
                let mut b = a.clone();
                interp::run(&program(0), &mut a).unwrap();
                interp::run(&program(1), &mut b).unwrap();
                assert_eq!(a, b);
            }
        }
    }

    #[cfg(feature = "cpsat")]
    #[test]
    fn original_forced_and_open_are_scheduled_on_the_same_expansion() {
        use crate::cpsat_scheduler::alt_groups::Optional;
        use crate::cpsat_scheduler::{
            schedule_ssa_cpsat, ConstChoiceMode, CpsatObjective, CpsatStatus, CpsatTuning, SelectChoiceMode,
            SsaCpsatConfig, SsaCpsatHints,
        };
        use std::io::Write;
        for pressure in [false, true] {
            let mut ctx = fixture(false, 1, pressure);
            assert_eq!(offer(&mut ctx, 0).unwrap(), 1);
            let roots = |op: &SsaOp| op.engine == Engine::Store || op.trace_id.is_some();
            let expansion = Expansion::build(&ctx.ops, &ctx.alt_groups, &roots, Some(&ctx.vector_group_lanes)).unwrap();
            let mut outcomes = Vec::new();
            let mut all_optimal = true;
            for fixed in [Some(0usize), Some(1), None] {
                let choice = fixed.map(|v| vec![v]);
                let result = schedule_ssa_cpsat(
                    &ctx.ops,
                    SsaCpsatConfig {
                        const_choice_mode: ConstChoiceMode::ForceLoad,
                        select_choice_mode: SelectChoiceMode::ForceVselect,
                        enable_valu_shift: false,
                        deterministic_time_limit: Some(2.0),
                        tuning: CpsatTuning {
                            workers: 1,
                            random_seed: Some(0),
                            objective: CpsatObjective::Makespan,
                            ..Default::default()
                        },
                        ..Default::default()
                    },
                    SsaCpsatHints {
                        alt_groups: Some(&ctx.alt_groups),
                        fixed_alt_choices: choice.as_deref(),
                        vector_group_lanes: Some(&ctx.vector_group_lanes),
                        zero_reserved: true,
                        ..Default::default()
                    },
                    None,
                )
                .unwrap();
                let Some(result) = result else {
                    writeln!(
                        std::io::stderr().lock(),
                        "affine-select pressure={pressure} fixed={fixed:?} no incumbent (status unavailable)"
                    )
                    .unwrap();
                    all_optimal = false;
                    continue;
                };
                all_optimal &= result.status == CpsatStatus::Optimal;
                if result.status == CpsatStatus::Optimal {
                    assert_eq!(result.lb_cycles, Some(result.makespan));
                }
                let resolution = result.alt_resolution.as_ref().unwrap();
                let mut slots = HashMap::new();
                let mut peak = HashMap::new();
                for (i, op) in expansion.ops.iter().enumerate() {
                    let present = match &expansion.optional[i] {
                        None => true,
                        Some(Optional::Impl { g, k }) => resolution.chosen[*g] == *k,
                        Some(Optional::Producer { .. }) => !resolution.absent_producers.contains(&i),
                    };
                    if !present || result.eliminated_vbroadcast_ops.contains(&op.id) {
                        continue;
                    }
                    let cycle = result.cycle_assignments[i];
                    assert!(cycle >= 0);
                    let count = slots.entry((cycle, op.engine)).or_insert(0usize);
                    *count += 1;
                    assert!(*count <= op.engine.slot_limit());
                    let high = peak.entry(op.engine).or_insert(0usize);
                    *high = (*high).max(*count);
                }
                writeln!(
                    std::io::stderr().lock(),
                    "affine-select pressure={pressure} fixed={fixed:?} status={:?} objective={} bound={:?} peak={peak:?} stats={:?}",
                    result.status,
                    result.makespan,
                    result.lb_cycles,
                    result.solve_stats
                )
                .unwrap();
                outcomes.push(result.makespan);
            }
            if !pressure {
                assert!(all_optimal && outcomes.len() == 3);
            }
            if all_optimal && outcomes.len() == 3 {
                assert_eq!(outcomes[2], outcomes[0].min(outcomes[1]));
            }
        }
    }
}
