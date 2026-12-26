# Working on the test harness

- [put.gd-desktop](https://github.com/putgd/put.gd-desktop) owns the product, packages and release process.
- [test-harness](https://github.com/putgd/test-harness) owns testing requirements, desktop checks and map generation.
- [lab](https://github.com/putgd/lab) owns Kubernetes operations and [job commands](https://github.com/putgd/lab/blob/main/docs/bug-checks.md).
- [put.gd-evidence](https://github.com/putgd/put.gd-evidence) holds reviewed results for [map.put.gd](https://map.put.gd/).

Read [testing](docs/testing/README.md), the [matrix](docs/testing/acceptance-matrix.md)
and [retention rules](docs/testing/evidence-retention.md) before changing checks.
Run all tests in Kubernetes containers only, including unit tests and deliberate failures.
Use synthetic data, disposable profiles and isolated destinations. Never include secrets,
personal data or raw artifacts in commits, commands, logs, screenshots or reviews.

Confirm the exact app build, harness revision, bundle manifest and desktop session.
Record actual Intel or AMD GPU use and software fallback separately. Hardware the lab
does not own stays untested. Never count retired physical, VM, monitor or greeter paths
as passes. Keep mock results distinct from observed desktop behavior.

Review map changes against the reader before publishing. Keep private trials and
deliberate faults out of public results. Require independent review of the current
head and passing required checks before merge. Stable publication belongs to the
product and requires acceptance on the exact files and explicit release-owner approval.
