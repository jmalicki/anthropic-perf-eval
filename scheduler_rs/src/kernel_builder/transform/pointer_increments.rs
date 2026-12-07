//! Rebase constant-offset addresses on earlier addresses of the same pointer.
//!
//! `d = B + K` (an `Add` whose operands are a pointer `B`, i.e. not a known constant, and a
//! known constant `K > 0`, `K` a multiple of 8) becomes `d = d' + p` where `d' = B + (K - p)`
//! is an earlier add of the same `B` in program order and `p` is the largest power of two
//! (at least 8) for which that address exists. The offset literals other than the powers of
//! two lose their readers; `K - p = 0` sites (`B + p`) are left alone. The 880 builds its
//! value pointers by such increments. Value: `(B + (K - p)) + p = B + K` mod 2^32, the
//! identity `R35-pointer-increment` (verification/rewrites.py).
//!
//! Motivation (docs/research/endpoint-fill.md, section 7): the executed startup/8 fragment
//! is LOAD-bound on the offset literals `8 g`; with them replaced it matches the 880.
//! The chains are at most log2(K / 8) + 1 adds deep.
//!
//! An optional site limit chooses the first eligible scalar Values addresses for FLOW
//! `add_imm B, K` instead. Both instructions add the same u32 operands modulo 2^32.
//! It removes the dependency on a materialized literal without extending a rebase chain.

use std::collections::{BTreeMap, BTreeSet, HashSet};

use crate::kernel_builder::SsaProgram;
use crate::types::{Engine, MemRegion, Opcode, Operand, VReg};

use super::graph::SsaGraph;
use super::report::{counts_of, dce_counts, sub, RuleReport};
use super::surgery::{Finished, Stamp, Surgery};
use super::values::{safe_literals, shadowed_named_suppliers, MemoryLayout, ValueFacts};

const MIN_STEP: i64 = 8;

/// (index, base VReg, offset) of every eligible add, in program order.
fn sites(program: &SsaProgram, graph: &SsaGraph, facts: &ValueFacts) -> Vec<(usize, VReg, i64)> {
    let grouped: BTreeSet<VReg> = program.vector_group_lanes.values().flatten().copied().collect();
    let mut out = Vec::new();
    for (i, op) in program.ops.iter().enumerate() {
        if op.engine != Engine::Alu
            || op.opcode != Opcode::Add
            || op.srcs.len() != 2
            || op.keep_live.is_some()
            || op.trace_id.is_some()
        {
            continue;
        }
        let Some(dest) = op.dest.filter(|d| d.is_scalar() && !grouped.contains(d)) else { continue };
        if graph.is_redefined(dest) {
            continue;
        }
        let (Some(a), Some(b)) = (op.srcs[0].as_vreg(), op.srcs[1].as_vreg()) else { continue };
        for (base, k) in [(a, b), (b, a)] {
            if facts.value(graph, base).is_some() {
                continue;
            }
            if let Some(k) = facts.value(graph, k) {
                if k > 0 && k % MIN_STEP == 0 && k < (1 << 20) {
                    out.push((i, base, k));
                    break;
                }
            }
        }
    }
    out
}

