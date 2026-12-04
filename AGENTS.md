# FrameFinery Engine Agent Guide

This file is for AI coding agents working in this repository. It captures the
initial project intent and boundaries agreed while splitting this work out of
the FrameFinery Engine hardware repository.

The scope of this file is the whole repository.

## Project Identity

FrameFinery Engine is the software-only media pipeline sibling of the original
FrameFinery Engine hardware project. The hardware repository remains the RTL research
and verification workspace.
This repository is intended to grow as a safe Rust media toolkit around the
pipeline model:

```text
input -> decode -> filter -> encode -> output
```

The initial implementation focus is experimental video encoding and validation,
starting from AV2 and VVC concepts already explored in FrameFinery Engine. The long-term
scope may include additional codecs, stream tools, filters, metrics, validation
adapters, and media-pipeline utilities.

This project should not be treated as the RTL hardware model. It is allowed to
optimize for software usability, safe Rust APIs, performance, and codec quality.

## Relationship To FrameFinery Engine

- `framefinery`: hardware/software co-design, RTL, synthesis, hardware-golden
  Rust models, and strict SW/RTL/reference validation.
- `framefinery-engine`: software-only safe Rust media pipeline and codec toolkit.

This repository may reuse ideas and carefully imported code from FrameFinery Engine,
but it should not inherit hardware-specific constraints unless they are useful
for validation or interoperability.

Avoid trying to keep this repository as a full mirror of FrameFinery Engine. Treat
FrameFinery Engine as a source of tested codec syntax/reconstruction ideas and
validation practices, not as a repo to merge wholesale.

## Licensing Intent

The intended license model is dual licensing:

- open-source distribution under the GNU Affero General Public License version
  3 or later (`AGPL-3.0-or-later`);
- commercial/private licensing under separate written agreement from the
  applicable copyright holder(s).

Project intent:

- open-source users may use, study, modify, and share the project under the
  open license;
- companies and individuals that need proprietary integration, private-source
  derivative distribution, hosted service deployment, or other terms different
  from AGPL-3.0-or-later should use a separate commercial license;
- paid support, custom development, integration, and optimization work should
  be allowed for the maintainer and for third parties under the applicable
  license terms.

Codec patent obligations are separate from source-code copyright licensing.
Documentation should make clear that users are responsible for evaluating codec
patent or deployment obligations for their use case and jurisdiction.

## Safety Posture

The implementation should use safe Rust.

Guidelines:

- Performance work should use safe Rust, algorithmic improvements,
  optimizer-friendly data layout, and compiler-supported optimizations.
- Prove optimized safe implementations are bit-exact against simple scalar
  implementations when replacing correctness-critical kernels.
- Prefer checked, saturating, or explicitly wrapping arithmetic where overflow
  behavior matters.
- Validate frame dimensions and buffer lengths before allocation or indexing.

The intended public claim is not that bugs are impossible; it is that the
default implementation avoids memory-unsafe Rust and uses validation to catch
codec correctness errors.

## Architecture Direction

Make the pipeline concept first-class. Useful abstractions may include:

- sources that produce packets or frames;
- decoders that convert packets into frames;
- filters that transform frames;
- encoders that convert frames into packets/bitstreams;
- sinks that write packets or streams;
- metrics stages for bitrate, PSNR, checksums, and validation.

Keep codec internals independent at first. Do not force AV2 and VVC into a
premature shared abstraction for entropy, block trees, prediction, transform, or
mode decisions. Share stable, boring infrastructure first:

- frame and plane buffers;
- pixel formats and color metadata;
- raw YUV/PNG I/O helpers;
- byte/bitstream output helpers;
- metrics and checksums;
- reference-decoder validation adapters;
- command-line plumbing and benchmarks.

## Profiles And Builds

If profile-specific behavior is needed, prefer build-time selection for
independent products rather than runtime mode flags. The user-facing software
encoder should not include hardware-model-only decision logic unless there is a
specific reason.

