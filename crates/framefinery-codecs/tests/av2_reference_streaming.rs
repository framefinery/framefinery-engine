//! Explicit required-reference check; generated inputs need no private fixtures.
#![cfg(feature = "av2")]

use framefinery_api::{
    CodecId, Frame, FrameInfo, FrameRate, PixelFormat, ReconstructionMode, VideoChunkKind,
    VideoEncodeOutput, VideoEncoderConfig, VideoEncoderSetting, VideoRateControl,
};
use std::{env, fs, io::Write, path::Path, process::Command, time::SystemTime};

fn changed_frame(info: FrameInfo, value: u16) -> Frame {
    let mut data = vec![0; info.expected_len()];
    let bits = info.format.bit_depth();
    for y in 0..info.height {
        for x in info.width / 2..info.width {
            framefinery_api::write_planar_sample(
                &mut data,
                y * info.width + x,
                value << (bits.bits() - 8),
                bits,
            )
            .unwrap();
        }
    }
    Frame::new(info, data).unwrap()
}

fn obu_types(mut data: &[u8]) -> Vec<u8> {
    let mut types = Vec::new();
    while !data.is_empty() {
        let mut size = 0usize;
        let mut shift = 0;
        loop {
            let byte = data[0];
            data = &data[1..];
            assert!(shift < usize::BITS);
            size |= usize::from(byte & 127) << shift;
            if byte < 128 {
                break;
            }
            shift += 7;
        }
        assert!(size > 0 && size <= data.len());
        types.push((data[0] >> 2) & 31);
        data = &data[size..];
    }
    types
}

fn decode_required(decoder: &Path, directory: &Path, count: usize, prefix: &[u8]) -> Vec<u8> {
    let input = directory.join(format!("prefix-{count}.obu"));
    let output = directory.join(format!("prefix-{count}-reference.yuv"));
    fs::write(&input, prefix).unwrap();
    let result = Command::new(decoder)
        .arg("--rawvideo")
        .arg("-o")
        .arg(&output)
        .arg(&input)
        .output()
        .expect("required AVM decoder must execute on this host");
    fs::write(
        directory.join(format!("prefix-{count}.stdout")),
        result.stdout,
    )
    .unwrap();
    fs::write(
        directory.join(format!("prefix-{count}.stderr")),
        result.stderr,
    )
    .unwrap();
    assert!(
        result.status.success(),
        "AVM failed; inspect {}",
        directory.display()
    );
    fs::read(output).unwrap()
}

