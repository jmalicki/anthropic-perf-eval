//! Reuse equal, typed pure expressions in finished, straight-line SSA.
//!
//! Each representative precedes the discarded definition and its consumers.
//! Round barriers guide scheduling but do not change the value of any SSA
//! register. Reusing a value across a barrier can extend its scratch lifetime.
//! R26 checks binary congruence, the commuted binary cases and a broadcast
//! example. The other supported shapes compare all typed operands in order
//! and use the deterministic semantics of the corresponding instruction.

use std::collections::{hash_map::DefaultHasher, HashMap, HashSet};
use std::hash::{Hash, Hasher};

use crate::kernel_builder::SsaProgram;
use crate::types::{Engine, Opcode, Operand, SsaOp, VReg, VRegWidth};

use super::graph::SsaGraph;
use super::report::{counts_of, dce_counts, RuleReport};
use super::surgery::{Finished, Surgery};

#[derive(PartialEq, Eq, Hash)]
struct Expression {
    engine: Engine,
    opcode: Opcode,
    width: VRegWidth,
    srcs: Vec<Operand>,
    constant: Option<i64>,
}

/// Validate the instruction shape independently of the expression key. Loads,
/// stores, scheduler choices and potentially trapping division are excluded.
fn supported(op: &SsaOp, dest: VReg) -> bool {
    if op.mem_loc.is_some()
        || op.trace_id.is_some()
        || op.keep_live.is_some()
        || op.symmetry_hint.is_some()
        || op.const_alternatives.is_some()
        || op.delta_vreg.is_some()
        || op.sub_temp_vreg.is_some()
        || op.select_choice_parent.is_some()
    {
        return false;
    }

    let srcs = op.srcs.as_slice();
    let same_width = |srcs: &[Operand]| {
        srcs.iter()
            .all(|s| s.as_vreg().is_some_and(|v| v.width == dest.width))
    };
    match (op.engine, op.opcode) {
        (
            Engine::Alu | Engine::Valu,
            Opcode::Add
            | Opcode::Sub
            | Opcode::Mul
            | Opcode::And
            | Opcode::Or
            | Opcode::Xor
            | Opcode::Shl
            | Opcode::Shr
            | Opcode::Eq
            | Opcode::Lt,
        ) => dest.is_vector() == (op.engine == Engine::Valu) && srcs.len() == 2 && same_width(srcs),
        (Engine::Valu, Opcode::Vbroadcast) => {
            dest.is_vector() && matches!(srcs, [Operand::VReg(src)] if src.is_scalar())
        }
        (Engine::Valu, Opcode::MultiplyAdd) | (Engine::Flow, Opcode::Vselect) => {
            dest.is_vector() && srcs.len() == 3 && same_width(srcs)
        }
        (Engine::Flow, Opcode::Select) => dest.is_scalar() && srcs.len() == 3 && same_width(srcs),
        (Engine::Flow, Opcode::AddImm) => {
            dest.is_scalar()
                && matches!(srcs, [Operand::VReg(src), Operand::Imm(_)] if src.is_scalar())
        }
        _ => false,
    }
}

#[derive(Clone, Debug, serde::Serialize)]
pub struct PureCseReport {
    /// (Class id, scalar ALU ops removed, representative width in words,
    /// distance in SSA op positions from first definition to last duplicate).
    pub candidates: Vec<(usize, usize, usize, usize)>,
    pub selected: Vec<usize>,
    pub signature: String,
}

struct Class {
    representative: (usize, VReg),
    members: Vec<(usize, VReg)>,
}

