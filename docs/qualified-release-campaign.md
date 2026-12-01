# Qualified release campaigns

The ordinary prerelease run produces provisional evidence. Run it with required
AVM and VTM and keep its JSON receipt, matrix and logs. Keep the public dashcam
receipt from `scripts/validate_public_dashcam.py` and the measured comparison evidence.

After independent review, check the same completed run through the normal entry
point. Supply the original arguments and the campaign digest received from the
reviewer.

```sh
make pre-release-validation AOMCTC_ROOT="$AOMCTC_ROOT" \
  PRE_RELEASE_RUN="$COMPLETED_RUN" PRE_RELEASE_REFERENCE_MODE=required \
  PRE_RELEASE_QUALIFIED_CAMPAIGN="$CAMPAIGN" \
  PRE_RELEASE_CAMPAIGN_SHA256="$REVIEWED_CAMPAIGN_SHA256"
```

The qualified route reads the completed run without rebuilding or encoding. Its
Markdown is a candidate preview. `--report-only` remains provisional and cannot
be combined with qualification. `make ci-policy-tests` exercises both the
candidate and protected routes with synthetic receipts.

## Campaign and policy records

The campaign JSON has version `framefinery-qualified-campaign/v1` and these
required fields:

| Field | Content |
| --- | --- |
| `policy_sha256` | Digest of the active protected policy |
| `candidate` | Exact Git `commit`, `tree` and executable `binary_sha256` |
| `prerelease_receipt_sha256` | Digest of the actual completed prerelease receipt |
| `matrix_settings` | Effective `set`, `reference_mode`, `av2_gop`, `vvc_gop`, `av2_lossy_qp`, `vvc_lossy_qp` and `vvc_fast_search` |
| `metric_version` | Release score input version |
| `score_input`, `trust`, `dashcam` | Each has `path` and raw-file `sha256`. Paths are relative to the campaign file unless absolute. |
| `conditions` | Every six-screen vector × AV2/VVC × lossless/lossy row, both public dashcams in each codec's lossless mode, and every frozen neighbor. Each has `group` (`screen`, `dashcam`, or `neighbor`), `asset`, the full release-score `identity`, `bitstream_sha256`, and `roles`. |

Each condition declares both `parent` and `fixed` in `roles`. Each role supplies
`binary_sha256`, `comparison_sha256`, `review_receipt_sha256`, the actual scoring
`outcome`, and a `decision` of `within-tolerances` or `exact-exception`. The approved
limits are nonnegative `max_bits_increase_pct` and `max_user_cpu_increase_pct`. The
least favorable end of each component's paired interval must meet its limit.
An applicable score registry exception can cover one exact comparison, after
correctness and score qualification. Neighbors must meet their own limits.
Missing or unresolved metrics, reference results, or reviewed comparisons hold
the campaign.

Before acquisition, freeze the policy over the effective matrix settings,
score version and conditions sorted by `identity.id`. Each policy condition
contains `group`, `asset`, the complete `identity` including `settings_sha256`,
`fixed_binary_sha256`, `quality_plans` (the planned release-score
`plan_sha256` per role, null for lossless), and `tolerances` (the two limits per
role). The policy's `policy_conditions_sha256` is the release score canonical
digest of that object with the keys `conditions`, `matrix_settings`, and
`metric_version`. The per-campaign `baseline_roles_sha256` uses the same digest
of the sorted array of `[condition_id, {parent, fixed}]` records, where each role
value is its exact binary SHA-256. Freeze parent and codec-fixed build provenance
with the acquisition review. The independent reviewer checks comparison receipts
and source, bitstream, decoder and execution provenance before approving the
measured campaign digest. The verifier rechecks the pinned artifacts and score
contracts. It does not repeat a measured encode or decode.

## Protected reviewer entry

Install the reviewer verifier, its listed Python dependencies, and its
reference manifests from an independently reviewed revision in a private
reviewer-owned directory. The worker may submit evidence to the reviewer. Give
the worker no write access to the installation, policy, authority, or verdict
directories. Independently pin the complete verifier manifest and authority
SHA-256 in the protected launcher. Use an isolated interpreter, a trusted
`PATH` and the intended decoder environment when invoking it.

```sh
python3 -I "$REVIEWER_INSTALL/scripts/review_release_campaign.py" \
  --verifier-manifest "$REVIEWER_MANIFEST" --verifier-sha256 "$REVIEWER_MANIFEST_SHA256" \
  --authority "$REVIEWER_AUTHORITY" --authority-sha256 "$REVIEWER_AUTHORITY_SHA256"
```

The command above issues a create-once receipt. For promotion, run the same
protected launcher with `--consume` appended after the trusted manifest and
authority arguments. It revalidates the campaign and current candidate, then
requires the protected receipt to contain the complete matching verdict. It
writes no receipt in consume mode. Promotion callers must require this check
at handoff and use the protected authority's exact candidate as the promotion
target.

