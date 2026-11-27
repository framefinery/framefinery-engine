fn partition_context_lookup(block_size: Av2MvpBlockSize) -> (u8, u8) {
    match (block_size.width, block_size.height) {
        (8, 8) => (32 + 30, 32 + 30),
        (8, 16) => (32 + 30, 32 + 28),
        (16, 8) => (32 + 28, 32 + 30),
        (16, 16) => (32 + 28, 32 + 28),
        (16, 32) => (32 + 28, 32 + 24),
        (32, 16) => (32 + 24, 32 + 28),
        (32, 32) => (32 + 24, 32 + 24),
        (32, 64) => (32 + 24, 32 + 16),
        (64, 32) => (32 + 16, 32 + 24),
        (64, 64) => (32 + 16, 32 + 16),
        (8, 32) => (32 + 30, 32 + 24),
        (32, 8) => (32 + 24, 32 + 30),
        (16, 64) => (32 + 28, 32 + 16),
        (64, 16) => (32 + 16, 32 + 28),
        (8, 64) => (32 + 30, 32 + 16),
        (64, 8) => (32 + 16, 32 + 30),
        _ => unreachable!("unsupported AV2 MVP block size"),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn av2_single_inter_mode_context_scans_both_edge_endpoints() {
        let size = Av2MvpBlockSize::new(8, 8);
        let mut context = Av2InterModeContext::new(4, 4);
        let left = 2 * 4 + 1;
        let bottom_left = 3 * 4 + 1;
        context.coded[left] = true;
        context.inter[left] = true;
        context.newmv[left] = true;
        context.coded[bottom_left] = true;

        assert_eq!(context.inter_single_mode_ctx(2, 2, size, 0), 3);
        assert_eq!(context.inter_single_mode_ctx(2, 2, size, 1), 0);
    }

    #[test]
    fn av2_inter_flag_uses_line_buffer_neighbor_order() {
        let size = Av2MvpBlockSize::new(8, 8);
        let mut context = Av2InterModeContext::new(4, 4);
        let mark = |ctx: &mut Av2InterModeContext, row: usize, col: usize, inter| {
            let i = row * 4 + col;
            ctx.coded[i] = true;
            ctx.inter[i] = inter;
        };
        mark(&mut context, 2, 1, false);
        assert_eq!(context.intra_inter_ctx(2, 2, size), 2);
        mark(&mut context, 1, 2, false);
        assert_eq!(context.intra_inter_ctx(2, 2, size), 3);
        mark(&mut context, 3, 1, true);
        assert_eq!(context.intra_inter_ctx(2, 2, size), 1);
        mark(&mut context, 1, 3, true);
        assert_eq!(context.intra_inter_ctx(2, 2, size), 0);
    }

    #[test]
    fn av2_shared_tree_signals_elongated_partition_directions() {
        let context = Av2PartitionContext::new(32, 32);
        for (width, height, partition, direction) in [
            (8, 32, Av2MvpPartition::Horz, 0),
            (32, 8, Av2MvpPartition::Vert, 1),
            (16, 64, Av2MvpPartition::Horz, 0),
            (64, 16, Av2MvpPartition::Vert, 1),
        ] {
            let decision = Av2TileDecision {
                kind: Av2TileDecisionKind::Partition(partition),
                row: 4,
                col: 4,
                block_size: Av2MvpBlockSize::new(width, height),
            };
            let mut writer = Av2EntropyWriter::with_cdf_updates_and_fields(false, true);
            write_partition(&mut writer, decision, partition, &context, 32, 32);
            let payload = writer.finish();
            let fields: Vec<_> = payload
                .fields
                .iter()
                .map(|field| (field.name, field.symbol))
                .collect();
            assert_eq!(
                fields,
                [
                    ("tile.partition.do_split", Some(1)),
                    ("tile.partition.rect_type", Some(direction)),
                ],
                "{width}x{height}",
            );
        }
    }

    #[test]
    fn av2_lossless_inter_rejects_mixed_unsplittable_children() {
        let wide = Av2MvpBlockSize::new(64, 16);
        let mut wide_modes = vec![Av2LosslessInterBlockMode::ZeroMv; 16];
        wide_modes[9] = Av2LosslessInterBlockMode::ZeroMvResidual;
        wide_modes[13] = Av2LosslessInterBlockMode::ZeroMvResidual;
        let wide_modes = Av2LosslessInterTileBlockModes::new(8, 2, wide_modes);
        assert_eq!(
            choose_lossless_inter_partition(
                0,
                0,
                wide,
                4,
                16,
                Av2ChromaFormat::Yuv420,
                &wide_modes
            ),
            Av2MvpPartition::Vert,
        );

        let tall = Av2MvpBlockSize::new(16, 64);
        let mut tall_modes = vec![Av2LosslessInterBlockMode::ZeroMv; 16];
        tall_modes[3] = Av2LosslessInterBlockMode::ZeroMvResidual;
        tall_modes[11] = Av2LosslessInterBlockMode::ZeroMvResidual;
        let tall_modes = Av2LosslessInterTileBlockModes::new(2, 8, tall_modes);
        assert_eq!(
            choose_lossless_inter_partition(
                0,
                0,
                tall,
                16,
                4,
                Av2ChromaFormat::Yuv420,
                &tall_modes
            ),
            Av2MvpPartition::Horz,
        );
    }

    #[test]
    fn av2_shared_tree_422_infers_direction_when_vert_would_create_4x64_chroma() {
        let region = Av2TileRegion {
            origin_x: 0,
            origin_y: 0,
            width: 64,
            height: 64,
        };
        let block_modes = Av2LosslessInterTileBlockModes::new(
            8,
            8,
            vec![Av2LosslessInterBlockMode::ZeroMv; 64],
        );
        for format in [
            Av2ChromaFormat::Yuv422,
            Av2ChromaFormat::Yuv420,
            Av2ChromaFormat::Yuv444,
        ] {
            let mut plan = Av2Black444TilePlan::for_region_with_inter_partition_modes(
                region,
                Av2Black444MvpProfile::current(),
                format,
                &block_modes,
            );
            plan.decisions = vec![Av2TileDecision {
                kind: Av2TileDecisionKind::Partition(Av2MvpPartition::Horz),
                row: 0,
                col: 0,
                block_size: Av2MvpBlockSize::new(16, 64),
            }];
            let mut writer = Av2EntropyWriter::with_cdf_updates_and_fields(false, true);
            plan.write_lossless_mixed_inter_entropy(&mut writer, 1, &block_modes);
            let payload = writer.finish();
            let fields: Vec<_> = payload.fields.iter().map(|field| field.name).collect();
            let expected = if format == Av2ChromaFormat::Yuv422 {
                &["tile.partition.do_split"][..]
            } else {
                &["tile.partition.do_split", "tile.partition.rect_type"][..]
            };
            assert_eq!(fields, expected, "shared-tree direction for {format:?}");
        }
    }

    #[test]
    fn av2_shared_tree_signals_wide_partition_direction_at_bottom_boundary() {
        let context = Av2PartitionContext::new(142, 128);
        let partition = Av2MvpPartition::Vert;
        let decision = Av2TileDecision {
            kind: Av2TileDecisionKind::Partition(partition),
            row: 140,
            col: 0,
            block_size: Av2MvpBlockSize::new(64, 16),
        };
        let mut writer = Av2EntropyWriter::with_cdf_updates_and_fields(false, true);
        write_partition(&mut writer, decision, partition, &context, 142, 128);
        let payload = writer.finish();

        assert_eq!(payload.fields.len(), 1);
        assert_eq!(payload.fields[0].name, "tile.partition.rect_type");
        assert_eq!(payload.fields[0].symbol, Some(1));
    }

    #[test]
    fn av2_black_444_tile_plan_uses_8x8_leaves() {
        let plan = Av2Black444TilePlan::for_region(
            Av2TileRegion::root(Av2VideoGeometry {
                width: 64,
                height: 64,
            }),
            Av2Black444MvpProfile::current(),
            Av2ChromaFormat::Yuv444,
            false,
            false,
            None,
            None,
        );

        let partition_none_count = plan
            .decisions
            .iter()
            .filter(|decision| {
                decision.kind == Av2TileDecisionKind::Partition(Av2MvpPartition::None)
            })
            .count();
        let luma_leaf_count = plan
            .decisions
            .iter()
            .filter(|decision| {
                decision.kind
                    == Av2TileDecisionKind::IntraLumaMode {
                        mode: Av2LumaIntraMode::Dc,
                        use_dpcm_y: false,
                        dpcm_horz: false,
                        use_fsc: false,
                    }
            })
            .count();

        assert_eq!(partition_none_count, 64);
        assert_eq!(luma_leaf_count, 64);
        assert!(plan.decisions.iter().any(|decision| {
            decision.kind == Av2TileDecisionKind::BlackDcResidualCoefficients
                && decision.row == 0
                && decision.col == 0
                && decision.block_size == Av2MvpBlockSize::new(8, 8)
        }));
    }

    #[test]
    fn av2_lossless_subsampled_plan_keeps_larger_leaves() {
        let plan = Av2Black444TilePlan::for_region_with_partition_policy(
            Av2TileRegion::root(Av2VideoGeometry {
                width: 64,
                height: 64,
            }),
            Av2Black444MvpProfile::current(),
            Av2ChromaFormat::Yuv420,
            Av2PartitionPolicy::LargestLosslessLeaves,
            false,
            false,
            None,
            None,
        );

        let partition_none_count = plan
            .decisions
            .iter()
            .filter(|decision| {
                decision.kind == Av2TileDecisionKind::Partition(Av2MvpPartition::None)
            })
            .count();
        assert_eq!(partition_none_count, 1);
        assert!(plan.decisions.iter().any(|decision| {
            decision.kind == Av2TileDecisionKind::BlackDcResidualCoefficients
                && decision.row == 0
                && decision.col == 0
                && decision.block_size == Av2MvpBlockSize::new(64, 64)
        }));
    }

    #[test]
    fn av2_black_444_tile_payload_emits_root_partition_symbol() {
        let payload = av2_black_444_tile_entropy_payload(
            Av2VideoGeometry {
                width: 64,
                height: 64,
            },
            Av2Black444MvpProfile::current(),
        );

        for name in [
            "tile.partition.do_split",
            "tile.intra.use_dpcm_y",
            "tile.intra.y_mode_set_index",
            "tile.intra.y_mode_idx_dc",
            "tile.intra.use_dpcm_uv",
            "tile.coeff.y.txb_nonzero_tx4x4_ctx1",
            "tile.coeff.y.dc_base_lf_eob_ctx0",
            "tile.coeff.y.dc_sign_negative_ctx0",
            "tile.coeff.u.txb_nonzero_tx4x4_ctx6",
            "tile.coeff.u.dc_sign_negative",
            "tile.coeff.v.txb_nonzero_tx4x4_ctx9",
            "tile.coeff.v.dc_sign_negative",
        ] {
            assert!(
                payload.fields.iter().any(|field| field.name == name),
                "missing AV2 entropy field {name}"
            );
        }
        assert!(
            payload.fields.iter().any(|field| {
                field.name == "tile.intra.uv_mode_idx_dc"
                    || field.name == "tile.intra.uv_mode_idx_v"
                    || field.name == "tile.intra.uv_mode_idx_h"
            }),
            "missing AV2 entropy field for non-DPCM UV mode"
        );
        assert_eq!(
            payload
                .fields
                .iter()
                .filter(|field| field.name.starts_with("tile.coeff.y.txb_nonzero_tx4x4_ctx"))
                .count(),
            256
        );
        assert_eq!(
            payload
                .fields
                .iter()
                .filter(|field| field.name.starts_with("tile.coeff.u.txb_nonzero_tx4x4_ctx"))
                .count(),
            256
        );
        assert_eq!(
            payload
                .fields
                .iter()
                .filter(|field| field.name.starts_with("tile.coeff.v.txb_nonzero_tx4x4_ctx"))
                .count(),
            256
        );
        assert!(payload.symbol_bits > 0);
    }

    #[test]
    fn av2_black_444_tile_payload_supports_all_8_pixel_geometries() {
        for height in (8..=64).step_by(8) {
            for width in (8..=64).step_by(8) {
                let payload = av2_black_444_tile_entropy_payload(
                    Av2VideoGeometry { width, height },
                    Av2Black444MvpProfile::current(),
                );
                assert!(
                    payload
                        .fields
                        .iter()
                        .any(|field| field.name == "tile.intra.y_mode_idx_dc"),
                    "missing AV2 luma mode for {width}x{height}"
                );
                assert!(
                    payload
                        .fields
                        .iter()
                        .any(|field| field.name.starts_with("tile.coeff.y.txb_nonzero_tx4x4_ctx")),
                    "missing AV2 luma TXB residuals for {width}x{height}"
                );
            }
        }
    }

    #[test]
    fn av2_black_444_tile_payload_emits_boundary_partitions() {
        let payload = av2_black_444_tile_entropy_payload(
            Av2VideoGeometry {
                width: 16,
                height: 8,
            },
            Av2Black444MvpProfile::current(),
        );

        assert!(payload
            .fields
            .iter()
            .any(|field| field.name == "tile.partition.do_split"));
        assert!(payload.symbol_bits > 0);
    }

    #[test]
    fn av2_chroma_eob_supports_last_transform_scan_positions() {
        fn levels_and_bounds<const SAMPLES: usize, Syntax>(
            coefficients: &[i32; SAMPLES],
        ) -> ([u32; SAMPLES], Option<(usize, usize)>)
        where
            Syntax: Av2ChromaTxbSyntax<SAMPLES>,
        {
            coefficient_levels_and_bounds(
                coefficients,
                Syntax::SCAN,
                Syntax::SCALING_INVARIANT,
            )
        }

        let tx4x4_last = *TX4X4_SCAN.last().expect("TX_4X4 scan is non-empty");
        let mut tx4x4_coefficients = [0i32; TX4X4_SAMPLES];
        tx4x4_coefficients[tx4x4_last] = 8;
        let (tx4x4_levels, tx4x4_bounds) = levels_and_bounds::<
            TX4X4_SAMPLES,
            Av2ChromaTx4x4Syntax,
        >(&tx4x4_coefficients);

        // AV2 v1.0.0 Section 5.20.7.27 coeffs(), mirrored by AVM coefficient
        // coding, permits EOB values up to the transform sample count. A
        // nonzero final scan coefficient must therefore signal eob=16, not
        // wrap to txb_skip=1 in narrower RTL state.
        assert_eq!(tx4x4_levels[tx4x4_last], 1);
        assert_eq!(
            tx4x4_bounds,
            Some((TX4X4_SAMPLES - 1, TX4X4_SAMPLES))
        );
        assert_eq!(eob_pos_token(TX4X4_SAMPLES), (5, 7));

        let tx8x8_last = *TX8X8_SCAN.last().expect("TX_8X8 scan is non-empty");
        let mut tx8x8_coefficients = [0i32; TX8X8_SAMPLES];
        tx8x8_coefficients[tx8x8_last] = -16;
        let (tx8x8_levels, tx8x8_bounds) =
            levels_and_bounds::<TX8X8_SAMPLES, Av2ChromaTx8x8Syntax>(&tx8x8_coefficients);
        assert_eq!(tx8x8_levels[tx8x8_last], 2);
        assert_eq!(
            tx8x8_bounds,
            Some((TX8X8_SAMPLES - 1, TX8X8_SAMPLES))
        );

        let tx4x8_last = *TX4X8_SCAN.last().expect("TX_4X8 scan is non-empty");
        let mut tx4x8_coefficients = [0i32; TX4X8_SAMPLES];
        tx4x8_coefficients[tx4x8_last] = 24;
        let (tx4x8_levels, tx4x8_bounds) =
            levels_and_bounds::<TX4X8_SAMPLES, Av2ChromaTx4x8Syntax>(&tx4x8_coefficients);
        assert_eq!(tx4x8_levels[tx4x8_last], 3);
        assert_eq!(
            tx4x8_bounds,
            Some((TX4X8_SAMPLES - 1, TX4X8_SAMPLES))
        );
    }

    #[test]
    fn av2_eob_writers_keep_geometry_specific_point_and_extra_fields() {
        type EobWriter = fn(&mut Av2EntropyWriter, usize);

        let cases: [(EobWriter, usize, &str, usize, &str, u32, usize); 5] = [
            (
                write_eob_y,
                TX4X4_SAMPLES,
                "tile.coeff.y.eob_pt_tx4x4",
                4,
                "tile.coeff.y.eob_extra",
                3,
                2,
            ),
            (
                write_eob_y_inter,
                TX4X4_SAMPLES,
                "tile.coeff.y.inter_eob_pt_tx4x4",
                4,
                "tile.coeff.y.inter_eob_extra",
                3,
                2,
            ),
            (
                write_eob_uv,
                TX4X4_SAMPLES,
                "tile.coeff.uv.eob_pt_tx4x4",
                4,
                "tile.coeff.uv.eob_extra",
                3,
                2,
            ),
            (
                write_eob_uv_tx8x8,
                TX8X8_SAMPLES,
                "tile.coeff.uv.eob_pt_tx8x8",
                6,
                "tile.coeff.uv.eob_extra_tx8x8",
                15,
                4,
            ),
            (
                write_eob_uv_tx4x8,
                TX4X8_SAMPLES,
                "tile.coeff.uv.eob_pt_tx4x8",
                5,
                "tile.coeff.uv.eob_extra_tx4x8",
                7,
                3,
            ),
        ];

        for (write, eob, point_name, point_symbol, extra_name, low_bits, bit_count) in cases {
            let mut writer = Av2EntropyWriter::new();
            write(&mut writer, eob);
            let fields = writer.finish().fields;

            assert_eq!(fields.len(), 3, "unexpected field count for {point_name}");
            assert_eq!(fields[0].name, point_name);
            assert_eq!(fields[0].symbol, Some(point_symbol));
            assert_eq!(fields[1].name, "tile.coeff.eob_extra_bit");
            assert_eq!(fields[1].symbol, Some(1));
            assert_eq!(fields[2].name, extra_name);
            assert_eq!(fields[2].literal_value, Some(low_bits));
            assert_eq!(fields[2].bit_count, bit_count);
        }

        let mut writer = Av2EntropyWriter::new();
        write_eob_uv(&mut writer, 1);
        let fields = writer.finish().fields;
        assert_eq!(fields.len(), 1);
        assert_eq!(fields[0].name, "tile.coeff.uv.eob_pt_tx4x4");
        assert_eq!(fields[0].symbol, Some(0));
    }

    #[test]
    fn av2_chroma_coefficient_levels_share_branches_across_geometries() {
        fn emitted_fields<const SAMPLES: usize, Syntax>(
            pos: usize,
            is_eob: bool,
        ) -> Vec<&'static str>
        where
            Syntax: Av2ChromaTxbSyntax<SAMPLES>,
        {
            let level = 6;
            let mut levels = [0u32; SAMPLES];
            levels[pos] = level;
            let mut writer = Av2EntropyWriter::new();
            write_chroma_coefficient_level::<SAMPLES, Syntax>(
                &mut writer,
                &levels,
                pos,
                is_eob,
                0,
                level,
            );
            writer
                .finish()
                .fields
                .into_iter()
                .map(|field| field.name)
                .collect()
        }

        fn assert_geometry<const SAMPLES: usize, Syntax>(expected: [&'static str; 5])
        where
            Syntax: Av2ChromaTxbSyntax<SAMPLES>,
        {
            assert_eq!(
                emitted_fields::<SAMPLES, Syntax>(0, true),
                [expected[0]]
            );
            assert_eq!(
                emitted_fields::<SAMPLES, Syntax>(1, true),
                [expected[1], expected[4]]
            );
            assert_eq!(
                emitted_fields::<SAMPLES, Syntax>(0, false),
                [expected[2]]
            );
            assert_eq!(
                emitted_fields::<SAMPLES, Syntax>(1, false),
                [expected[3], expected[4]]
            );
        }

        assert_geometry::<TX4X4_SAMPLES, Av2ChromaTx4x4Syntax>([
                "tile.coeff.uv.base_lf_eob",
                "tile.coeff.uv.base_eob",
                "tile.coeff.uv.base_lf",
                "tile.coeff.uv.base",
                "tile.coeff.uv.low_range",
            ]);
        assert_geometry::<TX8X8_SAMPLES, Av2ChromaTx8x8Syntax>([
                "tile.coeff.uv.base_lf_eob_tx8x8",
                "tile.coeff.uv.base_eob_tx8x8",
                "tile.coeff.uv.base_lf_tx8x8",
                "tile.coeff.uv.base_tx8x8",
                "tile.coeff.uv.low_range_tx8x8",
            ]);
        assert_geometry::<TX4X8_SAMPLES, Av2ChromaTx4x8Syntax>([
            "tile.coeff.uv.base_lf_eob_tx4x8",
                "tile.coeff.uv.base_eob_tx4x8",
                "tile.coeff.uv.base_lf_tx4x8",
                "tile.coeff.uv.base_tx4x8",
                "tile.coeff.uv.low_range_tx4x8",
        ]);
    }

    #[test]
    fn av2_chroma_txb_traversal_uses_geometry_policy() {
        fn emitted_fields<const SAMPLES: usize, Syntax>(
            plane: Av2ChromaPlane,
            coefficients: &[i32; SAMPLES],
            syntax_context: bool,
        ) -> ((u8, bool), Vec<&'static str>)
        where
            Syntax: Av2ChromaTxbSyntax<SAMPLES>,
        {
            let mut writer = Av2EntropyWriter::new();
            let result = write_chroma_txb::<SAMPLES, Syntax>(
                &mut writer,
                plane,
                6,
                coefficients,
                syntax_context,
            );
            let fields = writer
                .finish()
                .fields
                .into_iter()
                .map(|field| field.name)
                .collect();
            (result, fields)
        }

        fn assert_geometry<const SAMPLES: usize, Syntax>(
            zero_field: &'static str,
            nonzero_fields: [&'static str; 4],
        ) where
            Syntax: Av2ChromaTxbSyntax<SAMPLES>,
        {
            let zero = [0i32; SAMPLES];
            assert_eq!(
                emitted_fields::<SAMPLES, Syntax>(Av2ChromaPlane::U, &zero, true),
                ((0, false), vec![zero_field])
            );

            let mut dc = [0i32; SAMPLES];
            dc[0] = 8;
            let (result, fields) = emitted_fields::<SAMPLES, Syntax>(
                Av2ChromaPlane::U,
                &dc,
                false,
            );
            assert!(result.1);
            assert_eq!(fields, nonzero_fields);
        }

        assert_geometry::<TX4X4_SAMPLES, Av2ChromaTx4x4Syntax>(
            "tile.coeff.u.txb_all_zero_fsc_tx4x4_ctx6",
            [
                "tile.coeff.u.txb_nonzero_tx4x4_ctx6",
                "tile.coeff.uv.eob_pt_tx4x4",
                "tile.coeff.uv.base_lf_eob",
                "tile.coeff.u.dc_sign_negative",
            ],
        );
        assert_geometry::<TX8X8_SAMPLES, Av2ChromaTx8x8Syntax>(
            "tile.coeff.u.txb_all_zero_inter_tx8x8_ctx6",
            [
                "tile.coeff.u.txb_nonzero_tx8x8_ctx6",
                "tile.coeff.uv.eob_pt_tx8x8",
                "tile.coeff.uv.base_lf_eob_tx8x8",
                "tile.coeff.u.dc_sign_negative_tx8x8",
            ],
        );
        assert_geometry::<TX4X8_SAMPLES, Av2ChromaTx4x8Syntax>(
            "tile.coeff.u.txb_all_zero_inter_tx8x8_ctx6",
            [
                "tile.coeff.u.txb_nonzero_tx8x8_ctx6",
                "tile.coeff.uv.eob_pt_tx4x8",
                "tile.coeff.uv.base_lf_eob_tx4x8",
                "tile.coeff.u.dc_sign_negative_tx4x8",
            ],
        );

        let tx4x8_zero = [0i32; TX4X8_SAMPLES];
        assert_eq!(
            emitted_fields::<TX4X8_SAMPLES, Av2ChromaTx4x8Syntax>(
                Av2ChromaPlane::V,
                &tx4x8_zero,
                true,
            ),
            (
                (0, false),
                vec!["tile.coeff.v.txb_all_zero_tx4x4_ctx6"]
            )
        );
    }

    #[test]
    fn av2_lossless_422_chroma_h_predictor_uses_row_edges() {
        let geometry = Av2VideoGeometry {
            width: 16,
            height: 16,
        };
        let y_len = geometry.width * geometry.height;
        let c_width = geometry.width / 2;
        let c_len = c_width * geometry.height;
        let mut source = vec![128u8; y_len + 2 * c_len];
        let v_offset = y_len + c_len;
        for y in 0..geometry.height {
            for x in 0..c_width {
                source[v_offset + y * c_width + x] = 96 + (y as u8) * 4;
            }
        }
        let mut recon = source.clone();
        let lossless = Av2LosslessSubsampledTileState::new(
            geometry,
            Av2TileRegion::root(geometry),
            Av2ChromaFormat::Yuv422,
            SampleBitDepth::new(8).expect("valid bit depth"),
            Av2LosslessSubsampledModeSearch::Exhaustive,
            &source,
            &mut recon,
        );

        assert_eq!(
            lossless.tx4x4_coefficients(Av2LosslessPlane::V, 4, 0),
            [0; TX4X4_SAMPLES]
        );
    }

    #[test]
    fn av2_v_txb_skip_context_matches_shared_tree_chroma_refs() {
        assert_eq!(
            v_txb_skip_context_for_chroma_format(
                0,
                0,
                false,
                Av2ChromaFormat::Yuv420,
                Av2MvpBlockSize::new(8, 8)
            ),
            chroma_txb_skip_base_context(0, 0)
        );
        assert_eq!(
            v_txb_skip_context_for_chroma_format(
                0,
                0,
                false,
                Av2ChromaFormat::Yuv420,
                Av2MvpBlockSize::new(16, 16)
            ),
            chroma_txb_skip_base_context(0, 0) + 3
        );
        assert_eq!(
            v_txb_skip_context_for_chroma_format(
                0,
                0,
                false,
                Av2ChromaFormat::Yuv422,
                Av2MvpBlockSize::new(8, 8)
            ),
            chroma_txb_skip_base_context(0, 0) + 3
        );
        assert_eq!(
            v_txb_skip_context_for_chroma_format(
                0,
                0,
                false,
                Av2ChromaFormat::Yuv444,
                Av2MvpBlockSize::new(8, 8)
            ),
            chroma_txb_skip_base_context(0, 0) + 3
        );
        assert_eq!(
            v_txb_skip_context_for_chroma_format(
                1,
                0,
                true,
                Av2ChromaFormat::Yuv422,
                Av2MvpBlockSize::new(8, 8)
            ),
            chroma_txb_skip_base_context(1, 0) + 3 + 6
        );
    }
}
