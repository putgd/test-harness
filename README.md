# put.gd desktop tests

These tests drive a packaged Linux app in a fresh desktop session. The [lab](https://github.com/putgd/lab)
starts Kubernetes jobs. The [app](https://github.com/putgd/put.gd-desktop) supplies the release and the
matching UI catalog. [map.put.gd](https://map.put.gd/) reads small, audited records from
[put.gd-evidence](https://github.com/putgd/put.gd-evidence).

## Choose a check

With a sibling lab checkout and its authorized Kubernetes context, run these commands from a clean
checkout of this repository. Replace the sample version with a release staged in the lab registry.

```sh
python3 -B suite_plan.py --desktop kubuntu-kde-wayland --tier nightly --seed 123
../lab/lab checks 26.1225.11794-nightly settings_folders.config_file --desktop kubuntu
../lab/lab checks 26.1225.11794-nightly settings_folders.config_file --desktop kubuntu --red
```

The first command lists the inventory, selection and reasons for exclusions. The second opens
the app's configuration folder and verifies what the file manager shows. The last deliberately
misses the click. Expect the lab command to exit 1. Confirm the exact missed assertion in the
receipt. A timeout or setup error does not prove the test detects a fault.

The planner uses profile IDs. The lab command uses the shorter keys in the lab's
[desktop list](https://github.com/putgd/lab/blob/main/lab.json). A numeric seed advances the
rotation by one batch. Reuse the same tier, profile, seed and harness commit to inspect a plan.

| Tier | Recipes per profile | Use |
| --- | ---: | --- |
| pr | 2 | Small private trial |
| commit | 4 | Private trial |
| nightly | 30 | Daily rotation |
| weekly | 32 | Weekly rotation |
| stable | 64 | Private release checks |

The tier controls selection. It does not verify a pull request or authorize a release.
The scheduled matrix uses only local test data. Live account sessions stay in the separate
private provider controller. A container run cannot prove a physical monitor or hardware path.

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

Run the following contract checks in the lab before updating the pin.

```sh
python3 -B -m unittest test_bundle test_suite_plan test_map_export
```

The MCP helper fixture and its dependency lock came from
[the tested app revision](https://github.com/putgd/put.gd-desktop/tree/8dd91cc1a5889030fa2eb70e3f60c8d0f8a58033/tools/mcp).
Update the entire fixture from the app when it changes. Verify its tree ID and run
`history.mcp_inspect` on a fresh desktop. Keep the map's action IDs and release rules in sync
with the reader before publishing new claims.
