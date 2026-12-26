# Verification and gaps

## Current state

Read the dated [results index](https://github.com/putgd/put.gd-evidence/blob/main/records/README.md)
for observed results. Match the complete app and test revisions, package hashes, profile,
job, actions and evidence to the [matrix](acceptance-matrix.md). This migration certifies
no build. Earlier observations retain their original dates and scope. See the product's
[historical index](https://github.com/putgd/put.gd-desktop/blob/nightly/docs/history/README.md#verification-run-records).

## Blocked gates

- The harness and product CI workflows still target hosted runners. A green job
  does not establish Kubernetes execution. Do not launch those tests outside the
  cluster. Require Kubernetes job evidence even for headless checks.
- The planner selects a bounded sample. For instance, it excludes `outcomes.idle_memory`
  as incomplete, gates provider work and excludes some fault and recognition cases.
  Require independent receipts for every missing check. Keep the full workload, memory,
  GUI/CLI/MCP parity and fresh-agent walkthrough visible in the release review.
- A profile file cannot establish that a Kubernetes image, native package, required
  compositor, accelerated encoder or provider fixture is available. Record unavailable
  requirements explicitly. Distinguish software fallback from hardware use.
- Review the stable receipt manually. The product publisher checks its declared
  status and file identity. It cannot establish complete row coverage or approval.
  The map's release titles and actions need reconciliation with this matrix.
- Physical, VM, monitor and greeter routes are retired. They count as no passes.
  Unowned hardware is untested. Preserve those distinctions in summaries.

## Where new records go

Use [evidence retention](evidence-retention.md). Keep results and issue links with the
dated run, including failures, missing observations and later corrections. Update this
page when requirements or known limitations change. Never carry a pass forward to
another build.

## Earlier release records

These records document the earlier process and certify no Kubernetes run.

- [v26.1221.9027 acceptance, 2026-12-21](https://github.com/putgd/put.gd-evidence/tree/27704929539fa4450c3ac757bc8c91eee2d697e6/records/2026-12-21-v26.1221.9027-acceptance)
- [v26.1216.8716 acceptance, 2026-12-17](https://github.com/putgd/put.gd-evidence/tree/96856fd88415666b30ab45c6204aad533b8a3d76/records/2026-12-16-v26.1216.8716-acceptance)
- [v26.1216.8709 acceptance, 2026-12-16](https://github.com/putgd/put.gd-evidence/tree/9cedbe23a72265a5413d5c52241f42ef7835922a/records/2026-12-16-v26.1216.8709-acceptance)
- [v26.1216.8695 acceptance, 2026-12-16](https://github.com/putgd/put.gd-evidence/tree/99142d11674d3e737a5ff0722d209c2150bc12a4/records/2026-12-16-v26.1216.8695-acceptance)
- [stable v26.1201.7501 acceptance, 2026-12-01](https://github.com/putgd/put.gd-evidence/tree/c1bb5cb9d20f902a7f3b8d68af5d8ca5011654c6/records/2026-12-01-v26.1201.7501-acceptance)

## Other historical evidence

Read the original dates and limitations before citing a result.

| Topic | Previous records |
| --- | --- |
| Native package full acceptance (A–Q) | [native full acceptance, 2026-10-23](https://github.com/putgd/put.gd-desktop/blob/nightly/docs/history/verification/2026-10-23-native-package-full-acceptance-375-377-382.md), [#495 drivers, 2026-10-24](https://github.com/putgd/put.gd-desktop/blob/nightly/docs/history/verification/2026-10-24-native-acceptance-driver-hardening-495.md), [first stable acceptance, 2026-11-05](https://github.com/putgd/put.gd-desktop/blob/nightly/docs/history/verification/2026-11-05-first-stable-acceptance-v26-1105-3906.md) |
| AppImage full acceptance (A–K) | [first stable gate plan, 2026-10-22](https://github.com/putgd/put.gd-desktop/blob/nightly/docs/history/verification/2026-10-22-first-stable-gate-plan.md), [AppImage audit, 2026-10-22](https://github.com/putgd/put.gd-desktop/blob/nightly/docs/history/verification/2026-10-22-appimage-exact-asset-audit-rehearsal-383.md) |
| Screen recording | [#410, 2026-10-24](https://github.com/putgd/put.gd-desktop/blob/nightly/docs/history/verification/2026-10-24-recording-session-contract-410.md), [recording closeout, 2026-10-20](https://github.com/putgd/put.gd-desktop/blob/nightly/docs/history/verification/2026-10-20-recording-closeout-87-166-165-164-89.md), [#87 sweep, 2026-10-19](https://github.com/putgd/put.gd-desktop/blob/nightly/docs/history/verification/2026-10-19-screen-recording-acceptance-sweep-87.md) |
| Resident and family memory | [integrated campaign, 2026-10-25](https://github.com/putgd/put.gd-desktop/blob/nightly/docs/history/verification/2026-10-25-integrated-linux-development-campaign.md), [#558, 2026-10-25](https://github.com/putgd/put.gd-desktop/blob/nightly/docs/history/verification/2026-10-25-history-open-memory-558.md) |
| History gallery (#1151) | [#1151, 2026-11-02](https://github.com/putgd/put.gd-desktop/blob/nightly/docs/history/verification/2026-11-02-history-gallery-blanking-scrolling-and-gap-crash-1151.md) |
| GUI, CLI and MCP parity, AE17, fresh-agent walkthrough (#378) | [first stable gate plan, 2026-10-22](https://github.com/putgd/put.gd-desktop/blob/nightly/docs/history/verification/2026-10-22-first-stable-gate-plan.md), [integrated campaign, 2026-10-25](https://github.com/putgd/put.gd-desktop/blob/nightly/docs/history/verification/2026-10-25-integrated-linux-development-campaign.md), [physical native gates, 2026-10-31](https://github.com/putgd/put.gd-desktop/blob/nightly/docs/history/verification/2026-10-31-published-nightly-physical-native-gates.md) |
| KDE/X11 rows, graphical-store installs (#385) | [first stable gate plan, 2026-10-22](https://github.com/putgd/put.gd-desktop/blob/nightly/docs/history/verification/2026-10-22-first-stable-gate-plan.md) |
| Login-startup uninstall (#382) | [#382 contract, 2026-10-24](https://github.com/putgd/put.gd-desktop/blob/nightly/docs/history/verification/2026-10-24-login-startup-uninstall-contract-382.md) |
| Clipboard on Wayland without a native adapter (#1105) | [#1105, 2026-11-01](https://github.com/putgd/put.gd-desktop/blob/nightly/docs/history/verification/2026-11-01-link-copied-on-wayland-desktops-with-no-native-adapter-1105.md) |
| Historical UI catalog comparison (#708; retired by PR #1326) | [#708, 2026-10-30](https://github.com/putgd/put.gd-desktop/blob/nightly/docs/history/verification/2026-10-30-ui-catalog-reference-images-708.md) |
| AppImage icons and editor window refusal | [#523, 2026-10-23](https://github.com/putgd/put.gd-desktop/blob/nightly/docs/history/verification/2026-10-23-appimage-window-icon-on-plasma-523.md), [X11 refusal, 2026-10-19](https://github.com/putgd/put.gd-desktop/blob/nightly/docs/history/verification/2026-10-19-x11-editor-window-refusal.md), [GNOME refusal, 2026-10-19](https://github.com/putgd/put.gd-desktop/blob/nightly/docs/history/verification/2026-10-19-gnome-editor-window-refusal.md), [Wayland icons, 2026-10-19](https://github.com/putgd/put.gd-desktop/blob/nightly/docs/history/verification/2026-10-19-appimage-wayland-window-icons.md) |
| Build, cold capture, live S3, release and fresh-agent (#3, #4, #5) | [acceptance index, 2026-10-13](https://github.com/putgd/put.gd-desktop/blob/nightly/docs/history/verification/2026-10-13-current-acceptance-index.md), [live-S3 regression, 2026-10-12](https://github.com/putgd/put.gd-desktop/blob/nightly/docs/history/verification/2026-10-12-historical-live-s3-regression.md) |
| Proton | [Proton reconciliation, 2026-10-15](https://github.com/putgd/put.gd-desktop/blob/nightly/docs/history/verification/2026-10-15-proton-evidence-reconciliation.md) |
