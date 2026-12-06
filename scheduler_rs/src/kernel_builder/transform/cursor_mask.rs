//! Factor a paged cursor plus a selected bias into a selected mask applied directly
//! to its original cursor. All facts are universal over lanes and both select arms.
use std::collections::{BTreeSet, HashMap};

use super::graph::SsaGraph;
use crate::cpsat_scheduler::alt_groups::{AltGroup, AltImpl};
use crate::types::{Engine, Opcode, Operand, SsaOp, VReg};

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

pub(super) fn append(
    graph: &SsaGraph,
    known: &impl Fn(VReg) -> Option<u32>,
    eligible: &impl Fn(usize, &SsaOp, VReg) -> bool,
    supplied: &impl Fn(usize) -> bool,
    groups: &mut Vec<AltGroup>,
    next_op: &mut usize,
    next_reg: &mut u32,
) {
    let mut sets = HashMap::new();
    let mut constants = HashMap::new();
    for (i, op) in graph.ops.iter().enumerate() {
        let Some(dest) = op.dest else { continue };
        let value = known(dest);
        if let Some(rows) = value.map(|v| Domain::from([v])).or_else(|| domain(op, &sets, known)) {
            sets.insert(dest, rows);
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
            let (Opcode::And, [Operand::VReg(l), Operand::VReg(r)]) = (p.opcode, p.srcs.as_slice()) else { continue };
            let (Opcode::Vselect, [Operand::VReg(predicate), Operand::VReg(t), Operand::VReg(f)]) =
                (s.opcode, s.srcs.as_slice())
            else {
                continue;
            };
            let Some((x, k)) = known(*r).map(|k| (*l, k)).or_else(|| known(*l).map(|k| (*r, k))) else { continue };
            let (Some(t), Some(f), Some(rows)) = (known(*t), known(*f), sets.get(&x)) else { continue };
            let Some((code, masks)) = fit(rows, k, [t, f]) else { continue };
            let mut ops = Vec::new();
            let mut defs = HashMap::new();
            let mut emit = |engine, code, vector, srcs: Vec<Operand>| {
                let out = if vector { VReg::vector(*next_reg) } else { VReg::scalar(*next_reg) };
                *next_reg += 1;
                let mut ins = SsaOp::new(*next_op, engine, code, Some(out), srcs);
                ins.dep_ids = ins
                    .srcs
                    .iter()
                    .filter_map(Operand::as_vreg)
                    .filter_map(|v| defs.get(&v).copied().or_else(|| graph.def_op(v).map(|op| op.id)))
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
                        constants.get(&mask).copied().filter(|v| *v != dest).unwrap_or_else(|| {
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
