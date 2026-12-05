# Test Vector Sets

This directory contains portable CSV manifests for deterministic raw-video
fixtures. They are generated on demand by `scripts/generate_test_vectors.py`;
generated `.yuv`, encoded streams, and logs live under
`verification/generated/` and are not committed.
External reference source/build trees live under `verification/references/`
when `make reference-setup` is used; those are local artifacts too.

Manifest format:

```text
# description=Short description.
name,width,height,frames,format,pattern,fps,lossless,filters
black_16x16,16,16,1,yuv420p8,black,30,false,
identity_16x16,16,16,1,yuv420p8,checker,30,true,identity
```

`fps` may be an integer, decimal, or fraction such as `30000/1001`.
`lossless` is optional and defaults to false. When true, validation passes
`--set lossless` to the encoder and compares the internal reconstruction
against the generated source bytes.
Manifest column names are validated before rows are parsed. Unknown, duplicate,
or empty column names fail the generator; boolean row values such as `true`
belong under the `lossless` header and are rejected if they accidentally appear
as a header name.
`codecs` is optional and defaults to all codecs. Use a `|`-separated list such
as `av2|vvc` to enable a row only for selected codec validation and compression
comparison runs, or `none` to keep the vector generateable while no codec path
currently claims support for it.
`filters` is optional and uses the same `|`-separated style. Validation appends
each listed transform filter to the `ff encode` command. The committed portable
pipeline smoke manifest covers `identity`, `crop`, and `scale`; mutating
filters do not participate in source-byte lossless comparison because their
reconstruction intentionally differs from the unfiltered input.
Local manifests may use `pattern=source_file` with a `path` column. Raw YUV
and raw RGB-family sources require explicit width, height, format, and frame count. Y4M source
rows may leave width, height, format, and fps empty; the generator reads those
from the Y4M header and strips the Y4M container markers when writing raw
generated fixtures. Source-file generation supports planar 4:2:0, 4:2:2, and
4:4:4 rows with the same 8-through-16-bit format spelling accepted by the
fixture generator, plus `gbrp8` planar RGB rows.
Rows may also use `pattern=source_y4m_convert` with a Y4M `path` to materialize
a raw planar YUV clip at a different chroma sampling while preserving bit
depth. This is intended for release fixtures that need 4:2:2 or 4:4:4 coverage
from an external 4:2:0 Y4M source without keeping derived raw files on disk.
Committed source-file manifests should declare width, height, format, and fps
explicitly so `make test-vector-sets` can list manifests on machines where the
local media corpus is not mounted. Validation and benchmark targets still need
the referenced source files when a row is executed.

Manifest `format` values follow the CLI raw input contract. Planar YUV and gray
formats use checked numeric bit depths from 8 through 16, such as
`yuv420p9le`, `yuv444p12le`, and `gray16le`; see
`docs/raw-input-formats.md` for the CLI and Rust API details.

Supported generated formats:

- `yuv420p8` through `yuv420p16le`
- `yuv422p8` through `yuv422p16le`
- `yuv444p8` through `yuv444p16le`
- `gbrp8` generated patterns and source-file clips

Supported patterns:

- `black`
- `checker`
- `gradient`
- `color_blocks`
- `bitdepth_canary`
- `source_y4m_convert` for external Y4M-backed chroma conversion fixtures
- `source_crop_canary` for local high-depth PNG-backed crop fixtures

`bitdepth_canary` is a high-depth smoke pattern that writes deterministic
non-zero lower bits into generated 10-bit and 12-bit samples. It is intended to
catch internal truncation, not to act as a compression-efficiency benchmark.
The committed high-depth smoke manifest keeps 4:2:2 canaries generateable but
enables them only for codec paths that emit reference-decodable lossless 4:2:2
streams. VVC 4:2:0, 4:2:2, and 4:4:4 high-depth canaries are enabled through
12 bits, and AV2 is enabled for the 10-bit 4:2:0, 4:2:2, and 4:4:4 canary
paths.

`source_crop_canary` behaves like `source_crop` for PNG-backed local fixtures,
but high-depth output keeps the 8-bit crop value in the upper bits and writes a
deterministic non-zero pattern into the lower bits. This is useful for lossless
crop sweeps that should expose accidental low-bit pruning.

Generated filenames include metadata in the CLI-supported form:

```text
name_<WxH>[_<fps>]_<frames>f_<pixfmt>.yuv
```

Fractional FPS values use a slash-safe filename label such as
`30000over1001`; validation and comparison scripts pass the exact FPS from the
manifest to `ff`.

The same manifests can also drive input-free source-filter validation when the
pattern is supported by the CLI:

```sh
make validate-set CODEC=av2 VALIDATION_SET=smoke VALIDATION_SOURCE_FILTERS=1
```

