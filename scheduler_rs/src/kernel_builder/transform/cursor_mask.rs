//! Factor a paged cursor plus a selected bias into a selected mask applied directly
//! to its original cursor. All facts are universal over lanes and both select arms.
use std::collections::{BTreeSet, HashMap, HashSet};

use super::graph::SsaGraph;
use crate::cpsat_scheduler::alt_groups::{AltGroup, AltImpl};
use crate::types::{ConstEncoding, Engine, Opcode, Operand, SsaOp, VReg};

const MAX_ROWS: usize = 64;
type Domain = BTreeSet<u32>;

fn submasks(bits: u32) -> Option<Domain> {
    if bits.count_ones() > 6 {
        return None;
    }
    let mut result = Domain::new();
    let mut x = bits;
    loop {
        result.insert(x);
        if x == 0 {
            return Some(result);
        }
        x = x.wrapping_sub(1) & bits;
    }
}

fn domain(op: &SsaOp, sets: &HashMap<VReg, Domain>, known: &impl Fn(VReg) -> Option<u32>) -> Option<Domain> {
    let regs: Vec<_> = op.srcs.iter().map(Operand::as_vreg).collect::<Option<_>>()?;
    let mut out = Domain::new();
    match (op.opcode, regs.as_slice()) {
        (Opcode::Vbroadcast, [v]) => return sets.get(v).cloned(),
        (Opcode::Vselect | Opcode::Select, [_, a, b]) => {
            out.extend(sets.get(a)?);
            out.extend(sets.get(b)?);
        }
        (Opcode::MultiplyAdd, [a, b, c]) => {
            for x in sets.get(a)? {
                for y in sets.get(b)? {
                    for z in sets.get(c)? {
                        out.insert(x.wrapping_mul(*y).wrapping_add(*z));
                        if out.len() > MAX_ROWS {
                            return None;
                        }
                    }
                }
            }
        }
        (code @ (Opcode::And | Opcode::Or | Opcode::Add | Opcode::Sub | Opcode::Mul), [a, b]) => {
            if let (Some(aa), Some(bb)) = (sets.get(a), sets.get(b)) {
                for x in aa {
                    for y in bb {
                        out.insert(match code {
                            Opcode::And => x & y,
                            Opcode::Or => x | y,
                            Opcode::Add => x.wrapping_add(*y),
                            Opcode::Sub => x.wrapping_sub(*y),
                            _ => x.wrapping_mul(*y),
                        });
                        if out.len() > MAX_ROWS {
                            return None;
                        }
                    }
                }
            } else {
                let k = known(*a).or_else(|| known(*b))?;
                return match code {
                    Opcode::And => submasks(k),
                    Opcode::Or => Some(submasks(!k)?.into_iter().map(|v| k | v).collect()),
                    _ => None,
                };
            }
        }
        _ => return None,
    }
    (out.len() <= MAX_ROWS).then_some(out)
}

fn fit(rows: &Domain, page: u32, biases: [u32; 2]) -> Option<(Opcode, [u32; 2])> {
    for code in [Opcode::Or, Opcode::And] {
        let masks = biases.map(|bias| {
            rows.iter().fold(if code == Opcode::Or { 0 } else { u32::MAX }, |m, &x| {
                let y = (x & page).wrapping_add(bias);
                if code == Opcode::Or {
                    m | (y & !x)
                } else {
                    m & !(x & !y)
                }
            })
        });
        if rows.iter().all(|&x| {
            biases.iter().zip(masks).all(|(&bias, mask)| {
                let result = if code == Opcode::Or { x | mask } else { x & mask };
                result == (x & page).wrapping_add(bias)
            })
        }) {
            return Some((code, masks));
        }
    }
    None
}

/// ConstChoice dependencies name scalar producers by value, so only accept an
/// earlier, unambiguous, already-proved supplier for every derived operand.
fn literal(op: &SsaOp, zero: Option<VReg>, named: &HashSet<i64>) -> Option<u32> {
    let [Operand::Imm(n)] = op.srcs.as_slice() else { return None };
    let value = *n as u32;
    if op.engine != Engine::Load || !op.dest?.is_scalar() || op.produces_constant != Some(*n) {
        return None;
    }
    match (op.opcode, &op.const_alternatives) {
        (Opcode::Const, None) => Some(value),
        (Opcode::ConstChoice, Some(menu)) if !menu.is_empty() => menu
            .iter()
            .all(|enc| {
                if !enc.dependencies().iter().all(|v| named.contains(v)) {
                    return false;
                }
                match *enc {
                    ConstEncoding::Load => true,
                    ConstEncoding::AddImm { value: k } => zero.is_some() && k as u32 == value,
                    ConstEncoding::Add { a_value: a, b_value: b } => (a as u32).wrapping_add(b as u32) == value,
                    ConstEncoding::Sub { a_value: a, b_value: b } => (a as u32).wrapping_sub(b as u32) == value,
                    ConstEncoding::Mul { a_value: a, b_value: b } => (a as u32).wrapping_mul(b as u32) == value,
                    ConstEncoding::Shift { base_value: b, shift_amount: s } => {
                        (b as u32).checked_shl(s.into()).unwrap_or(0) == value
                    }
                }
            })
            .then_some(value),
        _ => None,
    }
}