Codec and filter availability may also be selected at build time. Prefer
separate Cargo features or crates for optional codecs and filters so binaries
can be built with only the media stages they need.

Avoid scattering profile checks through codec syntax and reconstruction code.
If profiles are introduced, resolve them at construction or crate feature
boundaries and keep shared syntax/reconstruction code profile-neutral.

Potential future products:

- a user-facing safe software encoder build;
- optional experimental builds;
- optional hardware-compatibility import tools, kept separate from normal user
  binaries.

## Validation Principles

Validation should remain strict and reproducible:

- reference decoders validate generated bitstreams when available;
- lossless paths must reconstruct exactly;
- lossy paths should report PSNR and bitrate;
- bitstream sizes, checksums, and metrics should be recorded for regressions;
- test vectors should be deterministic and regenerable;
- do not weaken validation criteria to make incomplete work appear correct.

FrameFinery Engine hardware validation can inspire the workflow, but this repository is
free to add software-specific benchmarks and quality tests.

## Development Boundaries

Avoid early feature creep into a general-purpose media suite. The broad vision
is a media pipeline toolkit, but the early milestones should stay narrow:

1. establish a clean safe Rust project structure;
2. import or reimplement minimal frame/pixel/bitstream primitives;
3. bring up one codec path with reference-decoder validation;
4. add metrics and reproducible tests;
5. expand codecs and filters incrementally.

When adding features, keep APIs small and practical. Prefer code that can be
validated now over abstractions for codecs or container formats that do not
exist yet.

## Agent Workflow

- Read this file before making changes.
- Read `README.md`, `docs/architecture.md`, and `docs/validation.md` before
  changing code or project structure. Also read any focused docs relevant to
  the files being changed.
- Official product documentation is normative. Fix implementation divergence;
  do not redefine the goal to bless current behavior. Keep API signatures and
  examples accurate, and label unfinished behavior as an implementation gap.
