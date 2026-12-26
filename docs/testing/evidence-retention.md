# Evidence retention

Keep the evidence needed to explain what shipped and reproduce a failure. Test
source and saved test results are different: this policy archives results, not
coverage. Compression changes storage, never a pass/fail decision.

## What to keep

| Material | Retention |
| --- | --- |
| Merged acceptance summaries, source/tree and binary identities, workload parameters, evaluator inputs, original failures, review resolutions, production cleanup receipts | Keep readable and indexed in [put.gd-evidence](https://github.com/putgd/put.gd-evidence) when sanitized; retain referenced raw evidence |
| Cold source-transfer tar files and large repeated build/test logs | Lossless compression with original and compressed SHA-256, original path, size, mode and restore instructions |
| Latest baseline, active experiment, pending PR/release evidence | Keep directly usable until superseded and reviewed |
| Rebuildable object files and dependency caches | Separate lifecycle decision; verify no active build or installed runtime needs them before removal |
| Synthetic images/databases or diagnostic dumps | Private unless explicitly sanitized; compression does not sanitize content |

Age alone does not justify deletion. A failed attempt can explain the fix better
than another passing run. Keep its first useful error, source identity, command,
expected/actual result and the successful correction. Large repetitive logs can
be archived without retaining every copy inline. Never rewrite historic receipts
or relabel old measurements with a newer documentation commit.

## Where records live

Keep a private run directory per attempt. Record UTC time, job and image identity,
profile, distro and session versions, display protocol, scale, Qt platform, compositor,
renderer, encoder, acceleration and fallback, package and SHA-256, installed and running
identities, app commit and tree, catalog, harness pin and source manifest, driver,
selection, seed, synthetic fixture version, expected and actual outcomes, operation IDs,
cleanup and blockers. Use opaque IDs for public references. Preserve private run and
recipe receipts, terminal status, frame hashes, failing artifacts and logs before retrying.
A receipt from a different build or a partial retry cannot replace missing observations.

Review a separate sanitized summary and machine-readable results for
[put.gd-evidence](https://github.com/putgd/put.gd-evidence). Keep original private
artifacts out of Git, public maps, issues and reviews. Exclude credentials, account
identifiers, source names, clipboard contents, provider URLs, payloads, raw traces,
machine details and private paths. Never commit evidence to the product or harness.
Follow [the map export rules](map-rounds.md) for automated records. Use a separate
dated directory for stable acceptance with the exact identities, row outcomes, issues
and unresolved gaps. Retain its immutable link with the release receipt.

## Archive and restore

Respect holds for pending work and all references to prior attempts. Keep a restore
index. For cold logs and transfer archives record the original path, mode, byte count,
hash, compressed hash and recovery procedure. Verify a full round trip in a fresh private
directory before retiring any loose copy. Never overwrite an existing destination.
Compare duplicate images by bytes and preserve all referenced names. A visual resemblance
does not establish identity. Quarantine uncertainty. [Raw evidence](nightly-raw.md)
has stricter rules. No automatic archival or deletion policy is implied.
