# Nightly raw evidence

Keep raw results private. These are admission criteria for private archival in a
Kubernetes job. A qualifying file still needs an authorized archive and a tested
restore path. Without both, leave originals untouched. Never publish these files.

## Run and recover

Preserve the original attempt and sidecars. Index each admitted digest against the
run, relative path, length, version and manifest. Restore to a fresh private location,
verify each pinned version and repeat admission. Stop on mismatch. A failed or
interrupted restore never justifies deleting a source file.

## What can pass

- The controller's exact one- or two-line JSON worker summaries can pass.
  Other logs, mixed archives and unverified desktop frames stay local.
- The four-color functional PNG must match the lab's fixed image byte for
  byte, including its encoding. Every decoded pixel must match its quadrant.
  This fixture is distinct from a desktop screenshot.
- Region screenshots and silent region recordings require an independent
  local visual review of the synthetic scene. The job's successful pixel
  or motion oracle writes a scene record next to the payload and binds its
  hash in the attempt receipt. It cannot authorize its own upload.

For an independent review use the exact file in a private Kubernetes job. Check
that the selected area contained only the known moving bars and fixture
clock. Review control provenance throughout capture, including overlays and
notifications, and inspect the container, embedded metadata and every
decoded RGB frame locally. Refuse any unexpected text, missing provenance,
unverified control, ambiguous frame, extra stream, audio or uninspected
metadata. Never send media to an external scanner. Never derive clearance
from file names, a successful test or sampled frames.

Only after that review, an operator can pin the exact file SHA-256 as a key
in the independent controller reference file. The entry records `scene`
as `smpte75-clock`, `controls` as `fixture-only`, and true booleans for
`controlAudit`, `metadataReviewed` and `noFreeText`. For a 600×280 RGB
PNG pin `pixels` as SHA-256 of the decoded RGB bytes in row order. For a
640×320 silent H.264 MP4 pin `frames` as an ordered array of those hashes,
one for **every** decoded RGB24 frame with no resampling. A decoder
difference or any mismatch holds the original. Keep all prior reference
entries for restore. Never populate this file automatically from the scan.
