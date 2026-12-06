//! Modular arithmetic checks for a proposed per-lane origin displacement.
//!
//! These checks are only one part of a rewrite certificate: the caller must
//! prove constant values for every allowed encoding, memory safety, operand
//! widths, SSA ownership and all observable effects before applying edits.

#[derive(Clone, Copy, Debug)]
pub(crate) enum Formula {
    Literal { old: u32, new: u32 },
    Copy,
    Add,
    Sub,
    Mul { left: Option<u32>, right: Option<u32> },
    Fma { left: Option<u32>, right: Option<u32> },
    Select,
    Opaque,
}

/// Check that output displacement follows from input displacements mod 2^32.
/// A supplied constant means the caller proved that value in every legal
/// encoding, including any implicit or alternative producers.
pub(crate) fn check(formula: Formula, input: &[u32], output: u32) -> bool {
    let equal = |expected: u32| expected == output;
    match (formula, input) {
        (Formula::Literal { old, new }, []) => equal(new.wrapping_sub(old)),
        (Formula::Copy, [a]) => equal(*a),
        (Formula::Add, [a, b]) => equal(a.wrapping_add(*b)),
        (Formula::Sub, [a, b]) => equal(a.wrapping_sub(*b)),
        (Formula::Mul { left: Some(k), .. }, [a, b]) if *a == 0 => equal(k.wrapping_mul(*b)),
        (Formula::Mul { right: Some(k), .. }, [a, b]) if *b == 0 => equal(k.wrapping_mul(*a)),
        (Formula::Fma { left: Some(k), .. }, [a, b, c]) if *a == 0 => equal(k.wrapping_mul(*b).wrapping_add(*c)),
        (Formula::Fma { right: Some(k), .. }, [a, b, c]) if *b == 0 => equal(k.wrapping_mul(*a).wrapping_add(*c)),
        (Formula::Select, [predicate, a, b]) => *predicate == 0 && a == b && equal(*a),
        (Formula::Opaque, values) => values.iter().all(|v| *v == 0) && output == 0,
        _ => false,
    }
}

#[cfg(test)]
mod tests {
    use super::{check, Formula};

    #[test]
    fn wrap_and_coupled_product() {
        let k = 0x4000_0001u32;
        for d in [0, 1, 7, u32::MAX] {
            assert!(check(Formula::Literal { old: 0, new: d }, &[], d));
            assert!(check(Formula::Mul { left: None, right: Some(k) }, &[d, 0], k.wrapping_mul(d)));
            let product = k.wrapping_mul(d);
            assert!(check(Formula::Add, &[product, product.wrapping_neg()], 0));
            assert!(check(Formula::Sub, &[d, d], 0));
            assert!(check(Formula::Copy, &[d], d));
        }
    }

    #[test]
    fn refuses_unproved_factors_and_changed_predicates() {
        assert!(!check(Formula::Mul { left: None, right: None }, &[7, 0], 0));
        assert!(!check(Formula::Mul { left: None, right: Some(2) }, &[7, 1], 14));
        assert!(!check(Formula::Select, &[1, 7, 7], 7));
        assert!(!check(Formula::Select, &[0, 7, 8], 7));
        assert!(check(Formula::Select, &[0, 7, 7], 7));
        assert!(check(Formula::Fma { left: None, right: Some(2) }, &[7, 0, 3], 17));
        assert!(!check(Formula::Opaque, &[0, 1], 0));
        assert!(check(Formula::Opaque, &[0, 0], 0));
    }
}

/// Per-original-op output word displacements, plus the selected source-lane
/// and literal replacements. The caller must verify memory bounds, ownership,
/// effects, and that `known` contains only all-encoding-proved constants.
#[derive(Clone, Debug, Default)]
pub struct Certificate {
    pub displacements: std::collections::BTreeMap<usize, Vec<u32>>,
    pub selected: std::collections::BTreeMap<usize, usize>,
    pub literals: std::collections::BTreeMap<usize, (i64, i64)>,
}

