# Validation Notes

FrameFinery Engine should keep validation strict and reproducible.

CI and the default validation commands require reference decoding. `make ci`
executes the existing open-session AVM/VTM regressions, including ignored
external-tool tests, plus `ci-smoke`, `regression`, `multictu-regression`,
`unusual-geometry-smoke`, and `pipeline-smoke` for both codecs in lossless and
QP24 modes with GOP 0, -1 and 3. The native format/depth exclusions in
`ci-smoke` reflect the codec support matrix; they are not failure waivers.
Missing decoders, decode failures, checksum mismatches and unspecified VVC
profile/level diagnostics fail the gate. Every group runs and the aggregate
status retains earlier failures. Portable cases complement the six-stream gate.
Each CI run has its own output directory. Successful media and generated
inputs are removed; failures and their logs remain available.
Source-filter lossless comparisons use the public `PatternSource` semantics:
full-range high-depth scaling and RGB tuples packed into the requested order.
The historical file-fixture generator uses zero-padded high-depth samples and
a GBR tuple interpretation. The source-filter oracle adapts the shared Python
renderer at that boundary; file fixtures and their checksums remain unchanged.
GitHub Actions builds the pinned AVM v1.0.0 and VTM 24.0 revisions declared in
the workflow. Local CI uses already available tools and never installs them.

