"""A decoder exit status alone must not establish stream conformance."""
from argparse import Namespace
from dataclasses import replace
import hashlib
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import run_validation_set
import generate_test_vectors


def generated_pattern_bytes(vector):
    return b"".join(run_validation_set.source_filter_pattern_frame(vector, index)
                    for index in range(vector.frames))


class ReferenceValidationTests(unittest.TestCase):
    def check_decoder(self, returncode, diagnostic, reference=b"pixels", *, expected=None):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            internal, decoded = root / "internal.yuv", root / "decoded.yuv"
            if expected is None:
                internal.write_bytes(b"pixels")
            decoded.write_bytes(reference)
            with patch("run_validation_set.subprocess.run", return_value=
                       subprocess.CompletedProcess([], returncode, stdout=diagnostic)):
                return run_validation_set.validate_reference_decode(
                    Namespace(codec="vvc", reference_mode="required"), root / "stream.vvc",
                    internal, decoded, root / "decode.log", Namespace(fmt="yuv420p8"),
                    expected_reconstruction=expected)

    def test_unknown_level_fails_despite_matching_pixels(self):
        self.assertEqual(self.check_decoder(0, "Warning: Level set to none, invalid or unknown value\n")[0], "FAIL")

    def test_unknown_profile_fails_despite_matching_pixels(self):
        self.assertEqual(self.check_decoder(0, "Warning: Profile set to none or unknown value\n")[0], "FAIL")

    def test_missing_required_decoder_cannot_skip(self):
        self.assertEqual(self.check_decoder(2, "no decoder found")[0], "FAIL")

    def test_decoder_failure_cannot_pass_with_matching_pixels(self):
        self.assertEqual(self.check_decoder(1, "decoder failed")[0], "FAIL")

    def test_mismatched_pixels_cannot_pass(self):
        self.assertEqual(self.check_decoder(0, "", b"different")[0], "FAIL")

    def test_success_requires_matching_pixels_and_valid_diagnostics(self):
        self.assertEqual(self.check_decoder(0, "POC 0 I-SLICE\n")[0], "PASS")

    def test_pinned_reconstruction_checks_stock_after_internal_retirement(self):
        pin = (6, hashlib.sha256(b"pixels").hexdigest())
        self.assertEqual(self.check_decoder(0, "", expected=pin)[0], "PASS")
        self.assertIn("size differs", self.check_decoder(0, "", b"pixel", expected=pin)[1])
        self.assertIn("checksum differs", self.check_decoder(0, "", b"pixe1s", expected=pin)[1])

    def vector(self, fmt, pattern, frames=1):
        return generate_test_vectors.TestVector(
            name="oracle", width=1, height=1, frames=frames, fmt=fmt, pattern=pattern,
            fps="30", source_path=None, source=None, crop_x=None, crop_y=None,
            lossless=True, codecs=None, filters=())

    def test_filter_depth_scaling_does_not_change_file_fixtures(self):
        vector = self.vector("yuv444p10le", "checker")
        self.assertEqual(generated_pattern_bytes(vector),
                         b"\x42\x03\xc2\x02\x41\x01")  # 834, 706, 321
        self.assertEqual(generate_test_vectors.generate_yuv(vector, {}),
                         b"\x40\x03\xc0\x02\x40\x01")  # Existing zero-padded file fixture.

    def test_filter_rgb_order_and_temporal_phase(self):
        gbr = self.vector("gbrp8", "color_blocks", 2)
        rgb = self.vector("rgb24", "blocks", 2)
        self.assertEqual(generated_pattern_bytes(gbr),
                         bytes([128, 128, 32, 96, 176, 80]))
        self.assertEqual(generated_pattern_bytes(rgb),
                         bytes([32, 128, 128, 80, 96, 176]))
        self.assertEqual(generate_test_vectors.generate_yuv(gbr, {}),
                         bytes([32, 128, 128, 80, 96, 176]))


