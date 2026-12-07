//! Address forms of the three-bit packet addresses (choice producer for count bounds).
//!
//! A site is a vector multiply_add `addr = P * s + base` whose eight lanes each feed exactly one
//! VLOAD (other readers, such as the downstream carry, are allowed), where `P = 4*b0 + 2*b1 + b2`
//! over three Boolean lanes (`x & 1`), proved per site either by `BitPaths` or by exhaustive
//! 32-bit evaluation of the exclusive cone over the 8 bit assignments. The site's address op is
//! replaced by an equal computation into the SAME destination VReg, so every reader is unchanged:
//!   a: keep the emitted cover (baseline);
//!   b: low=sel(b1,off1,off0); high=sel(b1,off3,off2); pre=sel(b0,high,low); addr=madd(b2,s,pre);
//!   c: pre=sel(b0,off2,off0); t=madd(b1,2,b2); addr=madd(t,s,pre);
//!   d: select from all eight offsets using b0 first, b1 second and b2 last.
//!   e: retain a and distribute the following affine carry over the predecessor FMA.
//!      The carry now uses the existing dimensionless rank, with two rebased biases.
//! For b and c, off_k = base + 2*k*s (an existing broadcast of base_scalar +/- c is reused, else created).
//! Identities mod 2^32 for symbolic base, stride and Boolean bits: verification/address_form_templates.py.
//! The old cone dies (Surgery's DCE) unless something else reads it.
//! Choices: `CompilerConfig::address_forms`, keyed by [`AddressFormKey`]: preferably the site's
//! (round, group) (`r{R}.g{G}`), which no renumbering of the emission changes; legacy maps are
//! keyed by the address op's destination VReg id (`v123` or `123`), valid only for the emission
//! they were captured on.
//! An empty or absent map leaves the program untouched.

use std::collections::BTreeMap;

use crate::kernel_builder::pipeline::passes::transform::TransformOutcome;
use crate::types::{Engine, Opcode, Operand, SsaOp, VReg, VLEN};

use super::super::SsaProgram;
use super::graph::SsaGraph;
use super::select_bits::{BitForm, BitPaths};
use super::supplied_affine_select::{constant_producers, valid_constant_menus};
use super::surgery::{Finished, Stamp, Surgery};
use super::temporary_memory::TemporaryMemory;
use super::values::{MemoryLayout, ValueFacts};

/// Key of an address-form choice.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub enum AddressFormKey {
    /// The site of this round and group (`r{R}.g{G}`): stable under any renumbering of ids.
    Site { round: u32, group: u32 },
    /// Legacy: the destination VReg id of the site's address op (`v123` or `123`).
    Vreg(u32),
}

impl std::fmt::Display for AddressFormKey {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            AddressFormKey::Site { round, group } => write!(f, "r{round}.g{group}"),
            AddressFormKey::Vreg(v) => write!(f, "v{v}"),
        }
    }
}

impl std::str::FromStr for AddressFormKey {
    type Err = String;
    fn from_str(text: &str) -> Result<Self, String> {
        let bad = || format!("address_forms key {text:?}: expected r<round>.g<group>, v<id> or <id>");
        let parse_id = |digits: &str| {
            if !digits.bytes().all(|b| b.is_ascii_digit()) {
                return Err(bad());
            }
            digits.parse::<u32>().map_err(|_| bad())
        };
        if let Some(rest) = text.strip_prefix('r') {
            let (r, g) = rest.split_once(".g").ok_or_else(bad)?;
            return Ok(AddressFormKey::Site { round: parse_id(r)?, group: parse_id(g)? });
        }
        parse_id(text.strip_prefix('v').unwrap_or(text)).map(AddressFormKey::Vreg)
    }
}

struct AddressSite {
    pub address: usize,
    pub round: Option<u32>,
    pub group: Option<u32>,
    base_scalar: VReg,
    base: VReg,
    stride: VReg,
    stride_value: u32,
    bits: [VReg; 3],
}

fn fma(op: &SsaOp) -> Option<[VReg; 3]> {
    match op.srcs.as_slice() {
        [Operand::VReg(x), Operand::VReg(y), Operand::VReg(z)]
            if op.engine == Engine::Valu && op.opcode == Opcode::MultiplyAdd =>
        {
            Some([*x, *y, *z])
        }
        _ => None,
    }
}

fn mk(engine: Engine, opcode: Opcode, dest: VReg, inputs: &[VReg]) -> SsaOp {
    SsaOp::new(0, engine, opcode, Some(dest), inputs.iter().copied().map(Operand::VReg).collect())
}

