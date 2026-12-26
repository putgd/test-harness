# Map checks

Use the [lab commands](https://github.com/putgd/lab/blob/main/docs/bug-checks.md)
for Kubernetes jobs. Keep product, harness and lab revisions separate. The controller's
[harness pin](https://github.com/putgd/lab/blob/main/nightly/harness.rev) determines
what ran. Check the actual manifest and app identity before comparing trials.

## What runs and when it stops

The [planner](../../suite_plan.py) uses a desktop profile, tier and seed. Inspect the
selected recipe IDs and exclusions. Reuse the same inventory, revisions, profile and
seed for reproduction. The scheduled pool uses reviewed local recipes. Live destinations,
unsafe fixtures and unported checks are excluded. The planner's old `physical` classification
marks excluded display setups. They are dropped. Never promote exclusions or rotations
to complete coverage. The stable tier also samples recipes.

For a bug, compare the same scenario on the affected and fixed builds. A deliberate
miss must fail at the intended assertion. Keep setup errors, deliberate faults and
genuine failures distinct. Preserve failed attempts and unresolved issues. Stop on lost
ownership, unexpected input or unresolved cleanup. Keep private package trials private.

## Publish

[Map export](../../map_export.py) reads container run directories with `run.json` and
`results.json`. It checks attempts against driver receipts, observed builds, terminal
status and visible frame hashes. Preserve the full batch including later failures.
A private source, deliberate fault, old pass, unresolved result or missing witness
cannot become a fresh green cell. Never hand-edit a result to bypass a rejection.

Only the trusted controller publishes audited schema 2 records to
[put.gd-evidence](https://github.com/putgd/put.gd-evidence). The [map](https://map.put.gd/)
refreshes separately. A record describes the actions actually exercised. For release
mapping, review [the rules](../../tools/lab/surface_map/release/checks.json) against
every requirement, desktop and observed interaction. Preserve stable keys. Missing
rules, wrong build attribution and unknown actions need resolution before publishing.
Do not infer coverage from a title match.