VVC SPS checks assert level 15.5 and the mandatory high-tier flag under
[H.266 (09/2023), Annex A.4](https://www.itu.int/rec/T-REC-H.266-202309-S/en).
VTM accepts a reserved zero tier flag for that level, so syntax assertions
are required in addition to successful reference reconstruction. The encoder
does not claim ordinary bounded-level decoder capability.

Expected validation layers:

- unit tests for frame, packet, syntax, and reconstruction primitives;
- integration tests using deterministic generated vectors;
- reference-decoder checks for generated bitstreams when a reference is
  available;
- checksum comparison for lossless paths;
- PSNR and bitrate reporting for lossy paths;
- benchmark and throughput reporting for performance-sensitive stages.

Do not weaken pass criteria to hide incomplete codec support. Unsupported
syntax or geometry should fail visibly until implemented. Manifest `codecs`
gates may keep future vectors generateable while excluding them from a codec's
validation run, but an enabled row is expected to pass.

## Mandatory Six-Stream Change Gate

Full checkpoint acceptance requires the complete six-stream gate and neighboring
contract checks for every change. The existing `release-six-vectors-full.csv` defines
the corpus: Scene Composition YUV4208/YUV4228, Mission Control YUV42010/YUV42210/
YUV44410 (130 frames per row), and Wayland GBR8 (500 frames). Preserve native
geometry, declared source rates, source identity and conversion. These are
user-provided fixtures, not distributed portable test data. Resolve and verify
them on the target machine; missing fixtures mean pending evidence. Do not
commit machine-specific manifests or change the existing manifest to hide a
missing row. Short or generated probes supplement this gate, never replace it.

Use both AV2 and VVC, lossless and QP24 neighboring modes, with unchanged
predictive `gop=-1`, preset and effective search/profile settings. Additional
intra/GOP-reset controls do not replace normal prediction. Do not disable a
supported feature, change defaults/QP/search, reduce dimensions/frame counts or
omit rows to evade a defect. Check real changed-frame prediction, repeated-frame
reuse and resets where supported; distinguish inherited capability gaps from
preservation. Header labels or a P picture summary alone do not establish block
prediction or its compression benefit.

Run the strict six-original functional matrix with the registered input files
and both pinned stock decoders available.

```sh
make six-stream-checkpoint AOMCTC_ROOT=/path/to/aomctc
```

This command requires all 24 codec/mode/source conditions from the committed
manifest. It checks the encoder-reported settings, native frame counts,
source/internal/stock equality for lossless, and internal/stock equality plus
pooled and per-plane SSE/PSNR for lossy. The report pins the selected source
samples, manifest, executable and stock decoders. Its diagnostic CLI timings
include reconstruction output. Stock decoding and quality measurement run
after the timed CLI command. The command processes all four conditions for a
source before retiring its converted raw input. When free space cannot hold
both regular reconstructions with 512 MiB of reserve, it uses `zstd` from
`PATH` to archive the internal reconstruction under a live size bound. It
verifies the full archive round trip before removing the regular internal
file, then checks the required stock output against the pinned length and
SHA-256. Every accepted row leaves an individual result before cleanup. The
storage observations record bytes owned by that row and filesystem free space
at each completed phase. Cases that archive the internal output also leave an
archive receipt. A failed validation keeps the archive and any stock output.
To recover the internal pixels, decode the retained archive with
`zstd -dc` to a new file with enough space and verify its length and SHA-256
against the archive receipt. Results and logs go under
`verification/generated/six_stream_checkpoint/`. Per-row resource,
latency, actual prediction use and matched baseline decisions below still
require their own reviewed evidence.


Freeze the following before long runs and present the preflight for review:

- Parent and fixed campaign baseline revisions, candidate revision/diff,
  binary hashes, compiler, ordinary-release options/features and reference
  decoder revisions/binary hashes. Isolate historical builds; preserve failures.
- Full source hashes, geometry/format/depth, intervals, frame rates and conversion
  provenance. Match exact effective setting key/value pairs across revisions.
- Same-host hardware/storage, actual threading policy, one heavy job at a time,
  fixed run order/warmups and initially three matched repetitions. Record
  thermal/clock, memory/swap and contention conditions; retain every observation.
- Metric definitions and timing boundaries. Prepare input conversion before
  timing; exclude compilation, decoding and metrics from encoder throughput.
  Diagnostic instrumentation is separate from ordinary release measurements.

For every row report parent and fixed-baseline deltas, individual repetitions
and spread for bytes/bitrate/compression, encode wall time/FPS, peak process RSS,
quality and applicable latency. Bitrate uses source duration; define the raw-byte
basis for compression. Pooled sequence PSNR uses total sample SSE and count at
the declared depth, not the mean of frame PSNRs. Infinity requires zero SSE.
Require source/internal/reference equality for lossless and internal/reference
equality plus valid source-relative quality for lossy. Missing, contradictory or
incomplete counts/settings/metrics/reference/prediction evidence stays pending;
two missing values never establish parity. Required decoders must execute.

The CLI/source path supplies the full-corpus throughput comparison. Also measure
owned sessions over a documented changed/repeated multi-frame interval of the
same content, pairing source/session bytes, reconstruction, settings and input
identity. Require complete output before finalization, persistent state and
duration-independent retention. Record first complete-frame availability at the
same observation boundary, distinguish writer/transport delivery, and preserve
historical buffered pre-flush counts rather than treating zero as missing.
RSS is a process peak, not a whole-machine peak; current swap use is not a
historical peak. Longer-duration retention probes remain complementary.

Default acceptance preserves correctness, supported features, compression/
quality, speed, memory and latency. Decision-preserving refactors require
identical bytes/reconstruction at matched settings. Necessary syntax changes
need a separate correctness explanation and measured cost. Invalid historical
streams remain visible and cannot serve as valid quality/performance baselines.

No score or average may conceal a harmed row. A minor necessary cost is eligible
only for a major repair, with explicit measured cause/benefit and companion
improvements compensating for the loss, reviewed together. Substantial or
unexplained losses block final performance acceptance. There is no automatic percentage allowance
or credit for promised future work. Investigate adverse deltas against measured
uncertainty; repeat runs only when noise or unresolved results justify it.

Individual working-fix commits require the case-by-case evidence and cost review
in [agent goal discipline](agent-goal-discipline.md#internal-pull-request-cycle);
they do not close this gate. Carry all open issues and original-baseline plus
immediate-parent comparisons forward without resetting historical obligations.

Each commit/review packet must bind this evidence and neighboring API/CLI/WASM,
lifecycle, format/depth, lossless/lossy, intra/inter, safe shared-path and feature
checks to the actual candidate. Reuse earlier artifacts only after proving
unchanged binaries/inputs/settings and relevant validation applicability; a
prior green label is insufficient. Collection completion is not acceptance.
Keep empirical scripts, manifests, inputs, results, comparisons and prior/rejected
records outside the checkout and Git. Portable policy and behavioral regressions
belong in Git. Stop for independent review with remaining gaps explicit.

## Investigate escaped conformance failures

When an independently decoded output fails at a publicly reachable setting,
retain the original command, source interval, encoder and decoder identities,
first failing output, and complete logs. Record the first observed bad build
and last comparable good build, or mark that bound unknown. Follow the
effective setting through public dispatch and the writer. Use history searches
and blame to distinguish introduction, reachability, and later propagation.
A source path that could fail is separate evidence from an actual bad run.

Trace the earliest decoder disagreement with a pinned reference and bind any
fix to a narrow red/green regression that runs in the normal required-reference
route. For a setting boundary, cover both sides and the affected frame classes,
formats or depths and context resets. Retain an adjacent previously passing
control and compare reconstruction bytes. Check which default workflow missed
the case, what the new normal-path test exercises, and its measured cost.
Keep machine-specific incident and experiment records outside Git.

## Release validation checklist

Run these commands from the checkout. Keep generated evidence in the requested
run directory. Preserve original fixtures, including the persistent Wayland
capture under `verification/generated/test_vectors/screen_capture/`, and
user-requested browser recordings. Clean only disposable outputs.

1. **Fast checks.** Run formatting and policy regressions.

   ```sh
   make fmt-check ci-policy-tests
   ```

2. **Affected streaming changes.** Select the required AVM and VTM binaries,
   install the Rust WASM target and Node.js, and use matching Chromium and
   ChromeDriver builds for changes to the demo page or receiver.

   ```sh
   export FRAMEFINERY_AV2_DECODER=/path/to/avmdec
   export FRAMEFINERY_VTM_DECODER=/path/to/DecoderAppStatic
   python3 scripts/streaming_smoke.py --output /path/to/validation-output \
     --chromium /path/to/chromium --chromedriver /path/to/chromedriver
   ```

   The [portable smoke](#portable-streaming-smoke) runs required native
   reference and prediction tests, generated CLI cases and compiled WASM.
   Chromium exercises the real page and loopback receiver. Choose additional
   affected-format or lifecycle checks when the change reaches beyond those
   cases.

3. **Full release coverage.** Run the broader build, feature, lint, packaging
   and generated validation checks with the required decoders selected.

   ```sh
   make ci package-verify clippy-perf
   make pre-release-checkpoint AOMCTC_ROOT=/path/to/aomctc PRE_RELEASE_REFERENCE_MODE=required
   ```

   The prerelease target also needs every external file declared by
   `release-aomctc` and `release-six-vectors-full`, including the persistent
   Wayland source. A partial media inventory leaves this run pending. Retain
   the original receipt and artifact logs. For supplemental KITTI coverage,
   prepare the two [dashcam fixtures](../verification/test_vector_sets/README.md#kitti-dashcam)
   at their declared dimensions from the original camera frames.

   ```sh
   export FFE_PUBLIC_VIDEO_ROOT=/path/to/public-video
   python3 scripts/validate_public_dashcam.py --ff ./ff --output /path/to/validation-output
   ```

   Review the full measured six-vector campaign separately using the exact
   ordinary release binary, pinned source files and required decoders. Keep
   native frame intervals and explicit effective settings for every row.
   Record per-row correctness, source/reference equality where applicable,
   prediction evidence, compression, throughput and resource use across the
   reviewed repetitions and comparator runs. Preserve failed rows and report
   unmeasured quantities as unknown. The smoke and prerelease reports establish
   their named coverage. Performance and architecture acceptance require
   separate evidence and review.

## Portable streaming smoke

Install the Rust `wasm32-unknown-unknown` target and Node.js, and select the
required AVM and VTM decoders. Run this command from the checkout:

```sh
FRAMEFINERY_AV2_DECODER=/path/to/avmdec \
FRAMEFINERY_VTM_DECODER=/path/to/DecoderAppStatic \
python3 scripts/streaming_smoke.py --output /path/to/validation-output
```

The command builds native `ff` and the WASM module in private Cargo target
directories. It runs both required native open-session prefix tests, the
required [prediction preservation check](#prediction-preservation-regression),
and the generated CLI smoke for both codecs in lossless and QP24 modes with GOP3.
Node executes the compiled WASM and compares lossless bitstreams to native
`ff`. Both required decoders check every WASM prefix. The tests exercise pending
output, drain, reconfigure, flush and abort. The output retains build and test
commands, status and artifacts in a new directory per run.

To include the real demo page and its loopback receiver, add
`--chromium /path/to/chromium --chromedriver /path/to/chromedriver` using
matching local versions. Use `--browser-temp-dir` to select a local directory
for the temporary Chromium profile. This case uses deterministic canvas capture and checks
recording completion and abort on a send failure. The script reports explicitly
when Chromium is omitted. This smoke has no full-media rows, performance verdict
or platform feature matrix. For wider coverage use the relevant targets below.

## Incremental Session Reference Check

The AV2 session regression uses generated six-frame 8/10-bit YUV420 sequences
with lossless and QP24 coding, changed predictive frames, repeated frames and GOP
resets. It decodes each ordered output prefix **before session finalization**,
requiring the exact frame count and reference/internal reconstruction agreement;
lossless reference bytes must also equal source. No external media is needed.

First build/select the pinned AVM decoder using the revision and override checks
in [reference-decoder-smoke.md](reference-decoder-smoke.md). Then run from the
repository root, with `AVM_DECODER` set to that verified executable and
`TEST_ARTIFACT_DIR` set to a writable local directory outside the checkout:

```sh
FRAMEFINERY_AV2_DECODER="${AVM_DECODER:?verified AVM executable required}" \
FRAMEFINERY_TEST_ARTIFACT_DIR="${TEST_ARTIFACT_DIR:?artifact directory required}" \
cargo test --locked -p framefinery-codecs --release --features av2 \
  --test av2_reference_streaming -- --ignored --test-threads=1 --nocapture
```

This external-only test is explicitly selected with `--ignored`; ordinary unit
tests do not require installed reference tools. Once selected it requires the
decoder and fails on missing tools, decode errors or mismatches, with no reference
skip. It preserves uniquely named bitstreams, source/internal/reference samples
and decoder logs under the supplied artifact directory. The unit tests in
`av2/session_tests.rs` independently cover ownership bounds, source/write order,
source/session byte parity and terminal lifecycle without external tools.

## VVC Incremental Session Reference Check

`tests/vvc_reference_streaming.rs` in `framefinery-codecs` decodes each of six
ordered output prefixes while the same VVC session remains open. Generated
changed/repeated frames exercise GOP3 in lossless and QP24 modes for YUV420,
YUV422 and YUV444 at 8–12 bits and GBR8. Additional lossless YUV444/GOP0 rows
exercise SCC at every supported depth. Exact frame count and reference/internal
equality are required; lossless reference output must also equal source.
The VTM picture trace must show repeated-frame P slices with their reference
pictures and the GOP-reset I picture. The lossy YUV4208 row additionally requires
P slices for changed frames, so all-intra output cannot satisfy that regression.

After selecting the pinned VTM executable using
[reference-decoder-smoke.md](reference-decoder-smoke.md), run:

```sh
FRAMEFINERY_VVC_DECODER="${VTM_DECODER:?verified VTM executable required}" \
FRAMEFINERY_TEST_ARTIFACT_DIR="${TEST_ARTIFACT_DIR:?artifact directory required}" \
cargo test --locked -p framefinery-codecs --release --features vvc \
  --test vvc_reference_streaming -- --ignored --test-threads=1 --nocapture
```

The explicitly selected check fails on missing tools, decode errors or mismatches
and preserves uniquely named artifacts outside the checkout. Ordinary Rust tests
do not invoke the external decoder. `vvc/session_tests.rs` separately covers
complete source/session prefix parity, source consumption order, bounded state,
rejection, terminal errors, flush and reconstruction/metrics ownership. These
tests replace the obsolete whole-input buffering facade expectations; neither
test group claims browser/WASM execution or full release coverage.

## Prediction Preservation Regression

`tests/prediction_preservation.rs` supplements the open-session prefix checks
with generated six-frame lossless YUV4208/10 texture for both codecs. Changed
frames retain textured regions; repeated frames and a GOP3 reset are separate
controls. The source and owned-session paths must emit identical streams and
reconstructions. Each complete six-frame stream is decoded before session flush,
and both predictive and intra-only controls must match source exactly.

For this deliberately textured fixture, changed pictures outside the reset must
use less than half their intra-control bytes, and the whole stream must shrink.
This fixture-specific assertion excludes small header differences masquerading
as texture reuse; it is not a universal compression threshold or a performance
allowance. A decoded all-intra substitution must fail the check. Ordinary
negative controls also reject missing/empty chunks, corrupt reconstruction and
repeated-frame-only savings. Neither test replaces the full six-stream gate or
proves wide-layout AV2 lossless inter support, all lossy modes, or browser behavior.

With both pinned decoders selected as above, run the required check explicitly:

```sh
FRAMEFINERY_AV2_DECODER="${AVM_DECODER:?verified AVM executable required}" \
FRAMEFINERY_VVC_DECODER="${VTM_DECODER:?verified VTM executable required}" \
FRAMEFINERY_TEST_ARTIFACT_DIR="${TEST_ARTIFACT_DIR:?external artifact directory required}" \
cargo test --locked -p framefinery-codecs --release --features 'av2 vvc' \
  --test prediction_preservation -- --include-ignored --test-threads=1 --nocapture
```

The selected reference test fails if an enabled codec's decoder is unavailable,
fails to execute/decode, produces a wrong frame count or differs from source.
Its ordinary CI control does not invoke decoders or imply reference validation.

## Lossless VVC Screen-Content Reference Check

The generated regression in `tests/vvc_reference_scc.rs` within
`framefinery-codecs` exercises six-frame YUV444 streams at every depth from
8 through 12 bits, with lossless coding, `gop=0` and
`fast-search=lossless-speed`. Distinct constant planes followed by changed and
repeated half-frames reproduce the original decoder failure at 128x64. Mixed
8x8 blocks at 192x128 and 640x128 also exercise regular intra/IBC transitions,
CTU rows and the IBC virtual sample-buffer window in the shared single-tree path.
The checks guard I-slice merge/root-CBF CABAC initialization, coding-order
neighbour contexts, spatial/history BV prediction and reference availability.
The state tests in `vvc/inter/ibc.rs` additionally check cross-CTU predictor
priority and the distinct lifetimes of sample, neighbour and history state.

Select the pinned VTM decoder as described in
[reference-decoder-smoke.md](reference-decoder-smoke.md), then run:

```sh
FRAMEFINERY_VVC_DECODER="${VTM_DECODER:?verified VTM executable required}" \
FRAMEFINERY_TEST_ARTIFACT_DIR="${TEST_ARTIFACT_DIR:?artifact directory required}" \
cargo test --locked -p framefinery-codecs --release --features vvc \
  --test vvc_reference_scc -- --ignored --test-threads=1 --nocapture
```

The explicitly selected test requires source/internal/reference equality for
all six frames at each depth. Missing decoders, decode failures and mismatches
fail without a skip. Artifacts are preserved under the supplied directory
outside the checkout. This complements the open-session prefix check above.
The [portable streaming smoke](#portable-streaming-smoke) covers the compiled
WASM wrapper and can include the browser transport.

## Batch Fixtures

Portable generated-vector manifests live under:

```text
verification/test_vector_sets/
```

Use these targets for software-only CLI regression batches:

```sh
make test-vector-sets
make test-vectors TEST_VECTOR_SET=smoke
make validate-set CODEC=av2 VALIDATION_SET=smoke
make validate-set CODEC=vvc VALIDATION_SET=smoke
make validate-set CODEC=av2 VALIDATION_SET=smoke VALIDATION_SOURCE_FILTERS=1
make validate-set CODEC=av2 VALIDATION_SET=pipeline-smoke
make validate-set CODEC=av2 VALIDATION_SET=smoke VALIDATION_SETTINGS=lossless
make validate-release-aomctc
make release-performance-table
make regression
```

`scripts/generate_test_vectors.py` writes deterministic raw YUV inputs under
`verification/generated/test_vectors/`. `scripts/run_validation_set.py` encodes
each generated vector through `./ff encode`, writes the encoder's internal
reconstruction through `--recon`, checks that non-empty bitstream and
reconstruction outputs were produced, and prints a markdown summary with output
size, SHA-256 checksums, reason, and log path.
This validation path intentionally keeps using `--recon` because lossless and
reference-decoder checks compare reconstruction bytes. Encode-matrix benchmark
runs use `./ff encode --psnr` by default instead, so PSNR is computed directly
from the in-memory encoder reconstruction without materializing large raw
reconstruction streams. Set `ENCODE_MATRIX_WRITE_RECON=1` only when the matrix
also needs raw reconstruction files and `recon_sha256` entries.
For long source-file manifests, set `VALIDATION_DIRECT_SOURCE_FILES=1` or use
the release AOM CTC targets. This feeds Y4M/raw source rows directly into
`./ff` instead of writing large raw copies under `verification/generated/`.
Set `VALIDATION_CLEANUP_RECON=1` and `VALIDATION_CLEANUP_OUTPUT=1` to remove
successful reconstruction and encoded bitstream artifacts after checksums and
metrics have been collected. Failure artifacts are left in place for debugging.

Manifest `format` values use the same raw input names accepted by the CLI.
Planar YUV and gray bit depths from 8 through 16 are described in
[`raw-input-formats.md`](raw-input-formats.md), including exact higher-depth
codec support where available and the 8-bit fallback used by codec paths that
do not yet encode a higher depth natively.

Rows may set `lossless=true`. Validation passes that request to `ff encode`
with `--set lossless` and compares the encoder's internal reconstruction bytes
against the generated source bytes before optional reference-decoder checks.
When `VALIDATION_REFERENCE_MODE` is `auto` or `required` and a reference decoder
is used, the reference reconstruction must also match the internal
reconstruction. A lossless stream should only be enabled for a codec when both
checks are expected to pass.
Rows may also set `filters=<spec>|<spec>` to append executable transform
filters to the `ff encode` command. The committed `pipeline-smoke` set covers
`identity`, `crop`, and `scale`. Lossless validation applies the transform
chain independently to one source frame at a time and compares each visible
reconstructed frame with the expected pixels. Crop uses plane-aligned sample
coordinates, and scale uses nearest-neighbor sampling separately on each
plane. File inputs and generated pattern sources use this same check.
Required reference decoding still compares the reference and internal
reconstructions.
`pattern=source_y4m_convert` rows are generated from an external Y4M `path`
while changing only chroma sampling, not bit depth. Release benchmarks use this
for derived 4:2:2 and 4:4:4 rows so the scripts create and clean the raw
temporary clips instead of depending on persistent files under
`verification/generated`.
For `rgb24` lossless vectors, FrameFinery Engine writes packed RGB reconstruction bytes
while reference raw decoder output may be planar identity GBR. The validation
runner normalizes that reference output back to packed `rgb24` before comparing
checksums. For `gbrp8` vectors, the source and internal reconstruction are
already planar GBR, so validation compares the bytes directly.

Additional encoder settings can be passed to validation with
`VALIDATION_SETTINGS="key key=value"`. This is intended for codec experiments
that are not part of a manifest row yet, such as testing a fixed temporal GOP:

```sh
make validate-set CODEC=av2 \
  VALIDATION_SET=local-aomctc-b2-scc-predictive-sweep-3f \
  VALIDATION_SETTINGS=gop=30 \
  VALIDATION_REFERENCE_MODE=required
```

Explicit lossy AV2 and VVC smoke checks can invoke
`./ff encode ... --set qp=N` directly. `--set qp=<1..255>` is mutually exclusive with
`--set lossless`; lossy checks should compare bitstream size, reconstruction
PSNR, and reference-decoder agreement with the encoder reconstruction rather
than source-byte equality.

## Release AOM CTC Set

The committed `release-aomctc` manifest covers the existing AOM CTC A5 270p
and B2 screen-content Y4M streams. Set `AOMCTC_ROOT` to the local `aomctc`
directory before running targets that read those streams:

```text
AOMCTC_ROOT=/path/to/aomctc
```

It intentionally ignores `b1_syn.zip`; release validation does not decompress
anything. Each row points at an existing Y4M file and declares the local
metadata up front so repository discovery does not require the media directory.
Rows with dimensions that are not multiples of 8 can cover both AV2 and VVC
when the visible geometry is legal for the input format. Both codecs pad
internally to their current coded-canvas granularity and signal the visible crop
to the reference decoder.

Run the release crash/regression pass with:

```sh
make validate-release-aomctc AOMCTC_ROOT=/path/to/aomctc
```

The default release pass uses `RELEASE_AOMCTC_FRAMES=50` so every A5/B2 stream
gets a short multi-frame predictive check for AV2 and VVC, lossy and lossless.
It reads source files directly, writes reconstruction only long enough to
validate it, removes successful bitstreams and reconstructions, and prints
filesystem usage before and after the run. Set `RELEASE_AOMCTC_FRAMES=130` for
the full declared local release-candidate pass.

Run the combined local pre-release and strict six-stream checkpoint with:

```sh
make pre-release-checkpoint AOMCTC_ROOT=/path/to/aomctc
```

This runs `pre-release-validation` first, then requires the separate
`six-stream-checkpoint`. The independently callable `pre-release-validation`
retains its normal AV2 QP24 and VVC QP19 defaults, including its six-vector
matrix. That target uses predictive GOP (`gop=-1`) for AV2 and VVC, required reference
decoding by default, the full geometry sweep, unusual geometry,
`regression`, `multictu-regression`, the full AOM CTC A5/B2 streams, and the
full six-vector screen-content matrix. Supply the original
`screenshot-sweep-444.csv`, `screenshot-sweep-444-10bit.csv`, and
`screenshot-sweep-420-10bit-canary.csv` manifests and any source assets they
reference. The manifest directory is `verification/test_vector_sets/` by
default, with local manifests accepted under its `local/` subdirectory.
A live run reports all missing required set names before starting encodes.
It cleans successful encoded streams,
reconstruction outputs, and generated raw source vectors, while leaving logs and
the combined Markdown checkpoint under
`verification/generated/pre_release_validation/<run>/pre-release-validation.md`.
Run `python3 scripts/prerelease_validation.py` with the original script arguments
and `--report-only` to regenerate Markdown from a completed live run. The command
checks the live run receipt, exact command
arguments, validation logs and matrix JSON. Required mode pins the AVM and VTM
executables and checks each matrix row's encoded artifact, internal
reconstruction, and matching external decoder reconstruction before allowing
cleanup. The VVC fast-search setting is passed explicitly, including `off`.
Runs made before the receipt was
introduced need a new live run to produce verified reports.
Reports from this route are provisional. The [qualified campaign workflow](qualified-release-campaign.md)
checks a completed run against independently frozen coverage and uses a separate
protected reviewer entry to issue a candidate-specific promotion receipt.
The six-vector matrix keeps the native 4:2:0 AOM CTC rows as direct Y4M input,
materializes derived 4:2:2/4:4:4 rows through `source_y4m_convert`, reuses them
within the matrix run, and encodes the full-length RGB row from the persistent
local Wayland screen capture under
`verification/generated/test_vectors/screen_capture/`. The matrix and
validation cleanup helpers preserve that screen-capture source directory even
when `--cleanup-vectors` is enabled.

When a full-length high-resolution reference decode exceeds the available
interactive execution window, split the same manifest into bounded batches;
`--offset` is applied before `--limit`, so consecutive ranges cover every row:

```sh
TMPDIR=verification/generated/agent_scratch/tmp \
python3 scripts/run_validation_set.py --ff ./ff --codec av2 release-aomctc \
  --set-dir verification/test_vector_sets \
  --vector-dir verification/generated/test_vectors \
  --encoded-dir verification/generated/encoded \
  --log-dir verification/generated/validation_logs \
  --reference-mode required --direct-source-files --force-lossless \
  --cleanup-recon --cleanup-output --cleanup-vectors \
  --limit 1 --offset 0
```

Repeat with offsets `1`, `2`, and so on through the manifest length. Each batch
must finish with `OK` and required reference reconstruction before the release
checkpoint is considered complete. Keep logs under
`verification/generated/agent_scratch/` or the validation log directory; do
not use a system temporary directory for large media artifacts.

[Advisory release scoring](release-scoring.md) is available through
`make release-score` for explicitly supplied, independently reviewed paired
receipts. It leaves the release gate and the diagnostic table below unchanged.

For version-to-version performance tracking, run:

```sh
make release-performance-table AOMCTC_ROOT=/path/to/aomctc
```

This wraps `scripts/release_performance_table.py`, which uses the same
`release-aomctc` manifest, reports FPS, bytes, bitrate-compatible bitstream
size, and PSNR through the encode matrix markdown/JSON output, and removes
successful encoded bitstreams and generated raw source vectors by default. It
defaults to 50 frames per stream to exercise inter prediction without
materializing raw reconstructions.

Fresh matrix reports identify the measured wall-clock scope as
`framefinery.matrix.cli-wall/v1`. The timer brackets the complete encode CLI
subprocess, including process setup, its input/output and its requested PSNR.
The reported FPS divides source frames by these wall seconds. Vector
preparation, the stock decode, pooled PSNR and report generation run outside
that interval. Core timing and frame-delivery latency need separate clocks.
Rerendering an older report preserves its recorded metrics and does not assign
the scope to historical data without a scope field.

Encode-matrix baseline comparisons project each row's byte, PSNR, and FPS
deltas into a single tradeoff score:

```text
score = 10*log2(current_fps / baseline_fps)
      + 4*log2(baseline_bytes / current_bytes)
      + 8*(current_psnr_db - baseline_psnr_db)
```

The existing score implementation is a legacy probe-triage helper, not an
acceptance gate or codec-quality metric. Its `accept`/`watch` labels and percentage
thresholds do not authorize a regression, waive missing evidence or override the
[mandatory gate](#mandatory-six-stream-change-gate). It can score incomplete
metric sets and aggregate rows, and includes a rate/quality compensation shortcut.
Its quality input is mean frame PSNR, not pooled sequence PSNR. These are open
measurement/gate gaps; use verified raw-sample metrics and explicit per-row review
until repaired. Preserve historical scores with their definitions, but do not
present them as satisfying the intended product contract.

For a fresh file-backed, unfiltered encode matrix, add `--write-recon --pooled-psnr`
to `scripts/benchmark_encode_matrix.py`. It reads the exact source prefix and
complete reconstruction after the timed encode, before cleanup. The row's
`pooled_psnr` JSON records the measured frame count, sample depth, source-prefix
and reconstruction hashes, and separate plane and all-sample SSE, sample count,
and PSNR. It writes `"inf"` only for zero SSE. Direct Y4M inputs and materialized
raw rows use the same sample arithmetic. Invalid or missing sample data fails the
requested measurement. Historical `psnr_all_mean`, its legacy score and the
timed encoder command retain their definitions. Old receipts have no pooled value.

The existing optional score rejection command remains useful for triage; a zero
exit is insufficient for acceptance:

```sh
make benchmark-encode-matrix \
  ENCODE_MATRIX_BASELINE=verification/generated/encode_matrix/<baseline>.json \
  ENCODE_MATRIX_FAIL_ON_REGRESS=1
```

`scripts/generate_predictive_sweep.py` creates that local ignored manifest and
384 local Y4M crops: six AOM CTC B2 screen-content variants, 64 geometries from
8x8 through 64x64, and three frames per crop. Each crop currently repeats one
randomly selected source frame three times so AV2 show-existing-frame and
reference-buffer syntax are exercised across bit depth and subsampling
variants. A future companion set should use consecutive frames once block-level
inter prediction is implemented.

The `high-depth-smoke` set uses deterministic lower-bit canary samples so
truncation of 10-bit or 12-bit input is visible as a validation failure. VVC
4:2:0, 4:2:2, and 4:4:4 canaries are expected to pass with reference decoding;
AV2 10-bit 4:2:0, 4:2:2, and 4:4:4 canaries are expected to pass with
reference decoding. AV2 12-bit canaries remain gated until a reference-valid
12-bit profile path is available.

Reference tools are declared by JSON manifests under:

```text
verification/reference_codecs/
```

List and build declared references with:

```sh
make reference-list
make reference-setup
make reference-setup REFERENCE_CODEC=vvc
```

Reference source and build trees are local artifacts under
`verification/references/` and are not committed. `make validate-set` uses
`VALIDATION_REFERENCE_MODE=auto` by default. In `auto` mode, a built or
environment-configured decoder is used to decode the FrameFinery Engine bitstream and
the decoded output must match the internal reconstruction checksum. Missing
reference tools are reported as a skip. Use `VALIDATION_REFERENCE_MODE=required`
to make missing reference tools a failure, or `VALIDATION_REFERENCE_MODE=off`
for encode-only validation.

For pinned decoder-only builds and a portable one-frame lossless check, see
[`reference-decoder-smoke.md`](reference-decoder-smoke.md). That procedure uses
generated fixtures by default and requires source/internal/reference agreement;
it does not replace the full release validation matrix.

Reference encoder compression comparisons are intentionally separate from
decode-side validation. `make compare-compression` uses AVM/VTM encoders by
default to produce codec-native size baselines. These default reference outputs
are cached under `verification/generated/compression_compare/<codec>/<set>/`
and reused when the input, encoder path, preset, thread settings, and extra
reference arguments match. Set `COMPRESSION_REFRESH_REFERENCE=1` only when a
cached reference result should be regenerated.

AV2 does not currently have a fast dav1d-like production encoder separate from
AVM. For faster lossy iteration, `COMPRESSION_REFERENCE_BACKEND=rav1e` uses
the rav1e AV1 encoder as an explicit AV1 size/time baseline. rav1e does not
currently implement lossless encoding, so lossless manifests should keep the
default `COMPRESSION_REFERENCE_BACKEND=reference` path when a lossless AV1
baseline is required. The rav1e result is not an AV2 reference result, and it
is written under a backend-specific subdirectory such as
`verification/generated/compression_compare/av2/<set>/rav1e/` so it does not
clobber cached AVM results. Build it with:

```sh
make reference-setup REFERENCE_CODEC=rav1e
make compare-compression CODEC=av2 COMPRESSION_SET=smoke COMPRESSION_REFERENCE_BACKEND=rav1e
```

For realtime AV1 production-ceiling checks, `COMPRESSION_REFERENCE_BACKEND=ffmpeg-libaom`
uses the system `ffmpeg` binary with `libaom-av1`. The
`COMPRESSION_REFERENCE_PRESET=realtime-screen` preset enables realtime,
low-latency, screen-content-oriented libaom settings. This baseline may be
lossy even when the FrameFinery Engine row has `lossless=true`; use it to compare
speed and size against a realistic AV1 screen-share profile, not as a
stream-exact reference. Set `COMPRESSION_REFERENCE_PRESET=lossless` when an
AV1 lossless libaom baseline is needed instead. ffmpeg/libaom outputs are
cached under a backend-specific directory such as
`verification/generated/compression_compare/av2/<set>/ffmpeg-libaom/`.

Use `COMPRESSION_REFERENCE_BACKEND=libaom` to run the local `aomenc` binary
directly instead of going through ffmpeg. This is useful when comparing
FrameFinery Engine against libaom's native command-line behavior and checking whether
the ffmpeg wrapper is contributing materially different tuning. Build the
direct backend with:

```sh
make reference-setup REFERENCE_CODEC=libaom
make compare-compression CODEC=av2 \
  COMPRESSION_SET=smoke \
  COMPRESSION_REFERENCE_BACKEND=libaom \
  COMPRESSION_REFERENCE_PRESET=realtime-screen
```

For AV2 superblock bit accounting, compile the encoder with the gated
`av2-sb-bit-profile` feature through `AV2_SB_BITS=1`, then set
`FRAMEFINERY_AV2_SB_BITS` to a JSONL output path. The normal build does not
include this code unless the feature is enabled.

```sh
make build AV2_SB_BITS=1
FRAMEFINERY_AV2_SB_BITS=verification/generated/profiling/av2_sb_bits.jsonl \
  ./ff encode input.yuv --video 1920x1080:yuv420p8 --frames 1 \
  --encode av2:verification/generated/profiling/framefinery_sb_bits.obu --set qp=24
```

For AV2 lossy mode and TXB choice summaries, compile the separate gated
`av2-lossy-stats` feature through `AV2_LOSSY_STATS=1`, then set
`FRAMEFINERY_AV2_LOSSY_STATS=1` for the run. This keeps the normal encoder free
of the statistics counters and environment checks.

```sh
make build AV2_LOSSY_STATS=1
FRAMEFINERY_AV2_LOSSY_STATS=1 \
  ./ff encode input.yuv --video 1920x1080:yuv420p8 --frames 1 \
  --encode av2:verification/generated/profiling/framefinery_lossy_stats.obu \
  --set qp=24 2> verification/generated/profiling/framefinery_lossy_stats.log
```

For comparable direct-libaom superblock deltas, build the patched libaom
instrumentation in its separate build directory and set
`FRAMEFINERY_LIBAOM_SB_BITS` for the run. The direct libaom output is a total
arithmetic-coder bit delta per superblock; FrameFinery Engine additionally splits its
symbol bits into syntax categories such as partition, mode, and residual.

```sh
make reference-setup REFERENCE_CODEC=libaom LIBAOM_SB_BITS=1
FRAMEFINERY_LIBAOM_SB_BITS=verification/generated/profiling/libaom_sb_bits.jsonl \
  make compare-compression CODEC=av2 COMPRESSION_SET=smoke \
  COMPRESSION_REFERENCE_BACKEND=libaom \
  COMPRESSION_REFERENCE_PRESET=realtime-screen \
  LIBAOM_SB_BITS=1 COMPRESSION_REFRESH_REFERENCE=1
```

For comparable AVM superblock deltas, build the patched AVM instrumentation in
its separate build directory and set `FRAMEFINERY_AVM_SB_BITS` for the run. This
is useful for AV2-native tool guidance; AVM is not expected to be an fps
baseline.

```sh
make reference-setup REFERENCE_CODEC=av2 AVM_SB_BITS=1
FRAMEFINERY_AVM_SB_BITS=verification/generated/profiling/avm_sb_bits.jsonl \
  make compare-compression CODEC=av2 COMPRESSION_SET=smoke \
  COMPRESSION_REFERENCE_BACKEND=reference \
  COMPRESSION_REFERENCE_PRESET=fast \
  AVM_SB_BITS=1 COMPRESSION_REFRESH_REFERENCE=1
```

Summarize FrameFinery Engine, libaom, AVM, field-trace, and lossy-stats outputs with:

```sh
scripts/summarize_encoder_instrumentation.py --help
```

The comparative workflow and source-code audit pointers are documented in
[`av2-comparative-instrumentation.md`](av2-comparative-instrumentation.md).

For VVC frame-stage and per-CTU accounting, compile the gated `vvc-stats`
feature through `VVC_STATS=1`. `FRAMEFINERY_VVC_STATS` writes per-frame timing
and mode counts as JSONL, while `FRAMEFINERY_VVC_CTU_BITS` writes per-CTU CABAC
symbol estimates. The normal build does not compile these counters. Use
`FRAMEFINERY_VVC_CTU_BITS` selectively: CTU bit dumping is useful for syntax
analysis, but it adds work inside the CTU loop and should not be enabled for
clean hotspot timing.

```sh
make build VVC_STATS=1
FRAMEFINERY_VVC_STATS=verification/generated/profiling/vvc_stats.jsonl \
FRAMEFINERY_VVC_CTU_BITS=verification/generated/profiling/vvc_ctu_bits.jsonl \
  ./ff encode input.yuv --video 1920x1080:yuv420p8 --frames 1 \
  --encode vvc:verification/generated/profiling/framefinery_vvc.obu --set qp=24
```

VVC frame stats retain their inclusive stages and counters. New frames also
carry `framefinery.vvc.diagnostic_attribution.v1` for work introduced by the
diagnostic build. Request this data independently of the legacy timing report.

```sh
scripts/summarize_encoder_instrumentation.py --vvc-diagnostics \
  --vvc-stats verification/generated/profiling/vvc_stats.jsonl
```

Each diagnostic scope records its invocation count and observable accumulated
nanoseconds. The previous-source sample is included here only when ordinary
mixed-slice encoding would skip it. Predictive motion analysis, SCC analysis,
and CTU trace preparation/write/flush run inside the inclusive `ctu_quantize`
stage. The CTU scope records attempts while the CTU sink is enabled.
Historical records without attribution, unobserved durations, and
unavailable clock durations appear as JSON `null`. Compiling `vvc-stats`
enables supplemental motion and SCC analysis even when its output sink is
unset. The attribution covers the named scopes, while timing overhead,
counter updates and frame JSONL writing have no dedicated interval.
Ordinary encode time requires a separate ordinary-build measurement.

For codec wall-time profiling, `make profile-hotspots` builds only the requested
gated stats features, runs first-frame encodes over the selected vectors, writes
one stats JSONL file per case, and emits an encode matrix plus hotspot summary.
Set `HOTSPOT_VISUALIZE=1` to generate a Rust code-browser heatmap from the same
wall-time profile:

```sh
make profile-hotspots HOTSPOT_CODECS=vvc
make profile-hotspots HOTSPOT_CODECS="av2 vvc" HOTSPOT_VISUALIZE=1
make profile-hotspots HOTSPOT_CODECS=vvc HOTSPOT_RUN=vvc-rd-audit
make summarize-hotspots HOTSPOT_CODECS=vvc HOTSPOT_RUN=vvc-rd-audit
```

The default output root is:

```text
verification/generated/profiling/hotspots/latest/
```

For read-only reporting of retained stats, use
`make summarize-hotspots HOTSPOT_RUN=vvc-rd-audit HOTSPOT_REPORT_VERSION=2`.
It writes separate `*_v2` files and refuses to overwrite existing output. The
report ranks stage and timed-counter buckets separately per codec and mode,
counting positive and unknown observations. Its grouped durations are
diagnostic observations. Elapsed time, exclusive time, and elapsed-time shares
stay unavailable because the input does not establish disjoint timing
intervals. Zero or missing durations are unknown. V2 profiles are separate from
the legacy code-browser format. Legacy v1 reports retain their historical
bucket-share definition.

The hotspot summary ranks frame stages and timed counters by accumulated wall
time only. Candidate and mode-count counters may remain in the gated raw JSONL
for targeted analysis, but they are not part of the primary wall-time hotspot
view. Generated profiling outputs stay under `verification/generated/` and
should remain uncommitted.

For local source-file manifests backed by large Y4M inputs, set
`COMPRESSION_DIRECT_SOURCE_FILES=1` to feed the source path directly and use
the manifest `frames` value as the total-frame limiter instead of materializing
a frame-limited raw copy first:

```sh
make compare-compression CODEC=av2 \
  COMPRESSION_SET=local-aomctc-b2-scc-1080p-lossless-50f \
  COMPRESSION_REFERENCE_BACKEND=ffmpeg-libaom \
  COMPRESSION_REFERENCE_PRESET=realtime-screen \
  COMPRESSION_SETTINGS=gop=-1 \
  COMPRESSION_DIRECT_SOURCE_FILES=1
```

For AV2/VVC lossy QP comparisons, set `COMPRESSION_QP=<1..255>`. This forwards
`--set qp=<1..255>` to `./ff encode` and treats manifest `lossless=true`
rows as lossy FrameFinery Engine rows for that comparison run:

```sh
make compare-compression CODEC=av2 \
  COMPRESSION_SET=local-aomctc-b2-scc-1080p-lossless-50f \
  COMPRESSION_REFERENCE_BACKEND=ffmpeg-libaom \
  COMPRESSION_REFERENCE_PRESET=realtime-screen \
  COMPRESSION_QP=24 \
  COMPRESSION_DIRECT_SOURCE_FILES=1
```

For AV2 native reference comparisons, the Makefile defaults to
`COMPRESSION_REFERENCE_PRESET=fast`, which keeps `--cpu-used=9` and adds AVM
threading and low-latency speed options. Use
`COMPRESSION_REFERENCE_PRESET=default` to keep the legacy AVM argument set.
The fast preset can be tuned with:

```sh
make compare-compression CODEC=av2 COMPRESSION_REFERENCE_THREADS=8
make compare-compression CODEC=av2 COMPRESSION_AVM_TILE_COLUMNS=1
make compare-compression CODEC=av2 COMPRESSION_REFERENCE_PRESET=default
```

For broader market-style comparisons against production encoders and adjacent
codecs, keep the tool-specific runner under `external-drivers/` and call it
through `make benchmark-external-encoders`. The `external-drivers/` directory is
gitignored on purpose: local driver bundles may name installed tools, local
checkouts, command-line shapes, and tuning knobs without turning those choices
into committed project policy. The committed Make target only passes stable
FrameFinery paths, vector-set paths, report paths, and generic benchmark
controls.

```sh
make benchmark-external-driver-list
make benchmark-external-encoders
make benchmark-external-encoders \
  EXTERNAL_BENCHMARK_TARGET_PSNR=48:52 \
  EXTERNAL_BENCHMARK_AUTO_TUNE_PSNR=1
make benchmark-external-encoders EXTERNAL_BENCHMARK_MODE=lossless
make benchmark-external-encoders \
  EXTERNAL_BENCHMARK_DRIVERS="driver-id ..."
make benchmark-external-encoders \
  EXTERNAL_BENCHMARK_ARGS="--driver-owned-option value"
```

The ignored driver bundle owns the driver list, external tool inventory,
per-driver quality search, and the exact metric implementation. It should report
FPS, bytes/bitrate, and PSNR for lossy rows, and exactness, bytes/bitrate, and
FPS for lossless rows where a driver supports true lossless output. For lossy
comparisons, prefer setting `EXTERNAL_BENCHMARK_TARGET_PSNR=48:52` with
`EXTERNAL_BENCHMARK_AUTO_TUNE_PSNR=1`; if no attempted quality setting lands in
the target range, the local runner should keep the closest result and mark the
row as a target miss. Strict compatibility claims should still go through the
reference-decoder validation flow.

For vectors whose manifest pattern can be generated by the CLI, set
`VALIDATION_SOURCE_FILTERS=1`. The runner will skip input-file generation and
invoke the source filter directly, for example:

```sh
./ff encode --filter pattern=checker --video 16x24:yuv420p8 \
  --frames 1 --fps 30 --encode av2:out.obu
```

For local long-run memory smoke testing, prefer generated source filters and a
hard virtual-memory cap so a regression cannot exhaust the workstation:

```sh
(ulimit -v 262144; /usr/bin/time -v ./ff encode \
  --filter pattern=color_blocks \
  --video 3840x2160:gbrp8 \
  --fps 60 \
  --frames 3600 \
  --encode av2:/dev/null \
  --set qp=24)
```

`ulimit -v 262144` caps the process at 256 MiB. A healthy source-filter path
should stay bounded by a small number of frame buffers plus codec working state;
raise the cap only when the measured peak RSS justifies the larger working set.