#[test]
#[ignore = "requires FRAMEFINERY_AV2_DECODER; see docs/validation.md#incremental-session-reference-check"]
fn av2_required_reference_decodes_complete_prefixes_before_flush() {
    let decoder = env::var_os("FRAMEFINERY_AV2_DECODER").expect(
        "set FRAMEFINERY_AV2_DECODER to the pinned AVM decoder; no reference skip is allowed",
    );
    let stamp = SystemTime::now()
        .duration_since(SystemTime::UNIX_EPOCH)
        .unwrap()
        .as_nanos();
    let root = env::var_os("FRAMEFINERY_TEST_ARTIFACT_DIR")
        .map_or_else(env::temp_dir, Into::into)
        .join(format!(
            "av2-reference-streaming-{}-{stamp}",
            std::process::id()
        ));
    fs::create_dir_all(&root).unwrap();
    eprintln!("Preserving reference artifacts at {}", root.display());
    for bits in [8, 10] {
        for lossless in [true, false] {
            let info = FrameInfo::new(1024, 64, PixelFormat::yuv420(bits).unwrap()).unwrap();
            let config = VideoEncoderConfig::new(CodecId::new("av2").unwrap(), info)
                .with_rate_control(if lossless {
                    VideoRateControl::Lossless
                } else {
                    VideoRateControl::ConstantQuantizer(24)
                })
                .with_reconstruction(ReconstructionMode::Frames)
                .with_setting(VideoEncoderSetting::integer("gop", 3).unwrap());
            let mut session = framefinery_codecs::create_encoder(config).unwrap();
            let directory = root.join(format!("420-{bits}-lossless-{lossless}"));
            fs::create_dir(&directory).unwrap();
            // Explicit caller-owned recording for validation, never retained by the encoder.
            let mut prefix = Vec::new();
            let mut internal = Vec::new();
            let mut source = Vec::new();
            for (index, value) in [0, 90, 90, 91, 91, 92].into_iter().enumerate() {
                let frame = changed_frame(info, value);
                source.extend_from_slice(frame.data());
                let step = session.encode_frame(frame).unwrap();
                assert_eq!(step.chunks.len(), 1);
                assert_eq!(step.chunks[0].kind, VideoChunkKind::Frame);
                assert_eq!(step.chunks[0].frame_index, Some(index));
                if index % 3 == 0 {
                    assert!(step.chunks[0].keyframe);
                }
                assert_eq!(step.reconstructions.len(), 1);
                prefix.extend_from_slice(&step.chunks[0].data);
                internal.extend_from_slice(step.reconstructions[0].data());
                drop(step);
                fs::write(directory.join("internal.yuv"), &internal).unwrap();
                fs::write(directory.join("source.yuv"), &source).unwrap();
                // Decode the complete ordered prefix while the same encoder is still active.
                let reference =
                    decode_required(Path::new(&decoder), &directory, index + 1, &prefix);
                assert_eq!(reference.len(), info.expected_len() * (index + 1));
                assert!(
                    reference == internal,
                    "reference/internal mismatch: {} frame {index}",
                    directory.display()
                );
                if lossless {
                    assert!(reference == source, "lossless source mismatch");
                }
            }
            assert!(
                obu_types(&prefix).contains(&7),
                "must exercise regular predictive tile coding"
            );
            assert_eq!(session.flush().unwrap(), VideoEncodeOutput::default());
            assert_eq!(session.flush().unwrap(), VideoEncodeOutput::default());
        }
    }
}

fn moving_luma_and_chroma_markers(info: FrameInfo, shift: usize) -> Frame {
    let mut data = vec![0; info.expected_len()];
    let bits = info.format.bit_depth();
    let depth_shift = bits.bits() - 8;
    let mut offset = 0;
    for (plane, (width, height)) in [(1024, 64), (512, 32), (512, 32)].into_iter().enumerate() {
        let base = (88 + 16 * plane as u16) << depth_shift;
        let marker = (128 + 12 * plane as u16) << depth_shift;
        for y in 0..height {
            for x in 0..width {
                let marked = [(16 + shift, 8), (width / 2 - 32 + shift, height - 16)]
                    .into_iter()
                    .any(|(left, top)| {
                        (left..left + 8).contains(&x) && (top..top + 8).contains(&y)
                    });
                framefinery_api::write_planar_sample(
                    &mut data,
                    offset + y * width + x,
                    if marked { marker } else { base },
                    bits,
                )
                .unwrap();
            }
        }
        offset += width * height;
    }
    Frame::new(info, data).unwrap()
}

