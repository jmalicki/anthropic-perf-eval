//! Check that scheduler constant encodings preserve the canonical SSA words.

use std::collections::{HashMap, HashSet};

use super::{graph::SsaGraph, values::ValueFacts};
use crate::types::{ConstEncoding, Opcode, VReg, VecConstEncoding};

pub(super) fn known_words(graph: &SsaGraph, zero: Option<VReg>) -> Result<HashMap<VReg, u32>, String> {
    // Prove the ordinary instruction's value first. ConstChoice's immediate
    // is provisional until every alternative and every named supplier agree.
    let facts = ValueFacts::uniform_words(graph, zero);
    let mut known: HashMap<_, _> =
        graph.ops.iter().filter_map(|op| Some((op.dest?, facts.value(graph, op.dest?)? as u32))).collect();
    known.extend(zero.map(|reg| (reg, 0)));
    let mut scalar = HashSet::new();
    let mut vectors = HashSet::new();

    for op in graph.ops {
        if let Some(value) = op.produces_constant {
            let Some(dest) = op.dest else {
                return Err(format!("op {} claims a constant without a destination", op.id));
            };
            if known.get(&dest) != Some(&(value as u32)) {
                return Err(format!("op {} has an unproved constant annotation", op.id));
            }
            if dest.is_scalar() {
                scalar.insert(value);
            } else if op.opcode == Opcode::Vbroadcast {
                vectors.insert(value as u32);
            }
        }
        if op.opcode == Opcode::Vbroadcast {
            if let Some(value) = op.dest.and_then(|dest| known.get(&dest)) {
                vectors.insert(*value);
            }
        }
    }
    for op in graph.ops {
        match (op.opcode, &op.const_alternatives) {
            (Opcode::ConstChoice, Some(options)) if !options.is_empty() => {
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
                        || encoding.dependencies().iter().any(|x| !scalar.contains(x) && !(*x == 0 && zero.is_some()))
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
