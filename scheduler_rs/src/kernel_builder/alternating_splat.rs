//! SSA reads name the four scalar values in a carrier. Physical VSELECT reads
//! two full-width views of its nine-word window.

use std::collections::{BTreeMap, HashMap, HashSet};

use crate::types::{Engine, Opcode, Operand, SsaOp, VReg, VLEN};

pub(crate) const CARRIER_WIDTH: usize = VLEN + 1;

#[derive(Clone, Copy)]
pub(crate) struct AlternatingSplat {
    pub mask: [VReg; VLEN],
    pub carrier: [VReg; VLEN / 2],
}

impl AlternatingSplat {
    pub(crate) fn parse(op: &SsaOp) -> Result<Self, String> {
        let bad = || format!("invalid operands for alternating splat {}", op.id);
        if op.engine != Engine::Flow || !op.dest.is_some_and(|dest| dest.is_vector()) {
            return Err(bad());
        }
        let words: Vec<_> = op.srcs.iter().map(Operand::as_vreg).collect::<Option<_>>().ok_or_else(bad)?;
        if words.len() != VLEN + VLEN / 2 || !words.iter().all(VReg::is_scalar) {
            return Err(bad());
        }
        let (mask, carrier) = words.split_at(VLEN);
        Ok(Self { mask: mask.try_into().unwrap(), carrier: carrier.try_into().unwrap() })
    }

    pub(crate) fn bases(self, addresses: &HashMap<VReg, i64>) -> Result<[i64; 3], String> {
        let base = |r| addresses.get(&r).copied().ok_or_else(|| format!("no address for splat source {r:?}"));
        let mask = base(self.mask[0])?;
        let carrier = base(self.carrier[0])? - 1;
        let mask_words = self.mask.into_iter().enumerate().map(|(lane, word)| (word, mask + lane as i64));
        let carrier_words =
            self.carrier.into_iter().enumerate().map(|(lane, word)| (word, carrier + (2 * lane + 1) as i64));
        for (word, expected) in mask_words.chain(carrier_words) {
            if base(word)? != expected {
                return Err(format!("misaligned alternating splat source {word:?}"));
            }
        }
        if carrier < 0 {
            return Err("negative alternating splat carrier base".into());
        }
        Ok([mask, carrier + 1, carrier])
    }
}

/// A literal LOAD has no named or selectable arithmetic operand.
pub(crate) fn is_nonzero_constant(op: &SsaOp) -> bool {
    op.const_alternatives.is_none()
        && matches!((op.engine, op.opcode, op.srcs.as_slice()),
        (Engine::Load, Opcode::Const, [Operand::Imm(value)]) if u32::try_from(*value).is_ok_and(|v| v != 0))
}

pub(crate) struct SplatWindow {
    pub members: Vec<(VReg, usize)>,
    pub width: usize,
    /// Every associated select which may keep the window allocated.
    pub readers: Vec<usize>,
}

pub(crate) fn windows(ops: &[SsaOp]) -> Result<Vec<SplatWindow>, String> {
    if !ops.iter().any(|op| op.opcode == Opcode::AlternatingSplat) {
        return Ok(Vec::new());
    }
    let defs: HashMap<_, _> = ops.iter().filter_map(|op| Some((op.dest?, op))).collect();
    let mut masks = BTreeMap::new();
    let mut windows = Vec::new();
    let mut members = HashSet::new();
    for (idx, op) in ops.iter().enumerate().filter(|(_, op)| op.opcode == Opcode::AlternatingSplat) {
        let splat = AlternatingSplat::parse(op)?;
        let mask = masks.entry(splat.mask).or_insert_with(|| SplatWindow {
            members: splat.mask.into_iter().zip(0..VLEN).collect(),
            width: VLEN,
            readers: Vec::new(),
        });
        if mask.readers.is_empty() {
            for (lane, word) in splat.mask.into_iter().enumerate() {
                let code = if lane % 2 == 0 { Opcode::Eq } else { Opcode::Xor };
                let valid = defs.get(&word).is_some_and(|def| {
                    (lane % 2 == 0 && is_nonzero_constant(def))
                        || (matches!(def.srcs.as_slice(), [Operand::VReg(a), Operand::VReg(b)] if a == b && a.is_scalar())
                            && (def.engine, def.opcode) == (Engine::Alu, code))
                });
                if !valid || !members.insert(word) {
                    return Err(format!("unproven or overlapping predicate lane in alternating splat {}", op.id));
                }
            }
        }
        mask.readers.push(idx);
        let source = splat.carrier[0];
        for (lane, word) in splat.carrier.into_iter().enumerate() {
            let valid = defs.get(&word).is_some_and(|def| {
                lane == 0 || {
                    (def.engine, def.opcode) == (Engine::Alu, Opcode::And)
                        && def.srcs == [Operand::VReg(source), Operand::VReg(source)]
                }
            });
            if !valid || !members.insert(word) {
                return Err(format!("unproven or overlapping carrier lane in alternating splat {}", op.id));
            }
        }
        windows.push(SplatWindow {
            members: splat.carrier.into_iter().zip((1..CARRIER_WIDTH).step_by(2)).collect(),
            width: CARRIER_WIDTH,
            readers: vec![idx],
        });
    }
    windows.extend(masks.into_values());
    Ok(windows)
}