fn check_newmv_chroma(bits: u8) {
    let decoder = env::var_os("FRAMEFINERY_AV2_DECODER")
        .expect("set FRAMEFINERY_AV2_DECODER to the pinned AVM decoder");
    let stamp = SystemTime::now()
        .duration_since(SystemTime::UNIX_EPOCH)
        .unwrap()
        .as_nanos();
    let directory = env::var_os("FRAMEFINERY_TEST_ARTIFACT_DIR")
        .map_or_else(env::temp_dir, Into::into)
        .join(format!(
            "av2-newmv-chroma-{bits}-{}-{stamp}",
            std::process::id()
        ));
    fs::create_dir_all(&directory).unwrap();
    let info = FrameInfo::new(1024, 64, PixelFormat::yuv420(bits).unwrap()).unwrap();
    let config = VideoEncoderConfig::new(CodecId::new("av2").unwrap(), info)
        .with_frame_rate(FrameRate::new(15, 1).unwrap())
        .with_rate_control(VideoRateControl::Lossless)
        .with_reconstruction(ReconstructionMode::Frames)
        .with_setting(VideoEncoderSetting::integer("gop", -1).unwrap());
    let mut session = framefinery_codecs::create_encoder(config).unwrap();
    let mut prefix = Vec::new();
    let mut source = Vec::new();
    for shift in [0, 8, 8] {
        let frame = moving_luma_and_chroma_markers(info, shift);
        source.extend_from_slice(frame.data());
        let step = session.encode_frame(frame).unwrap();
        assert_eq!(step.chunks.len(), 1);
        assert_eq!(step.reconstructions.len(), 1);
        assert_eq!(
            step.reconstructions[0].data(),
            &source[source.len() - info.expected_len()..]
        );
        prefix.extend_from_slice(&step.chunks[0].data);
    }
    let picture_obus: Vec<_> = obu_types(&prefix)
        .into_iter()
        .filter(|kind| matches!(kind, 4 | 7 | 12))
        .collect();
    assert_eq!(picture_obus, [4, 7, 12]);
    fs::write(directory.join("source.yuv"), &source).unwrap();
    let reference = decode_required(Path::new(&decoder), &directory, 3, &prefix);
    assert!(
        reference == source,
        "{bits}-bit NEWMV reference/source chroma mismatch: {}",
        directory.display()
    );
    assert_eq!(session.flush().unwrap(), VideoEncodeOutput::default());
}

#[test]
#[ignore = "requires FRAMEFINERY_AV2_DECODER; see docs/validation.md"]
fn av2_required_reference_preserves_newmv_chroma_8_bit() {
    check_newmv_chroma(8);
}

#[test]
#[ignore = "requires FRAMEFINERY_AV2_DECODER; see docs/validation.md"]
fn av2_required_reference_preserves_newmv_chroma_10_bit() {
    check_newmv_chroma(10);
}

