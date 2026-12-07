//! Rule `vector-constants`: build small lane-uniform constant vectors from a ones vector.
//!
//! `vbroadcast(c)` of a constant needs the scalar `c` first, and at start-up every scalar
//! constant is a LOAD (`const`) or FLOW (`add_imm`) root: two LOAD slots and one FLOW slot a
//! cycle is what keeps the first cycles of a kernel idle.
//! `x == x` is 1 in every lane whatever `x` holds, so `ones = (z == z)` with `z` the reserved
//! zero VReg (scratch word 0; the vector op reads words 0..8 and compares each with itself)
//! has no data dependency and no LOAD/FLOW root. Every constant of `DERIVATIONS` is then one VALU
//! op from `ones` or from earlier ones:
//!
//! ```text
//! 1 = z == z     2 = 1 + 1     3 = 1 + 2      9 = 3 * 3      16 = 2 << 3
//! 19 = 3 + 16    33 = madd(2, 16, 1)          -7 = 2 - 9     -3 = 16 - 19
//! ```
//!
//! all modulo 2^32 (a `const` holds `value mod 2^32`, so they equal the loaded constants). The
//! rule replaces every live `vbroadcast` of a `ConstChoice`/`Const` with one of these values by
//! the derived vector, building only what is needed, right before the first such broadcast.
//! Same VALU count when every value of a chain is itself broadcast in the program; the scalar
//! constants die (dead code elimination) where nothing else reads them.
//!
//! Proof obligations: the identities above (`verification/rewrites.py`, R32-vector-constants), `x == x` = 1 lane-wise (the dataflow checker folds `a == a` to 1), dataflow
//! replay of the emitted kernel.

use std::collections::{BTreeMap, HashMap, HashSet};

use crate::kernel_builder::SsaProgram;
use crate::types::{Engine, Opcode, Operand, SsaOp, VReg};

use super::graph::SsaGraph;
use super::report::{counts_of, dce_counts, sub, RuleReport};
use super::surgery::{Finished, Stamp, Surgery};

/// Rule name (`--transform vector-constants`).
pub const VECTOR_CONSTANTS_RULE: &str = "vector-constants";

const M: i64 = 1 << 32;

/// The derivable values (as 32-bit words) and their derivation: opcode and operand values.
/// Order is a topological order of the derivations.
const DERIVATIONS: [(i64, Opcode, &[i64]); 9] = [
    (1, Opcode::Eq, &[]),
    (2, Opcode::Add, &[1, 1]),
    (3, Opcode::Add, &[1, 2]),
    (9, Opcode::Mul, &[3, 3]),
    (16, Opcode::Shl, &[2, 3]),
    (19, Opcode::Add, &[3, 16]),
    (33, Opcode::MultiplyAdd, &[2, 16, 1]),
    (M - 7, Opcode::Sub, &[2, 9]),
    (M - 3, Opcode::Sub, &[16, 19]),
];

fn word(v: i64) -> i64 {
    v.rem_euclid(M)
}

fn derivation(value: i64) -> Option<(Opcode, &'static [i64])> {
    DERIVATIONS.iter().find(|(v, _, _)| *v == value).map(|&(_, op, srcs)| (op, srcs))
}

/// Values `value` needs (itself included), in derivation order.
fn closure(values: &[i64]) -> Vec<i64> {
    let mut need = std::collections::BTreeSet::new();
    let mut stack: Vec<i64> = values.to_vec();
    while let Some(v) = stack.pop() {
        if need.insert(v) {
            stack.extend(derivation(v).expect("derivable value").1.iter().copied());
        }
    }
    DERIVATIONS.iter().map(|d| d.0).filter(|v| need.contains(v)).collect()
}

