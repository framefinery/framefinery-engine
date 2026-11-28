# Advisory release scoring v1

Use this calculator to summarize one reviewed matched release row at a time. The existing release gate and the legacy encode-matrix tradeoff report continue to run as before. The calculator neither runs encoders nor grants acceptance. It keeps the exact parent and codec-specific fixed comparison separate.

```sh
make release-score RELEASE_SCORE_INPUT=matched.json RELEASE_SCORE_TRUST=reviewed.json \
  RELEASE_SCORE_TRUST_SHA256=<independently-pinned-registry-sha256> \
  RELEASE_SCORE_OUTPUT=score.json
```

The direct command is `python3 scripts/release_score.py matched.json --trust reviewed.json --trust-sha256 HASH`. Omit the output flag to print JSON. The [v1 schema](../scripts/release_score_v1.schema.json) describes both input files. The CLI also enforces cross-field rules, chronology, unique receipts, finite values and exact identity. Malformed input exits 2 and creates no score file. Missing comparisons are explicit `unavailable` records with a reason.
Preserve historical fixed provenance separately in the review archive, including
the exact fixed binary, source, settings, run receipts and the reason those
observations cannot be paired. Keep the unavailable entry as an evidence gap
until a matched comparison exists. A valid but unqualified comparison preserves its ordered samples and explains the hold without computing a score.

## Measurement and evidence

For each ordered pair, the bits component is `log2(old encoded bits / new encoded bits)` and the user CPU component is `log2(old user seconds / new user seconds)`. The pair score is their arithmetic mean. Positive values favor the candidate. Report observed minimum, median and maximum for the pair scores and both components. These are descriptive paired intervals. Keep original order, including a reversed pair, and the matching evidence for every sample. There is no across-row aggregate. Read wall, FPS, system CPU, RSS and I/O in the original receipts. The calculator uses neither wall time nor FPS as another speed vote.

Supply the exact bitstream count in bits and measured process user CPU for the same native input, interval, settings/quality point and comparable environment, with distinct immutable sample receipt digests. The `settings_sha256` pins an
effective-settings manifest for the actual measured operating points, keyed by
candidate, parent and fixed reference as applicable. Include the old and new
effective settings for each supplied comparison, including QP where used.
Old and new QP may differ to reach measured quality equivalence. Keep required correctness, full reference decoding, feature checks and resource guards external. Lossless additionally requires all source sample bytes to match internal and required-reference reconstruction throughout the row. If review cannot establish comparable resource sampling for CPU, hold the comparison even if its output is valid. Historical or differently timed reference runs remain available to human review without being treated as pairs by the calculator.

For lossy, preregister quality metrics, units, sampling and tolerances separately for luma, both chroma planes, temporal effects and local screen risks. Bind the plan and the independent measurement/review receipt. Choose an actually measured equivalent point or two observed equivalent points within overlapping measured RD support. The latter requires the declared quality axis and both observed values inside the common interval. It never estimates speed at an interpolated point, extrapolates quality or turns the same QP into evidence of equivalence. Missing or harmful quality/risk evidence holds the score. Quality gates qualify the comparison and add no score or bit/CPU compensation. The use of separate plane metrics and review where objective metrics disagree is informed by [AOM Common Test Conditions v8 §2](https://aomedia.org/docs/CWG-F384o_AV2_CTC_v8.pdf). The FrameFinery policy here is independent of AOM CTC acceptance.

## Attestation and calibration

An independent reviewer checks the source, binaries, effective settings, ordered receipts, reference output, features and guards before recording an attestation. Use the CLI's `comparison_sha256` from an initial unscored run. It hashes the exact row identity, candidate binary, comparison role and comparison object using sorted compact JSON with ASCII escaping. Pin that key to the exact independent review receipt digest in the trust registry. Independently pin the registry itself by SHA-256 at invocation. The registry is the trust boundary. The tool checks bindings and declared evidence structure and does not authenticate a reviewer or open external encoder receipts. Keep those receipts beside the scoring input in the review archive. Do not approve an attestation from the calculator's input alone. Exact exceptions may record a separately documented owner acceptance or hold against an attested key. A held comparison still displays an exact attested exception as evidence with
`applicable: false` and the qualification reason. Exceptions leave the number
and review requirements unchanged.

The v1 provisional review margin is 0.02 log2 score units. A paired range wholly above or below it is favorable or unfavorable for review, a range wholly inside it is borderline, and a crossing range is inconclusive. No numerical status authorizes promotion. `review_flags` expose any observed increase in bits or user CPU, opposing
directions, and component intervals with both positive and negative
observations. `next_review: operator-review-required` requires separate
operator review whenever a component regresses or directions oppose, even
with a favorable combined score or an exact exception. Discuss owner
exceptions by exact row and binary identity.

For each new review cycle, append the verified parent and fixed outcomes, component intervals, physical/cache notes, exact exceptions, and final independently reviewed decision to the performance ledger. Include inconclusive and held rows. At the next calibration review, compare the classifications with subsequent controlled repeats and explicit owner decisions, including lossless screen and natural content and genuinely matched lossy rows when available. Use separate examples to check a proposed change to the weight or margin. Record disagreements and rationale. Publish any changed policy under a new version and retain earlier receipts with their original weights and margin.