fn expression_classes(program: &SsaProgram) -> Vec<Class> {
    let graph = SsaGraph::new(&program.ops, &program.vector_group_lanes);
    let live = graph.live();
    // Removing one of these definitions would leave an implicit alias reader or
    // scheduler temporary pointing to a value the explicit-use rename cannot fix.
    let protected: HashSet<_> = program
        .vector_group_lanes
        .iter()
        .flat_map(|(key, lanes)| std::iter::once(*key).chain(lanes.iter().copied()))
        .chain(program.ops.iter().filter_map(|op| op.sub_temp_vreg))
        .chain(program.zero_vreg)
        .collect();
    let mut representatives = HashMap::new();
    let mut aliases = HashMap::new();
    let mut classes: Vec<Class> = Vec::new();
    for (index, op) in program.ops.iter().enumerate() {
        let Some(dest) = op.dest else { continue };
        if !live[index] || protected.contains(&dest) || !supported(op, dest) {
            continue;
        }
        // Canonicalizing already-reused operands also exposes duplicates farther
        // along the def/use chain in this pass.
        let mut srcs: Vec<_> = op
            .srcs
            .iter()
            .map(|src| match src {
                Operand::VReg(reg) => Operand::VReg(*aliases.get(reg).unwrap_or(reg)),
                Operand::Imm(value) => Operand::Imm(*value),
            })
            .collect();
        if matches!(
            op.opcode,
            Opcode::Add | Opcode::Mul | Opcode::And | Opcode::Or | Opcode::Xor | Opcode::Eq
        ) {
            if let [Operand::VReg(a), Operand::VReg(b)] = srcs.as_slice() {
                if a > b {
                    srcs.swap(0, 1);
                }
            }
        }
        let key = Expression {
            engine: op.engine,
            opcode: op.opcode,
            width: dest.width,
            srcs,
            constant: op.produces_constant,
        };
        let class = *representatives.entry(key).or_insert_with(|| {
            let class = classes.len();
            classes.push(Class {
                representative: (index, dest),
                members: Vec::new(),
            });
            class
        });
        let class = &mut classes[class];
        if class.representative.1 != dest {
            aliases.insert(dest, class.representative.1);
            class.members.push((index, dest));
        }
    }
    classes.retain(|class| !class.members.is_empty());
    classes
}

fn describe(program: &SsaProgram, classes: &[Class]) -> PureCseReport {
    // An explicit mask is valid only for this input SSA, including its vector
    // aliases. Hash in program order and sort inputs with unspecified order.
    let mut shape = DefaultHasher::new();
    "pure-cse/1".hash(&mut shape);
    program.zero_vreg.hash(&mut shape);
    for op in &program.ops {
        op.engine.hash(&mut shape);
        op.opcode.hash(&mut shape);
        op.dest.hash(&mut shape);
        op.srcs.hash(&mut shape);
        op.mem_loc.hash(&mut shape);
        op.produces_constant.hash(&mut shape);
        op.trace_id.hash(&mut shape);
        op.delta_vreg.hash(&mut shape);
        op.keep_live.hash(&mut shape);
    }
    let mut groups: Vec<_> = program.vector_group_lanes.iter().collect();
    groups.sort_unstable_by_key(|(group, _)| **group);
    groups.hash(&mut shape);
    let candidates = classes
        .iter()
        .enumerate()
        .map(|(id, class)| {
            let (first, representative) = class.representative;
            let alu = class
                .members
                .iter()
                .filter(|&&(i, _)| program.ops[i].engine == Engine::Alu)
                .count();
            let last = class.members.last().unwrap().0;
            // Include the class membership, including exclusion decisions, in the signature.
            class.representative.hash(&mut shape);
            class.members.hash(&mut shape);
            (id, alu, representative.size(), last - first)
        })
        .collect();
    PureCseReport {
        candidates,
        selected: Vec::new(),
        signature: format!("pure-cse/1:{:016x}", shape.finish()),
    }
}