- Streaming reviews must check the authoritative
  [API streaming contract](docs/api-v0.md#encoder-sessions): current
  no-reordering modes require output per frame, persistent codec state, and
  internal retention independent of stream duration. Future B-frame/lookahead
  delay must have an explicit bound. Apply the recurring-buffering review and
  regression-test requirements in `docs/agent-goal-discipline.md`.
- For nontrivial implementation, optimization, validation, CLI/API, or
  mode-search work, read `docs/agent-goal-discipline.md` and follow its
  internal pull-request process before editing, before committing, and before
  reporting completion.
- Apply [research and staged improvements](docs/agent-goal-discipline.md#research-and-staged-improvements)
  within that process: both worker and supervisor may initiate bounded research;
  reuse working foundations and independently evaluate minimal steps.
- Check `git status --short` before edits.
- Keep commits small and scoped.
- Full checkpoint acceptance requires the [six-stream gate](docs/validation.md#mandatory-six-stream-change-gate)
  and neighboring contract checks. Name the exact candidate,
  binaries, inputs, settings and per-row evidence; missing evidence stays pending.
  Preserve all supported features and actual prediction. Do not evade failures
  with altered defaults, settings, dimensions, frame counts or omitted rows.
  Scores and averages cannot waive individual regressions. A minor necessary
  cost is eligible only for a major repair with measured companion improvements
  compensating for it; no automatic percentage allowance or future promise.
- Review individual working fixes case by case under
  [agent goal discipline](docs/agent-goal-discipline.md#internal-pull-request-cycle).
  A small commit is not checkpoint or performance acceptance. Carry unresolved
  feature and performance issues forward against both the original fixed
  baseline and immediate parent; retain failures and revisit excessive costs.
- Do not copy large chunks from FrameFinery Engine without preserving attribution and
  checking license compatibility.
- Prefer `rg` for search.
- Use `cargo fmt`, `cargo test`, and targeted validation once a Rust crate
  exists.
- Keep generated artifacts out of version control unless they are intentionally
  committed fixtures.
- Treat nontrivial codec, validation, CLI/API, performance, and mode-search
  changes as an internal pull request. Before editing, write a short preflight
  note that names the goal, the shared path affected, the policy or mode hook
  being changed, the likely split-path risk, the broader contracts at risk, and
  the tests or validation planned. If the shared path cannot be named, inspect
  more before changing code.
- During that internal pull request, do not create a new lossless/lossy,
  intra/inter, screen/camera, RGB/YUV, chroma/profile, traversal, residual,
  reconstruction, entropy, or validation path unless the codec specification or
  reference validation proves the shared path cannot represent the behavior.
  Record that boundary before implementing the split.
- After the diff, review it as a pull request against this file and the focused
  docs before committing. Look specifically for copied loops, weakened gates,
  broad defaults changed for a narrow case, removed tests, relaxed validation,
  hidden dead code, and behavior changes outside the stated goal. Include the
  architecture outcome, validation run, and remaining risk in the final note or
  commit message.
- Do not remove, ignore, downgrade, or loosen a failing test, reference check,
  validation manifest, lint, or assertion to make a change pass. If an existing
  check is obsolete, replace it with a more accurate check in the same change
  and document the contract change.
- Before finalizing a narrow fix, run a tablecloth check: identify nearby modes,
  formats, callers, settings, and validation rows that share the changed code,
  and make sure the fix did not solve one case by pulling behavior out from
  under another.

## Best Coding Practices

Treat maintainability and validation as part of codec correctness. Before adding
an optimization or mode, identify the shared path it changes and record the
expected byte, quality, speed, and reconstruction effects. Keep changes small
enough to benchmark and review independently.

- Keep one shared traversal, prediction, residual, reconstruction, and syntax
  pipeline for lossy, lossless, RGB, inter, and subsampled input where the
  specification permits it. Represent differences as explicit mode decisions
  or policy data, and gate unavailable or unhelpful tools at mode selection,
  not by copying the whole coding path.
- Use one search policy across supported input formats. Gate candidate
  availability on representation, syntax, or a validated capability boundary.
  Base search effort on causal evidence from the content. File and corpus
  identity, pixel format, and dimensions alone do not establish search utility.
  When behavior changes, add a regression that observes the decision across
  equivalent supported representations and covers a negative control.
- Do not add a second implementation to work around a difficult format. First
  isolate the differing syntax or reconstruction rule, then share the common
  analysis and finalization code around it. Any intentional separate path must
  state its format/specification boundary and have focused validation.
- Keep production modules focused. Split files that grow beyond roughly 1,000
  lines when the split follows a stable responsibility such as traversal,
  prediction, transform, quantization, entropy syntax, or validation. Keep
  test fixtures separate from test cases and organize tests by contract.
- Prefer small value types over long argument lists. Group immutable coding
  configuration, frame geometry, mode decisions, and scratch state into named
  structs when a function needs several related parameters. Avoid blanket
  `allow` attributes; scope exceptions to the narrowest module or function and
  document why they are necessary.
- Use `Result` for recoverable input, configuration, I/O, and codec errors.
  Reserve `expect`, `panic`, and `unreachable!` for invariants proven by
  validated state, and make the invariant clear in the surrounding code.
  Unsupported user input must be rejected before entering bitstream emission.
- Keep public API, CLI, WASM, and codec settings driven by one manifest or
  configuration source. Do not duplicate setting names, defaults, or legality
  checks in separate frontends.
- Make optimized kernels bit-exact against a simple reference implementation
  before measuring performance. Use checked or explicitly wrapping arithmetic
  where overflow behavior is part of the codec contract, and validate geometry
  and buffer lengths before allocation or indexing.
- Every retained codec change must pass formatting, workspace checks, focused
  tests, strict reference-decoder validation, and representative byte/PSNR/FPS
  comparisons. Lossless changes require exact source and reference
  reconstruction; lossy changes must report bitrate, PSNR, and speed together.
- Run feature and dead-code audits after changing conditional compilation.
  Classify validation-only, benchmark-only, experimental, and product code
  explicitly instead of hiding unused code with crate-wide lint allowances.
- Commit one coherent change at a time, with the measured baseline, result, and
  remaining risk linked in the review packet. Keep empirical records, local
  manifests, media and comparison artifacts outside Git; commit portable
  implementation, tests and normative documentation. Revert experiments that
  fail compliance or create an unexplained measurement regression.

## Current Build And CLI Contract

The main developer binary is `./ff`. `make build` should build a release binary
with all workspace codec/filter features by default, then copy it to the repo
root as `./ff`. Use `make debug` for debug artifacts.

The current primary command shape is:

```sh
./ff encode [<input.yuv>] [input-options] [--filter <spec>] \
  --encode <codec:output> [output-options]
```

Important current CLI behavior:

- `--encode` must name the codec and output path together, e.g.
  `--encode av2:out.obu`.
- `--recon <path>` writes the encoder's internal reconstructed raw frame
  stream and is used by validation.
- `--psnr` prints per-frame PSNR from the encoder's internal reconstruction
  without writing the raw reconstruction stream.
- Raw YUV dimensions, frame rate, frame count, and pixel format may be inferred
  from filenames such as `clip_640x360_30_10f_yuv444p8.yuv`.
- If a bare `.yuv` filename has dimensions but no pixel format suffix, the
  current default is `yuv420p8`.
- File inputs may omit `--frames`; encoding stops at EOF. Source filters do not
  have EOF and must specify a frame count.
- `--set lossless` is a global boolean setting. Keep new settings global unless
  there is a clear codec-specific reason.

Compressed input decode is not implemented yet. Avoid designing CLI flows that
pretend compressed decode exists until a real decoder stage is present.

## Reference Tools

External reference tools are declared by manifests under:

```text
verification/reference_codecs/
```

Local reference source and build trees live under `verification/references/`
and must remain uncommitted. Use:

```sh
make reference-list
make reference-setup
make reference-setup REFERENCE_CODEC=av2
make reference-setup REFERENCE_CODEC=vvc
```

The validation runner uses reference decoders only for decode-side validation:
FrameFinery Engine encodes the stream, the reference decoder decodes it, and the
reference reconstruction must match the internal reconstruction checksum. Do not
use AVM/VTM reference encoders as bitrate baselines in the normal validation
path.

`VALIDATION_REFERENCE_MODE` controls reference handling:

- `auto`: use a reference decoder if it is already available, otherwise report
  a skip.
- `required`: fail if the reference decoder is missing or reconstruction
  checksums differ.
- `off`: skip reference decoding.

Prefer `required` when validating a release or claiming reference compatibility.

Ad hoc decode/playback notes for generated WASM captures:

- WASM screen-capture streams are written under
  `verification/generated/wasm_screen_capture/`.
- To decode an AV2 `.obu` with the local reference decoder, use
  `python3 scripts/reference_tools.py decode --codec av2 --bitstream <in.obu>
  --output <out.yuv> --no-build`. This expects the AVM decoder at
  `verification/references/av2/avm/build/avmdec` if references have already
  been set up.
- The WASM screen-capture demo currently feeds browser frames as `gbrp8`.
  Reference-decoded raw output for these captures should normally be played as
  `gbrp`, not `yuv420p`. AVM `--i420` can fail for these RGB-family streams.
- The browser demo should center-crop the captured screen to the configured
  encode dimensions without scaling. Scaling browser screen captures into the
  encode size adds resampling noise that dominates screen-content experiments.
- Follow the [WASM demo host contract](examples/wasm-screen-capture/README.md).
  <!-- wasm-host-exports:start -->
  Copy pending bytes using `ff_wasm_output_ptr` and `ff_wasm_output_len`, send
  them over `/stream`, then call `ff_wasm_drain_output`. On finish, call
  `ff_wasm_flush` and send and drain any final bytes before sending the frame
  and byte counts. Wait for the matching finish acknowledgement before
  reporting a saved recording.
  <!-- wasm-host-exports:end -->
  Use the
  [portable streaming smoke](docs/validation.md#portable-streaming-smoke) to
  verify binding and host changes.
- If no sidecar metadata exists, infer raw playback dimensions from decoded
  size: for `gbrp8`, bytes = frames * width * height * 3. The frame count is
  often in the filename, e.g. `30f`.
- Example playback shape:
  `ffplay -f rawvideo -pixel_format gbrp -video_size <WxH> -framerate <fps>
  -autoexit <decoded.yuv>`.

VVC/VTM debugging notes:

- The local VTM tree is expected at `verification/references/vvc/vtm/`.
- VTM profile capabilities are defined in
  `source/Lib/CommonLib/ProfileTierLevel.cpp`; decoder-side profile constraint
  checks are in `source/Lib/DecoderLib/VLCReader.cpp`.
- When comparing SPS/PPS syntax against VTM, check the matching parser
  conditionals before changing the writer. For example, VTM reads
  `sps_gpm_enabled_flag` only when the signalled max merge candidate count is
  at least 2, and picture-header RPL/QP fields only when the PPS says those
  fields are carried in the picture header.
- VVC optimization history, external encoder/paper notes, and rejected probes
  are tracked in `docs/compiler-optimizations.md`. Search there before trying a
  new mode-search, CCLM, BDPCM, MTS, InterSkip, or mixed P-slice experiment.
- Use `scripts/benchmark_encode_matrix.py` for `[bytes, PSNR, FPS]` tradeoff
  scoring. The score implementation lives in `scripts/encode_tradeoff.py` and
  is documented in `docs/validation.md`; correctness and reference-decoder
  validation still gate before the score matters.
- Current VVC predictive mode limitation: lossy 4:2:0 mixed intra/InterSkip
  frames can use one P-slice. Lossless and high-chroma 4:2:2/4:4:4 mixed
  frames intentionally remain on the CTU-slice fallback; the 4:2:2/4:4:4
  single-tree path was made reference-clean in focused probes but rejected by
  the six-vector score gate because rectangular chroma residual quality dropped
  too much.
- For VVC profiling, build with `VVC_STATS=1` or the `vvc-stats` feature and
  write `FRAMEFINERY_VVC_STATS` under `verification/generated/`; avoid `/tmp`
  for large probes.
- If AOM CTC sources are not locally available, use ignored local manifests
  under `verification/test_vector_sets/local/` for focused probes. The
  persistent Wayland source row can be isolated with
  `local-wayland-screen-50f`, and generated mode-search rows can use
  `local-vvc-mode-probe-50f`.

Persistent local validation source:

- The six-vector RGB/screen-content row uses the regenerated Wayland capture at
  `verification/generated/test_vectors/screen_capture/current_screen_wayland_activity_2560x1440_30_500f_gbrp8.rgb`.
  This file is intentionally generated and uncommitted because it is about
  5.2 GiB, but it should be treated as a persistent local source fixture.
- Cleanup helpers should not delete files under
  `verification/generated/test_vectors/screen_capture/`; generated derivative
  vectors, encoded bitstreams, reconstructions, logs, and matrix reports may
  still be cleaned normally.
- Playback command:
  `ffplay -f rawvideo -pixel_format gbrp -video_size 2560x1440 -framerate 30
  verification/generated/test_vectors/screen_capture/current_screen_wayland_activity_2560x1440_30_500f_gbrp8.rgb`.

## Useful Commands

Common local quality gates:

```sh
make check-tools
make release-check
make test
make build
```

Validation examples:

```sh
make test-vectors TEST_VECTOR_SET=smoke
make validate-set CODEC=av2 VALIDATION_SET=smoke VALIDATION_REFERENCE_MODE=auto
make validate-set CODEC=vvc VALIDATION_SET=smoke VALIDATION_REFERENCE_MODE=auto
make validate-set CODEC=av2 VALIDATION_SET=smoke VALIDATION_REFERENCE_MODE=required
```

For source-filter-generated vectors, add:

```sh
VALIDATION_SOURCE_FILTERS=1
```