class TransformedLosslessValidationTests(unittest.TestCase):
    def run_case(self, vector, reconstructed, *, source_file=None, stock=None, force_lossless=False):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            args = Namespace(ff=root / "ff", codec="av2", set="transform",
                             encoded_dir=root / "encoded", recon_dir=root / "recon",
                             log_dir=root / "logs", force_lossless=force_lossless,
                             force_lossy=False, qp_setting=None, setting=[], reference_mode="required",
                             direct_source_files=source_file is not None,
                             cleanup_recon=False, cleanup_output=False)

            def decode_or_encode(command, **_kwargs):
                if command[1] == "encode":
                    stream = Path(command[command.index("--encode") + 1].split(":", 1)[1])
                    stream.write_bytes(b"encoded")
                    Path(command[command.index("--recon") + 1]).write_bytes(reconstructed)
                else:
                    Path(command[command.index("--output") + 1]).write_bytes(
                        reconstructed if stock is None else stock
                    )
                return subprocess.CompletedProcess(command, 0, stdout="")

            with patch("run_validation_set.subprocess.run", side_effect=decode_or_encode):
                if source_file is None:
                    return run_validation_set.run_source_case(vector, args)
                path = root / ("source.y4m" if vector.pattern == "source_file" else vector.filename)
                path.write_bytes(source_file)
                if vector.pattern == "source_file":
                    vector = replace(vector, source_path=path)
                return run_validation_set.run_file_case(vector, path, args)

    def test_shifted_native_crop_fails_when_stock_agrees(self):
        manifest = generate_test_vectors.DEFAULT_SET_DIR / "unusual-geometry-smoke.csv"
        fixture = next(row for row in generate_test_vectors.load_vector_set(manifest).vectors
                       if row.name == "crop_gbrp_37x29")
        for file_backed in (False, True):
            with self.subTest(file_backed=file_backed):
                raw = (generate_test_vectors.generate_yuv(fixture, {}) if file_backed else
                       generated_pattern_bytes(fixture))

                def gbr_crop(x):
                    plane_bytes = fixture.width * fixture.height
                    return b"".join(raw[plane * plane_bytes + y * fixture.width + x:
                                        plane * plane_bytes + y * fixture.width + x + 37]
                                    for plane in range(3) for y in range(5, 34))

                good, shifted = gbr_crop(3), gbr_crop(9)
                self.assertNotEqual(good, shifted)
                result = self.run_case(fixture, shifted, source_file=raw if file_backed else None)
                self.assertEqual(result.status, "FAIL")
                self.assertIn("differs from transformed source", result.reason)
                result = self.run_case(fixture, good, source_file=raw if file_backed else None)
                self.assertEqual(result.status, "PASS")
                self.assertIn("matches transformed source", result.reason)
                self.assertEqual(result.recon_sha256, result.reference_sha256)
                result = self.run_case(fixture, good, source_file=raw if file_backed else None, stock=shifted)
                self.assertEqual(result.status, "FAIL")
                self.assertIn("reference reconstruction checksum differs", result.reason)

    def test_direct_y4m_chroma_crop_identity_and_scale_follow_declared_order(self):
        manifest = generate_test_vectors.DEFAULT_SET_DIR / "pipeline-smoke.csv"
        fixture = next(row for row in generate_test_vectors.load_vector_set(manifest).vectors
                       if row.name == "scale_420")
        fixture = replace(fixture, width=4, height=4, frames=2, pattern="source_file",
                          filters=("crop=x=2:y=0:w=2:h=4", "identity", "scale=w=4:h=2"))
        first = bytes(range(24))
        second = bytes(range(24, 48))
        source = b"YUV4MPEG2 W4 H4 F30:1 Ip C420\nFRAME\n" + first + b"FRAME\n" + second
        expected_indexes = [2, 2, 3, 3, 10, 10, 11, 11, 17, 17, 21, 21]
        expected = bytes(frame[index] for frame in (first, second) for index in expected_indexes)
        result = self.run_case(fixture, expected, source_file=source, force_lossless=True)
        self.assertEqual(result.status, "PASS")
        self.assertIn("matches transformed source", result.reason)
        result = self.run_case(fixture, expected[::-1], source_file=source, force_lossless=True)
        self.assertEqual(result.status, "FAIL")
        self.assertIn("differs from transformed source", result.reason)

    def test_generated_source_stops_rendering_on_first_mismatch(self):
        manifest = generate_test_vectors.DEFAULT_SET_DIR / "unusual-geometry-smoke.csv"
        fixture = next(row for row in generate_test_vectors.load_vector_set(manifest).vectors
                       if row.name == "crop_gbrp_37x29")
        fixture = replace(fixture, frames=64)
        renderer = generate_test_vectors.render_frame
        with patch("generate_test_vectors.render_frame", wraps=renderer) as observed:
            result = self.run_case(fixture, bytes(37 * 29 * 3 * fixture.frames))
        self.assertEqual(result.status, "FAIL")
        self.assertIn("differs from transformed source at frame 1", result.reason)
        self.assertEqual([call.args[1] for call in observed.call_args_list], [0])

    def test_cropped_high_depth_canary_keeps_frame_index_and_low_bits(self):
        fixture = generate_test_vectors.TestVector(
            name="canary", width=4, height=2, frames=2, fmt="yuv422p10le", pattern="bitdepth_canary",
            fps="30", source_path=None, source=None, crop_x=None, crop_y=None,
            lossless=True, codecs=None, filters=("crop=w=+2:h=+1:y=+1:x=+2",))
        samples = (130, 131, 323, 449, 387, 387, 579, 705)
        expected = b"".join(sample.to_bytes(2, "little") for sample in samples)
        result = self.run_case(fixture, expected)
        self.assertEqual(result.status, "PASS")
        result = self.run_case(fixture, expected[:8] * 2)
        self.assertEqual(result.status, "FAIL")
        self.assertIn("differs from transformed source at frame 2", result.reason)

    def test_packed_reference_normalization_uses_visible_geometry(self):
        fixture = generate_test_vectors.TestVector(
            name="packed", width=4, height=2, frames=1, fmt="rgb24", pattern="gradient",
            fps="30", source_path=None, source=None, crop_x=None, crop_y=None,
            lossless=True, codecs=None, filters=("crop=x=1:y=0:w=2:h=1",))
        pattern = generated_pattern_bytes(fixture)
        packed = pattern[3:9]
        planar_gbr = packed[1::3] + packed[2::3] + packed[0::3]
        result = self.run_case(fixture, packed, stock=planar_gbr)
        self.assertEqual(result.status, "PASS")
        self.assertIn("after planar GBR to packed rgb24 normalization", result.reason)


if __name__ == "__main__":
    unittest.main()