impl Certificate {
    /// Parse a certificate emitted by the origin planner. Duplicate IDs and
    /// displacements outside the machine-word range are rejected.
    pub fn from_json(payload: &str) -> Result<Self, String> {
        #[derive(serde::Deserialize)]
        struct Wire {
            displacements: Vec<(usize, Vec<u64>)>,
            selected: Vec<(usize, usize)>,
            literals: Vec<(usize, i64, i64)>,
        }
        let wire: Wire = serde_json::from_str(payload).map_err(|e| format!("invalid origin certificate: {e}"))?;
        let mut certificate = Certificate::default();
        for (id, words) in wire.displacements {
            let values = words
                .into_iter()
                .map(|v| u32::try_from(v).map_err(|_| "origin displacement is not a word".to_string()))
                .collect::<Result<Vec<_>, _>>()?;
            if certificate.displacements.insert(id, values).is_some() {
                return Err(format!("duplicate displacement {id}"));
            }
        }
        for (id, lane) in wire.selected {
            if certificate.selected.insert(id, lane).is_some() {
                return Err(format!("duplicate selected load {id}"));
            }
        }
        for (id, old, new) in wire.literals {
            if certificate.literals.insert(id, (old, new)).is_some() {
                return Err(format!("duplicate literal edit {id}"));
            }
        }
        Ok(certificate)
    }
}

/// Verify the full SSA displacement equations without changing the program.
/// Unsupported instructions are accepted only when all their input and output
/// words are unchanged. This does not establish memory safety or op metadata.
pub(crate) fn verify_equations(
    program: &crate::kernel_builder::SsaProgram,
    certificate: &Certificate,
    known: &std::collections::HashMap<crate::types::VReg, u32>,
) -> Result<(), String> {
    use crate::types::{Opcode, Operand, VReg, VLEN};
    use std::collections::{BTreeSet, HashMap};

    let mut words: HashMap<VReg, Vec<u32>> = HashMap::new();
    let mut seen = BTreeSet::new();
    let mut selected = BTreeSet::new();
    let mut literals = BTreeSet::new();
    for op in &program.ops {
        if !seen.insert(op.id) {
            return Err(format!("duplicate op {}", op.id));
        }
        let read = |reg: VReg| -> Vec<u32> {
            if let Some(value) = words.get(&reg) {
                return value.clone();
            }
            if reg.is_vector() {
                if let Some(lanes) = program.vector_group_lanes.get(&reg) {
                    return lanes
                        .iter()
                        .map(|lane| words.get(lane).and_then(|v| v.first()).copied().unwrap_or(0))
                        .collect();
                }
                return vec![0; VLEN];
            }
            vec![0]
        };
        let inputs: Vec<_> = op.srcs.iter().filter_map(Operand::as_vreg).map(read).collect();
        if op.keep_live.iter().flatten().copied().chain(op.delta_vreg).any(|v| read(v).iter().any(|d| *d != 0)) {
            return Err(format!("shifted implicit reader at {}", op.id));
        }
        let output = if let Some(dest) = op.dest {
            let expected = if dest.is_vector() { VLEN } else { 1 };
            let values =
                certificate.displacements.get(&op.id).ok_or_else(|| format!("missing displacement {}", op.id))?;
            if values.len() != expected {
                return Err(format!("wrong displacement width at {}", op.id));
            }
            values.clone()
        } else {
            if certificate.displacements.contains_key(&op.id) {
                return Err(format!("displacement for effect {}", op.id));
            }
            Vec::new()
        };
        if op.live_out && output.iter().any(|d| *d != 0) {
            return Err(format!("shifted live-out at {}", op.id));
        }
        let change = match certificate.literals.get(&op.id) {
            Some(&(old, new)) => {
                if new != (new as i32 as i64) {
                    return Err(format!("literal is not a signed machine word at {}", op.id));
                }
                if !matches!(op.opcode, Opcode::Const | Opcode::ConstChoice | Opcode::AddImm)
                    || !matches!(op.srcs.last(), Some(Operand::Imm(value)) if *value == old)
                {
                    return Err(format!("literal mismatch at {}", op.id));
                }
                literals.insert(op.id);
                (new as u32).wrapping_sub(old as u32)
            }
            None => 0,
        };
        if matches!(op.opcode, Opcode::Store | Opcode::Vstore) {
            if inputs.iter().flatten().any(|d| *d != 0) || change != 0 {
                return Err(format!("shifted store at {}", op.id));
            }
            continue;
        }
        if matches!(op.opcode, Opcode::Load | Opcode::Vload | Opcode::LoadOffset) {
            if inputs.len() != 1 || (op.opcode != Opcode::LoadOffset && inputs[0].len() != 1) {
                return Err(format!("invalid load operands at {}", op.id));
            }
            let address_shift = inputs
                .first()
                .and_then(|v| v.first())
                .copied()
                .ok_or_else(|| format!("missing load address {}", op.id))?;
            let expected = match certificate.selected.get(&op.id) {
                Some(&lane) if op.opcode == Opcode::Vload && lane < VLEN => {
                    selected.insert(op.id);
                    lane as u32
                }
                Some(_) => return Err(format!("invalid selected load {}", op.id)),
                None => 0,
            };
            if address_shift != expected
                || inputs[0].iter().any(|d| *d != expected)
                || output.iter().any(|d| *d != 0)
                || change != 0
            {
                return Err(format!("incorrect load displacement at {}", op.id));
            }
        } else {
            if output.is_empty() && inputs.iter().flatten().any(|d| *d != 0) {
                return Err(format!("shifted effect at {}", op.id));
            }
            let source_regs: Vec<_> = op.srcs.iter().filter_map(Operand::as_vreg).collect();
            for (lane, &out) in output.iter().enumerate() {
                let ins: Vec<_> = inputs.iter().map(|v| v[if v.len() == 1 { 0 } else { lane }]).collect();
                if ins.iter().all(|d| *d == 0) && out == 0 && change == 0 {
                    continue;
                }
                let factor = |i: usize| source_regs.get(i).and_then(|v| known.get(v)).copied();
                let valid = match op.opcode {
                    Opcode::Const | Opcode::ConstChoice => ins.is_empty() && out == change,
                    Opcode::AddImm => ins.len() == 1 && out == ins[0].wrapping_add(change),
                    Opcode::Vbroadcast => check(Formula::Copy, &ins, out),
                    Opcode::Add => check(Formula::Add, &ins, out),
                    Opcode::Sub => check(Formula::Sub, &ins, out),
                    Opcode::Mul => check(Formula::Mul { left: factor(0), right: factor(1) }, &ins, out),
                    Opcode::MultiplyAdd => check(Formula::Fma { left: factor(0), right: factor(1) }, &ins, out),
                    Opcode::Select | Opcode::Vselect => check(Formula::Select, &ins, out),
                    Opcode::SelectChoice => {
                        // Equal arm shifts cancel in the explicit subtraction. A cached
                        // delta is already required to be unchanged. Without either,
                        // the alternate form relies on a zero false arm.
                        (op.delta_vreg.is_some() || op.sub_temp_vreg.is_some()) && check(Formula::Select, &ins, out)
                    }
                    _ => check(Formula::Opaque, &ins, out),
                };
                if !valid {
                    return Err(format!("invalid displacement at {} lane {}", op.id, lane));
                }
            }
        }
        if let Some(dest) = op.dest {
            if dest.is_vector() {
                if let Some(lanes) = program.vector_group_lanes.get(&dest) {
                    if lanes.len() != VLEN {
                        return Err(format!("invalid vector owner at {}", op.id));
                    }
                    for (&lane, &delta) in lanes.iter().zip(&output) {
                        words.insert(lane, vec![delta]);
                    }
                }
            }
            words.insert(dest, output);
        }
    }
    if certificate.displacements.keys().any(|id| !seen.contains(id))
        || selected.len() != certificate.selected.len()
        || literals.len() != certificate.literals.len()
    {
        return Err("certificate contains unknown operations".into());
    }
    Ok(())
}