fn discover(program: &SsaProgram, layout: &MemoryLayout) -> Vec<AddressSite> {
    let graph = SsaGraph::new(&program.ops, &program.vector_group_lanes);
    let values = ValueFacts::compute(&graph, program.zero_vreg, layout, &[]);
    let paths = BitPaths::compute(&graph, &values, layout, &[]);
    let live = graph.live();
    let mut sites = Vec::new();
    for address in 0..graph.ops.len() {
        let op = &graph.ops[address];
        let Some([path, stride, base]) = fma(op) else { continue };
        let Some(dest) = op.dest.filter(|v| v.is_vector()) else { continue };
        let Some(lanes) = graph.group_lanes(dest) else { continue };
        if !live[address] || lanes.len() != VLEN || op.trace_id.is_some() {
            continue;
        }
        // Exactly one VLOAD per lane. Direct readers such as the carry are allowed.
        let mut lane_loads = [0; VLEN];
        let mut illegal_reader = false;
        for &reader in graph.readers(address) {
            let op = &graph.ops[reader];
            for (lane, count) in lanes.iter().zip(&mut lane_loads) {
                if op.srcs.iter().any(|operand| operand.as_vreg() == Some(*lane)) {
                    if op.engine == Engine::Load && op.opcode == Opcode::Vload && op.srcs.len() == 1 {
                        *count += 1;
                    } else {
                        illegal_reader = true;
                    }
                }
            }
        }
        if illegal_reader || lane_loads != [1; VLEN] {
            continue;
        }
        let Some(stride_value) = values.value(&graph, stride).map(|v| v as u32) else { continue };
        let Some(base_op) = graph.def_index(base) else { continue };
        let bop = &graph.ops[base_op];
        let [Operand::VReg(base_scalar)] = bop.srcs.as_slice() else { continue };
        if bop.engine != Engine::Valu
            || bop.opcode != Opcode::Vbroadcast
            || !base_scalar.is_scalar()
            || base_op >= address
        {
            continue;
        }
        let bits = match paths.form(&graph, &values, path) {
            Some(BitForm::Pos(bits)) if bits.len() == 3 => [bits[0], bits[1], bits[2]],
            _ => match exhaustive_bits(&graph, &values, path) {
                Some(bits) => bits,
                None => continue,
            },
        };
        let [b0, b1, b2] = &bits;
        let Some(path_op) = graph.def_index(path) else { continue };
        if !graph.readers(path_op).iter().copied().filter(|&i| live[i]).eq([address]) {
            continue;
        }
        if [stride, base].contains(&path) {
            continue;
        }
        sites.push(AddressSite {
            address,
            round: op.region.and_then(|r| r.round),
            group: op.region.and_then(|r| r.group),
            base_scalar: *base_scalar,
            base,
            stride,
            stride_value,
            bits: [*b0, *b1, *b2],
        });
    }
    sites
}

/// A lane value that is 0 or 1: `x & 1` with a constant 1 operand.
fn is_bit(graph: &SsaGraph, values: &ValueFacts, v: VReg) -> bool {
    graph.def_index(v).is_some_and(|i| {
        let op = &graph.ops[i];
        op.opcode == Opcode::And
            && op.srcs.iter().any(|s| s.as_vreg().is_some_and(|c| values.value(graph, c) == Some(1)))
    })
}

fn leaves(graph: &SsaGraph, values: &ValueFacts, v: VReg, out: &mut Vec<VReg>, seen: &mut Vec<VReg>) -> bool {
    if seen.contains(&v) || values.value(graph, v).is_some() {
        return true;
    }
    seen.push(v);
    if is_bit(graph, values, v) {
        if !out.contains(&v) {
            out.push(v);
        }
        return out.len() <= 3;
    }
    let Some(i) = graph.def_index(v) else { return false };
    let op = &graph.ops[i];
    if !matches!(op.engine, Engine::Valu | Engine::Flow) || op.srcs.is_empty() || seen.len() > 64 {
        return false;
    }
    op.srcs.iter().all(|s| s.as_vreg().is_some_and(|w| leaves(graph, values, w, out, seen)))
}

fn eval(graph: &SsaGraph, values: &ValueFacts, v: VReg, env: &[(VReg, u32)]) -> Option<u32> {
    if let Some(&(_, x)) = env.iter().find(|(w, _)| *w == v) {
        return Some(x);
    }
    if let Some(c) = values.value(graph, v) {
        return Some(c as u32);
    }
    let op = &graph.ops[graph.def_index(v)?];
    let s: Vec<u32> =
        op.srcs.iter().map(|x| x.as_vreg().and_then(|w| eval(graph, values, w, env))).collect::<Option<_>>()?;
    Some(match (op.opcode, s.as_slice()) {
        (Opcode::Vselect, [c, a, b]) => {
            if *c != 0 {
                *a
            } else {
                *b
            }
        }
        (Opcode::MultiplyAdd, [a, b, c]) => a.wrapping_mul(*b).wrapping_add(*c),
        (Opcode::Add, [a, b]) => a.wrapping_add(*b),
        (Opcode::Sub, [a, b]) => a.wrapping_sub(*b),
        (Opcode::Mul, [a, b]) => a.wrapping_mul(*b),
        (Opcode::Xor, [a, b]) => a ^ b,
        (Opcode::And, [a, b]) => a & b,
        (Opcode::Or, [a, b]) => a | b,
        (Opcode::Shl, [a, b]) => {
            if *b < 32 {
                a << b
            } else {
                0
            }
        }
        (Opcode::Shr, [a, b]) => {
            if *b < 32 {
                a >> b
            } else {
                0
            }
        }
        _ => return None,
    })
}