#[test]
#[ignore = "requires FRAMEFINERY_AV2_DECODER; see docs/validation.md#incremental-session-reference-check"]
fn av2_required_reference_decodes_padded_four_column_chroma() {
    let decoder = env::var_os("FRAMEFINERY_AV2_DECODER")
        .expect("set FRAMEFINERY_AV2_DECODER to the pinned AVM decoder");
    let stamp = SystemTime::now()
        .duration_since(SystemTime::UNIX_EPOCH)
        .unwrap()
        .as_nanos();
    let root = env::var_os("FRAMEFINERY_TEST_ARTIFACT_DIR")
        .map_or_else(env::temp_dir, Into::into)
        .join(format!(
            "av2-padded-four-column-{}-{stamp}",
            std::process::id()
        ));
    fs::create_dir_all(&root).unwrap();
    eprintln!("Preserving reference artifacts at {}", root.display());

    for pixel_format in ["yuv422p8", "yuv422p10le"] {
        let directory = root.join(pixel_format);
        fs::create_dir(&directory).unwrap();
        let info = FrameInfo::new(2054, 1078, pixel_format.parse().unwrap()).unwrap();
        let depth = info.format.bit_depth();
        let word = depth.bytes_per_sample();
        let luma_len = info.width * info.height;
        let chroma_width = info.width / 2;
        let chroma_len = chroma_width * info.height;
        let mut base = vec![0; info.expected_len()];
        for sample in base.chunks_exact_mut(word) {
            sample[0] = 88;
        }
        let mut changed = base.clone();
        // Change U in the upper chroma TXB and V in the lower one in
        // the final 8x8 luma leaf. Keep every luma sample identical.
        for (offset, top, base_value) in [
            (luma_len, info.height - 6, 132u16),
            (luma_len + chroma_len, info.height - 2, 161u16),
        ] {
            for y in top..top + 2 {
                for x in chroma_width - 2..chroma_width {
                    framefinery_api::write_planar_sample(
                        &mut changed,
                        offset + y * chroma_width + x,
                        (base_value + (x + y) as u16 % 7) << (depth.bits() - 8),
                        depth,
                    )
                    .unwrap();
                }
            }
        }
        let base = Frame::new(info, base).unwrap();
        let changed = Frame::new(info, changed).unwrap();
        let samples = [&base, &changed, &changed, &base, &changed];
        let mut source = fs::File::create(directory.join("source.yuv")).unwrap();
        for sample in samples {
            source.write_all(sample.data()).unwrap();
        }
        let config = VideoEncoderConfig::new(CodecId::new("av2").unwrap(), info)
            .with_frame_rate(FrameRate::new(30, 1).unwrap())
            .with_rate_control(VideoRateControl::Lossless)
            .with_reconstruction(ReconstructionMode::Frames)
            .with_setting(VideoEncoderSetting::integer("gop", 3).unwrap());
        let mut session = framefinery_codecs::create_encoder(config.clone()).unwrap();
        let mut owned_stream = Vec::new();
        for (index, sample) in samples.into_iter().enumerate() {
            let step = session.encode_frame((*sample).clone()).unwrap();
            assert_eq!(step.chunks.len(), 1);
            assert_eq!(step.chunks[0].frame_index, Some(index));
            assert_eq!(step.chunks[0].keyframe, index % 3 == 0);
            assert_eq!(step.reconstructions.len(), 1);
            assert_eq!(step.reconstructions[0].data(), sample.data());
            owned_stream.extend_from_slice(&step.chunks[0].data);
        }
        assert_eq!(session.flush().unwrap(), VideoEncodeOutput::default());
        let pictures: Vec<_> = obu_types(&owned_stream)
            .into_iter()
            .filter(|kind| matches!(kind, 4 | 7 | 12))
            .collect();
        assert_eq!(pictures, [4, 7, 12, 4, 7], "{pixel_format}");

        let mut input = samples.into_iter();
        let mut read = |target: &mut [u8]| {
            Ok(input.next().is_some_and(|frame| {
                target.copy_from_slice(frame.data());
                true
            }))
        };
        let mut stream = Vec::new();
        let mut recon = Vec::new();
        framefinery_codecs::encode_source(&config, &mut read, &mut stream, Some(&mut recon), None)
            .unwrap();
        assert!(owned_stream == stream, "{pixel_format}");
        let reference = decode_required(Path::new(&decoder), &directory, samples.len(), &stream);
        assert_eq!(reference.len(), samples.len() * info.expected_len());
        assert!(reference == recon, "{pixel_format}");
        for (decoded, original) in reference.chunks_exact(info.expected_len()).zip(samples) {
            assert!(decoded == original.data(), "{pixel_format} source mismatch");
        }
    }
}

fn coefficient_bank_frame(info: FrameInfo, changed: bool) -> Frame {
    let mut bytes = vec![0; info.expected_len()];
    let bits = info.format.bit_depth();
    let subsampling = info.format.chroma_sampling().map_or((1, 1), |sampling| {
        (sampling.subsample_x(), sampling.subsample_y())
    });
    let mut offset = 0;
    for plane in 0..3 {
        let (sx, sy) = if plane == 0 { (1, 1) } else { subsampling };
        let (width, height) = (info.width / sx, info.height / sy);
        for y in 0..height {
            for x in 0..width {
                let level = 58 + 23 * plane + (3 * x + 2 * y + 3 * plane) % 75;
                let marker =
                    changed && (12 / sx..36 / sx).contains(&x) && (8 / sy..24 / sy).contains(&y);
                let value = level + if marker { 24 + (x + y) % 21 } else { 0 };
                framefinery_api::write_planar_sample(
                    &mut bytes,
                    offset + y * width + x,
                    (value as u16) << (bits.bits() - 8),
                    bits,
                )
                .unwrap();
            }
        }
        offset += width * height;
    }
    Frame::new(info, bytes).unwrap()
}