pub(crate) fn apply_pure_cse(
    program: SsaProgram,
    mask: Option<&[usize]>,
    signature: Option<&str>,
) -> Result<(SsaProgram, RuleReport, Option<PureCseReport>), String> {
    let mut report = RuleReport {
        rule: "pure-cse",
        ..Default::default()
    };
    if mask.is_none() && signature.is_some() {
        return Err("pure-cse signature requires a class mask".into());
    }
    let requires_matching_input = signature.is_some() || mask.is_some_and(|ids| !ids.is_empty());
    if program
        .ops
        .iter()
        .any(|op| matches!(op.opcode, Opcode::Jump | Opcode::CondJump | Opcode::Halt))
    {
        if requires_matching_input {
            return Err("pure-cse class selection requires straight-line SSA".into());
        }
        report.refused = Some("machine control flow requires a dominance proof".into());
        return Ok((program, report, None));
    }
    if let Err(reason) = Surgery::check(&program) {
        if requires_matching_input {
            return Err(format!("pure-cse class selection refused: {reason}"));
        }
        report.refused = Some(reason);
        return Ok((program, report, None));
    }
    let classes = expression_classes(&program);
    let mut stats = describe(&program, &classes);
    let selected: Vec<_> = match mask {
        None => (0..classes.len()).collect(),
        Some(ids) => {
            if (!ids.is_empty() || signature.is_some())
                && signature != Some(stats.signature.as_str())
            {
                return Err("pure-cse class mask requires the signature of the current SSA".into());
            }
            let mut ids = ids.to_vec();
            ids.sort_unstable();
            if ids.last().is_some_and(|&id| id >= classes.len())
                || ids.windows(2).any(|pair| pair[0] == pair[1])
            {
                return Err("pure-cse class mask has a duplicate or unknown class id".into());
            }
            ids
        }
    };
    if selected.is_empty() {
        return Ok((program, report, Some(stats)));
    }
    let before = dce_counts(&program);
    let mut surgery = Surgery::new(program)?;
    let mut removed_count = 0;
    for &id in &selected {
        let class = &classes[id];
        // Equality is a property of the original SSA. A class stays valid even
        // when equal operands are recomputed in other unselected classes.
        for &(index, old) in &class.members {
            let removed = counts_of([&surgery.ops()[index]])?.map(|n| -n);
            *report
                .site_classes
                .entry(("duplicate", removed))
                .or_default() += 1;
            surgery.replace_uses(old, class.representative.1);
            surgery.remove(index);
            removed_count += 1;
        }
    }
    match surgery.finish_or_refuse()? {
        Finished::Refused(p, reason) => {
            if requires_matching_input {
                return Err(format!("pure-cse class selection refused: {reason}"));
            }
            report.refused = Some(reason);
            report.site_classes.clear();
            Ok((p, report, Some(stats)))
        }
        Finished::Done(p, edits) => {
            report.surgery = edits;
            stats.selected = selected;
            report.sites.insert("duplicate", removed_count);
            match before.and_then(|before| Ok((before, dce_counts(&p)?))) {
                Ok((before, after)) => report.close(&before, &after),
                Err(e) => report.cost_error = Some(e),
            }
            Ok((p, report, Some(stats)))
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::kernel_builder::transform::{interp, tests::clone_program};
    use crate::kernel_builder::SsaEmitContext;
    use crate::types::{MemLocation, MemRegion};

    fn finished(emit: SsaEmitContext) -> SsaProgram {
        SsaProgram {
            ops: emit.ops,
            vreg_def: emit.vreg_def,
            vreg_count: emit.next_vreg_id,
            const_alternatives: emit.const_alternatives,
            zero_vreg: emit.zero_vreg,
            vector_group_lanes: emit.vector_group_lanes,
        }
    }

    fn fixture() -> SsaProgram {
        let mut e = SsaEmitContext::new();
        e.reserve_zero_vreg();
        let address = e.emit_const_choice(6);
        let predicate_address = e.emit_const_choice(5);
        let k = e.emit_const_choice(9);
        e.set_next_mem_loc(MemLocation::word(MemRegion::Header, 6));
        let input = e.emit_load(address);
        let first = e.emit_alu(Opcode::Add, input, k);
        let pred = e.emit_alu(Opcode::Lt, first, k);
        e.set_next_mem_loc(MemLocation::word(MemRegion::Header, 5));
        e.emit_store(predicate_address, pred);
        e.set_next_mem_loc(MemLocation::word(MemRegion::Header, 6));
        e.emit_store(address, first);
        e.emit_barrier();
        let second = e.emit_alu(Opcode::Add, k, input);
        let pred2 = e.emit_alu(Opcode::Lt, second, k);
        e.set_next_mem_loc(MemLocation::word(MemRegion::Header, 5));
        e.emit_store(predicate_address, pred2);
        e.set_next_mem_loc(MemLocation::word(MemRegion::Header, 6));
        e.emit_store(address, second);
        finished(e)
    }

    fn assert_same(p: &SsaProgram, q: &SsaProgram) {
        for x in [0, 3, u32::MAX, u32::MAX - 8, u32::MAX - 9] {
            let mut before = vec![x; 128];
            let mut after = before.clone();
            interp::run(p, &mut before).unwrap();
            interp::run(q, &mut after).unwrap();
            assert_eq!(before, after);
        }
    }

    #[test]
    fn discovers_and_shares_some_classes_across_barriers() {
        let p = fixture();
        let (discovered, report, stats) =
            apply_pure_cse(clone_program(&p), Some(&[]), None).unwrap();
        let stats = stats.unwrap();
        assert_eq!(report.n_sites(), 0);
        assert_eq!(p.ops.len(), discovered.ops.len());
        assert_eq!(stats.candidates.len(), 2);
        assert_eq!(stats.candidates[0].0, 0);
        assert_eq!(stats.candidates[0].1, 1);
        assert_eq!(stats.candidates[0].2, 1);
        assert!(stats.candidates[0].3 > 1);
        assert!(stats.selected.is_empty());

        for (opcode, id) in [(Opcode::Add, 0), (Opcode::Lt, 1)] {
            let (q, report, applied) =
                apply_pure_cse(clone_program(&p), Some(&[id]), Some(&stats.signature)).unwrap();
            let applied = applied.unwrap();
            assert_eq!(report.n_sites(), 1);
            assert_eq!(applied.signature, stats.signature);
            assert_eq!(applied.candidates, stats.candidates);
            assert_eq!(applied.selected, [id]);
            assert_eq!(q.ops.iter().filter(|op| op.opcode == opcode).count(), 1);
            assert_eq!(
                q.ops
                    .iter()
                    .filter(|op| op.opcode == Opcode::Barrier)
                    .count(),
                1
            );
            assert_same(&p, &q);
        }
        let (all, report, applied) = apply_pure_cse(clone_program(&p), None, None).unwrap();
        assert_eq!(applied.unwrap().selected, [0, 1]);
        assert_eq!(report.n_sites(), 2);
        assert_same(&p, &all);
        assert_eq!(apply_pure_cse(all, None, None).unwrap().1.n_sites(), 0);
    }

    #[test]
    fn rejects_stale_and_unknown_selections() {
        let p = fixture();
        for signature in [None, Some("obsolete")] {
            let reason = apply_pure_cse(clone_program(&p), Some(&[0]), signature)
                .err()
                .unwrap();
            assert!(reason.contains("signature"));
        }
        let (_, _, stats) = apply_pure_cse(clone_program(&p), Some(&[]), None).unwrap();
        let stats = stats.unwrap();
        for ids in [&[0, 0][..], &[999][..]] {
            let reason = apply_pure_cse(clone_program(&p), Some(ids), Some(&stats.signature))
                .err()
                .unwrap();
            assert!(reason.contains("duplicate or unknown"));
        }
        let mut different = clone_program(&p);
        different
            .ops
            .iter_mut()
            .find(|op| op.opcode == Opcode::Lt)
            .unwrap()
            .opcode = Opcode::Eq;
        assert!(apply_pure_cse(different, Some(&[0]), Some(&stats.signature)).is_err());
    }

    #[test]
    fn retains_ordered_and_unsupported_ops_and_mutable_reads() {
        let mut e = SsaEmitContext::new();
        e.reserve_zero_vreg();
        let addr = e.emit_const_choice(6);
        let k = e.emit_const_choice(7);
        for reverse in [false, true] {
            e.set_next_mem_loc(MemLocation::word(MemRegion::Header, 6));
            let read = e.emit_load(addr);
            let (a, b) = if reverse { (k, addr) } else { (addr, k) };
            let sub = e.emit_alu(Opcode::Sub, a, b);
            let div = e.emit_alu(Opcode::Div, k, addr);
            for v in [read, sub, div] {
                e.set_next_mem_loc(MemLocation::word(MemRegion::Header, 6));
                e.emit_store(addr, v);
            }
        }
        let p = finished(e);
        let (q, report, _) = apply_pure_cse(clone_program(&p), None, None).unwrap();
        assert_eq!(report.n_sites(), 0);
        assert_eq!(q.ops.len(), p.ops.len());
        let mut branched = p;
        branched.ops.push(SsaOp::new(
            branched.ops.len(),
            Engine::Flow,
            Opcode::Jump,
            None,
            vec![Operand::Imm(0)],
        ));
        assert!(apply_pure_cse(clone_program(&branched), Some(&[]), Some("stale")).is_err());
        let (_, report, stats) = apply_pure_cse(branched, None, None).unwrap();
        assert!(report.refused.unwrap().contains("dominance"));
        assert!(stats.is_none());
    }

    #[test]
    fn shares_commuting_vector_expressions_at_the_same_width() {
        let mut e = SsaEmitContext::new();
        e.reserve_zero_vreg();
        let address = e.emit_const_choice(6);
        let k = e.emit_const_choice(4);
        let (a, b) = (e.emit_vbroadcast(address), e.emit_vbroadcast(k));
        let first = e.emit_valu(Opcode::Eq, a, b);
        let second = e.emit_valu(Opcode::Eq, b, a);
        let scalar = e.emit_alu(Opcode::Eq, address, k);
        for vector in [first, second] {
            e.set_next_mem_loc(MemLocation::block(MemRegion::Values, 0, 8));
            e.emit_vstore(address, vector);
        }
        e.set_next_mem_loc(MemLocation::word(MemRegion::Header, 6));
        e.emit_store(address, scalar);
        let p = finished(e);
        let (q, report, stats) = apply_pure_cse(clone_program(&p), None, None).unwrap();
        assert_eq!(report.n_sites(), 1);
        assert_eq!(stats.unwrap().candidates[0].2, crate::types::VLEN);
        assert_eq!(q.ops.iter().filter(|op| op.opcode == Opcode::Eq).count(), 2);
        assert_same(&p, &q);
    }

    #[test]
    fn shares_exact_nonbinary_expressions_and_preserves_operand_order() {
        let mut e = SsaEmitContext::new();
        e.reserve_zero_vreg();
        let address = e.emit_const_choice(6);
        let limit = e.emit_const_choice(9);
        e.set_next_mem_loc(MemLocation::word(MemRegion::Header, 6));
        let x = e.emit_load(address);
        let cond = e.emit_alu(Opcode::Lt, x, limit);
        let x_vec = e.emit_vbroadcast_force(x);
        let x_repeated = e.emit_vbroadcast_force(x);
        let cond_vec = e.emit_vbroadcast(cond);
        let limit_vec = e.emit_vbroadcast(limit);
        let outputs = [
            x_vec,
            x_repeated,
            e.emit_select(cond, x, limit),
            e.emit_select(cond, x, limit),
            e.emit_select(cond, limit, x),
            e.emit_vselect(cond_vec, x_vec, limit_vec),
            e.emit_vselect(cond_vec, x_repeated, limit_vec),
            e.emit_vselect(cond_vec, limit_vec, x_vec),
            e.emit_fma(x_vec, limit_vec, cond_vec),
            e.emit_fma(x_repeated, limit_vec, cond_vec),
            e.emit_fma(x_vec, cond_vec, limit_vec),
            e.emit_add_imm(x, -5),
            e.emit_add_imm(x, -5),
            e.emit_add_imm(x, 5),
        ];
        for (i, result) in outputs.into_iter().enumerate() {
            let word = (1 + i as i64) * crate::types::VLEN as i64;
            let address = e.emit_const_choice(word);
            e.set_next_mem_loc(MemLocation::block(
                MemRegion::Values,
                word,
                result.size() as u32,
            ));
            if result.is_vector() {
                e.emit_vstore(address, result);
            } else {
                e.emit_store(address, result);
            }
        }

        let p = finished(e);
        let (q, report, _) = apply_pure_cse(clone_program(&p), None, None).unwrap();
        assert_eq!(report.n_sites(), 5);
        for opcode in [
            Opcode::Select,
            Opcode::Vselect,
            Opcode::MultiplyAdd,
            Opcode::AddImm,
        ] {
            assert_eq!(
                q.ops.iter().filter(|op| op.opcode == opcode).count(),
                2,
                "{opcode:?}"
            );
        }
        assert_eq!(
            q.ops
                .iter()
                .filter(|op| op.opcode == Opcode::Vbroadcast)
                .count(),
            3
        );
        assert_same(&p, &q);
    }

    #[test]
    fn retains_alias_definitions_and_traced_ops() {
        let mut e = SsaEmitContext::new();
        e.reserve_zero_vreg();
        let addr = e.emit_const_choice(6);
        let first = e.emit_vbroadcast_force(addr);
        let second = e.emit_vbroadcast_force(addr);
        let lane = e.decompose_vector(second)[0];
        e.set_next_mem_loc(MemLocation::block(MemRegion::Values, 0, 8));
        e.emit_vstore(addr, first);
        e.set_next_mem_loc(MemLocation::word(MemRegion::Header, 6));
        e.emit_store(addr, lane);
        let p = finished(e);
        assert_eq!(apply_pure_cse(p, None, None).unwrap().1.n_sites(), 0);

        let mut traced = fixture();
        for op in traced
            .ops
            .iter_mut()
            .filter(|op| matches!(op.opcode, Opcode::Add | Opcode::Lt))
        {
            op.trace_id = Some(format!("keep_{}", op.id));
        }
        let (q, report, _) = apply_pure_cse(clone_program(&traced), None, None).unwrap();
        assert_eq!(report.n_sites(), 0);
        assert_eq!(q.ops.len(), traced.ops.len());
    }
}