/// The bits (b0, b1, b2) with path == 4*b0 + 2*b1 + b2 for all 8 assignments of its three
/// Boolean leaves (exhaustive, 32-bit), or None.
fn exhaustive_bits(graph: &SsaGraph, values: &ValueFacts, path: VReg) -> Option<[VReg; 3]> {
    let mut out = Vec::new();
    let mut seen = Vec::new();
    if !leaves(graph, values, path, &mut out, &mut seen) || out.len() != 3 {
        return None;
    }
    let perms = [[0, 1, 2], [0, 2, 1], [1, 0, 2], [1, 2, 0], [2, 0, 1], [2, 1, 0]];
    'perm: for p in perms {
        let order = [out[p[0]], out[p[1]], out[p[2]]];
        for m in 0..8u32 {
            let bits = [(m >> 2) & 1, (m >> 1) & 1, m & 1];
            let env: Vec<(VReg, u32)> = order.iter().copied().zip(bits).collect();
            if eval(graph, values, path, &env) != Some(m) {
                continue 'perm;
            }
        }
        return Some(order);
    }
    None
}

/// An existing vector equal to base + word (broadcast of an ALU +/- of the base scalar and a
/// constant) defined before `before`, or None.
fn existing_offset(
    program: &SsaProgram,
    graph: &SsaGraph,
    values: &ValueFacts,
    base_scalar: VReg,
    word: u32,
    before: usize,
) -> Option<VReg> {
    for (i, op) in program.ops.iter().enumerate().take(before) {
        if op.engine != Engine::Alu || !matches!(op.opcode, Opcode::Add | Opcode::Sub) {
            continue;
        }
        let [Operand::VReg(a), Operand::VReg(c)] = op.srcs.as_slice() else { continue };
        if *a != base_scalar {
            continue;
        }
        let Some(cv) = values.value(graph, *c) else { continue };
        let cv = cv as u32;
        let got = if op.opcode == Opcode::Add { cv } else { cv.wrapping_neg() };
        if got != word {
            continue;
        }
        let Some(sum) = op.dest.filter(|dest| dest.is_scalar()) else { continue };
        for &r in graph.readers(i) {
            let rop = &program.ops[r];
            if r < before
                && rop.engine == Engine::Valu
                && rop.opcode == Opcode::Vbroadcast
                && rop.srcs.as_slice() == [Operand::VReg(sum)]
            {
                if let Some(dest) = rop.dest.filter(|dest| dest.is_vector()) {
                    return Some(dest);
                }
            }
        }
    }
    None
}

// A scalar bias is decomposed without interpreting a memory read. Its base
// remains the exact same SSA operand, so different header loads never alias here.
#[derive(Clone, Copy)]
struct LinearBias {
    base: Option<VReg>,
    scale: u32,
    constant: u32,
}

impl LinearBias {
    fn scaled(self, scale: u32) -> Self {
        Self { base: self.base, scale: self.scale.wrapping_mul(scale), constant: self.constant.wrapping_mul(scale) }
    }

    fn add(self, other: Self) -> Option<Self> {
        if self.base.is_some() && other.base.is_some() && self.base != other.base {
            return None;
        }
        Some(Self {
            base: self.base.or(other.base),
            scale: self.scale.wrapping_add(other.scale),
            constant: self.constant.wrapping_add(other.constant),
        })
    }
}

