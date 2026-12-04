fn av2_lossy_subsampled_zero_mv_inter_tiles_bitstream_and_reconstruction_for_frame(
    geometry: Av2VideoGeometry,
    stream_format: Av2StreamFormat,
    frame: &[u8],
    reference_source: &[u8],
    reference_reconstruction: &[u8],
    qp: u8,
    order_hint: u16,
) -> Option<(Vec<u8>, Vec<u8>)> {
    let expected_len = Picture::expected_len(
        geometry.width,
        geometry.height,
        stream_format.pixel_format(),
    );
    if frame.len() != expected_len
        || reference_source.len() != expected_len
        || reference_reconstruction.len() != expected_len
    {
        return None;
    }
    let layout = planar::Av2PlanarYuvLayout::new(
        geometry,
        stream_format.chroma_format,
        stream_format.bit_depth,
    )
    .ok()?;
    let tile_layout = Av2TileLayout::lossy_subsampled_for_geometry(geometry);
    if tile_layout.is_single_tile() {
        return None;
    }

    let mut zero_mv_tiles = Vec::with_capacity(tile_layout.tile_count());
    let mut motion_search_regions = Vec::new();
    for region in &tile_layout.regions {
        let zero_mv = layout.regions_equal_between(
            frame,
            region.origin_x,
            region.origin_y,
            reference_source,
            region.origin_x,
            region.origin_y,
            region.width,
            region.height,
        );
        zero_mv_tiles.push(zero_mv);
        if !zero_mv {
            motion_search_regions.push(Av2MotionSearchRegion {
                x0: region.origin_x,
                y0: region.origin_y,
                width: region.width,
                height: region.height,
            });
        }
    }
    if motion_search_regions.is_empty() {
        return None;
    }

    let use_exact_motion_residuals = stream_format.bit_depth.bits() <= 8;
    let motion_map = use_exact_motion_residuals
        .then(|| {
            motion::build_lossless_motion_map_for_regions(
                frame,
                reference_source,
                geometry,
                stream_format.chroma_format,
                stream_format.bit_depth,
                &motion_search_regions,
            )
            .ok()
        })
        .flatten();
    let tile_modes: Vec<_> = tile_layout
        .regions
        .iter()
        .zip(zero_mv_tiles.iter())
        .map(|(region, zero_mv)| {
            if *zero_mv {
                Av2PredictiveTileMode::ZeroMv
            } else if let Some(blocks) = motion_map
                .as_ref()
                .and_then(|map| lossy_tile_inter_residual_block_modes(map, *region))
            {
                Av2PredictiveTileMode::Residual(blocks)
            } else {
                Av2PredictiveTileMode::Intra
            }
        })
        .collect();
    let has_zero_mv_tile = tile_modes
        .iter()
        .any(|mode| matches!(mode, Av2PredictiveTileMode::ZeroMv));
    let has_residual_tile = tile_modes.iter().any(|mode| {
        matches!(
            mode,
            Av2PredictiveTileMode::Intra | Av2PredictiveTileMode::Residual(_)
        )
    });
    let has_newmv_residual_tile = tile_modes
        .iter()
        .any(|mode| matches!(mode, Av2PredictiveTileMode::Residual(_)));
    if !has_residual_tile || (!has_zero_mv_tile && !has_newmv_residual_tile) {
        return None;
    }

    let profile = Av2Black444MvpProfile::current();
    let inter_qp = av2_predictive_inter_qp_for_qp(qp, stream_format.bit_depth);
    let quantization = Av2QuantizationParams::regular_qp(inter_qp, stream_format.bit_depth);
    let palette = palette::build_luma_palette_lossless(
        frame,
        geometry,
        stream_format.chroma_format,
        stream_format.bit_depth,
    )
    .ok();
    let palette_ref = palette.as_ref();
    let mut reconstruction = vec![0; expected_len];
    let mut tile_payloads = Vec::with_capacity(tile_layout.tile_count());
    let mut zero_mv_payload_cache: Vec<(usize, usize, entropy::Av2EntropyPayload)> = Vec::new();
    for (&region, tile_mode) in tile_layout.regions.iter().zip(tile_modes.iter()) {
        match tile_mode {
            Av2PredictiveTileMode::ZeroMv => {
                if !layout.copy_region_between(
                    &mut reconstruction,
                    region.origin_x,
                    region.origin_y,
                    reference_reconstruction,
                    region.origin_x,
                    region.origin_y,
                    region.width,
                    region.height,
                ) {
                    return None;
                }
                let payload = if let Some((_, _, payload)) = zero_mv_payload_cache
                    .iter()
                    .find(|(width, height, _)| *width == region.width && *height == region.height)
                {
                    payload.clone()
                } else {
                    let payload = av2_lossless_predictive_tile_payload_for_mode(
                        region,
                        tile_mode,
                        profile,
                        geometry,
                        stream_format,
                        frame,
                        reference_source,
                        palette_ref,
                        Av2LosslessInterTrialOrder::ResidualFirst,
                    );
                    zero_mv_payload_cache.push((region.width, region.height, payload.clone()));
                    payload
                };
                tile_payloads.push(payload);
            }
            Av2PredictiveTileMode::Residual(residual_blocks) => {
                tile_payloads.push(
                    av2_lossy_fixed_inter_intra_tile_entropy_payload_for_region_with_fields(
                        region,
                        profile,
                        geometry,
                        stream_format.chroma_format,
                        stream_format.bit_depth,
                        frame,
                        reference_reconstruction,
                        &mut reconstruction,
                        residual_blocks,
                        inter_qp,
                        quantization.base_qindex,
                        false,
                    ),
                );
            }
            Av2PredictiveTileMode::Intra => {
                let residual_blocks = lossless_tile_zero_mv_residual_block_modes(region)?;
                tile_payloads.push(
                    av2_lossy_fixed_inter_intra_tile_entropy_payload_for_region_with_fields(
                        region,
                        profile,
                        geometry,
                        stream_format.chroma_format,
                        stream_format.bit_depth,
                        frame,
                        reference_reconstruction,
                        &mut reconstruction,
                        &residual_blocks,
                        inter_qp,
                        quantization.base_qindex,
                        false,
                    ),
                );
            }
            Av2PredictiveTileMode::NewMv(_)
            | Av2PredictiveTileMode::Mixed(_)
            | Av2PredictiveTileMode::MixedInterIntraOrResidual { .. } => return None,
        }
    }

    let mut payload =
        av2_mvp_regular_inter_header_payload(&tile_layout, stream_format, quantization, order_hint);
    let tile_payload = tile_group_payload_from_entropy(&tile_payloads);
    let bit_offset = payload.bytes.len() * 8;
    payload.fields.push(syntax::Av2SyntaxField {
        name: "tile_group.tile_entropy_payload",
        code: syntax::Av2SyntaxCode::TileEntropyPayload,
        bit_offset,
        bit_count: tile_payload.len() * 8,
    });
    payload.bytes.extend_from_slice(&tile_payload);

    let mut out = Vec::new();
    append_obu(
        &mut out,
        Av2ObuType::TemporalDelimiter,
        &Av2SyntaxPayload::default(),
    );
    append_obu(&mut out, Av2ObuType::RegularTileGroup, &payload);
    Some((out, reconstruction))
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Av2LosslessInterProfile {
    Legacy,
    Colocated(Av2LosslessInterTrialOrder),
    FullMotion,
}

impl Av2LosslessInterProfile {
    fn trial_order(self, has_motion_map: bool) -> Av2LosslessInterTrialOrder {
        match self {
            Self::Colocated(order) => order,
            Self::FullMotion if has_motion_map => {
                Av2LosslessInterTrialOrder::ResidualFirstBoundedIntra
            }
            Self::Legacy | Self::FullMotion => Av2LosslessInterTrialOrder::ResidualFirst,
        }
    }
}

fn av2_lossless_inter_profile(
    tile_layout: &Av2TileLayout,
    visible_geometry: Av2VideoGeometry,
    stream_format: Av2StreamFormat,
    input_format: PixelFormat,
) -> Option<Av2LosslessInterProfile> {
    if tile_layout.is_single_tile() {
        return None;
    }
    let aligned = visible_geometry.is_coded();
    let wide_tile = tile_layout.has_lossless_regular_inter_wide_tile();
    let two_column_wide = tile_layout.cols == 2 && wide_tile;
    let narrow_four_columns = tile_layout.cols == 4 && !wide_tile;
    let bounded_wide_tile = tile_layout.has_bounded_planar_wide_tile();
    let rgb_identity = matches!(input_format, PixelFormat::Gbrp8 | PixelFormat::Rgb24);
    let colocated_layout = match stream_format.chroma_format {
        Av2ChromaFormat::Yuv420 => narrow_four_columns || two_column_wide || bounded_wide_tile,
        Av2ChromaFormat::Yuv422 => narrow_four_columns || bounded_wide_tile,
        Av2ChromaFormat::Yuv444 if rgb_identity => tile_layout.cols == 4,
        Av2ChromaFormat::Yuv444 if !input_format.is_rgb() => {
            narrow_four_columns || bounded_wide_tile
        }
        _ => false,
    };
    // Wide two-row, one-column tiles use the same colocated writer for planar
    // samples and supported RGB identity samples.
    let one_column_wide = tile_layout.cols == 1
        && tile_layout.rows == 2
        && wide_tile
        && (!input_format.is_rgb() || rgb_identity);
    let padded_two_column_422 = two_column_wide
        && bounded_wide_tile
        && stream_format.chroma_format == Av2ChromaFormat::Yuv422
        && input_format == PixelFormat::planar_yuv(ChromaSampling::Cs422, stream_format.bit_depth);
    // The coded 8x8 comparison grid keeps the two vertical 4x4 chroma
    // transforms aligned through the visible crop. Bound this extension to
    // one extra block column at the right and at most one extra SB at the bottom.
    let regular_width = AV2_MVP_SUPERBLOCK_SIZE * 8;
    let padded_four_column_422 = !aligned
        && tile_layout.cols == 4
        && tile_layout.rows == 2
        && stream_format.chroma_format == Av2ChromaFormat::Yuv422
        && input_format == stream_format.pixel_format()
        && tile_layout.regions[0].height == regular_width
        && (regular_width + AV2_LOSSLESS_ME_BLOCK_SIZE..=regular_width + AV2_MVP_SUPERBLOCK_SIZE)
            .contains(&tile_layout.regions[tile_layout.cols].height)
        && tile_layout.regions.chunks_exact(4).all(|row| {
            row[..3].iter().all(|tile| tile.width == regular_width)
                && row[3].width == regular_width + AV2_LOSSLESS_ME_BLOCK_SIZE
        });
    let padded_planar_layout = (!input_format.is_rgb() && narrow_four_columns)
        || padded_two_column_422
        || padded_four_column_422;
    let padded_wide_planar_layout = !input_format.is_rgb()
        && two_column_wide
        && tile_layout.regions[0].width != tile_layout.regions[1].width
        && tile_layout.regions.iter().all(|tile| tile.width <= 576);
    let full_motion_rgb = rgb_identity
        && tile_layout.cols == 4
        && tile_layout.regions.iter().all(|tile| tile.width <= 640);
    // Coded tile coordinates are unchanged by the visible crop. Reuse
    // the colocated writer when the same bounded RGB layout is padded.
    let padded_colocated = !aligned && full_motion_rgb;
    let eligible = (colocated_layout || one_column_wide)
        && (aligned
            || one_column_wide
            || padded_planar_layout
            || padded_wide_planar_layout
            || padded_colocated)
        && matches!(stream_format.bit_depth.bits(), 8 | 10)
        && matches!(tile_layout.rows, 1 | 2);
    if !eligible {
        return if tile_layout.has_four_or_more_tile_columns() || wide_tile {
            None
        } else {
            Some(Av2LosslessInterProfile::Legacy)
        };
    }
    let full_motion_420 = stream_format.chroma_format == Av2ChromaFormat::Yuv420
        && (narrow_four_columns || two_column_wide);
    let full_motion_422 = stream_format.chroma_format == Av2ChromaFormat::Yuv422
        && input_format == PixelFormat::planar_yuv(ChromaSampling::Cs422, stream_format.bit_depth)
        && narrow_four_columns;
    let full_motion = aligned && (full_motion_420 || full_motion_422 || full_motion_rgb);
    if full_motion {
        Some(Av2LosslessInterProfile::FullMotion)
    } else {
        let order = if padded_colocated {
            Av2LosslessInterTrialOrder::ResidualFirstBoundedIntra
        } else if input_format == PixelFormat::Yuv420p8 && padded_wide_planar_layout && !aligned {
            Av2LosslessInterTrialOrder::IntraFirstBoundedResidual
        } else {
            Av2LosslessInterTrialOrder::ResidualFirst
        };
        Some(Av2LosslessInterProfile::Colocated(order))
    }
}

fn av2_lossless_subsampled_regular_inter_tiles_bitstream_and_reconstruction_for_frame<'frame>(
    visible_geometry: Av2VideoGeometry,
    stream_format: Av2StreamFormat,
    input_format: PixelFormat,
    frame: &'frame [u8],
    reference: &[u8],
    order_hint: u16,
) -> Option<(Vec<u8>, &'frame [u8])> {
    let geometry = visible_geometry.coded();
    let expected_len = Picture::expected_len(
        geometry.width,
        geometry.height,
        stream_format.pixel_format(),
    );
    if frame.len() != expected_len || reference.len() != expected_len {
        return None;
    }
    let layout = planar::Av2PlanarYuvLayout::new(
        geometry,
        stream_format.chroma_format,
        stream_format.bit_depth,
    )
    .ok()?;
    let tile_layout = Av2TileLayout::lossless_subsampled_regular_inter_for_geometry(geometry);
    let inter_profile =
        av2_lossless_inter_profile(&tile_layout, visible_geometry, stream_format, input_format)?;
    let colocated_only = matches!(inter_profile, Av2LosslessInterProfile::Colocated(_));

    let mut zero_mv_tiles = Vec::with_capacity(tile_layout.tile_count());
    let mut motion_search_regions = Vec::new();
    for region in &tile_layout.regions {
        let zero_mv = layout.regions_equal_between(
            frame,
            region.origin_x,
            region.origin_y,
            reference,
            region.origin_x,
            region.origin_y,
            region.width,
            region.height,
        );
        zero_mv_tiles.push(zero_mv);
        if !zero_mv {
            motion_search_regions.push(Av2MotionSearchRegion {
                x0: region.origin_x,
                y0: region.origin_y,
                width: region.width,
                height: region.height,
            });
        }
    }
    if motion_search_regions.is_empty() {
        return None;
    }

    let motion_map = if colocated_only {
        None
    } else {
        motion::build_lossless_motion_map_for_regions(
            frame,
            reference,
            geometry,
            stream_format.chroma_format,
            stream_format.bit_depth,
            &motion_search_regions,
        )
        .ok()
    };
    let tile_modes: Vec<_> = tile_layout
        .regions
        .iter()
        .zip(zero_mv_tiles.iter())
        .map(|(region, zero_mv)| {
            if *zero_mv {
                Av2PredictiveTileMode::ZeroMv
            } else if colocated_only {
                // The colocated profile uses zero motion only. The
                // narrow NEWMV predictor does not model the decoder stack.
                lossless_tile_colocated_modes(layout, frame, reference, *region)
                    .unwrap_or(Av2PredictiveTileMode::Intra)
            } else if let Some(mv) = motion_map
                .as_ref()
                .and_then(|map| uniform_lossless_tile_motion(map, *region))
            {
                Av2PredictiveTileMode::NewMv(mv)
            } else if let Some(blocks) = motion_map
                .as_ref()
                .and_then(|map| lossless_tile_inter_block_modes(map, *region))
            {
                Av2PredictiveTileMode::Mixed(blocks)
            } else if let Some(intra_blocks) = motion_map
                .as_ref()
                .and_then(|map| lossless_tile_inter_intra_block_modes(map, *region))
            {
                let residual_blocks = motion_map
                    .as_ref()
                    .and_then(|map| lossless_tile_inter_residual_block_modes(map, *region))
                    .expect("mixed inter/intra blocks should also form residual candidates");
                Av2PredictiveTileMode::MixedInterIntraOrResidual {
                    intra_blocks,
                    residual_blocks,
                }
            } else {
                Av2PredictiveTileMode::Intra
            }
        })
        .collect();
    let inter_tile_count = tile_modes
        .iter()
        .filter(|mode| !matches!(mode, Av2PredictiveTileMode::Intra))
        .count();
    let all_zero_mv = tile_modes
        .iter()
        .all(|mode| matches!(mode, Av2PredictiveTileMode::ZeroMv));
    if inter_tile_count == 0 || all_zero_mv {
        return None;
    }

    let profile = Av2Black444MvpProfile::current();
    let palette = palette::build_luma_palette_lossless(
        frame,
        geometry,
        stream_format.chroma_format,
        stream_format.bit_depth,
    )
    .ok();
    let palette_ref = palette.as_ref();
    let trial_order = inter_profile.trial_order(motion_map.is_some());
    let tile_payloads = tile_workers::map_av2_tile_jobs(tile_layout.tile_count(), |index| {
        av2_lossless_predictive_tile_payload_for_mode(
            tile_layout.regions[index],
            &tile_modes[index],
            profile,
            geometry,
            stream_format,
            frame,
            reference,
            palette_ref,
            trial_order,
        )
    });

    let mut payload = av2_mvp_regular_inter_header_payload(
        &tile_layout,
        stream_format,
        Av2QuantizationParams::lossless(),
        order_hint,
    );
    let tile_payload = tile_group_payload_from_entropy(&tile_payloads);
    let bit_offset = payload.bytes.len() * 8;
    payload.fields.push(syntax::Av2SyntaxField {
        name: "tile_group.tile_entropy_payload",
        code: syntax::Av2SyntaxCode::TileEntropyPayload,
        bit_offset,
        bit_count: tile_payload.len() * 8,
    });
    payload.bytes.extend_from_slice(&tile_payload);

    let mut out = Vec::new();
    append_obu(
        &mut out,
        Av2ObuType::TemporalDelimiter,
        &Av2SyntaxPayload::default(),
    );
    append_obu(&mut out, Av2ObuType::RegularTileGroup, &payload);
    Some((out, frame))
}