The manifest uses the usual SHA-256 file format relative to the installation
root and must list exactly the verifier's `VERIFIER_FILES`. The authority is
protected JSON declaring `candidate_repo`, pinned `campaign`, `policy` and
`preapproval` (each a protected `path` and `sha256`), `prerelease_args` (the original
command arguments, with explicit paths), and the protected, new
`promotion_receipt` path. The verifier never runs the candidate's Makefile,
Python scripts, or codec executable. Promotion uses solely the create-once
receipt at the protected path, matching its `qualified-for-promotion` verdict
and exact candidate commit, tree and binary to the proposed promotion. Ignore
worker exit status and similarly named files in worker storage.

The preapproval stores independently recorded `approved_at`,
`campaign_started_at`, `run_name`, `policy_sha256`, `candidate` and
`baseline_roles_sha256`. Reserve a distinct live run name for each acquisition.
The verifier checks that name against the validated prerelease receipt and
checks effective settings against the preapproved policy.
Use timezone-aware timestamps. A policy contains `version` (starting at 1),
`active_from`, and `policy_conditions_sha256`. A change increments the version
and records a `transition` containing `reason`, `approved_at`, and pinned
`previous`, `diff`, and `independent_approval` documents. Activate changes
prospectively and archive earlier policies and verdicts. Acquisition that
started before a policy became effective cannot qualify under that policy.


## Prospective screenshot inputs and acquisition

A new protected policy pins an independently approved `screenshot_roster`
document by `path` and `sha256`. Supply the authentic screenshot manifests
and original referenced assets before approving the roster. Its schema has
`version: 1` and a `sets` object keyed by the three exact screenshot set
names. Each entry has a `manifest` with relative `path`, `bytes` and `sha256`,
and a `sources` object. An effective manifest path is either the set's CSV name
or that name under `local/`. A source key is the path as declared by the
manifest. Its value pins the canonical absolute `path`, `bytes` and `sha256`.
Generated rows use the reviewed deterministic generator and their exact recipe
in the pinned manifest. A generated-only set has an empty `sources` object.

Use the reviewer-managed acquisition action of the protected campaign launcher.
It supplies the active policy index and verifier pins to `--acquire`. Provide
an independently pinned prospective authority containing `candidate_repo`, `policy`, `preapproval`,
`prerelease_args`, and `acquisition`. The last object supplies the dedicated
unprivileged `worker` account and a new protected `receipt` filename. Supply
absolute paths and the exact approved run name in the prerelease arguments.
Grant the protected launcher only the privilege needed to start this worker.
The worker must be able to read the approved checkout, executable, fixture
assets and stock decoders, and write its normal acquisition outputs. The
reviewer protects the checkout's root, executable, Python scripts and
decoder manifests from worker edits as well. The acquisition still relies on
reviewing the pinned candidate and the normal validation program. The effective set directory,
its local overlay if present, and the resolved manifests and source files must
be reviewer- or root-owned, with protected ancestors and no group or other
write access. The worker opens those reviewed inputs directly.

The launcher checks the effective manifest overlay and source bytes before
creating a protected start record. It runs the ordinary prerelease command
as the named worker. Success rechecks the screenshot input pins and binds the
completed live receipt to the protected acquisition. The final verdict
authority repeats the same acquisition fields and adds the measured campaign
and promotion receipt. Issue and consume require the same completed
acquisition and recheck the effective manifests and sources. Earlier
verdicts remain bound to their own archived verifier and authority. A normal
unprotected run and report regeneration do not confer protected authority.


## Full AOM evidence

A protected policy includes a pinned `aom_roster` object with `path` and
`sha256`. Store the independently prepared full roster as separate protected
JSON. For production inputs, export the `required_default_aom` object. It
contains the canonical manifest digest in `pins["ORIGINAL.csv"]`, effective
`settings`, and the fifteen ordered `cases`, with each asset's original
manifest path, dimensions, format, FPS, frame count, source byte count and
source SHA-256. Any unavailable asset leaves qualification held. The trusted
verifier manifest also includes the canonical `release-aomctc.csv`.

A normal live prerelease run in required-reference mode asks the existing
AOM child runner for four structured JSON receipts in the run's `logs`
directory, one per codec and mode. The outer live receipt pins all four.
Each records the actual encoder and decoder identities, original source
digest and size, effective settings, encoded digest and size, full internal
and stock reconstruction digests and byte counts, and source exactness
for lossless. The trusted issue and consume paths verify the canonical
manifest, protected source roster, current original bytes and all 60 cases.
Older reports remain available for provisional review. Their missing
structured receipts cannot qualify a protected promotion.
