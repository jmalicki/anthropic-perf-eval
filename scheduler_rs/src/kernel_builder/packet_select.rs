//! Scratch contract for a select over four child-first records.
//!
//! The packet loads retain their ordinary main-memory footprints. Their scratch
//! destinations advance by two words. Each load leaves its two child fields
//! intact when the following load overwrites its six trailing words. A tail
//! selector reverses load order, preserving the last two fields instead.

use std::collections::{HashMap, HashSet};

use crate::types::{Engine, MemEdgeKind, Opcode, Operand, SsaOp, VReg, VLEN};

const STRIDE: usize = 2;

/// Whether another VLOAD in this parity chain overwrites the selected field.
pub(super) fn overlaps_next_packet(tail: bool, field: usize) -> bool {
    if tail { field < VLEN - STRIDE } else { field >= STRIDE }
}

pub(crate) const PACKETS: usize = VLEN / STRIDE;
const WINDOW: usize = VLEN + STRIDE * (PACKETS - 1);

#[derive(Clone, Copy)]
pub(crate) struct PacketSelect {
    pub predicate: VReg,
    pub packets: [VReg; PACKETS],
    pub dest: VReg,
    pub parity: usize,
    /// Bit 1 of the encoded readout. Bit 0 remains the demanded lane parity.
    pub tail: bool,
}

impl PacketSelect {
    pub fn parse(op: &SsaOp) -> Result<Self, String> {
        let [Operand::VReg(predicate), Operand::VReg(a), Operand::VReg(b), Operand::VReg(c), Operand::VReg(d), Operand::Imm(parity)] =
            op.srcs.as_slice()
        else {
            return Err(format!("malformed demanded packet select {}", op.id));
        };
        let packets = [*a, *b, *c, *d];
        let dest = op.dest.filter(VReg::is_vector);
        if let Some(dest) = dest.filter(|_| {
            op.engine == Engine::Flow
                && predicate.is_vector()
                && packets.iter().all(VReg::is_vector)
                && matches!(parity, 0..=3)
        }) {
            return Ok(Self {
                predicate: *predicate,
                packets,
                dest,
                parity: (*parity as usize) % 2,
                tail: *parity >= 2,
            });
        }
        Err(format!(
            "invalid demanded packet select operands at {}",
            op.id
        ))
    }

    pub fn width(self) -> usize {
        WINDOW + self.parity.max(usize::from(self.tail))
    }

    pub fn packet_offset(self, index: usize) -> usize {
        self.parity + STRIDE * index
    }

    pub fn arm_bases(self, addresses: &HashMap<VReg, i64>) -> Result<[i64; 2], String> {
        let left = addresses[&self.packets[0]] - self.parity as i64;
        // For each live lane l = parity + 2*i, left+l and right+l are
        // the paired fields of packet i after adding its field offset. Both bases are full-width.
        if left < 0
            || self.packets.iter().enumerate().any(|(i, packet)| {
                addresses.get(packet) != Some(&(left + self.packet_offset(i) as i64))
            })
        {
            return Err(format!("misaligned child arms for {:?}", self.dest));
        }
        let start = left + if self.tail { 6 } else { 0 };
        Ok([start, start + 1])
    }
}

pub(crate) fn selections(ops: &[SsaOp]) -> impl Iterator<Item = &SsaOp> {
    ops.iter()
        .filter(|op| op.opcode == Opcode::DemandedPacketSelect)
}

