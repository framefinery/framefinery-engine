#[derive(Debug, Clone, PartialEq, Eq)]
struct Av2TxbEntropyContexts {
    y_above: Vec<u8>,
    y_left: Vec<u8>,
    u_above: Vec<u8>,
    u_left: Vec<u8>,
    v_above: Vec<u8>,
    v_left: Vec<u8>,
}

impl Av2TxbEntropyContexts {
    fn new(visible_rows_mi: usize, visible_cols_mi: usize) -> Self {
        Self {
            y_above: vec![0; visible_cols_mi],
            y_left: vec![0; visible_rows_mi],
            u_above: vec![0; visible_cols_mi],
            u_left: vec![0; visible_rows_mi],
            v_above: vec![0; visible_cols_mi],
            v_left: vec![0; visible_rows_mi],
        }
    }

    fn clear_leaf(
        &mut self,
        row_mi: usize,
        col_mi: usize,
        block_size: Av2MvpBlockSize,
        visible_rows_mi: usize,
        visible_cols_mi: usize,
        chroma_format: Av2ChromaFormat,
    ) {
        let txb_width = block_size
            .tx4x4_width()
            .min(visible_cols_mi.saturating_sub(col_mi));
        let txb_height = block_size
            .tx4x4_height()
            .min(visible_rows_mi.saturating_sub(row_mi));
        for col in col_mi..(col_mi + txb_width).min(self.y_above.len()) {
            self.y_above[col] = 0;
        }
        for row in row_mi..(row_mi + txb_height).min(self.y_left.len()) {
            self.y_left[row] = 0;
        }

        let chroma_span = chroma_tx4x4_span(
            Av2TileDecision {
                kind: Av2TileDecisionKind::Partition(Av2MvpPartition::None),
                row: row_mi,
                col: col_mi,
                block_size,
            },
            visible_rows_mi,
            visible_cols_mi,
            chroma_format,
        );
        for col in
            chroma_span.col..(chroma_span.col + chroma_span.width).min(self.u_above.len())
        {
            self.u_above[col] = 0;
            self.v_above[col] = 0;
        }
        for row in chroma_span.row..(chroma_span.row + chroma_span.height).min(self.u_left.len()) {
            self.u_left[row] = 0;
            self.v_left[row] = 0;
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
struct Av2IntrabcContext {
    coded: Vec<bool>,
    ibc: Vec<bool>,
    skip: Vec<bool>,
    rows: usize,
    cols: usize,
}

impl Av2IntrabcContext {
    fn new(visible_rows_mi: usize, visible_cols_mi: usize) -> Self {
        Self {
            coded: vec![false; visible_rows_mi * visible_cols_mi],
            ibc: vec![false; visible_rows_mi * visible_cols_mi],
            skip: vec![false; visible_rows_mi * visible_cols_mi],
            rows: visible_rows_mi,
            cols: visible_cols_mi,
        }
    }

    fn intrabc_ctx(&self, row_mi: usize, col_mi: usize, block_size: Av2MvpBlockSize) -> usize {
        // AV2 v1.0.0 read_intra_frame_mode_info()/get_intrabc_ctx(): the
        // context is derived from the first two available spatial neighbors
        // in AVM's bottom-left, above-right, left, above scan. At a 64x64 SB
        // top boundary AVM suppresses above/above-right for this context.
        self.neighbor_sum(row_mi, col_mi, block_size, true, |state| state.ibc)
    }

    fn skip_txfm_ctx(&self, row_mi: usize, col_mi: usize, block_size: Av2MvpBlockSize) -> usize {
        // AV2 v1.0.0 read_skip_txfm()/get_txb_ctx() uses neighboring
        // skip_txfm state from the same two-neighbor scan, but the line-buffer
        // variant keeps above/above-right available at SB top boundaries.
        self.neighbor_sum(row_mi, col_mi, block_size, false, |state| state.skip)
    }

    fn update_leaf(
        &mut self,
        row_mi: usize,
        col_mi: usize,
        block_size: Av2MvpBlockSize,
        use_intrabc: bool,
        skip_txfm: bool,
    ) {
        for row in row_mi..(row_mi + block_size.mi_height()).min(self.rows) {
            for col in col_mi..(col_mi + block_size.mi_width()).min(self.cols) {
                let index = row * self.cols + col;
                self.coded[index] = true;
                self.ibc[index] = use_intrabc;
                self.skip[index] = skip_txfm;
            }
        }
    }

    fn neighbor_sum(
        &self,
        row_mi: usize,
        col_mi: usize,
        block_size: Av2MvpBlockSize,
        suppress_above_at_sb_top: bool,
        value: impl Fn(Av2IntrabcNeighborState) -> bool,
    ) -> usize {
        let not_at_sb_top_boundary = row_mi % PARTITION_CONTEXT_DIM != 0;
        let include_above = !suppress_above_at_sb_top || not_at_sb_top_boundary;
        let mut count = 0usize;
        let mut sum = 0usize;

        let mut push = |state: Option<Av2IntrabcNeighborState>| {
            if count >= 2 {
                return;
            }
            if let Some(state) = state {
                sum += usize::from(value(state));
                count += 1;
            }
        };

        push(self.bottom_left_state(row_mi, col_mi, block_size));
        if include_above {
            push(self.above_right_state(row_mi, col_mi, block_size));
        }
        push(self.left_state(row_mi, col_mi));
        if include_above {
            push(self.above_state(row_mi, col_mi));
        }
        sum
    }

    fn state_at(&self, row_mi: usize, col_mi: usize) -> Option<Av2IntrabcNeighborState> {
        if row_mi >= self.rows || col_mi >= self.cols {
            return None;
        }
        let index = row_mi * self.cols + col_mi;
        self.coded[index].then_some(Av2IntrabcNeighborState {
            ibc: self.ibc[index],
            skip: self.skip[index],
        })
    }

    fn bottom_left_state(
        &self,
        row_mi: usize,
        col_mi: usize,
        block_size: Av2MvpBlockSize,
    ) -> Option<Av2IntrabcNeighborState> {
        col_mi
            .checked_sub(1)
            .and_then(|col| self.state_at(row_mi + block_size.mi_height().saturating_sub(1), col))
    }

    fn above_right_state(
        &self,
        row_mi: usize,
        col_mi: usize,
        block_size: Av2MvpBlockSize,
    ) -> Option<Av2IntrabcNeighborState> {
        row_mi
            .checked_sub(1)
            .and_then(|row| self.state_at(row, col_mi + block_size.mi_width().saturating_sub(1)))
    }

    fn left_state(&self, row_mi: usize, col_mi: usize) -> Option<Av2IntrabcNeighborState> {
        col_mi
            .checked_sub(1)
            .and_then(|col| self.state_at(row_mi, col))
    }

    fn above_state(&self, row_mi: usize, col_mi: usize) -> Option<Av2IntrabcNeighborState> {
        row_mi
            .checked_sub(1)
            .and_then(|row| self.state_at(row, col_mi))
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
struct Av2IntrabcNeighborState {
    ibc: bool,
    skip: bool,
}

#[derive(Debug, Clone, PartialEq, Eq)]
struct Av2InterModeContext {
    coded: Vec<bool>,
    inter: Vec<bool>,
    ref_frame: Vec<u8>,
    newmv: Vec<bool>,
    mv_row_px: Vec<i16>,
    mv_col_px: Vec<i16>,
    leaf_col_offset: Vec<u8>,
    rows: usize,
    cols: usize,
}

impl Av2InterModeContext {
    fn new(visible_rows_mi: usize, visible_cols_mi: usize) -> Self {
        Self {
            coded: vec![false; visible_rows_mi * visible_cols_mi],
            inter: vec![false; visible_rows_mi * visible_cols_mi],
            ref_frame: vec![0; visible_rows_mi * visible_cols_mi],
            newmv: vec![false; visible_rows_mi * visible_cols_mi],
            mv_row_px: vec![0; visible_rows_mi * visible_cols_mi],
            mv_col_px: vec![0; visible_rows_mi * visible_cols_mi],
            leaf_col_offset: vec![0; visible_rows_mi * visible_cols_mi],
            rows: visible_rows_mi,
            cols: visible_cols_mi,
        }
    }

    fn intra_inter_ctx(
        &self,
        row_mi: usize,
        col_mi: usize,
        block_size: Av2MvpBlockSize,
    ) -> usize {
        // AVM forms the line-buffer list in this order and uses its first
        // two available entries, including both entries if they name the
        // same neighboring block.
        let mut neighbors = [
            self.bottom_left_state(row_mi, col_mi, block_size),
            self.above_right_state(row_mi, col_mi, block_size),
            self.left_state(row_mi, col_mi),
            self.above_state(row_mi, col_mi),
        ]
        .into_iter()
        .flatten();
        match (neighbors.next(), neighbors.next()) {
            (Some(first), Some(second)) => match (!first.inter, !second.inter) {
                (true, true) => 3,
                (true, false) | (false, true) => 1,
                (false, false) => 0,
            },
            (Some(neighbor), None) => 2 * usize::from(!neighbor.inter),
            (None, _) => 0,
        }
    }

    fn inter_single_mode_ctx(
        &self,
        row_mi: usize,
        col_mi: usize,
        block_size: Av2MvpBlockSize,
        ref_frame: u8,
    ) -> usize {
        let row = [
            self.above_right_state(row_mi, col_mi, block_size),
            self.above_state(row_mi, col_mi),
        ];
        let col = [
            self.bottom_left_state(row_mi, col_mi, block_size),
            self.left_state(row_mi, col_mi),
        ];
        let matches_ref = |state: Av2InterNeighborState| state.inter && state.ref_frame == ref_frame;
        let row_match = row.into_iter().flatten().any(matches_ref);
        let col_match = col.into_iter().flatten().any(matches_ref);
        // AVM scans both endpoints of each edge. A farther endpoint cannot
        // suppress a matching or NEWMV neighbor at the nearer endpoint.
        let any_newmv = row
            .into_iter()
            .chain(col)
            .flatten()
            .any(|state| matches_ref(state) && state.newmv);
        usize::from(row_match) + usize::from(col_match) + 2 * usize::from(any_newmv)
    }

    fn single_ref_ctx(
        &self,
        row_mi: usize,
        col_mi: usize,
        ref_frame: u8,
        total_refs: usize,
    ) -> usize {
        let mut this_ref_count = 0usize;
        let mut next_refs_count = 0usize;
        for state in [self.left_state(row_mi, col_mi), self.above_state(row_mi, col_mi)]
            .into_iter()
            .flatten()
            .filter(|state| state.inter)
        {
            if state.ref_frame == ref_frame {
                this_ref_count += 1;
            } else if usize::from(state.ref_frame) > usize::from(ref_frame)
                && usize::from(state.ref_frame) < total_refs
            {
                next_refs_count += 1;
            }
        }
        match this_ref_count.cmp(&next_refs_count) {
            std::cmp::Ordering::Less => 0,
            std::cmp::Ordering::Equal => 1,
            std::cmp::Ordering::Greater => 2,
        }
    }

    fn update_leaf(
        &mut self,
        row_mi: usize,
        col_mi: usize,
        block_size: Av2MvpBlockSize,
        inter: bool,
        ref_frame: u8,
        newmv: bool,
        mv_row_px: i16,
        mv_col_px: i16,
    ) {
        for row in row_mi..(row_mi + block_size.mi_height()).min(self.rows) {
            for col in col_mi..(col_mi + block_size.mi_width()).min(self.cols) {
                let index = row * self.cols + col;
                self.coded[index] = true;
                self.inter[index] = inter;
                self.ref_frame[index] = ref_frame;
                self.newmv[index] = newmv;
                self.mv_row_px[index] = mv_row_px;
                self.mv_col_px[index] = mv_col_px;
                // Every leaf is at most one superblock wide, so its
                // column offset fits in a byte at any tile width.
                self.leaf_col_offset[index] =
                    u8::try_from(col - col_mi).expect("AV2 leaf column offset fits in one byte");
            }
        }
    }

    fn nearest_ref_mv(
        &self,
        row: usize,
        col: usize,
        block_size: Av2MvpBlockSize,
        ref_frame: u8,
    ) -> (i16, i16) {
        // The current profile writes DRL zero and disables temporal and
        // bank candidates and DRL reordering. Duplicate vectors and their
        // weights cannot displace the first eligible vector in this order.
        let width = block_size.mi_width();
        let height = block_size.mi_height();
        let sb_mi = MVP_SUPERBLOCK_SIZE / MI_SIZE;
        let top = row.checked_sub(1);
        let left = col.checked_sub(1);
        let bottom = row + height - 1;
        let right = col + width - 1;
        let sb_top_edge = row % sb_mi == 0;
        let upper_edge_right = if sb_top_edge {
            (col + width.saturating_sub(2)) & !1
        } else {
            right
        };
        let upper_edge_left = (width > if sb_top_edge { 2 } else { 1 }).then_some(col);
        let diagonal_right = (width <= sb_mi
            && (sb_top_edge || (right + 1) / sb_mi == col / sb_mi))
            .then_some(if sb_top_edge {
                (right + 1) & !1
            } else {
                right + 1
            });
        let diagonal_bottom =
            (height <= sb_mi && (bottom + 1) / sb_mi == row / sb_mi).then_some(bottom + 1);
        let upper_left = if sb_top_edge {
            col.checked_sub(2).map(|col| col & !1)
        } else {
            left
        };

        let motion_at = |probe_row: Option<usize>, probe_col: Option<usize>| {
            let (r, c) = probe_row.zip(probe_col)?;
            let state = self.state_at(r, c)?;
            (state.inter && state.ref_frame == ref_frame)
                .then_some((state.mv_row_px, state.mv_col_px))
        };
        let near = [
            (Some(bottom), left),
            (top, Some(upper_edge_right)),
            ((height > 1).then_some(row), left),
            (top, upper_edge_left),
            (diagonal_bottom, left),
            (top, diagonal_right),
            (top, upper_left),
        ]
        .into_iter()
        .find_map(|(r, c)| motion_at(r, c));
        if let Some(prediction) = near {
            return prediction;
        }

        // A farther-left probe must name a different leaf than its
        // neighboring inner probe, even when the inner leaf is intra.
        let farther_left = col.checked_sub(3 - usize::from(width == 1 && col % 2 == 1));
        let leaf_start = |r: usize, c: usize| {
            self.state_at(r, c)
                .map(|_| c - usize::from(self.leaf_col_offset[r * self.cols + c]))
        };
        [Some(bottom), (height > 1).then_some(row)]
            .into_iter()
            .flatten()
            .find_map(|r| {
                let near_leaf = left.and_then(|c| leaf_start(r, c));
                let far = farther_left.filter(|&c| {
                    leaf_start(r, c).is_some_and(|far_leaf| Some(far_leaf) != near_leaf)
                });
                motion_at(Some(r), far)
            })
            .unwrap_or((0, 0))
    }

    fn state_at(&self, row_mi: usize, col_mi: usize) -> Option<Av2InterNeighborState> {
        if row_mi >= self.rows || col_mi >= self.cols {
            return None;
        }
        let index = row_mi * self.cols + col_mi;
        self.coded[index].then_some(Av2InterNeighborState {
            inter: self.inter[index],
            ref_frame: self.ref_frame[index],
            newmv: self.newmv[index],
            mv_row_px: self.mv_row_px[index],
            mv_col_px: self.mv_col_px[index],
        })
    }

    fn bottom_left_state(
        &self,
        row_mi: usize,
        col_mi: usize,
        block_size: Av2MvpBlockSize,
    ) -> Option<Av2InterNeighborState> {
        col_mi
            .checked_sub(1)
            .and_then(|col| self.state_at(row_mi + block_size.mi_height().saturating_sub(1), col))
    }

    fn above_right_state(
        &self,
        row_mi: usize,
        col_mi: usize,
        block_size: Av2MvpBlockSize,
    ) -> Option<Av2InterNeighborState> {
        row_mi
            .checked_sub(1)
            .and_then(|row| self.state_at(row, col_mi + block_size.mi_width().saturating_sub(1)))
    }

    fn left_state(&self, row_mi: usize, col_mi: usize) -> Option<Av2InterNeighborState> {
        col_mi
            .checked_sub(1)
            .and_then(|col| self.state_at(row_mi, col))
    }

    fn above_state(&self, row_mi: usize, col_mi: usize) -> Option<Av2InterNeighborState> {
        row_mi
            .checked_sub(1)
            .and_then(|row| self.state_at(row, col_mi))
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Av2ActiveInterLeaf {
    Skip { row: usize, col: usize },
    Residual {
        row: usize,
        col: usize,
        mv_row_px: i16,
        mv_col_px: i16,
    },
}

impl Av2ActiveInterLeaf {
    fn origin(self) -> (usize, usize) {
        match self {
            Self::Skip { row, col } | Self::Residual { row, col, .. } => (row, col),
        }
    }
}

fn active_inter_leaf_matches(
    active_inter_leaf: Option<Av2ActiveInterLeaf>,
    decision: Av2TileDecision,
) -> Option<Av2ActiveInterLeaf> {
    let active_inter_leaf = active_inter_leaf?;
    let (row, col) = active_inter_leaf.origin();
    (row == decision.row && col == decision.col).then_some(active_inter_leaf)
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
struct Av2InterNeighborState {
    inter: bool,
    ref_frame: u8,
    newmv: bool,
    mv_row_px: i16,
    mv_col_px: i16,
}

fn write_inter_globalmv_skip(
    writer: &mut Av2EntropyWriter,
    decision: Av2TileDecision,
    skip_context: &Av2IntrabcContext,
    inter_context: &Av2InterModeContext,
    total_refs: usize,
) {
    write_inter_intra_flag(writer, decision, inter_context, true);

    let skip_ctx = skip_context.skip_txfm_ctx(decision.row, decision.col, decision.block_size);
    let mut skip_cdf = DEFAULT_SKIP_TXFM_CDFS[skip_ctx];
    writer.write_symbol_with_static_cdf_key(
        "tile.inter.skip_txfm",
        inter_skip_txfm_static_cdf_key(skip_ctx),
        1,
        &mut skip_cdf,
        2,
        false,
    );

    if total_refs > 1 {
        let single_ref_ctx = inter_context.single_ref_ctx(decision.row, decision.col, 0, total_refs);
        let mut single_ref_cdf = DEFAULT_SINGLE_REF_CDFS[single_ref_ctx][0];
        writer.write_symbol_with_static_cdf_key(
            "tile.inter.single_ref",
            inter_single_ref_static_cdf_key(single_ref_ctx),
            1,
            &mut single_ref_cdf,
            2,
            false,
        );
    }

    let mode_ctx =
        inter_context.inter_single_mode_ctx(decision.row, decision.col, decision.block_size, 0);
    let mut mode_cdf = DEFAULT_INTER_SINGLE_MODE_CDFS[mode_ctx];
    writer.write_symbol_with_static_cdf_key(
        "tile.inter.single_mode",
        inter_single_mode_static_cdf_key(mode_ctx),
        1,
        &mut mode_cdf,
        3,
        false,
    );
}

fn write_inter_globalmv_residual(
    writer: &mut Av2EntropyWriter,
    decision: Av2TileDecision,
    skip_context: &Av2IntrabcContext,
    inter_context: &Av2InterModeContext,
    total_refs: usize,
) {
    write_inter_intra_flag(writer, decision, inter_context, true);

    let skip_ctx = skip_context.skip_txfm_ctx(decision.row, decision.col, decision.block_size);
    let mut skip_cdf = DEFAULT_SKIP_TXFM_CDFS[skip_ctx];
    writer.write_symbol_with_static_cdf_key(
        "tile.inter.skip_txfm",
        inter_skip_txfm_static_cdf_key(skip_ctx),
        0,
        &mut skip_cdf,
        2,
        false,
    );

    if total_refs > 1 {
        let single_ref_ctx = inter_context.single_ref_ctx(decision.row, decision.col, 0, total_refs);
        let mut single_ref_cdf = DEFAULT_SINGLE_REF_CDFS[single_ref_ctx][0];
        writer.write_symbol_with_static_cdf_key(
            "tile.inter.single_ref",
            inter_single_ref_static_cdf_key(single_ref_ctx),
            1,
            &mut single_ref_cdf,
            2,
            false,
        );
    }

    let mode_ctx =
        inter_context.inter_single_mode_ctx(decision.row, decision.col, decision.block_size, 0);
    let mut mode_cdf = DEFAULT_INTER_SINGLE_MODE_CDFS[mode_ctx];
    writer.write_symbol_with_static_cdf_key(
        "tile.inter.single_mode",
        inter_single_mode_static_cdf_key(mode_ctx),
        1,
        &mut mode_cdf,
        3,
        false,
    );
}

fn write_inter_intra_flag(
    writer: &mut Av2EntropyWriter,
    decision: Av2TileDecision,
    inter_context: &Av2InterModeContext,
    is_inter: bool,
) {
    let intra_inter_ctx = inter_context.intra_inter_ctx(decision.row, decision.col, decision.block_size);
    let mut intra_inter_cdf = DEFAULT_INTRA_INTER_CDFS[intra_inter_ctx];
    writer.write_symbol_with_static_cdf_key(
        "tile.inter.is_inter",
        inter_is_inter_static_cdf_key(intra_inter_ctx),
        usize::from(is_inter),
        &mut intra_inter_cdf,
        2,
        false,
    );
}

const AV2_INTER_MV_FIELD_NAMES: Av2OnePelMvFieldNames = Av2OnePelMvFieldNames {
    shell_set: "tile.inter.mv.shell_set",
    shell_class0: "tile.inter.mv.shell_class0",
    shell_class1: "tile.inter.mv.shell_class1",
    shell_offset_low: "tile.inter.mv.shell_offset_low",
    shell_offset_class2: "tile.inter.mv.shell_offset_class2",
    shell_offset: "tile.inter.mv.shell_offset",
    col_gt: "tile.inter.mv.col_gt",
    col_remainder: "tile.inter.mv.col_remainder",
    col_index: "tile.inter.mv.col_index",
};

fn write_inter_newmv_skip(
    writer: &mut Av2EntropyWriter,
    decision: Av2TileDecision,
    skip_context: &Av2IntrabcContext,
    inter_context: &Av2InterModeContext,
    total_refs: usize,
    mv_row_px: i16,
    mv_col_px: i16,
) {
    write_inter_newmv(
        writer,
        decision,
        skip_context,
        inter_context,
        total_refs,
        mv_row_px,
        mv_col_px,
        true,
    );
}

fn write_inter_newmv_residual(
    writer: &mut Av2EntropyWriter,
    decision: Av2TileDecision,
    skip_context: &Av2IntrabcContext,
    inter_context: &Av2InterModeContext,
    total_refs: usize,
    mv_row_px: i16,
    mv_col_px: i16,
) {
    write_inter_newmv(
        writer,
        decision,
        skip_context,
        inter_context,
        total_refs,
        mv_row_px,
        mv_col_px,
        false,
    );
}

#[allow(clippy::too_many_arguments)]
fn write_inter_newmv(
    writer: &mut Av2EntropyWriter,
    decision: Av2TileDecision,
    skip_context: &Av2IntrabcContext,
    inter_context: &Av2InterModeContext,
    total_refs: usize,
    mv_row_px: i16,
    mv_col_px: i16,
    skip_txfm: bool,
) {
    let intra_inter_ctx = inter_context.intra_inter_ctx(decision.row, decision.col, decision.block_size);
    let mut intra_inter_cdf = DEFAULT_INTRA_INTER_CDFS[intra_inter_ctx];
    writer.write_symbol_with_static_cdf_key(
        "tile.inter.is_inter",
        inter_is_inter_static_cdf_key(intra_inter_ctx),
        1,
        &mut intra_inter_cdf,
        2,
        false,
    );

    let skip_ctx = skip_context.skip_txfm_ctx(decision.row, decision.col, decision.block_size);
    let mut skip_cdf = DEFAULT_SKIP_TXFM_CDFS[skip_ctx];
    writer.write_symbol_with_static_cdf_key(
        "tile.inter.skip_txfm",
        inter_skip_txfm_static_cdf_key(skip_ctx),
        usize::from(skip_txfm),
        &mut skip_cdf,
        2,
        false,
    );

    if total_refs > 1 {
        let single_ref_ctx = inter_context.single_ref_ctx(decision.row, decision.col, 0, total_refs);
        let mut single_ref_cdf = DEFAULT_SINGLE_REF_CDFS[single_ref_ctx][0];
        writer.write_symbol_with_static_cdf_key(
            "tile.inter.single_ref",
            inter_single_ref_static_cdf_key(single_ref_ctx),
            1,
            &mut single_ref_cdf,
            2,
            false,
        );
    }

    let mode_ctx =
        inter_context.inter_single_mode_ctx(decision.row, decision.col, decision.block_size, 0);
    let mut mode_cdf = DEFAULT_INTER_SINGLE_MODE_CDFS[mode_ctx];
    writer.write_symbol_with_static_cdf_key(
        "tile.inter.single_mode",
        inter_single_mode_static_cdf_key(mode_ctx),
        2,
        &mut mode_cdf,
        3,
        false,
    );

    let mut drl_cdf = DEFAULT_DRL_CDFS[0][mode_ctx];
    writer.write_symbol_with_static_cdf_key(
        "tile.inter.drl_idx",
        inter_drl_static_cdf_key(mode_ctx),
        0,
        &mut drl_cdf,
        2,
        false,
    );

    let (ref_mv_row_px, ref_mv_col_px) =
        inter_context.nearest_ref_mv(decision.row, decision.col, decision.block_size, 0);
    let delta_row_px = i32::from(mv_row_px) - i32::from(ref_mv_row_px);
    let delta_col_px = i32::from(mv_col_px) - i32::from(ref_mv_col_px);
    write_av2_one_pel_mv_magnitude(
        writer,
        AV2_INTER_MV_FIELD_NAMES,
        delta_row_px.unsigned_abs() as usize,
        delta_col_px.unsigned_abs() as usize,
    );
    if delta_row_px != 0 {
        writer.write_literal_bit("tile.inter.mv.sign", delta_row_px < 0);
    }
    if delta_col_px != 0 {
        writer.write_literal_bit("tile.inter.mv.sign", delta_col_px < 0);
    }
}

#[cfg(test)]
#[test]
fn av2_newmv_predictor_prefers_decoder_adjacent_scan_order() {
    let mut context = Av2InterModeContext::new(16, 16);
    let target = Av2MvpBlockSize::new(8, 16);
    let neighbor = Av2MvpBlockSize::new(8, 8);
    assert_eq!(context.nearest_ref_mv(0, 0, target, 0), (0, 0));
    context.update_leaf(4, 10, neighbor, true, 0, true, -8, 0);
    context.update_leaf(2, 12, neighbor, true, 0, true, 0, 8);
    context.update_leaf(6, 10, neighbor, true, 1, true, 0, -8);
    assert_eq!(context.nearest_ref_mv(4, 12, target, 0), (0, 8));
    assert_eq!(context.nearest_ref_mv(4, 12, target, 1), (0, -8));
    context.update_leaf(6, 10, neighbor, true, 0, true, 0, -8);
    assert_eq!(context.nearest_ref_mv(4, 12, target, 0), (0, -8));
    context.update_leaf(2, 12, neighbor, true, 0, true, 0, -8);
    assert_eq!(context.nearest_ref_mv(4, 12, target, 0), (0, -8));
}

#[cfg(test)]
fn set_spatial_probe_cell(
    context: &mut Av2InterModeContext,
    row: usize,
    col: usize,
    inter: bool,
    reference: u8,
    motion: (i16, i16),
) {
    // A grid fixture models one sample location, without constructing an
    // unsupported production 4x4 block.
    let index = row * context.cols + col;
    context.coded[index] = true;
    context.inter[index] = inter;
    context.ref_frame[index] = reference;
    context.newmv[index] = inter;
    context.mv_row_px[index] = motion.0;
    context.mv_col_px[index] = motion.1;
    context.leaf_col_offset[index] = 0;
}

#[cfg(test)]
#[test]
fn av2_newmv_predictor_uses_true_diagonals_and_tile_bounds() {
    let block = Av2MvpBlockSize::new(8, 8);
    let mut context = Av2InterModeContext::new(32, 32);
    set_spatial_probe_cell(&mut context, 7, 10, true, 0, (-8, 0));
    assert_eq!(context.nearest_ref_mv(8, 8, block, 0), (-8, 0));
    set_spatial_probe_cell(&mut context, 10, 7, true, 0, (-8, -8));
    assert_eq!(context.nearest_ref_mv(8, 8, block, 0), (-8, -8));
    set_spatial_probe_cell(&mut context, 9, 7, true, 1, (0, 8));
    assert_eq!(context.nearest_ref_mv(8, 8, block, 1), (0, 8));
    set_spatial_probe_cell(&mut context, 10, 7, false, 0, (0, 0));
    assert_eq!(context.nearest_ref_mv(8, 8, block, 0), (-8, 0));
    set_spatial_probe_cell(&mut context, 7, 16, true, 0, (16, 0));
    assert_eq!(context.nearest_ref_mv(8, 14, block, 0), (0, 0));
    set_spatial_probe_cell(&mut context, 16, 13, true, 0, (16, 0));
    assert_eq!(context.nearest_ref_mv(14, 14, block, 0), (0, 0));
}

#[cfg(test)]
#[test]
fn av2_newmv_predictor_aligns_top_and_preserves_distinct_order() {
    let block = Av2MvpBlockSize::new(8, 8);
    let mut context = Av2InterModeContext::new(32, 32);
    set_spatial_probe_cell(&mut context, 15, 6, true, 0, (-8, 0));
    set_spatial_probe_cell(&mut context, 15, 7, true, 0, (8, 0));
    set_spatial_probe_cell(&mut context, 15, 8, true, 0, (0, 8));
    set_spatial_probe_cell(&mut context, 16, 5, true, 0, (-8, 0));
    assert_eq!(context.nearest_ref_mv(16, 6, block, 0), (-8, 0));
    set_spatial_probe_cell(&mut context, 16, 5, true, 0, (0, 8));
    set_spatial_probe_cell(&mut context, 17, 5, false, 0, (0, 0));
    assert_eq!(context.nearest_ref_mv(16, 6, block, 0), (-8, 0));
}

#[cfg(test)]
#[test]
fn av2_newmv_predictor_rejects_far_probe_into_same_leaf() {
    let block = Av2MvpBlockSize::new(8, 8);
    let mut context = Av2InterModeContext::new(32, 32);
    context.update_leaf(8, 4, Av2MvpBlockSize::new(16, 8), true, 0, true, 0, -8);
    assert_eq!(context.nearest_ref_mv(8, 8, block, 0), (0, -8));
    assert_eq!(context.leaf_col_offset[8 * context.cols + 5], 1);
    assert_eq!(context.leaf_col_offset[8 * context.cols + 7], 3);
    let mut outer = Av2InterModeContext::new(32, 32);
    set_spatial_probe_cell(&mut outer, 9, 5, true, 0, (-16, 0));
    set_spatial_probe_cell(&mut outer, 9, 7, false, 0, (0, 0));
    assert_eq!(outer.nearest_ref_mv(8, 8, block, 0), (-16, 0));
    set_spatial_probe_cell(&mut outer, 7, 7, true, 0, (0, -8));
    assert_eq!(outer.nearest_ref_mv(8, 8, block, 0), (0, -8));
}