#[cfg(test)]
mod graph_tests {
    use super::{verify_equations, Certificate};
    use crate::kernel_builder::{SsaEmitContext, SsaProgram};
    use crate::types::Opcode;
    use std::collections::HashMap;

    fn fixture() -> (SsaProgram, usize, usize) {
        let mut emit = SsaEmitContext::new();
        let zero = emit.reserve_zero_vreg();
        let address = emit.emit_const_choice(4);
        let loaded = emit.emit_vload(address);
        let lanes = emit.decompose_vector(loaded);
        emit.emit_store(zero, lanes[7]);
        let literal = emit.ops.iter().find(|op| op.dest == Some(address)).unwrap().id;
        let load = emit.ops.iter().find(|op| op.opcode == Opcode::Vload).unwrap().id;
        (
            SsaProgram {
                ops: emit.ops,
                vreg_def: emit.vreg_def,
                vreg_count: emit.next_vreg_id,
                const_alternatives: emit.const_alternatives,
                zero_vreg: Some(zero),
                vector_group_lanes: emit.vector_group_lanes,
            },
            literal,
            load,
        )
    }

    #[test]
    fn rejects_duplicate_and_out_of_range_json_words() {
        let valid = r#"{"displacements":[[1,[4294967295]]],"selected":[],"literals":[]}"#;
        assert_eq!(Certificate::from_json(valid).unwrap().displacements[&1], vec![u32::MAX]);
        let duplicate = r#"{"displacements":[[1,[0]],[1,[0]]],"selected":[],"literals":[]}"#;
        assert!(Certificate::from_json(duplicate).is_err());
        let invalid = r#"{"displacements":[[1,[4294967296]]],"selected":[],"literals":[]}"#;
        assert!(Certificate::from_json(invalid).is_err());
    }