The committed `release-aomctc` manifest points at the local AOM CTC A5/B2 Y4M
streams through `${AOMCTC_ROOT}`. Use
`make validate-release-aomctc AOMCTC_ROOT=/path/to/aomctc` for the recurring
release crash/regression pass. The full checkpoint target is
`make pre-release-checkpoint AOMCTC_ROOT=/path/to/aomctc`. Release targets read
source files directly when possible and clean generated raw source copies before
the script exits.
The `release-six-vectors-full` set uses direct AOM CTC Y4M input only for the
native 4:2:0 rows. Its 4:2:2 and 4:4:4 rows are generated and cleaned by the
benchmark script. Its full-length RGB row uses the persistent local Wayland
screen capture at
`verification/generated/test_vectors/screen_capture/current_screen_wayland_activity_2560x1440_30_500f_gbrp8.rgb`.
The validation and matrix cleanup helpers preserve files under
`verification/generated/test_vectors/screen_capture/` even when
`--cleanup-vectors` is enabled.
`multictu-regression` is the committed small generated set for rows that cross
VVC CTU / AV2 superblock boundaries, including visible sizes that are not
multiples of 8 where the pixel format allows them.
Rows with dimensions that are not multiples of 8 may cover both AV2 and VVC when
the visible geometry is legal for the input format. Both codecs pad internally
to their current coded-canvas granularity and signal the visible crop to the
reference decoder.

## Public video supplements

Set `FFE_PUBLIC_VIDEO_ROOT` to the directory where you keep the downloaded and
generated media. The manifests select the first 33 frames at source resolution.

```sh
export FFE_PUBLIC_VIDEO_ROOT="$HOME/fixtures/framefinery-public-video"
mkdir -p "$FFE_PUBLIC_VIDEO_ROOT/screen"
```

### AOM screen content

Download the Spreadsheet and MissionControlClip3 Y4M files named in
`public-screen-content.csv` from the
[AOM ECF-6 archive](https://media.xiph.org/video/aomctc/ecf_test_set/ctc_v1/ecf-6/)
into `$FFE_PUBLIC_VIDEO_ROOT/screen`. Use the archive files directly. They
contain 130 frames and differ from the files identified by the MD5 values in
[AOM CTC v8, Table 19](https://aomedia.org/docs/CWG-F384o_AV2_CTC_v8.pdf).

The validated archive files have these SHA-256 digests:

```text
9c925e35745834c3311143efb89e7b4a924ee6f09504e1510f93a24a2bf7e891  Spreadsheet_SDR_1920x1080p30_yuv422p.y4m
d538c0bef7331ccbb2d07b0037318f8f1653e633435fd7c657ba7ff35bf50c8b  MissionControlClip3_SDR_1920x1080p60_yuv444p.y4m
```

```sh
for codec in av2 vvc; do
    make validate-set VALIDATION_SET=public-screen-content CODEC="$codec" \
        VALIDATION_DIRECT_SOURCE_FILES=1 VALIDATION_REFERENCE_MODE=required \
        VALIDATION_CLEANUP_RECON=1 || exit
done
```

### KITTI dashcam

Download and extract the synchronized
[KITTI Raw](https://www.cvlibs.net/datasets/kitti/raw_data.php) drives
[`2011_09_26_drive_0005`](https://s3.eu-central-1.amazonaws.com/avg-kitti/raw_data/2011_09_26_drive_0005/2011_09_26_drive_0005_sync.zip)
and
[`2011_09_30_drive_0016`](https://s3.eu-central-1.amazonaws.com/avg-kitti/raw_data/2011_09_30_drive_0016/2011_09_30_drive_0016_sync.zip).
Use the rectified left color camera PNGs from `image_02/data`. Convert the
first 33 files to planar GBR at 10 fps without resizing.

```sh
KITTI_RAW_ROOT="$HOME/datasets/kitti"
mkdir -p "$FFE_PUBLIC_VIDEO_ROOT/dashcam"
for drive in 2011_09_26_drive_0005 2011_09_30_drive_0016; do
    day=${drive%_drive_*}
    ffmpeg -framerate 10 -start_number 0 \
        -i "$KITTI_RAW_ROOT/$day/${drive}_sync/image_02/data/%010d.png" \
        -frames:v 33 -pix_fmt gbrp -f rawvideo \
        "$FFE_PUBLIC_VIDEO_ROOT/dashcam/$drive.rgb" || exit
done
```

The validated raw files have these SHA-256 digests:

```text
19a78e737c2cae3c5e1a147ad174b8302aba0e44688be7468a721376d483b2ef  2011_09_26_drive_0005.rgb
ad740894d98f1facfac615c02dbe2ce3bb082a808ca72783ff6e3423f9824086  2011_09_30_drive_0016.rgb
```

```sh
python3 scripts/validate_public_dashcam.py --ff ./ff --output /path/to/validation-output
```

Use a built native `ff` and the required AVM and VTM decoder overrides from
[the reference decoder guide](../../docs/reference-decoder-smoke.md).
The dashcam command checks both raw fixture digests and sizes, runs all 33
frames at the published dimensions for each codec, and verifies that both
reconstructions match the source bytes. It keeps the original files in place
and writes the four row results and artifacts to a new output directory.
