//! Materialize subtree records in consumed index memory.

use crate::types::{MemLocation, MemOffset, MemRegion, Opcode, VLEN};

use super::tick_tock_ssa::SsaTickTockKernelBuilder;

#[derive(Clone, Copy)]
pub(super) struct PacketTable {
    pub depth: usize,
    pub levels: usize,
    pub offset: usize,
    pub aligned: bool,
}

impl PacketTable {
    fn parents(self) -> usize {
        1 << self.depth
    }

    fn record_words(self) -> usize {
        (1 << self.levels) - 1
    }

    pub fn stride(self) -> usize {
        if self.aligned { VLEN } else { self.record_words() }
    }

    pub fn stored_words(self) -> usize {
        self.parents() * self.stride()
    }

    pub fn tree_end(self) -> usize {
        self.parents() * (1 << self.levels) - 1
    }

    pub fn read_end(self) -> usize {
        self.offset + self.stored_words() - self.stride() + VLEN
    }

    pub fn read_location(self) -> MemLocation {
        let lo = self.offset as i64;
        MemLocation {
            region: MemRegion::Indices,
            offset: MemOffset::Range {
                lo,
                hi: lo + ((self.parents() - 1) * self.stride()) as i64 + 1,
            },
            width: VLEN as u32,
        }
    }

    /// Translate a breadth-first record position into its offset in the source band.
    /// At descendant level k, the band has (2^k - 1) nodes on earlier levels per parent.
    fn heap_offset(self, parent: usize, word: usize) -> usize {
        let level_width = 1 << (word + 1).ilog2();
        (self.parents() - 1) * (level_width - 1) + level_width * parent + word
    }
}

impl SsaTickTockKernelBuilder {
    /// Emit after the input index loads. Fixed index-region stores acquire the
    /// necessary WAR/RAW/WAW edges against input reads, packet reads and final stores.
    pub(super) fn emit_packet_setup(&mut self, table: PacketTable) {
        let parents = table.parents();
        let words = table.record_words() * parents;
        let forest = self.ctx.forest_p.unwrap();
        let indices = self.ctx.idx_p.unwrap();
        let mask = self.ctx.stage5_xor_s.unwrap();

        // Nodes at the packet depths form a contiguous band in heap order.
        let mut heap_words = Vec::with_capacity(words);
        // Each batch vector already materializes its offset. Reuse those scalars
        // for the packet addresses so only the band origin needs a flow slot.
        let band = self.emit.emit_add_imm(forest, (parents - 1) as i64);
        for offset in (0..words).step_by(VLEN) {
            let tree_offset = (parents - 1 + offset) as i64;
            let address = if offset == 0 {
                band
            } else {
                let off = self.emit.emit_const_choice(offset as i64);
                self.emit.emit_alu(Opcode::Add, band, off)
            };
            self.emit.set_next_mem_loc(MemLocation::block(MemRegion::Tree, tree_offset, VLEN as u32));
            let block = self.emit.emit_vload(address);
            heap_words.extend(self.emit.decompose_vector(block));
        }

        for offset in (0..table.stored_words()).step_by(VLEN) {
            let (packet_block, lanes) = self.emit.fresh_vector_group();
            for (i, lane) in lanes.into_iter().enumerate() {
                let word = offset + i;
                let parent = word / table.stride();
                // Fill alignment lanes by repeating the start of the record.
                let record_word = (word % table.stride()) % table.record_words();
                let heap_offset = table.heap_offset(parent, record_word);
                self.emit.emit_alu_into(Opcode::Xor, heap_words[heap_offset], mask, lane);
            }
            let offset = offset + table.offset;
            let address = if offset == 0 {
                indices
            } else {
                let off = self.emit.emit_const_choice(offset as i64);
                self.emit.emit_alu(Opcode::Add, indices, off)
            };
            self.emit.set_next_mem_loc(MemLocation::block(MemRegion::Indices, offset as i64, VLEN as u32));
            self.emit.emit_vstore(address, packet_block);
        }
    }
}