fn linear_bias(graph: &SsaGraph, v: VReg, zero: Option<VReg>, depth: u8) -> Option<LinearBias> {
    fn literal(value: u32) -> LinearBias {
        LinearBias { base: None, scale: 0, constant: value }
    }
    if depth == 0 || !v.is_scalar() {
        return None;
    }
    if zero == Some(v) {
        return Some(literal(0));
    }
    let def = graph.def_index(v).map(|i| &graph.ops[i]);
    if let Some(op) = def {
        match (op.engine, op.opcode, op.srcs.as_slice()) {
            (Engine::Load, Opcode::Const | Opcode::ConstChoice, [Operand::Imm(n)]) => {
                return Some(literal(*n as u32));
            }
            (Engine::Flow, Opcode::AddImm, [Operand::VReg(a), Operand::Imm(n)]) => {
                return linear_bias(graph, *a, zero, depth - 1)?.add(literal(*n as u32));
            }
            (Engine::Alu, Opcode::Add | Opcode::Sub | Opcode::Mul, [Operand::VReg(a), Operand::VReg(b)]) => {
                let a = linear_bias(graph, *a, zero, depth - 1)?;
                let b = linear_bias(graph, *b, zero, depth - 1)?;
                return match op.opcode {
                    Opcode::Add => a.add(b),
                    Opcode::Sub => a.add(b.scaled(u32::MAX)),
                    Opcode::Mul if a.base.is_none() => Some(b.scaled(a.constant)),
                    Opcode::Mul if b.base.is_none() => Some(a.scaled(b.constant)),
                    _ => None,
                };
            }
            _ => (),
        }
    }
    Some(LinearBias { base: Some(v), scale: 1, constant: 0 })
}

fn broadcast_input(graph: &SsaGraph, v: VReg) -> Option<VReg> {
    let op = &graph.ops[graph.def_index(v)?];
    match (op.engine, op.opcode, op.srcs.as_slice()) {
        (Engine::Valu, Opcode::Vbroadcast, [Operand::VReg(scalar)]) if scalar.is_scalar() => Some(*scalar),
        _ => None,
    }
}

fn vector_literal(graph: &SsaGraph, vector: VReg, zero: Option<VReg>, depth: u8) -> Option<u32> {
    if depth == 0 || !vector.is_vector() {
        return None;
    }
    if let Some(scalar) = broadcast_input(graph, vector) {
        let form = linear_bias(graph, scalar, zero, depth - 1)?;
        return form.base.is_none().then_some(form.constant);
    }
    let op = &graph.ops[graph.def_index(vector)?];
    let (Engine::Valu, opcode, [Operand::VReg(a), Operand::VReg(b)]) = (op.engine, op.opcode, op.srcs.as_slice())
    else {
        return None;
    };
    if opcode == Opcode::Eq && Some(*a) == zero && a == b {
        return Some(1);
    }
    let [a, b] = [*a, *b].map(|reg| vector_literal(graph, reg, zero, depth - 1));
    let (a, b) = (a?, b?);
    match opcode {
        Opcode::Add => Some(a.wrapping_add(b)),
        Opcode::Sub => Some(a.wrapping_sub(b)),
        Opcode::Mul => Some(a.wrapping_mul(b)),
        Opcode::Shl => Some(a.checked_shl(b).unwrap_or(0)),
        _ => None,
    }
}

struct RankCarry {
    consumer: usize,
    rank: VReg,
    scale: u32,
    pred: VReg,
    base: VReg,
    offsets: [u32; 2],
    anchor: usize,
}

fn rank_carry(graph: &SsaGraph, facts: &ValueFacts, zero: Option<VReg>, site: &AddressSite) -> Option<RankCarry> {
    let old_address = &graph.ops[site.address];
    let [rank, _, _] = fma(old_address)?;
    if !rank.is_vector() {
        return None;
    }
    let base_bias = linear_bias(graph, site.base_scalar, zero, 12)?;
    let address = old_address.dest?;
    let mut candidates = graph.readers(site.address).iter().filter_map(|&consumer| {
        let op = &graph.ops[consumer];
        let [a, factor, bias] = fma(op)?;
        if a != address
            || ![factor, bias, op.dest?].into_iter().all(|v| v.is_vector())
            || op.keep_live.as_ref().is_some_and(|v| !v.is_empty())
        {
            return None;
        }
        // Fold only an ordinary broadcast literal here. Unknown uniform
        // expressions can carry dependencies outside the address cone.
        let scale = linear_bias(graph, broadcast_input(graph, factor)?, zero, 12)?;
        if scale.base.is_some() {
            return None;
        }
        let select_index = graph.def_index(bias)?;
        let select = &graph.ops[select_index];
        let (Engine::Flow, Opcode::Vselect, [Operand::VReg(pred), Operand::VReg(t), Operand::VReg(f)]) =
            (select.engine, select.opcode, select.srcs.as_slice())
        else {
            return None;
        };
        if ![*pred, *t, *f].into_iter().all(|v| v.is_vector()) {
            return None;
        }
        let combined = |operand| {
            base_bias.scaled(scale.constant).add(linear_bias(graph, broadcast_input(graph, operand)?, zero, 12)?)
        };
        let [t, f] = [combined(*t)?, combined(*f)?];
        let base = t.base?;
        if t.scale != 1 || f.scale != 1 || f.base != Some(base) || base_bias.base != Some(base) {
            return None;
        }
        // All newly folded scalar forms depend on the same actual base.
        // The predecessor address stays live at its original eight loads.
        let anchor = graph.def_index(site.base)?;
        let stride = vector_literal(graph, site.stride, zero, 12)?;
        if Some(stride) != facts.value(graph, site.stride).map(|n| n as u32) {
            return None;
        }
        Some(RankCarry {
            consumer,
            rank,
            scale: scale.constant.wrapping_mul(stride),
            pred: *pred,
            base,
            offsets: [t.constant, f.constant],
            anchor,
        })
    });
    let candidate = candidates.next()?;
    candidates.next().is_none().then_some(candidate)
}