pub(crate) fn apply_pointer_increments(
    program: SsaProgram,
    layout: MemoryLayout,
    immediate_limit: usize,
) -> Result<(SsaProgram, RuleReport), String> {
    let mut report = RuleReport { rule: "pointer-increments", ..Default::default() };
    if program.ops.iter().any(|op| matches!(op.opcode, Opcode::Jump | Opcode::CondJump)) {
        report.refused = Some("control flow requires a dominance proof".into());
        return Ok((program, report));
    }
    if let Err(reason) = Surgery::check(&program) {
        report.refused = Some(reason);
        return Ok((program, report));
    }
    if immediate_limit > 0
        && program.ops.iter().any(|op| !op.vselect_only_deps.is_empty() || !op.fma_only_deps.is_empty())
    {
        report.refused = Some("pointer immediates cannot preserve conditional dependencies".into());
        return Ok((program, report));
    }
    let (found, direct, certified_steps, named_suppliers) = {
        let graph = SsaGraph::new(&program.ops, &program.vector_group_lanes);
        let facts = ValueFacts::compute(&graph, program.zero_vreg, &layout, &[]);
        let mut found = sites(&program, &graph, &facts);
        let mut named_suppliers = HashSet::new();
        let certified_steps = (immediate_limit > 0).then(|| {
            let reserved_zero = program.zero_vreg.is_some_and(|zero| {
                zero.is_scalar()
                    && graph.def_index(zero).is_none()
                    && graph.element_of(zero).is_none()
                    && graph.group_lanes(zero).is_none()
            });
            let (literals, named) = safe_literals(&graph, reserved_zero, &HashSet::new());
            named_suppliers = shadowed_named_suppliers(&program.ops, &named);
            // Both the direct immediate and any earlier address it supplies to
            // the increment chain need certified, effect-free offset words.
            found.retain(|&(index, base, offset)| {
                base.is_scalar()
                    && program.ops[index]
                        .srcs
                        .iter()
                        .filter_map(Operand::as_vreg)
                        .any(|v| v != base && literals.get(&v).copied() == Some(offset as u32))
            });
            // A nominal step supplier may have a false encoding even when the
            // original two offsets were certified. Find the first actual word.
            program
                .ops
                .iter()
                .enumerate()
                .rev()
                .filter_map(|(i, op)| {
                    let value = op.dest?;
                    Some((i64::from(*literals.get(&value)?), (i, value)))
                })
                .collect::<BTreeMap<_, _>>()
        });

        let direct: BTreeMap<_, _> = found
            .iter()
            .filter(|&&(i, base, _)| {
                base.is_scalar()
                    && graph.readers(i).iter().any(|&reader| {
                        let op = &program.ops[reader];
                        op.srcs.first().and_then(Operand::as_vreg) == program.ops[i].dest
                            && op.mem_loc.is_some_and(|loc| loc.region == MemRegion::Values)
                            && matches!(op.opcode, Opcode::Vload | Opcode::Vstore)
                    })
            })
            .take(immediate_limit)
            .map(|&(i, base, offset)| (i, (base, offset)))
            .collect();
        (found, direct, certified_steps, named_suppliers)
    };
    // Per base: offset -> first add computing it.
    let mut by_base: BTreeMap<VReg, BTreeMap<i64, usize>> = BTreeMap::new();
    for &(i, base, k) in &found {
        by_base.entry(base).or_default().entry(k).or_insert(i);
    }
    let mut plan = Vec::new(); // (index, earlier add, step)
    for offs in by_base.values() {
        for (&k, &i) in offs {
            let mut p = 1i64 << (63 - (k as u64).leading_zeros());
            while p >= MIN_STEP && !offs.contains_key(&(k - p)) && k != p {
                p >>= 1;
            }
            if p < MIN_STEP || k == p {
                continue;
            }
            let prev = offs[&(k - p)];
            if prev < i
                && !direct.contains_key(&i)
                && certified_steps.as_ref().is_none_or(|steps| steps.get(&p).is_some_and(|&(at, _)| at < i))
            {
                plan.push((i, prev, p));
            }
        }
    }
    if plan.is_empty() && direct.is_empty() {
        return Ok((program, report));
    }
    let before = dce_counts(&program);
    let mut surgery = Surgery::new(program)?;
    for &(i, prev, p) in &plan {
        let op = surgery.ops()[i].clone();
        let stamp = Stamp::of(&op);
        let step = match &certified_steps {
            Some(steps) => steps[&p].1,
            None => surgery.constant(p, prev, &stamp),
        };
        let earlier = surgery.ops()[prev].dest.expect("matched add has a result");
        let mut new = op.clone();
        new.srcs = vec![Operand::VReg(earlier), Operand::VReg(step)];
        surgery.insert_before(i, new, &stamp);
        surgery.remove(i);
    }
    for (&i, &(base, offset)) in &direct {
        let old = &surgery.ops()[i];
        let stamp = Stamp::of(old);
        let mut new = old.clone();
        new.engine = Engine::Flow;
        new.opcode = Opcode::AddImm;
        new.srcs = vec![Operand::VReg(base), Operand::Imm(offset)];
        let delta = sub(&counts_of([&new])?, &counts_of([old])?);
        *report.site_classes.entry(("values-pointer-immediate", delta)).or_default() += 1;
        surgery.insert_before(i, new, &stamp);
        surgery.remove(i);
    }
    if !direct.is_empty() {
        report.sites.insert("values-pointer-immediate", direct.len());
    }
    if !plan.is_empty() {
        report.sites.insert("pointer-increment", plan.len());
    }
    match surgery.finish_protecting(|op| named_suppliers.contains(&op.id))? {
        Finished::Refused(p, why) => {
            report.refused = Some(why);
            report.site_classes.clear();
            report.sites.clear();
            Ok((p, report))
        }
        Finished::Done(p, edits) => {
            report.surgery = edits;
            report.add_facts(&[layout.fact()]);
            match before.and_then(|before| Ok((before, dce_counts(&p)?))) {
                Ok((before, after)) => report.close(&before, &after),
                Err(e) => report.cost_error = Some(e),
            }
            Ok((p, report))
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::kernel_builder::config::TransformKind;
    use crate::kernel_builder::pipeline::passes::transform::apply_transform;
    use crate::kernel_builder::transform::{interp, tests::clone_program};
    use crate::kernel_builder::SsaEmitContext;
    use crate::types::{MemLocation, MemRegion, VLEN};

    fn fixture(groups: i64) -> SsaProgram {
        let mut emit = SsaEmitContext::new();
        emit.reserve_zero_vreg();
        let word = emit.emit_const_choice(6);
        emit.set_next_mem_loc(MemLocation::word(MemRegion::Header, 6));
        let values = emit.emit_load(word);
        let mut loaded = Vec::new();
        for g in 0..groups {
            let off = emit.emit_const_choice(8 * g);
            let addr = emit.emit_alu(Opcode::Add, values, off);
            emit.set_next_mem_loc(MemLocation::block(MemRegion::Values, 8 * g, VLEN as u32));
            loaded.push((addr, emit.emit_vload(addr)));
        }
        for (g, (addr, v)) in loaded.into_iter().enumerate() {
            let w = emit.emit_valu(Opcode::Add, v, v);
            emit.set_next_mem_loc(MemLocation::block(MemRegion::Values, 8 * g as i64, VLEN as u32));
            emit.emit_vstore(addr, w);
        }
        SsaProgram {
            ops: emit.ops,
            vreg_def: emit.vreg_def,
            vreg_count: emit.next_vreg_id,
            const_alternatives: emit.const_alternatives,
            zero_vreg: emit.zero_vreg,
            vector_group_lanes: emit.vector_group_lanes,
        }
    }

    #[test]
    fn lowers_only_the_first_two_values_addresses_to_flow_immediates() {
        let before = fixture(8);
        let (after, report) = apply_pointer_increments(clone_program(&before), MemoryLayout::problem(64), 2).unwrap();
        assert_eq!(report.sites["values-pointer-immediate"], 2);
        let immediates: Vec<_> = after
            .ops
            .iter()
            .filter(|op| op.engine == Engine::Flow && op.opcode == Opcode::AddImm)
            .map(|op| op.srcs[1].clone())
            .collect();
        assert_eq!(immediates, [Operand::Imm(8), Operand::Imm(16)]);
        for header in [7usize, 8] {
            let mut actual: Vec<u32> = (0..header + 128).map(|i| 3 * i as u32 + 1).collect();
            actual[6] = header as u32 + 40;
            let mut expected = actual.clone();
            interp::run(&before, &mut expected).unwrap();
            interp::run(&after, &mut actual).unwrap();
            assert_eq!(actual, expected);
        }
    }

    #[test]
    fn a_certified_step_can_follow_the_earlier_address() {
        let before = fixture(6);
        let literal = |word| before.ops.iter().find(|op| op.produces_constant == Some(word)).unwrap().dest.unwrap();
        let step = literal(32);
        let address_using = |offset| {
            before
                .ops
                .iter()
                .find(|op| op.opcode == Opcode::Add && op.reads().any(|v| v == offset))
                .unwrap()
                .dest
                .unwrap()
        };
        let earlier = address_using(literal(8));
        let target = address_using(literal(40));
        let (after, _) = apply_pointer_increments(before, MemoryLayout::problem(48), 1).unwrap();
        let rewritten = after.ops.iter().find(|op| op.dest == Some(target)).unwrap();
        assert_eq!(rewritten.srcs, [Operand::VReg(earlier), Operand::VReg(step)]);
    }

    #[test]
    fn immediate_requires_every_literal_encoding_to_match() {
        use crate::types::ConstEncoding;
        let mut before = fixture(4);
        for word in [8, 16, 24] {
            let literal = before.ops.iter_mut().find(|op| op.produces_constant == Some(word)).unwrap();
            let value = if word == 8 { 9 } else { word };
            literal.const_alternatives = Some(vec![ConstEncoding::Load, ConstEncoding::AddImm { value }]);
        }
        let literal = |word| before.ops.iter().find(|op| op.produces_constant == Some(word)).unwrap().dest.unwrap();
        let bad_word = literal(8);
        let original_offset = literal(24);
        // The first certified immediate uses 16. The 24-word address could
        // otherwise be rebased on that address using the forged step of 8.
        let (after, _) = apply_pointer_increments(before, MemoryLayout::problem(32), 1).unwrap();
        assert!(after.ops.iter().any(|op| op.opcode == Opcode::Add && op.reads().any(|v| v == original_offset)));
        assert!(after.ops.iter().any(|op| op.opcode == Opcode::Add && op.reads().any(|v| v == bad_word)));
        assert!(!after.ops.iter().any(|op| op.opcode == Opcode::AddImm && op.srcs[1] == Operand::Imm(8)));
    }

    #[test]
    fn immediate_does_not_replace_an_offset_that_can_fault() {
        let mut emit = SsaEmitContext::new();
        let zero = emit.reserve_zero_vreg();
        let input = emit.emit_load(zero);
        let one = emit.emit_const_choice(1);
        let divide = emit.emit_alu(Opcode::Div, one, input);
        let masked = emit.emit_alu(Opcode::And, divide, zero);
        let eight = emit.emit_const_choice(8);
        let offset = emit.emit_alu(Opcode::Add, masked, eight);
        let word = emit.emit_const_choice(6);
        emit.set_next_mem_loc(MemLocation::word(MemRegion::Header, 6));
        let values = emit.emit_load(word);
        let address = emit.emit_alu(Opcode::Add, values, offset);
        let loc = MemLocation::block(MemRegion::Values, 8, VLEN as u32);
        emit.set_next_mem_loc(loc);
        let vector = emit.emit_vload(address);
        emit.set_next_mem_loc(loc);
        emit.emit_vstore(address, vector);
        let before = SsaProgram {
            ops: emit.ops,
            vreg_def: emit.vreg_def,
            vreg_count: emit.next_vreg_id,
            const_alternatives: emit.const_alternatives,
            zero_vreg: emit.zero_vreg,
            vector_group_lanes: emit.vector_group_lanes,
        };
        let (after, report) = apply_pointer_increments(before, MemoryLayout::problem(16), 1).unwrap();
        assert!(!report.sites.contains_key("values-pointer-immediate"));
        assert!(after.ops.iter().any(|op| op.opcode == Opcode::Div));
    }

    #[test]
    fn rebases_offsets_on_power_of_two_steps_and_keeps_memory() {
        let before = fixture(8);
        let kind = TransformKind::from_str("pointer-increments").unwrap();
        let (after, outcome) = apply_transform(clone_program(&before), kind, Some(64)).unwrap();
        // Offsets 24, 40, 48, 56 are rebased (8, 16, 32 are base + power of two).
        assert_eq!(outcome.sites, 4);
        let consts: BTreeSet<i64> = after.ops.iter().filter_map(|o| o.produces_constant).collect();
        for k in [24, 40, 48, 56] {
            assert!(!consts.contains(&k), "literal {k} should be dead");
        }
        for header in [7usize, 8] {
            let mut actual: Vec<u32> = (0..header + 128).map(|i| 3 * i as u32 + 1).collect();
            actual[6] = header as u32 + 40;
            let mut expected = actual.clone();
            interp::run(&before, &mut expected).unwrap();
            interp::run(&after, &mut actual).unwrap();
            assert_eq!(actual, expected);
        }
        let (_, again) = apply_transform(clone_program(&after), kind, Some(64)).unwrap();
        assert_eq!(again.sites, 0, "idempotent");
    }
}
