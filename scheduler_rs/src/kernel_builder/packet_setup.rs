//! Materialize the depth-5/6 parent and its two children in consumed index memory.

use crate::types::{MemLocation, MemRegion, Opcode, VLEN};

use super::tick_tock_ssa::SsaTickTockKernelBuilder;

impl SsaTickTockKernelBuilder {
    /// Emit after the input index loads. Fixed index-region stores acquire the
    /// necessary WAR/RAW/WAW edges against input reads, packet reads and final stores.
    pub(super) fn emit_packet_setup(&mut self) {
        const PARENTS: usize = 1 << 5;
        const WORDS: usize = 3 * PARENTS;
        let forest = self.ctx.forest_p.unwrap();
        let indices = self.ctx.idx_p.unwrap();
        let mask = self.ctx.stage5_xor_s.unwrap();

        // Nodes at these two depths form a contiguous 96-word band in heap order.
        let mut heap_words = Vec::with_capacity(WORDS);
        // Each batch vector already materializes its offset. Reuse those scalars
        // for the packet addresses so only the band origin needs a flow slot.
        let band = self.emit.emit_add_imm(forest, (PARENTS - 1) as i64);
        for offset in (0..WORDS).step_by(VLEN) {
            let tree_offset = (PARENTS - 1 + offset) as i64;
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

        for offset in (0..WORDS).step_by(VLEN) {
            let (packet_block, lanes) = self.emit.fresh_vector_group();
            for (i, lane) in lanes.into_iter().enumerate() {
                let word = offset + i;
                let parent = word / 3;
                let heap_offset = match word % 3 {
                    0 => parent,
                    arm => PARENTS + 2 * parent + arm - 1,
                };
                self.emit.emit_alu_into(Opcode::Xor, heap_words[heap_offset], mask, lane);
            }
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