fn emit_rank_carry(surgery: &mut Surgery, carry: RankCarry, offsets: &mut BTreeMap<(VReg, u32), VReg>) {
    let mut stamp = Stamp::of(&surgery.ops()[carry.consumer]);
    let dest = surgery.ops()[carry.consumer].dest.unwrap();
    stamp.symmetry_hint = None;
    let [t, f] = carry.offsets.map(|word| {
        *offsets.entry((carry.base, word)).or_insert_with(|| {
            let constant = surgery.constant(word as i64, carry.anchor, &stamp);
            let scalar = surgery.fresh(false);
            surgery.insert_after(carry.anchor, mk(Engine::Alu, Opcode::Add, scalar, &[carry.base, constant]), &stamp);
            surgery.broadcast(scalar, carry.anchor, &stamp)
        })
    });
    let weight = surgery.vector_constant(carry.scale as i64, carry.anchor, &stamp, &stamp);
    let bias = surgery.fresh(true);
    surgery.insert_before(carry.consumer, mk(Engine::Flow, Opcode::Vselect, bias, &[carry.pred, t, f]), &stamp);
    surgery.insert_before(
        carry.consumer,
        mk(Engine::Valu, Opcode::MultiplyAdd, dest, &[carry.rank, weight, bias]),
        &stamp,
    );
    surgery.remove(carry.consumer);
}

/// Run the mixed arithmetic/select cover only where its bias already has a
/// live producer. Native layout screening can keep the ordinary cover when
/// the extra FLOW issue lengthens the paid physical schedule.
pub(crate) fn apply_automatic_mixed(
    program: SsaProgram,
    layout: MemoryLayout,
) -> Result<(SsaProgram, TransformOutcome), String> {
    let unchanged = |program, reason: String| {
        let summary = format!("packet-address-mixed: {reason}");
        (program, TransformOutcome { sites: 0, summary, refused: Some(reason) })
    };
    if let Err(reason) = Surgery::check(&program) {
        return Ok(unchanged(program, reason));
    }
    if let Some(op) = program.ops.iter().find(|op| {
        op.trace_id.is_some()
            || op.earliest_issue.is_some()
            || op.live_out
            || !op.vselect_only_deps.is_empty()
            || !op.fma_only_deps.is_empty()
            || op.engine == Engine::Debug
            || (op.opcode == Opcode::Vselect && op.srcs.len() != 3)
    }) {
        let reason = format!(
            "op {} ({:?}) has explicit observations, conditional dependencies or an invalid select",
            op.id, op.opcode,
        );
        return Ok(unchanged(program, reason));
    }
    let Some(nodes) = layout.n_nodes else {
        return Ok(unchanged(program, "needs the logical memory shape".into()));
    };
    if let Err(reason) = TemporaryMemory::check_totality(
        &program.ops,
        &program.vector_group_lanes,
        program.zero_vreg,
        nodes as usize,
        layout.batch_size as usize,
    ) {
        return Ok(unchanged(program, reason.0));
    }
    let graph = SsaGraph::new(&program.ops, &program.vector_group_lanes);
    let values = ValueFacts::compute(&graph, program.zero_vreg, &layout, &[]);
    let live = graph.live();
    let choices: BTreeMap<_, _> = discover(&program, &layout)
        .into_iter()
        .filter_map(|site| {
            if graph.ops[site.address].keep_live.is_some() {
                return None;
            }
            let bias = existing_offset(
                &program,
                &graph,
                &values,
                site.base_scalar,
                site.stride_value.wrapping_mul(4),
                site.address,
            )?;
            if !live[graph.def_index(bias)?] {
                return None;
            }
            Some((AddressFormKey::Vreg(graph.ops[site.address].dest?.id), 'c'))
        })
        .collect();
    if choices.is_empty() {
        return Ok(unchanged(program, "no exclusive path with a live high-bit bias".into()));
    }
    let (program, summary, sites) = apply_forms(program, layout, &choices, true)?;
    Ok((program, TransformOutcome { sites, summary, refused: None }))
}