#[derive(Debug, Clone, PartialEq, Eq)]
enum Av2PredictiveTileMode {
    ZeroMv,
    NewMv(Av2MotionVector),
    Mixed(Av2LosslessInterTileBlockModes),
    Residual(Av2LosslessInterTileBlockModes),
    MixedInterIntraOrResidual {
        intra_blocks: Av2LosslessInterTileBlockModes,
        residual_blocks: Av2LosslessInterTileBlockModes,
    },
    Intra,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Av2LosslessInterTrialOrder {
    ResidualFirst,
    ResidualFirstBoundedIntra,
    IntraFirstBoundedResidual,
}

fn av2_lossless_predictive_tile_payload_for_mode(
    region: Av2TileRegion,
    tile_mode: &Av2PredictiveTileMode,
    profile: Av2Black444MvpProfile,
    geometry: Av2VideoGeometry,
    stream_format: Av2StreamFormat,
    frame: &[u8],
    reference: &[u8],
    palette: Option<&Av2LumaPalette444>,
    trial_order: Av2LosslessInterTrialOrder,
) -> entropy::Av2EntropyPayload {
    match tile_mode {
        Av2PredictiveTileMode::ZeroMv => {
            av2_lossless_zero_mv_inter_tile_entropy_payload_for_region_with_fields(
                region,
                profile,
                stream_format.chroma_format,
                false,
            )
        }
        Av2PredictiveTileMode::NewMv(mv) => {
            av2_lossless_new_mv_inter_tile_entropy_payload_for_region_with_fields(
                region,
                profile,
                stream_format.chroma_format,
                mv.row_px,
                mv.col_px,
                false,
            )
        }
        Av2PredictiveTileMode::Mixed(blocks) => {
            av2_lossless_mixed_inter_tile_entropy_payload_for_region_with_fields(
                region,
                profile,
                stream_format.chroma_format,
                blocks,
                false,
            )
        }
        Av2PredictiveTileMode::Residual(_) => {
            unreachable!("lossless predictive path does not emit lossy residual tile modes")
        }
        Av2PredictiveTileMode::MixedInterIntraOrResidual {
            intra_blocks,
            residual_blocks,
        } => {
            let mut scratch_reconstruction = Vec::new();
            let mut trial = |blocks: &Av2LosslessInterTileBlockModes, byte_limit| {
                scratch_reconstruction.clear();
                av2_lossless_mixed_inter_intra_tile_entropy_payload_for_region_with_fields(
                    region,
                    profile,
                    geometry,
                    stream_format.chroma_format,
                    stream_format.bit_depth,
                    frame,
                    reference,
                    &mut scratch_reconstruction,
                    palette,
                    blocks,
                    false,
                    byte_limit,
                )
            };
            if trial_order == Av2LosslessInterTrialOrder::IntraFirstBoundedResidual {
                let intra_payload =
                    trial(intra_blocks, None).expect("unbounded intra trial completes");
                let decisive_limit = av2_lossless_decisive_residual_byte_limit(
                    region,
                    stream_format.chroma_format,
                    stream_format.bit_depth,
                );
                // Strictly exceeding both limits rules out the residual
                // shortcut and the finalized rate comparison, including ties.
                let bound = decisive_limit.max(intra_payload.bytes.len());
                if let Some(residual_payload) =
                    trial(residual_blocks, Some(bound)).filter(|payload| {
                        av2_lossless_residual_beats_intra(
                            av2_entropy_payload_rate_key(payload),
                            av2_entropy_payload_rate_key(&intra_payload),
                            decisive_limit,
                        )
                    })
                {
                    return residual_payload;
                }
                return intra_payload;
            }
            let residual_payload =
                trial(residual_blocks, None).expect("unbounded residual trial completes");
            if av2_lossless_residual_payload_is_decisive(
                &residual_payload,
                region,
                stream_format.chroma_format,
                stream_format.bit_depth,
            ) {
                return residual_payload;
            }

            let Some(intra_payload) = trial(
                intra_blocks,
                (trial_order == Av2LosslessInterTrialOrder::ResidualFirstBoundedIntra)
                    .then_some(residual_payload.bytes.len()),
            ) else {
                return residual_payload;
            };
            if av2_entropy_payload_rate_key(&residual_payload)
                < av2_entropy_payload_rate_key(&intra_payload)
            {
                residual_payload
            } else {
                intra_payload
            }
        }
        Av2PredictiveTileMode::Intra => {
            let mut scratch_reconstruction = Vec::new();
            av2_lossless_subsampled_regular_inter_intra_tile_entropy_payload_for_region_with_fields(
                region,
                profile,
                geometry,
                stream_format.chroma_format,
                stream_format.bit_depth,
                frame,
                &mut scratch_reconstruction,
                palette,
                false,
            )
        }
    }
}

fn av2_entropy_payload_rate_key(payload: &entropy::Av2EntropyPayload) -> (usize, usize) {
    (payload.bytes.len(), payload.symbol_bits)
}

fn av2_lossless_residual_beats_intra(
    residual_rate: (usize, usize),
    intra_rate: (usize, usize),
    decisive_limit: usize,
) -> bool {
    residual_rate.0 <= decisive_limit || residual_rate < intra_rate
}

#[cfg(test)]
#[test]
fn bounded_residual_trial_preserves_decisive_override_and_final_rate_order() {
    let decisive_limit = 100;
    for (residual, intra, wins) in [
        ((100, 8), (90, 1), true),
        ((101, 8), (90, 1), false),
        ((101, 9), (102, 1), true),
        ((110, 8), (110, 9), true),
        ((110, 9), (110, 8), false),
        ((110, 9), (110, 9), false),
        ((111, 8), (110, 9), false),
    ] {
        assert_eq!(
            av2_lossless_residual_beats_intra(residual, intra, decisive_limit),
            wins,
            "residual {residual:?}, intra {intra:?}"
        );
        if residual.0 > decisive_limit.max(intra.0) {
            assert!(!wins);
        }
    }
}

const AV2_LOSSLESS_RESIDUAL_SHORTCUT_SOURCE_DENOMINATOR: usize = 32;

fn av2_lossless_residual_payload_is_decisive(
    payload: &entropy::Av2EntropyPayload,
    region: Av2TileRegion,
    chroma_format: Av2ChromaFormat,
    bit_depth: SampleBitDepth,
) -> bool {
    payload.bytes.len()
        <= av2_lossless_decisive_residual_byte_limit(region, chroma_format, bit_depth)
}

fn av2_lossless_decisive_residual_byte_limit(
    region: Av2TileRegion,
    chroma_format: Av2ChromaFormat,
    bit_depth: SampleBitDepth,
) -> usize {
    let chroma_samples = match chroma_format {
        Av2ChromaFormat::Yuv420 => region.width * region.height / 2,
        Av2ChromaFormat::Yuv422 => region.width * region.height,
        Av2ChromaFormat::Yuv444 => region.width * region.height * 2,
    };
    let source_bytes =
        (region.width * region.height + chroma_samples) * bit_depth.bytes_per_sample();
    source_bytes / AV2_LOSSLESS_RESIDUAL_SHORTCUT_SOURCE_DENOMINATOR
}

fn uniform_lossless_tile_motion(
    motion_map: &Av2LosslessMotionMap,
    region: Av2TileRegion,
) -> Option<Av2MotionVector> {
    if region.origin_x % AV2_LOSSLESS_ME_BLOCK_SIZE != 0
        || region.origin_y % AV2_LOSSLESS_ME_BLOCK_SIZE != 0
        || region.width % AV2_LOSSLESS_ME_BLOCK_SIZE != 0
        || region.height % AV2_LOSSLESS_ME_BLOCK_SIZE != 0
    {
        return None;
    }

    let mut selected = None;
    for y in (region.origin_y..region.origin_y + region.height).step_by(AV2_LOSSLESS_ME_BLOCK_SIZE)
    {
        for x in
            (region.origin_x..region.origin_x + region.width).step_by(AV2_LOSSLESS_ME_BLOCK_SIZE)
        {
            let block = motion_map.candidate_at(x, y)?;
            if block.mv.row_px == 0 && block.mv.col_px == 0 {
                return None;
            }
            match selected {
                Some(mv) if mv != block.mv => return None,
                Some(_) => {}
                None => selected = Some(block.mv),
            }
        }
    }
    selected
}

fn lossless_tile_colocated_modes(
    layout: planar::Av2PlanarYuvLayout,
    frame: &[u8],
    reference: &[u8],
    region: Av2TileRegion,
) -> Option<Av2PredictiveTileMode> {
    let size = AV2_LOSSLESS_ME_BLOCK_SIZE;
    debug_assert_eq!(region.width % size, 0);
    debug_assert_eq!(region.height % size, 0);
    let blocks_wide = region.width / size;
    let blocks_high = region.height / size;
    let mut intra = Vec::with_capacity(blocks_wide * blocks_high);
    let mut residual = Vec::with_capacity(blocks_wide * blocks_high);
    let mut has_match = false;
    for y in (region.origin_y..region.origin_y + region.height).step_by(size) {
        for x in (region.origin_x..region.origin_x + region.width).step_by(size) {
            if layout.regions_equal_between(frame, x, y, reference, x, y, size, size) {
                has_match = true;
                intra.push(Av2LosslessInterBlockMode::ZeroMv);
                residual.push(Av2LosslessInterBlockMode::ZeroMv);
            } else {
                intra.push(Av2LosslessInterBlockMode::Intra);
                residual.push(Av2LosslessInterBlockMode::ZeroMvResidual);
            }
        }
    }
    has_match.then(|| Av2PredictiveTileMode::MixedInterIntraOrResidual {
        intra_blocks: Av2LosslessInterTileBlockModes::new(blocks_wide, blocks_high, intra),
        residual_blocks: Av2LosslessInterTileBlockModes::new(blocks_wide, blocks_high, residual),
    })
}

fn lossless_tile_inter_block_modes(
    motion_map: &Av2LosslessMotionMap,
    region: Av2TileRegion,
) -> Option<Av2LosslessInterTileBlockModes> {
    if region.origin_x % AV2_LOSSLESS_ME_BLOCK_SIZE != 0
        || region.origin_y % AV2_LOSSLESS_ME_BLOCK_SIZE != 0
        || region.width % AV2_LOSSLESS_ME_BLOCK_SIZE != 0
        || region.height % AV2_LOSSLESS_ME_BLOCK_SIZE != 0
    {
        return None;
    }

    let blocks_wide = region.width / AV2_LOSSLESS_ME_BLOCK_SIZE;
    let blocks_high = region.height / AV2_LOSSLESS_ME_BLOCK_SIZE;
    let mut blocks = Vec::with_capacity(blocks_wide * blocks_high);
    let mut has_nonzero = false;
    for y in (region.origin_y..region.origin_y + region.height).step_by(AV2_LOSSLESS_ME_BLOCK_SIZE)
    {
        for x in
            (region.origin_x..region.origin_x + region.width).step_by(AV2_LOSSLESS_ME_BLOCK_SIZE)
        {
            let block = motion_map.candidate_at(x, y)?;
            if block.mv.row_px == 0 && block.mv.col_px == 0 {
                blocks.push(Av2LosslessInterBlockMode::ZeroMv);
            } else {
                has_nonzero = true;
                blocks.push(Av2LosslessInterBlockMode::NewMv {
                    row_px: block.mv.row_px,
                    col_px: block.mv.col_px,
                });
            }
        }
    }
    has_nonzero.then(|| Av2LosslessInterTileBlockModes::new(blocks_wide, blocks_high, blocks))
}

fn lossless_tile_inter_intra_block_modes(
    motion_map: &Av2LosslessMotionMap,
    region: Av2TileRegion,
) -> Option<Av2LosslessInterTileBlockModes> {
    lossless_tile_mixed_inter_block_modes(motion_map, region, Av2LosslessInterBlockMode::Intra)
}

fn lossless_tile_inter_residual_block_modes(
    motion_map: &Av2LosslessMotionMap,
    region: Av2TileRegion,
) -> Option<Av2LosslessInterTileBlockModes> {
    lossless_tile_mixed_inter_block_modes(
        motion_map,
        region,
        Av2LosslessInterBlockMode::ZeroMvResidual,
    )
}

fn lossy_tile_inter_residual_block_modes(
    motion_map: &Av2LosslessMotionMap,
    region: Av2TileRegion,
) -> Option<Av2LosslessInterTileBlockModes> {
    if region.origin_x % AV2_LOSSLESS_ME_BLOCK_SIZE != 0
        || region.origin_y % AV2_LOSSLESS_ME_BLOCK_SIZE != 0
        || region.width % AV2_LOSSLESS_ME_BLOCK_SIZE != 0
        || region.height % AV2_LOSSLESS_ME_BLOCK_SIZE != 0
    {
        return None;
    }

    let blocks_wide = region.width / AV2_LOSSLESS_ME_BLOCK_SIZE;
    let blocks_high = region.height / AV2_LOSSLESS_ME_BLOCK_SIZE;
    let mut blocks = Vec::with_capacity(blocks_wide * blocks_high);
    let mut has_newmv_residual = false;
    for y in (region.origin_y..region.origin_y + region.height).step_by(AV2_LOSSLESS_ME_BLOCK_SIZE)
    {
        for x in
            (region.origin_x..region.origin_x + region.width).step_by(AV2_LOSSLESS_ME_BLOCK_SIZE)
        {
            if let Some(block) = motion_map.candidate_at(x, y) {
                if block.mv.row_px != 0 || block.mv.col_px != 0 {
                    has_newmv_residual = true;
                    blocks.push(Av2LosslessInterBlockMode::NewMvResidual {
                        row_px: block.mv.row_px,
                        col_px: block.mv.col_px,
                    });
                    continue;
                }
            }
            blocks.push(Av2LosslessInterBlockMode::ZeroMvResidual);
        }
    }

    has_newmv_residual
        .then(|| Av2LosslessInterTileBlockModes::new(blocks_wide, blocks_high, blocks))
}

fn lossless_tile_zero_mv_residual_block_modes(
    region: Av2TileRegion,
) -> Option<Av2LosslessInterTileBlockModes> {
    if region.origin_x % AV2_LOSSLESS_ME_BLOCK_SIZE != 0
        || region.origin_y % AV2_LOSSLESS_ME_BLOCK_SIZE != 0
        || region.width % AV2_LOSSLESS_ME_BLOCK_SIZE != 0
        || region.height % AV2_LOSSLESS_ME_BLOCK_SIZE != 0
    {
        return None;
    }

    let blocks_wide = region.width / AV2_LOSSLESS_ME_BLOCK_SIZE;
    let blocks_high = region.height / AV2_LOSSLESS_ME_BLOCK_SIZE;
    Some(Av2LosslessInterTileBlockModes::new(
        blocks_wide,
        blocks_high,
        vec![Av2LosslessInterBlockMode::ZeroMvResidual; blocks_wide * blocks_high],
    ))
}

fn lossless_tile_mixed_inter_block_modes(
    motion_map: &Av2LosslessMotionMap,
    region: Av2TileRegion,
    missing_block_mode: Av2LosslessInterBlockMode,
) -> Option<Av2LosslessInterTileBlockModes> {
    if region.origin_x % AV2_LOSSLESS_ME_BLOCK_SIZE != 0
        || region.origin_y % AV2_LOSSLESS_ME_BLOCK_SIZE != 0
        || region.width % AV2_LOSSLESS_ME_BLOCK_SIZE != 0
        || region.height % AV2_LOSSLESS_ME_BLOCK_SIZE != 0
    {
        return None;
    }

    let blocks_wide = region.width / AV2_LOSSLESS_ME_BLOCK_SIZE;
    let blocks_high = region.height / AV2_LOSSLESS_ME_BLOCK_SIZE;
    let mut blocks = Vec::with_capacity(blocks_wide * blocks_high);
    let mut exact_inter_blocks = 0usize;
    for y in (region.origin_y..region.origin_y + region.height).step_by(AV2_LOSSLESS_ME_BLOCK_SIZE)
    {
        for x in
            (region.origin_x..region.origin_x + region.width).step_by(AV2_LOSSLESS_ME_BLOCK_SIZE)
        {
            if let Some(block) = motion_map.candidate_at(x, y) {
                if block.mv.row_px == 0 && block.mv.col_px == 0 {
                    blocks.push(Av2LosslessInterBlockMode::ZeroMv);
                } else {
                    blocks.push(Av2LosslessInterBlockMode::NewMv {
                        row_px: block.mv.row_px,
                        col_px: block.mv.col_px,
                    });
                }
                exact_inter_blocks += 1;
            } else {
                blocks.push(missing_block_mode);
            }
        }
    }
    if exact_inter_blocks == 0 || exact_inter_blocks == blocks.len() {
        return None;
    }
    Some(Av2LosslessInterTileBlockModes::new(
        blocks_wide,
        blocks_high,
        blocks,
    ))
}

fn av2_order_hint_for_frame(frame_index: usize) -> u16 {
    let mask = (1u16 << AV2_PREDICTIVE_ORDER_HINT_BITS) - 1;
    (frame_index as u16) & mask
}