#[test]
#[ignore = "requires FRAMEFINERY_AV2_DECODER; see docs/validation.md#incremental-session-reference-check"]
fn av2_required_reference_decodes_lossy_coefficient_bank_transitions() {
    let decoder = env::var_os("FRAMEFINERY_AV2_DECODER")
        .expect("set FRAMEFINERY_AV2_DECODER to the pinned AVM decoder");
    let stamp = SystemTime::now()
        .duration_since(SystemTime::UNIX_EPOCH)
        .unwrap()
        .as_nanos();
    let root = env::var_os("FRAMEFINERY_TEST_ARTIFACT_DIR")
        .map_or_else(env::temp_dir, Into::into)
        .join(format!(
            "av2-coefficient-banks-{}-{stamp}",
            std::process::id()
        ));
    fs::create_dir_all(&root).unwrap();
    for (format, qp) in [
        ("yuv420p8", 27),
        ("yuv420p8", 28),
        ("yuv420p8", 42),
        ("yuv420p8", 43),
        ("yuv420p8", 57),
        ("yuv420p8", 58),
        ("yuv420p8", 86),
        ("yuv420p10le", 50),
        ("yuv422p10le", 58),
        ("yuv444p8", 50),
        ("gbrp8", 50),
    ] {
        let directory = root.join(format!("{format}-QP{qp}"));
        fs::create_dir(&directory).unwrap();
        let info = FrameInfo::new(1024, 64, format.parse().unwrap()).unwrap();
        let config = VideoEncoderConfig::new(CodecId::new("av2").unwrap(), info)
            .with_frame_rate(FrameRate::new(15, 1).unwrap())
            .with_rate_control(VideoRateControl::ConstantQuantizer(qp))
            .with_reconstruction(ReconstructionMode::Frames)
            .with_setting(VideoEncoderSetting::integer("gop", 3).unwrap());
        let samples =
            [false, true, true, false].map(|changed| coefficient_bank_frame(info, changed));
        let mut session = framefinery_codecs::create_encoder(config.clone()).unwrap();
        let mut owned_stream = Vec::new();
        let mut owned_recon = Vec::new();
        for source in &samples {
            let step = session.encode_frame(source.clone()).unwrap();
            assert_eq!(step.chunks.len(), 1);
            assert_eq!(step.reconstructions.len(), 1);
            owned_stream.extend_from_slice(&step.chunks[0].data);
            owned_recon.extend_from_slice(step.reconstructions[0].data());
        }
        assert_eq!(session.flush().unwrap(), VideoEncodeOutput::default());
        let pictures: Vec<_> = obu_types(&owned_stream)
            .into_iter()
            .filter(|kind| matches!(kind, 4 | 7 | 12))
            .collect();
        assert_eq!(pictures, [4, 7, 12, 4], "{format} QP{qp}");
        let mut input = samples.iter();
        let mut read = |target: &mut [u8]| {
            Ok(input.next().is_some_and(|frame| {
                target.copy_from_slice(frame.data());
                true
            }))
        };
        let mut stream = Vec::new();
        let mut recon = Vec::new();
        framefinery_codecs::encode_source(&config, &mut read, &mut stream, Some(&mut recon), None)
            .unwrap();
        assert!(
            owned_stream == stream && owned_recon == recon,
            "{format} QP{qp}"
        );
        fs::write(directory.join("internal.yuv"), &recon).unwrap();
        let reference = decode_required(Path::new(&decoder), &directory, samples.len(), &stream);
        assert_eq!(reference.len(), samples.len() * info.expected_len());
        assert!(
            reference == recon,
            "reference/internal mismatch: {}",
            directory.display()
        );
    }
}