pub(crate) fn apply_address_forms(
    program: SsaProgram,
    layout: MemoryLayout,
    choices: &BTreeMap<AddressFormKey, char>,
) -> Result<(SsaProgram, String, usize), String> {
    apply_forms(program, layout, choices, false)
}

fn apply_forms(
    program: SsaProgram,
    layout: MemoryLayout,
    choices: &BTreeMap<AddressFormKey, char>,
    automatic: bool,
) -> Result<(SsaProgram, String, usize), String> {
    if let Some((k, c)) = choices.iter().find(|(_, c)| !"abcde".contains(**c)) {
        return Err(format!("address_forms: site {k}: unknown form {c:?} (expected a, b, c, d or e)"));
    }
    let sites = discover(&program, &layout);
    let found: Vec<String> = sites
        .iter()
        .map(|s| format!("{}:{}", s.round.map_or(-1, |r| r as i64), s.group.map_or(-1, |g| g as i64)))
        .collect();
    // Resolve every key to one site index; a site may be named once only.
    let site_of = |k: &AddressFormKey| -> Option<usize> {
        match *k {
            AddressFormKey::Site { round, group } => {
                let hits: Vec<usize> = (0..sites.len())
                    .filter(|&i| sites[i].round == Some(round) && sites[i].group == Some(group))
                    .collect();
                (hits.len() == 1).then(|| hits[0])
            }
            AddressFormKey::Vreg(v) => (0..sites.len()).find(|&i| program.ops[sites[i].address].dest.unwrap().id == v),
        }
    };
    let mut by_site: BTreeMap<usize, char> = BTreeMap::new();
    for (k, &c) in choices {
        let i = site_of(k).ok_or_else(|| match k {
            AddressFormKey::Site { .. } => {
                format!("address_forms: {k} is not exactly one matched three-bit address site")
            }
            AddressFormKey::Vreg(_) => {
                format!("address_forms: {k} is not the destination of a matched three-bit address site")
            }
        })?;
        if by_site.insert(i, c).is_some() {
            return Err(format!("address_forms: site {} is named twice", found[i]));
        }
    }
    if choices.values().all(|&form| form == 'a') {
        return Ok((program, format!("address forms: {} sites, baseline forms retained", sites.len()), 0));
    }
    let mut carries = BTreeMap::new();
    if choices.values().any(|&form| form == 'e') {
        Surgery::check(&program)?;
        if program.ops.iter().any(|op| {
            matches!(op.opcode, Opcode::Jump | Opcode::CondJump | Opcode::Halt)
                || op.trace_id.is_some()
                || op.earliest_issue.is_some()
                || op.live_out
                || !op.vselect_only_deps.is_empty()
                || !op.fma_only_deps.is_empty()
        }) || program.zero_vreg.is_some_and(|zero| {
            !zero.is_scalar()
                || program.ops.iter().any(|op| op.dest == Some(zero))
                || program.vector_group_lanes.values().any(|lanes| lanes.contains(&zero))
        }) {
            return Err("address_forms: rank carry requires a straight-line graph with immutable zero".into());
        }
        let graph = SsaGraph::new(&program.ops, &program.vector_group_lanes);
        let facts = ValueFacts::compute(&graph, program.zero_vreg, &layout, &[]);
        let literals_authentic = program.ops.iter().all(|op| {
            let Some(n) = op.produces_constant else { return true };
            match op.opcode {
                Opcode::Const | Opcode::ConstChoice => op.srcs.as_slice() == [Operand::Imm(n)],
                _ => op.dest.and_then(|dest| facts.value(&graph, dest)).is_some_and(|value| value as u32 == n as u32),
            }
        });
        if !literals_authentic
            || !valid_constant_menus(&graph, program.zero_vreg, &facts, &constant_producers(&graph), true)
        {
            return Err("address_forms: unauthenticated literal materialization in rank carry".into());
        }
        for (&index, _) in by_site.iter().filter(|&(_, &form)| form == 'e') {
            let carry = rank_carry(&graph, &facts, program.zero_vreg, &sites[index])
                .ok_or_else(|| format!("address_forms: {} has no supported affine carry", found[index]))?;
            carries.insert(index, carry);
        }
    }
    let offsets_existing: Vec<[Option<VReg>; 8]> = {
        let graph = SsaGraph::new(&program.ops, &program.vector_group_lanes);
        let values = ValueFacts::compute(&graph, program.zero_vreg, &layout, &[]);
        sites
            .iter()
            .enumerate()
            .map(|(si, site)| {
                let mut offsets = [Some(site.base), None, None, None, None, None, None, None];
                for (index, offset) in offsets.iter_mut().enumerate().skip(1) {
                    if index % 2 != 0 && by_site.get(&si) != Some(&'d') {
                        continue;
                    }
                    let word = site.stride_value.wrapping_mul(index as u32);
                    *offset = existing_offset(&program, &graph, &values, site.base_scalar, word, site.address);
                }
                offsets
            })
            .collect()
    };
    let mut surgery = Surgery::new(program)?;
    let mut counts: BTreeMap<char, usize> = BTreeMap::new();
    let mut created_offsets = 0usize;
    // Discovery visits consumers in SSA order. A new bias is defined at the first
    // consumer's base broadcast, so it dominates every subsequent use of the same sum.
    let mut emitted_offsets = BTreeMap::new();
    let mut rank_offsets = BTreeMap::new();
    for (si, (site, existing)) in sites.iter().zip(offsets_existing).enumerate() {
        let alt = *by_site.get(&si).unwrap_or(&'a');
        *counts.entry(alt).or_default() += 1;
        if alt == 'a' {
            continue;
        }
        if let Some(carry) = carries.remove(&si) {
            emit_rank_carry(&mut surgery, carry, &mut rank_offsets);
            continue;
        }
        let stamp = Stamp::of(&surgery.ops()[site.address]);
        let mut select_stamp = stamp.clone();
        select_stamp.symmetry_hint = None;
        let dest = surgery.ops()[site.address].dest.unwrap();
        let mut off = [site.base; 8];
        let needed: &[usize] = match alt {
            'd' => &[1, 2, 3, 4, 5, 6, 7],
            'b' => &[2, 4, 6],
            _ => &[4],
        };
        for &k in needed {
            let word = site.stride_value.wrapping_mul(k as u32);
            let key = (site.base_scalar, word);
            off[k] = match existing[k].or_else(|| emitted_offsets.get(&key).copied()) {
                Some(v) => v,
                None => {
                    // base_scalar + ks (mod 2^32), placed beside the base broadcast.
                    created_offsets += 1;
                    let distance = i64::from(word as i32);
                    let base_def = {
                        let graph = SsaGraph::new(surgery.ops(), surgery.lanes());
                        graph.def_index(site.base).unwrap()
                    };
                    let c = surgery.constant(distance.abs(), base_def, &stamp);
                    let scalar = surgery.fresh(false);
                    let opcode = if distance < 0 { Opcode::Sub } else { Opcode::Add };
                    surgery.insert_after(base_def, mk(Engine::Alu, opcode, scalar, &[site.base_scalar, c]), &stamp);
                    let vector = surgery.broadcast(scalar, base_def, &stamp);
                    emitted_offsets.insert(key, vector);
                    vector
                }
            };
        }
        let [b0, b1, b2] = site.bits;
        let replacement: Vec<SsaOp> = if alt == 'b' {
            let low = surgery.fresh(true);
            let high = surgery.fresh(true);
            let pre = surgery.fresh(true);
            vec![
                mk(Engine::Flow, Opcode::Vselect, low, &[b1, off[2], off[0]]),
                mk(Engine::Flow, Opcode::Vselect, high, &[b1, off[6], off[4]]),
                mk(Engine::Flow, Opcode::Vselect, pre, &[b0, high, low]),
                mk(Engine::Valu, Opcode::MultiplyAdd, dest, &[b2, site.stride, pre]),
            ]
        } else if alt == 'd' {
            // Four first-level choices can issue when the oldest bit is ready.
            let a = surgery.fresh(true);
            let b = surgery.fresh(true);
            let c = surgery.fresh(true);
            let d = surgery.fresh(true);
            let lo = surgery.fresh(true);
            let hi = surgery.fresh(true);
            vec![
                mk(Engine::Flow, Opcode::Vselect, a, &[b0, off[4], off[0]]),
                mk(Engine::Flow, Opcode::Vselect, b, &[b0, off[5], off[1]]),
                mk(Engine::Flow, Opcode::Vselect, c, &[b0, off[6], off[2]]),
                mk(Engine::Flow, Opcode::Vselect, d, &[b0, off[7], off[3]]),
                mk(Engine::Flow, Opcode::Vselect, lo, &[b1, c, a]),
                mk(Engine::Flow, Opcode::Vselect, hi, &[b1, d, b]),
                mk(Engine::Flow, Opcode::Vselect, dest, &[b2, hi, lo]),
            ]
        } else {
            let two_s = surgery.constant(2, site.address.saturating_sub(1), &stamp);
            let two = surgery.broadcast(two_s, site.address.saturating_sub(1), &stamp);
            let pre = surgery.fresh(true);
            let t = surgery.fresh(true);
            vec![
                mk(Engine::Flow, Opcode::Vselect, pre, &[b0, off[4], off[0]]),
                mk(Engine::Valu, Opcode::MultiplyAdd, t, &[b1, two, b2]),
                mk(Engine::Valu, Opcode::MultiplyAdd, dest, &[t, site.stride, pre]),
            ]
        };
        for op in replacement {
            let st = if op.opcode == Opcode::Vselect { &select_stamp } else { &stamp };
            surgery.insert_before(site.address, op, st);
        }
        surgery.remove(site.address);
    }
    let summary = format!(
        "address forms: {} sites [{}], choices {:?}, offsets created {}",
        sites.len(),
        found.join(" "),
        counts,
        created_offsets
    );
    let result = if automatic || choices.values().any(|&form| form == 'e') {
        surgery.finish_preserving_faults()
    } else {
        surgery.finish_or_refuse()
    }?;
    match result {
        Finished::Done(program, _) => {
            let applied = counts.iter().filter(|(&form, _)| form != 'a').map(|(_, &n)| n).sum();
            Ok((program, summary, applied))
        }
        Finished::Refused(original, why) if automatic => Ok((original, format!("packet-address-mixed: {why}"), 0)),
        Finished::Refused(_, why) => Err(format!("joint packet address refused: {why}")),
    }
}

