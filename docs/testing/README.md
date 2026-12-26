# Testing and acceptance

Start with the [Linux acceptance matrix](acceptance-matrix.md) for required observations,
[verification](verification.md) for gaps and recorded results, and the
[lab guide](https://github.com/putgd/lab/blob/main/docs/bug-checks.md) for commands.

## Guarantees

Every test runs in a Kubernetes container. A real desktop check needs the installed
build, the declared compositor and session, actual input and an independent result.
Mocks, offscreen Qt and isolated protocol fixtures prove only the behavior they
exercise. Keep them separate from desktop evidence. Retired physical, VM, monitor
and greeter paths never count as passes. Record actual Intel or AMD GPU use and
software fallback separately. Unowned hardware remains untested.

Use synthetic content, an isolated destination and a new private directory with short
paths. The complete Unix socket path must fit in 107 UTF-8 bytes. Never expose secrets
or login values in source, configuration, arguments, logs, captures or reviews. Store
credential references only. Never change bucket policy or versioning or touch objects
the run did not create. Keep live provider checks in authorized private jobs separate
from scheduled local checks. Preserve failures and cleanup receipts. A missing fixture
or unverifiable outcome is a gap. No test tier authorizes stable publication.

## Documents

| Topic | Guides |
| --- | --- |
| Product contracts | [Suites](testing.md) and [removed tests](removed-tests.md) |
| Desktop actions | [Driver prerequisites](surface-driver-prerequisites.md), [hotkeys](shortcut-dispatch.md), [X11 refresh](x11-shortcut-refresh.md), [tray progress](tray-progress.md) |
| Reliability | [Fuzzing](fuzzing.md), [action sequences](action-fuzzing.md), [ThreadSanitizer](thread-sanitizer.md), [race investigation](race-hunting.md) |
| Exploratory checks | [GUI random walks](gui-fuzz.md), [Quick redact on seeded scenes](redact-fuzz.md), [false prompts on synthetic pages](redact-sites.md) |
| Provider checks | [Live S3](live-s3.md), [S3 comparisons](s3-differential.md), [Imgur](imgur-canary.md) |
| Results | [Map checks](map-rounds.md), [retention](evidence-retention.md), [raw evidence](nightly-raw.md) |