/// Prove the relative layout from the live SSA. Returns the same edges for
/// scheduling and for checking a final calendar, including zero-lag WAR.
pub(crate) fn scratch_edges(
    ops: &[SsaOp],
    groups: &HashMap<VReg, Vec<VReg>>,
) -> Result<Vec<(usize, usize, MemEdgeKind)>, String> {
    if selections(ops).next().is_none() {
        return Ok(Vec::new());
    }
    let defs: HashMap<_, _> = ops
        .iter()
        .enumerate()
        .filter_map(|(i, op)| op.dest.map(|dest| (dest, i)))
        .collect();
    let mut packet_vecs = HashSet::new();
    let mut packet_fields = HashMap::new();
    let mut selects = HashMap::new();
    let mut dead_outputs = HashSet::new();
    let mut edges = Vec::new();
    for (index, op) in ops
        .iter()
        .enumerate()
        .filter(|(_, op)| op.opcode == Opcode::DemandedPacketSelect)
    {
        let select = PacketSelect::parse(op)?;
        let outputs = groups
            .get(&select.dest)
            .filter(|lanes| lanes.len() == VLEN)
            .ok_or_else(|| format!("demanded packet select {} needs output lane aliases", op.id))?;
        dead_outputs.insert(select.dest);
        for (lane, &reg) in outputs.iter().enumerate() {
            if lane % STRIDE != select.parity {
                dead_outputs.insert(reg);
            }
        }
        let mut loads = [0; PACKETS];
        let mut location = None;
        for (i, &packet) in select.packets.iter().enumerate() {
            let load = *defs
                .get(&packet)
                .ok_or_else(|| format!("missing packet {:?}", packet))?;
            let producer = &ops[load];
            if load >= index
                || (i > 0 && if select.tail { load >= loads[i - 1] } else { load <= loads[i - 1] })
                || producer.engine != Engine::Load
                || producer.opcode != Opcode::Vload
                || !producer
                    .mem_loc
                    .is_some_and(|loc| loc.width as usize == VLEN)
                || (i > 0 && producer.mem_loc != location)
                || !packet_vecs.insert(packet)
            {
                return Err(format!(
                    "invalid full-width packet producer {} in select {}",
                    producer.id, op.id
                ));
            }
            location = producer.mem_loc;
            loads[i] = load;
            if i > 0 {
                // The complete eight-word writes overlap. They cannot coissue.
                let prior = loads[i - 1];
                edges.push((prior.min(load), prior.max(load), MemEdgeKind::Waw));
            }
        }
        for (i, &packet) in select.packets.iter().enumerate() {
            let fields = groups
                .get(&packet)
                .filter(|fields| fields.len() == VLEN)
                .ok_or_else(|| format!("missing field aliases for packet {:?}", packet))?;
            for (field, &reg) in fields.iter().enumerate() {
                let clobber = if select.tail {
                    (overlaps_next_packet(true, field) && i > 0).then(|| loads[i - 1])
                } else {
                    (overlaps_next_packet(false, field) && i + 1 < PACKETS).then(|| loads[i + 1])
                };
                packet_fields.insert(reg, (loads[i], clobber));
            }
        }
        selects.insert(index, select);
    }
    for (index, op) in ops.iter().enumerate() {
        for reg in op
            .reads()
            .chain(op.keep_live.iter().flatten().copied())
            .chain(op.delta_vreg)
        {
            if dead_outputs.contains(&reg) {
                return Err(format!(
                    "op {} observes an undemanded packet select output",
                    op.id
                ));
            }
            if packet_vecs.contains(&reg)
                && !selects
                    .get(&index)
                    .is_some_and(|select| select.packets.contains(&reg))
            {
                return Err(format!(
                    "op {} observes a complete overlapping packet",
                    op.id
                ));
            }
            if let Some(&(load, clobber)) = packet_fields.get(&reg) {
                // ALU ops and scalar stores (an anchor bank) read single fields.
                if !matches!(op.engine, Engine::Alu | Engine::Store) || index <= load {
                    return Err(format!(
                        "op {} cannot read an overlapping packet field",
                        op.id
                    ));
                }
                if let Some(writer) = clobber {
                    if index >= writer {
                        return Err(format!(
                            "op {} reads a packet field after its overwrite",
                            op.id
                        ));
                    }
                    edges.push((index, writer, MemEdgeKind::War));
                }
            }
        }
    }
    edges.sort_unstable();
    edges.dedup();
    Ok(edges)
}
