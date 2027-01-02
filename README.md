# put.gd desktop tests

- [put.gd-desktop](https://github.com/putgd/put.gd-desktop) owns the product, packages and release process.
- [test-harness](https://github.com/putgd/test-harness) owns testing requirements, desktop checks and map generation.
- [lab](https://github.com/putgd/lab) owns Kubernetes operations and [job commands](https://github.com/putgd/lab/blob/main/docs/bug-checks.md).
- [put.gd-evidence](https://github.com/putgd/put.gd-evidence) holds reviewed results for [map.put.gd](https://map.put.gd/).

Read [testing and acceptance](docs/testing/README.md) and the
[Linux matrix](docs/testing/acceptance-matrix.md). Run every test in a Kubernetes
container, including contracts. Physical sessions, VMs, monitor setups and greeter
flows are dropped and never count as passes. Record actual Intel or AMD GPU use,
identify software fallback and leave hardware the lab does not own untested.

## Choose a check

Follow the [lab guide](https://github.com/putgd/lab/blob/main/docs/bug-checks.md)
to select a package, desktop and recipe. For a deliberate miss, verify the intended
assertion in the receipt. A timeout or setup error cannot prove fault detection.

The planner uses profile IDs. The lab command uses the shorter keys in the lab's
[desktop list](https://github.com/putgd/lab/blob/main/lab.json). A numeric seed advances the
rotation by one batch. Reuse the same tier, profile, seed and harness commit to inspect a plan.

For Wayland checks on Ubuntu and Kubuntu 26.10, use lab keys `ubuntu2610` and
`kubuntu2610`. Their map rows are `ubuntu2610-gnome-wayland` and
`kubuntu2610-kde-wayland`. The keys `ubuntu` and `kubuntu` still select 26.04.

| Tier | Recipes per profile | Use |
| --- | ---: | --- |
| pr | 2 | Small private trial |
| commit | 4 | Private trial |
| nightly | 30 | Daily rotation |
| weekly | 32 | Weekly rotation |
| stable | 64 | Private release checks |

The tier controls selection. It does not verify a pull request or authorize a release.
The scheduled matrix uses only local test data. Live accounts require a separately authorized private container job.

## Evidence and review

The controller checks out the exact commit in the lab's
[harness pin](https://github.com/putgd/lab/blob/main/nightly/harness.rev).
The bundle contains the Git modes and hashes of the files sent to each desktop. The receipt
names the actual app commit separately. A clean source, matching build, driver audit and visible
frames with matching hashes are required for a pass. An unexplained failure stays unresolved.
Deliberate faults never enter the map.

Keep raw run folders private. The exporter accepts the directories containing both run.json and
results.json. It stages schema 2 JSON and a generated README. Only the trusted controller publishes.
The public map refreshes on its own schedule. Private trials do not publish automatically.

Before updating the pin, run both [contract checks](.github/workflows/contracts.yml)
from the root of a clean harness Git checkout in a disposable Kubernetes job.
The bundle test reads the committed tree with Git. The keyring and notice tests
need Pillow (`python3-pil` on Ubuntu) for the system Python.

```sh
set -e
python3 -B -m unittest test_private_source test_bundle test_suite_plan test_map_export test_container_profiles test_package_lifecycle
/usr/bin/python3 -B -m unittest tests.desktop.test_surface_keyring_notice
```

No put.gd package has the MCP helper, so there is no copy of it here either: a run fetches the helper and
its dependency lock from put.gd's repository, at the commit of the build that it tests
(`mcp_helper()` in `tools/lab/map_suite/suite.py`). A private build needs its commit on GitHub for
these checks. Keep the map's action IDs and release rules in sync
with the reader before publishing new claims.