pub(super) fn append(
    graph: &SsaGraph,
    zero: Option<VReg>,
    producers: &impl Fn(&[Operand]) -> HashSet<usize>,
    eligible: &impl Fn(usize, &SsaOp, VReg) -> bool,
    supplied: &impl Fn(usize) -> bool,
    pure: &impl Fn(VReg, [VReg; 3]) -> bool,
    groups: &mut Vec<AltGroup>,
    next_op: &mut usize,
    next_reg: &mut u32,
) {
    let mut sets = HashMap::new();
    let mut constants = HashMap::new();
    // Match model.rs's first declared producer across every op, including
    // vector producers and ops without a destination. The solver records this
    // exact op ID in AluDeriveInfo for physical lowering.
    let mut declarations = HashMap::new();
    for op in graph.ops {
        if let Some(n) = op.produces_constant {
            declarations.entry(n).or_insert(op.id);
        }
    }
    let mut named = HashSet::new();
    if let Some(z) = zero {
        sets.insert(z, Domain::from([0]));
        if !declarations.contains_key(&0) {
            named.insert(0);
        }
    }

    for (i, op) in graph.ops.iter().enumerate() {
        let Some(dest) = op.dest else { continue };
        // A vector encoding menu changes the actual producer; unsupported menus
        // provide no domain. Never recover a value from nominal metadata alone.
        if op.vector_const_alternatives.is_some() {
            continue;
        }
        let singleton = |sets: &HashMap<VReg, Domain>, v: VReg| {
            sets.get(&v).and_then(|rows| (rows.len() == 1).then(|| *rows.first().unwrap()))
        };
        let direct = literal(op, zero, &named);
        if let Some(rows) = direct.map(|v| Domain::from([v])).or_else(|| domain(op, &sets, &|v| singleton(&sets, v))) {
            sets.insert(dest, rows);
        }
        let known = |v| singleton(&sets, v);
        let value = known(dest);
        if let Some(n) = op.produces_constant {
            if dest.is_scalar() && declarations.get(&n) == Some(&op.id) && value == Some(n as u32) {
                named.insert(n);
            }
        }
        if let Some(v) = value.filter(|_| dest.is_vector() && supplied(i)) {
            constants.insert(v, dest);
        }
        let (Engine::Valu, Opcode::Add, [Operand::VReg(a), Operand::VReg(b)]) =
            (op.engine, op.opcode, op.srcs.as_slice())
        else {
            continue;
        };
        if !eligible(i, op, dest) {
            continue;
        }
        for (page, bias) in [(a, b), (b, a)] {
            let (Some(p), Some(s)) = (graph.def_op(*page), graph.def_op(*bias)) else { continue };
            if p.vector_const_alternatives.is_some() || s.vector_const_alternatives.is_some() {
                continue;
            }
            let (Opcode::And, [Operand::VReg(l), Operand::VReg(r)]) = (p.opcode, p.srcs.as_slice()) else { continue };
            let (Opcode::Vselect, [Operand::VReg(predicate), Operand::VReg(t), Operand::VReg(f)]) =
                (s.opcode, s.srcs.as_slice())
            else {
                continue;
            };
            let Some((x, k)) = known(*r).map(|k| (*l, k)).or_else(|| known(*l).map(|k| (*r, k))) else { continue };
            let (Some(t), Some(f), Some(rows)) = (known(*t), known(*f), sets.get(&x)) else { continue };
            let Some((code, masks)) = fit(rows, k, [t, f]) else { continue };
            // The original page is removed. Distinct masks can also retire
            // the bias inputs, including its predicate when the masks agree.
            let kept = if masks[0] == masks[1] { x } else { *predicate };
            if !pure(*page, [x; 3]) || (masks != [t, f] && !pure(*bias, [kept; 3])) {
                continue;
            }
            let mut ops = Vec::new();
            let mut defs = HashMap::new();
            let mut emit = |engine, code, vector, srcs: Vec<Operand>| {
                let out = if vector { VReg::vector(*next_reg) } else { VReg::scalar(*next_reg) };
                *next_reg += 1;
                let mut ins = SsaOp::new(*next_op, engine, code, Some(out), srcs);
                ins.dep_ids = producers(&ins.srcs)
                    .into_iter()
                    .chain(ins.srcs.iter().filter_map(Operand::as_vreg).filter_map(|v| defs.get(&v).copied()))
                    .collect();
                if let [Operand::Imm(k)] = ins.srcs.as_slice() {
                    ins.produces_constant = Some(*k);
                }
                defs.insert(out, *next_op);
                *next_op += 1;
                ops.push(ins);
                out
            };
            let mut local = HashMap::new();
            let mask = if masks == [t, f] {
                // The original selected bias already is the selected bit mask.
                *bias
            } else {
                let [m1, m0] = masks.map(|mask| {
                    *local.entry(mask).or_insert_with(|| {
                        constants.get(&mask).copied().filter(|v| *v != dest && pure(*v, [x; 3])).unwrap_or_else(|| {
                            let lit = emit(Engine::Load, Opcode::Const, false, vec![Operand::Imm(mask.into())]);
                            emit(Engine::Valu, Opcode::Vbroadcast, true, vec![Operand::VReg(lit)])
                        })
                    })
                });
                if m1 == m0 {
                    m1
                } else {
                    emit(Engine::Flow, Opcode::Vselect, true, [*predicate, m1, m0].map(Operand::VReg).to_vec())
                }
            };
            let out = emit(Engine::Valu, code, true, [x, mask].map(Operand::VReg).to_vec());
            groups.push(AltGroup {
                conditional_scratch_input: None,
                inline_ops: vec![op.id],
                outputs: vec![dest],
                address_bindings: vec![],
                implementations: vec![
                    AltImpl { name: "paged-add".into(), ops: vec![], outputs: vec![dest] },
                    AltImpl { name: "conditional-mask".into(), ops, outputs: vec![out] },
                ],
            });
            break;
        }
    }
}