#[cfg(test)]
mod key_tests {
    use super::{linear_bias, mk, AddressFormKey, Engine, LinearBias, Opcode, SsaGraph, SsaOp, VReg};

    #[test]
    fn keys_parse_and_print() {
        for (text, key) in [
            ("r7.g12", AddressFormKey::Site { round: 7, group: 12 }),
            ("v2217", AddressFormKey::Vreg(2217)),
            ("2217", AddressFormKey::Vreg(2217)),
        ] {
            assert_eq!(text.parse::<AddressFormKey>().unwrap(), key);
        }
        assert_eq!(AddressFormKey::Site { round: 7, group: 12 }.to_string(), "r7.g12");
        for bad in ["r7", "r7.g", "g12", "x1", "-1", "r-1.g0", "r+7.g0", "r٧.g0", "v4294967296"] {
            assert!(bad.parse::<AddressFormKey>().is_err(), "{bad}");
        }
    }

    #[test]
    fn existing_offset_requires_the_physical_broadcast_input() {
        use super::{existing_offset, MemoryLayout, Operand, SsaProgram, ValueFacts};
        let base = VReg::scalar(0);
        let distance = VReg::scalar(1);
        let bias = VReg::scalar(2);
        let decoy = VReg::vector(3);
        let actual = VReg::vector(4);
        let mut constant = SsaOp::new(0, Engine::Load, Opcode::Const, Some(distance), vec![Operand::Imm(12)]);
        constant.produces_constant = Some(12);
        let sum = mk(Engine::Alu, Opcode::Sub, bias, &[base, distance]);
        let mut unrelated = mk(Engine::Valu, Opcode::Vbroadcast, decoy, &[distance]);
        unrelated.delta_vreg = Some(bias);
        let supply = mk(Engine::Valu, Opcode::Vbroadcast, actual, &[bias]);
        let program = SsaProgram {
            ops: vec![constant, sum, unrelated, supply],
            vreg_def: Default::default(),
            vreg_count: 5,
            const_alternatives: Vec::new(),
            zero_vreg: Some(base),
            vector_group_lanes: Default::default(),
        };
        let graph = SsaGraph::new(&program.ops, &program.vector_group_lanes);
        let values = ValueFacts::compute(&graph, Some(base), &MemoryLayout::problem(8), &[]);
        assert_eq!(existing_offset(&program, &graph, &values, base, (-12i32) as u32, 3), None);
        assert_eq!(existing_offset(&program, &graph, &values, base, (-12i32) as u32, 4), Some(actual));
    }

    #[test]
    fn carries_linear_bias_through_wrapping_product() {
        let scalar = |id| VReg::scalar(id);
        let base = scalar(1);
        let other = scalar(2);
        let factor = scalar(3);
        let product = scalar(4);
        let negative = scalar(5);
        let mixed = scalar(6);
        let ops = [
            SsaOp::new(
                0,
                Engine::Load,
                Opcode::Const,
                Some(factor),
                vec![crate::types::Operand::Imm(i64::from(u32::MAX))],
            ),
            mk(Engine::Alu, Opcode::Mul, product, &[base, factor]),
            mk(Engine::Alu, Opcode::Sub, negative, &[base, product]),
            mk(Engine::Alu, Opcode::Add, mixed, &[negative, other]),
        ];
        let lanes = Default::default();
        let zero = Some(scalar(0));
        let graph = SsaGraph::new(&ops, &lanes);
        let result = linear_bias(&graph, negative, zero, 12).unwrap();
        assert_eq!((result.base, result.scale, result.constant), (Some(base), 2, 0));
        assert!(linear_bias(&graph, mixed, zero, 12).is_none());
        let renamed = LinearBias { base: Some(other), scale: 1, constant: 0 };
        assert!(result.add(renamed).is_none());
    }
}