/// Apply the rule.
///
/// # Arguments
/// * `program` - The finished SSA program (before dependencies are computed).
///
/// # Returns
/// The rewritten program and the report; the program is unchanged when no broadcast matches,
/// when it has no zero VReg, or when the surgery refuses.
pub(crate) fn apply_vector_constants(program: SsaProgram) -> Result<(SsaProgram, RuleReport), String> {
    let mut report = RuleReport { rule: VECTOR_CONSTANTS_RULE, ..Default::default() };
    let Some(zero) = program.zero_vreg else {
        report.refused = Some("no reserved zero VReg to compare with itself".into());
        return Ok((program, report));
    };
    if let Err(reason) = Surgery::check(&program) {
        report.refused = Some(reason);
        return Ok((program, report));
    }
    let graph = SsaGraph::new(&program.ops, &program.vector_group_lanes);
    let live = graph.live();
    // The constant value of each scalar a ConstChoice / Const defines.
    let constant: BTreeMap<VReg, i64> = program
        .ops
        .iter()
        .filter(|op| matches!(op.opcode, Opcode::ConstChoice | Opcode::Const))
        .filter_map(|op| Some((op.dest?, word(op.produces_constant.or_else(|| op.srcs.first()?.as_imm())?))))
        .collect();
    // Matched broadcasts: (op index, value).
    let sites: Vec<(usize, i64)> = program
        .ops
        .iter()
        .enumerate()
        .filter(|&(i, op)| {
            live[i]
                && op.opcode == Opcode::Vbroadcast
                && op.keep_live.is_none()
                && op.trace_id.is_none()
                && op.dest.is_some_and(|d| !program.vector_group_lanes.contains_key(&d))
        })
        .filter_map(|(i, op)| {
            let v = *constant.get(&op.srcs.first()?.as_vreg()?)?;
            derivation(v).map(|_| (i, v))
        })
        .collect();
    if sites.is_empty() {
        return Ok((program, report));
    }
    let before = dce_counts(&program);
    let anchor = sites[0].0;
    let mut surgery = Surgery::new(program)?;
    let stamp = Stamp::of(&surgery.ops()[anchor]);
    let values: Vec<i64> = sites.iter().map(|&(_, v)| v).collect();
    let mut built: BTreeMap<i64, VReg> = BTreeMap::new();
    let mut new_ops = Vec::new();
    for v in closure(&values) {
        let (opcode, srcs) = derivation(v).unwrap();
        let operands: Vec<Operand> = if opcode == Opcode::Eq {
            // ones = z == z: reads scratch words 0..8 and compares each with itself.
            vec![Operand::VReg(zero), Operand::VReg(zero)]
        } else {
            srcs.iter().map(|s| Operand::VReg(built[s])).collect()
        };
        let dest = surgery.fresh(true);
        let op = SsaOp::new(0, Engine::Valu, opcode, Some(dest), operands);
        new_ops.push(op.clone());
        surgery.insert_before(anchor, op, &stamp);
        built.insert(v, dest);
    }
    let removed: Vec<&SsaOp> = sites.iter().map(|&(i, _)| &surgery.ops()[i]).collect();
    let delta = sub(&counts_of(new_ops.iter())?, &counts_of(removed)?);
    *report.site_classes.entry(("broadcasts", delta)).or_default() += 1;
    for &(i, v) in &sites {
        let dest = surgery.ops()[i].dest.expect("broadcast has a result");
        surgery.remove(i);
        surgery.replace_uses(dest, built[&v]);
    }
    match surgery.finish_or_refuse()? {
        Finished::Refused(p, why) => {
            report.refused = Some(why);
            report.site_classes.clear();
            Ok((p, report))
        }
        Finished::Done(p, edits) => {
            report.surgery = edits;
            report.sites.insert("broadcast", sites.len());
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

    /// Every derivation evaluates to its value modulo 2^32, operands from earlier rows.
    #[test]
    fn derivations_evaluate_to_their_values() {
        let mut val: BTreeMap<i64, i64> = BTreeMap::new();
        for &(v, op, srcs) in DERIVATIONS.iter() {
            let a: Vec<i64> = srcs.iter().map(|s| val[s]).collect();
            let got = match op {
                Opcode::Eq => 1,
                Opcode::Add => a[0] + a[1],
                Opcode::Sub => a[0] - a[1],
                Opcode::Mul => a[0] * a[1],
                Opcode::Shl => a[0] << a[1],
                Opcode::MultiplyAdd => a[0] * a[1] + a[2],
                _ => unreachable!(),
            };
            assert_eq!(word(got), v, "derivation of {}", v);
            val.insert(v, word(got));
        }
    }

    #[test]
    fn closure_is_ordered_and_complete() {
        assert_eq!(closure(&[M - 3]), vec![1, 2, 3, 16, 19, M - 3]);
        assert_eq!(closure(&[33]), vec![1, 2, 3, 16, 33]);
        assert_eq!(closure(&[1]), vec![1]);
    }
}

/// Return broadcasts whose typed, unique scalar supplier has the same value
/// under every encoding. Exclude assembled registers from both ends of a
/// broadcast: the scalar and the full vector must have one actual definition.
pub(crate) fn broadcast_literals(
    ops: &[SsaOp],
    lanes: &HashMap<VReg, Vec<VReg>>,
    zero_reserved: bool,
) -> BTreeMap<usize, (usize, i64)> {
    let graph = SsaGraph::new(ops, lanes);
    let aliases: HashSet<_> =
        lanes.iter().flat_map(|(v, members)| std::iter::once(v).chain(members)).copied().collect();
    let (known, _) = super::values::safe_literals(&graph, zero_reserved, &HashSet::new());
    ops.iter()
        .enumerate()
        .filter_map(|(idx, op)| {
            let [Operand::VReg(scalar)] = op.srcs.as_slice() else { return None };
            let dest = op.dest?;
            if op.engine != Engine::Valu
                || op.opcode != Opcode::Vbroadcast
                || !dest.is_vector()
                || !scalar.is_scalar()
                || graph.is_redefined(dest)
                || aliases.contains(&dest)
                || aliases.contains(scalar)
                || op.keep_live.is_some()
                || op.trace_id.is_some()
                || op.mem_loc.is_some()
                || !op.vselect_only_deps.is_empty()
                || !op.fma_only_deps.is_empty()
            {
                return None;
            }
            Some((idx, (graph.def_index(*scalar)?, i64::from(*known.get(scalar)?))))
        })
        .collect()
}

pub(crate) fn encoding_of(value: i64) -> Option<crate::types::VecConstEncoding> {
    use crate::types::VecConstEncoding;
    let (opcode, inputs) = derivation(value)?;
    Some(if opcode == Opcode::Eq {
        VecConstEncoding::Ones
    } else {
        VecConstEncoding::Derive { opcode, operands: inputs.to_vec() }
    })
}

/// Rule name of the choice form (`--transform vector-constants-choice`).
pub const VECTOR_CONSTANTS_CHOICE_RULE: &str = "vector-constants-choice";

/// Offer, instead of applying, the derivations of `vector-constants`: every live broadcast of a
/// value in the table gets `SsaOp::vector_const_alternatives` = `[Broadcast, Ones]` for 1, or
/// `[Broadcast, Derive(op, operand values)]` when every operand value is itself a live broadcast
/// of the program (so its producer exists whatever is chosen). No op changes: the scheduler
/// chooses per constant (CP-SAT; the greedy and, until that model lands, everything takes
/// `Broadcast`, so the emitted kernel is the one without this rule).
pub(crate) fn apply_vector_constant_offers(mut program: SsaProgram) -> Result<(SsaProgram, RuleReport), String> {
    use crate::types::VecConstEncoding;
    let mut report = RuleReport { rule: VECTOR_CONSTANTS_CHOICE_RULE, ..Default::default() };
    if program.zero_vreg.is_none() {
        report.refused = Some("no reserved zero VReg to compare with itself".into());
        return Ok((program, report));
    }
    let graph = SsaGraph::new(&program.ops, &program.vector_group_lanes);
    let live = graph.live();
    let zero_reserved = program.zero_vreg.is_some_and(|zero| {
        zero.is_scalar()
            && graph.def_index(zero).is_none()
            && !program.vector_group_lanes.iter().any(|(vector, lanes)| *vector == zero || lanes.contains(&zero))
    });
    if !zero_reserved {
        return Ok((program, report));
    }
    let sites: Vec<_> = broadcast_literals(&program.ops, &program.vector_group_lanes, zero_reserved)
        .into_iter()
        .filter(|(idx, (_, value))| live[*idx] && derivation(*value).is_some())
        .map(|(idx, (_, value))| (idx, value))
        .collect();
    let present: std::collections::BTreeSet<i64> = sites.iter().map(|&(_, v)| v).collect();
    let mut offered = 0;
    for &(i, v) in &sites {
        let alt = encoding_of(v).filter(|encoding| match encoding {
            VecConstEncoding::Derive { operands, .. } => operands.iter().all(|s| present.contains(s)),
            _ => true,
        });
        if let Some(alt) = alt {
            program.ops[i].vector_const_alternatives = Some(vec![VecConstEncoding::Broadcast, alt]);
            offered += 1;
        }
    }
    report.sites.insert("offer", offered);
    Ok((program, report))
}