    #[test]
    fn rejects_shifts_through_a_select_choice_with_no_delta_or_subtraction() {
        let mut emit = SsaEmitContext::new();
        let predicate_word = emit.emit_const_choice(1);
        let true_word = emit.emit_const_choice(7);
        let false_word = emit.emit_const_choice(0);
        let predicate = emit.emit_vbroadcast(predicate_word);
        let true_value = emit.emit_vbroadcast(true_word);
        let false_value = emit.emit_vbroadcast(false_word);
        let result = emit.emit_select_choice(predicate, true_value, false_value);
        let select = emit.ops.last_mut().unwrap();
        assert!(select.delta_vreg.is_none());
        select.needs_subtraction = false;
        let subtraction = select.sub_temp_vreg.take();
        let select_id = select.id;
        let mut program = SsaProgram {
            ops: emit.ops,
            vreg_def: emit.vreg_def,
            vreg_count: emit.next_vreg_id,
            const_alternatives: emit.const_alternatives,
            zero_vreg: emit.zero_vreg,
            vector_group_lanes: emit.vector_group_lanes,
        };
        let mut certificate = Certificate::default();
        for op in &program.ops {
            let Some(dest) = op.dest else { continue };
            let shift = u32::from([true_word, false_word, true_value, false_value, result].contains(&dest));
            certificate.displacements.insert(op.id, vec![shift; if dest.is_vector() { 8 } else { 1 }]);
        }
        certificate.literals.insert(program.vreg_def[&true_word], (7, 8));
        certificate.literals.insert(program.vreg_def[&false_word], (0, 1));
        assert!(verify_equations(&program, &certificate, &HashMap::new())
            .unwrap_err()
            .contains(&format!("invalid displacement at {select_id}")));
        let select = program.ops.last_mut().unwrap();
        select.needs_subtraction = true;
        select.sub_temp_vreg = subtraction;
        verify_equations(&program, &certificate, &HashMap::new()).unwrap();
    }

    #[test]
    fn validates_all_original_ops_and_rejects_mutated_witness() {
        let (program, literal, load) = fixture();
        let mut cert = Certificate::default();
        for op in &program.ops {
            if let Some(dest) = op.dest {
                cert.displacements.insert(op.id, vec![0; if dest.is_vector() { 8 } else { 1 }]);
            }
        }
        cert.displacements.insert(literal, vec![7]);
        cert.literals.insert(literal, (4, 11));
        cert.selected.insert(load, 7);
        verify_equations(&program, &cert, &HashMap::new()).unwrap();
        cert.selected.insert(load, 6);
        assert!(verify_equations(&program, &cert, &HashMap::new()).is_err());
        cert.selected.insert(load, 7);
        cert.literals.insert(literal, (4, 10));
        assert!(verify_equations(&program, &cert, &HashMap::new()).is_err());
        cert.literals.insert(literal, (4, 11));
        cert.displacements.insert(usize::MAX, vec![0]);
        assert!(verify_equations(&program, &cert, &HashMap::new()).is_err());
        cert.displacements.remove(&usize::MAX);
        let mut observed = program;
        let shifted = observed.ops.iter().find(|op| op.id == literal).unwrap().dest.unwrap();
        observed.ops.iter_mut().find(|op| op.opcode == Opcode::Store).unwrap().keep_live = Some(vec![shifted]);
        assert!(verify_equations(&observed, &cert, &HashMap::new()).is_err());
        observed.ops.iter_mut().find(|op| op.opcode == Opcode::Store).unwrap().keep_live = None;
        observed.ops.iter_mut().find(|op| op.id == literal).unwrap().live_out = true;
        assert!(verify_equations(&observed, &cert, &HashMap::new()).is_err());
    }
}
