# Test suites

Run only in a disposable Kubernetes container. Use the
[lab guide](https://github.com/putgd/lab/blob/main/docs/bug-checks.md) for job commands.
Unless marked as harness tools, paths and commands refer to the matching
[product tree](https://github.com/putgd/put.gd-desktop/tree/nightly) inside the job.
If the image lacks a prerequisite or the job is unavailable, report the check as blocked.

Use the [product build guide](https://github.com/putgd/put.gd-desktop/blob/nightly/docs/release/build.md) for dependencies. In the product tree
the development sequence is `cmake --preset dev`, `cmake --build --preset dev`, then
`ctest --preset dev`. Include the [MCP contracts](https://github.com/putgd/put.gd-desktop/blob/nightly/docs/automation/mcp.md#headless-contract-checks-and-remaining-acceptance)
separately. Capture the command, versions, test inventory, skips and failures. Check
[removed coverage](removed-tests.md) before relying on old test names.

## Structured records and replay

Use [the evidence rules](evidence-retention.md). Start each attempt in its own private
directory and keep failures and interrupted attempts. For pixel comparisons, record
the pre-action geometry, focus, requested rectangle, dimensions, artifact digest and
independent paste. Decode every pixel against the deterministic fixture. Compare the
window and desktop against the whole painted area. A four-quadrant region should
cross both boundaries. Retain the expected and actual result separately.
Use [the matrix](acceptance-matrix.md) for desktop checks. Never aim auto-scroll
outside a window opened by the test. Feed fixtures only synthetic data. All live probes below require a separately authorized private provider job. Never put credentials in the test definition or logs.

## Settings, naming and payload ownership regressions

The standard CTest suite checks old configuration files, filename templates,
Unicode byte limits, local collisions and signed S3 requests against a fixture.
For example, `settings_contract` checks that configurations from before Copy
image and Copy text still load. See the [second round](removed-tests.md#second-round)
for gaps in Settings, naming, payload and History coverage.

The [third round](removed-tests.md#third-round) removed the Python schema
integration. A discovery run that reports zero tests proves nothing. For a
schema change, compare the resident's defaults and the CLI output with
`schemas/config.schema.json`. Check custom patterns, old documents that omit
optional fields, invalid tokens and out-of-range budgets separately.

`json_ref_lifetime_contract` scans `src/` and `tests/` for an `auto` variable that
keeps the `QJsonValueRef` returned by `operator[]` on a temporary from
`toObject()`, `toArray()`, `object()` or `array()`. `Settings::validate` had this
defect and crashed the Debian 13 resident on `settings.save`. GCC and clang both
poison the dead temporary, but only exported functions in the uninstrumented distro
libQt6Core read through the reference, so the asan preset passed with the defect in
place. The CI `sanitizers` job loads an ASan-instrumented QtCore for that reason
([ci.md](https://github.com/putgd/put.gd-desktop/blob/nightly/docs/release/ci.md#jobs)). Read through `.value(key)` or `.at(index)`, or convert in the
same expression.

Build the `clang-asan` preset with the ASan/UBSan setup in
[build.md](https://github.com/putgd/put.gd-desktop/blob/nightly/docs/release/build.md).
Use the full preset to include the GUI and collision checks. Check the
list of tests that ran.

```sh
ctest --preset clang-asan-all --no-tests=error \
  -R '^(payload_contract|archive_contract|upload_naming_contract|settings_contract|operations_contract|gui_settings_[a-z_]+|gui_history_view|collision_policy_integration)$'
```

Omit `-R` and its argument for the broader [nightly sanitizer run](https://github.com/putgd/put.gd-desktop/blob/nightly/docs/release/ci.md#every-test-under-the-sanitizers-nightly).
Check the exclusions in `CMakePresets.json`. The `clang-asan` test preset
selects only the pull request subset. Both presets read
`tests/sanitizer/lsan.supp`, which may hold only leaks inside a third-party library, each
with its reason.
Keep separate JUnit/logs per attempt; a prior failure remains evidence even when
the final source passes. Native UI witnesses and the exact controlled inputs are
recorded in [the settings-refinement evidence](https://github.com/putgd/put.gd-evidence/blob/874703b35562c732268c6fe0bc9b42614ffda928/records/2026-10-08-settings-refinement.json); offscreen results establish no
compositor certification.

### History details during refresh

In `gui_history_view`, `copyLinkKeepsDetailsWhileRefreshing` (#2691) pauses
the detail request after **Copy link**. It checks that the link, button and
preview stay visible, then changes the stored URL and checks that the reply
updates the same selection.

For a desktop check, select an uploaded test image in History's list view.
Wait for the preview, then click **Copy link** several times. Inspect the
frames between the click and the reply. The link and actions should stay in
place throughout. In a narrow window, open **Advanced file details**, scroll
down and trigger a background update for the same file. Check that the
preview size and scroll position stay steady when the content is unchanged.
Switch to a different image and verify that its own preview and link appear.

### Settings GUI area suites

Four test binaries cover Settings. `gui_settings_general` includes capture,
shortcut recording, retention and diagnostics. Its History preview check
verifies that changing quality leaves the cache budget unchanged and keeps
local copies off. `gui_settings_credentials`
checks credential handling. The two destination suites,
`gui_settings_destinations` and `gui_settings_destination_drafts`, run
separately to stay within their 120 s budgets on a four-core runner (#2265).

The suites check that secrets stay out of the config, saved view state and
credential hints, that edits and routes follow the right destination after a
move or removal, that opening Settings leaves the config unchanged and that
diagnostics upload only when requested. Shared fixtures live in
`tests/gui/SettingsGuiFixture.h`. CTest also runs the update command layout
case with large text as `gui_settings_updates_commands_large_text`.
Run all five entries with

```sh
ctest --preset dev --no-tests=error -R '^gui_settings_'
```

Historical evidence retains the original `gui_settings` name and runtime.

### Custom uploader suites

The custom HTTP uploader (#1361) is tested in four layers:

- `http_uploader_rules` (unit, no network or files): response values, `.sxcu` import
  including legacy fields and text bodies, the settings rules, which hosts and
  transports are allowed, and that stored values stay names until they are needed and
  out of what is shown or recorded.
- `http_uploader_integration`: the production provider and `putgd-http-worker` against
  the scripted loopback receiver `tests/fixtures/http_uploader_server.py`. It covers the
  multipart, JSON and header reply styles, where the token travels, refusals, lost and
  late replies, redirects that keep credentials on their host, deletion that the server
  did not do or that belongs to another upload, and History with an explicit retry that
  may leave two copies. The receiver also plays a careless or hostile server: it repeats
  the credential it was sent in the link, the thumbnail or the deletion URL, echoes a
  key out of a stored JSON body or around a control character, names a stored value in
  a deletion that is redirected to another host, and cuts its reply short. Imports run
  one at a time and never take another destination's keychain entry.
- `customUploaderImportKeepsItsTokenOutOfSettingsAndCheckpoints` in
  `gui_settings_destination_drafts` drives the form: import, masked rows, store, and the
  token's absence from `config.json` and every checkpoint.
  `CustomUploaderResidentTests` in `tests/integration/test_mcp.py`
  does the same through the MCP helper against a real private resident
  ([mcp.md](https://github.com/putgd/put.gd-desktop/blob/nightly/docs/automation/mcp.md#headless-contract-checks-and-remaining-acceptance)).
- Check Zipline, Chibisafe and XBackBone imports separately using isolated
  receiver containers and their actual exported files.

### SFTP suites

The SFTP destination (#1871) is tested in three layers:

- `sftp_rules` (unit, no network or files): the Server field's paste forms and refusals
  (a password in the address, a leading hyphen, a bad port), the saved settings' rules,
  folders, links and `host:/path`, passwords left out of addresses and user parts out of
  links, the optional password and passphrase, askpass answering only ssh's exact local
  password and passphrase prompts as whole strings, literal host tokens, host-key fingerprints as
  `ssh-keygen -l` prints them, and the bounds of the SFTP reply parser.
- `fuzz_sftpwire` ([fuzzing](fuzzing.md)): the same parser on arbitrary bytes.
- `test_sftp_live`, opt-in and not a CTest entry: the production provider, `putgd-sftp-worker`,
  `putgd-sftp-askpass` and the machine's own `ssh` against the storage lab's real OpenSSH
  server inside the job. Use only isolated test accounts and protected references.
  Missing inputs skip the case. Exercise both plain and passphrase-protected keys.
  The suite
  covers an unknown host key shown and trusted only by its exact fingerprint (put.gd's
  `ssh/known_hosts` private, its folder closed to others), then a full
  Test with the link fetched over the lab's HTTPS location and compared; the password user
  with no, a wrong and a misplaced secret; an agent of its own; a cancelled 256 MB upload
  whose partial file is removed (and says so); upload, collision, the recorded `known_hosts`
  line in the receipt, an unknown upload not reconciled without its own evidence, a deletion
  from a new session proved against the recorded line alone, a record whose recorded key isn't
  the server's refused as `sftp_server_changed` with the file left in place, deletion and a
  changed file's refusal;
  the passphrase key with and without its passphrase (and a password refused at that
  prompt); the read-only and full folders, a missing folder and Create folder, and the server
  without the SFTP subsystem. Exercise host-key changes only on the isolated fixture.

### Incomplete HTTP replies

Whether a reply is whole is tested without relying on timing (#1393). The rows of
`aReplyCutOffAfterItsStatusLineIsUnknown` cut a reply by an unfulfilled
`Content-Length`, a reset in the body, a chunked reply without its last chunk and a
reset inside a chunk, and expect one outcome and one code for all of them.
`aShortReplyThatWaitedWhileTheFileWasSentIsUnknown` makes the receiver send a short
reply while the file is still arriving and close afterwards. That is the order of
events in which Qt reports a request it could not send again (error 205) where it
normally reports a closed connection, and in which a short reply holding a whole link
was once recorded as an upload; the rule produces it on every run, where load produced
it in about one run in forty. `lostAndLateRepliesAreUnknown` checks that an upload
with no body is sent once when its reply is lost, is not failed by the connect timeout
while its reply is slow, is unknown when no reply comes, and is a plain failure when
the server is absent. Run the suite under contention with the container stress job,
`tools/ci/stress_suite.py`, after a change to the worker's reply handling.

The suites cannot show on one machine the refusal of a returned address that is, or
resolves to, this computer, because the scripted receiver is on loopback and a loopback
destination may be answered with loopback addresses. The tables that covered it went
in the second round of [removed tests](removed-tests.md#second-round).

### Nextcloud and WebDAV suites

- `dav_rules`: Nextcloud and WebDAV address and settings rules (#1872): pasted Files and share
  links reduce to the server (route suffixes only), plain HTTP only where allowed, per-segment
  URL encoding, share token redaction, sign-in pages kept on the server and strong ETags only.
- `dav_integration` uses a loopback WebDAV server to check worker reuse,
  account isolation and cleanup when a session ends. A separate Nextcloud
  case checks rejection of an untrusted certificate. It skips when the job
  supplies no test server.

On isolated servers, check Test connection, uploads, collisions, opening a
shared link as a visitor and refusal to delete a changed file. Exercise
chunked upload and cancellation with a 60 MiB file. Check Login Flow v2 in a
browser, sign-out, missing and newly created folders, a wrong password, a
full quota, disabled public links and mandatory link passwords and expiry.
Record these outcomes separately from the CTest result.

### Google Cloud Storage suites

The Google Cloud Storage destination (#2339) is tested in four layers:

- `gcs_rules` (`tests/unit/test_gcs_rules.cpp`, unit, no network or files): GCS bucket naming
  rules, pure settings validation, RFC 3986 path encoding and public URLs, Service Account JSON
  parsing and `namedCredentials`, OAuth2 RS256 JWT assertions, and V4 Signed URL
  (`GOOG4-RSA-SHA256`) generation and signature verification.
- `gcs_integration` (`tests/integration/test_gcs.cpp`, integration): the production `GcsProvider`
  and `putgd-gcs-worker` against the scripted offline loopback fixture `tests/fixtures/gcs_server.py`.
  It covers multipart upload, public and custom-domain URLs, `stat`, `reconcile`, atomic
  conditional deletion, V4 signed URLs and `refreshLink`, multi-chunk resumable uploads with
  `308 Resume Incomplete` offset probing, retry and `DELETE` (HTTP 499) cancellation, failed
  durable checkpoints blocking destructive deletion, least-privilege object-only `testDestination`,
  and security/edge-case regressions.
- Settings GUI, catalog and MCP contracts: `gcsDestinationFormDrivesCleanlyAndHidesSecrets` in
  `gui_settings_destinations` (`tests/gui/test_settings_destinations.cpp`),
  the `settings-gcs` capture in `putgd-ui-catalog`, and MCP `drive_gcs_destination` /
  `drive_file_dialog` (`gcsKey`) schema rejection checks in `tests/integration/test_mcp.py`.
- `gcs_live_probe` (`tests/performance/gcs_live_probe.cpp`, opt-in `EXCLUDE_FROM_ALL`, not a CTest
  entry). Use protected inputs in a private provider job only.

### Dropbox suites

The Dropbox destination (#2359) is tested in four layers:

- `dropbox_rules` (`tests/unit/test_dropbox_rules.cpp`, unit, no network or files): pure settings
  validation, App key and account/folder path rules (`""` App folder root and `/Subfolder`),
  US-ASCII `\uXXXX` `Dropbox-API-Arg` encoding, RFC 7636 PKCE `S256` vector verification, 4 MiB
  block-wise `content_hash` calculation, exact-match loopback redirect URI pool (`45821`–`45824`),
  least-privilege scope validation (refusing missing required scopes), diagnostic/test-journal
  redaction, and `namedCredentials` (refusing direct `oauthSessionJson` injection).
- `dropbox_integration` (`tests/integration/test_dropbox_integration.cpp`, integration): the
  production `DropboxProvider` and `putgd-dropbox-worker` against the scripted offline loopback
  fixture `tests/fixtures/dropbox_server.py`. It checks single-request uploads,
  collisions, share creation and revocation, conditional deletion, recovery
  after an incorrect upload offset, token rotation, sign-out with shared
  credentials and deletion through History after adding an account again.
  Check sign-in with the first redirect port busy, folder pagination and
  a complete multi-chunk transfer separately.
- Settings GUI, catalog and MCP contracts: `dropboxDestinationFormDrivesCleanlyAndHidesSecrets` in
  `gui_settings_destinations` (`tests/gui/test_settings_destinations.cpp`),
  the `settings-dropbox` capture in `putgd-ui-catalog`, and MCP `drive_dropbox_destination` schema
  rejection checks in `tests/integration/test_mcp.py`.
- `dropbox_live_probe` (`tests/performance/dropbox_live_probe.cpp`, opt-in `EXCLUDE_FROM_ALL`, not
  a CTest entry): live Dropbox API v2 acceptance probe reading OAuth client JSON and refresh-token
  JSON paths from environment variables in memory and deleting every synthetic test file and
  folder it creates before exiting (if a step fails mid-run, check `/Apps/put.gd` in Dropbox for
  any residual synthetic objects).

### Google Drive suites

The Google Drive destination (#2346) is tested in four layers:

- `gdrive_rules` (`tests/unit/test_gdrive_rules.cpp`, unit, no network or files): pure settings
  validation, Drive query escaping and filename checks, RFC 7636 PKCE `S256` vector verification,
  Desktop OAuth client JSON validation (rejecting web and service-account JSONs and untrusted
  endpoints), auth/upload URL allowlists, diagnostic/test-journal redaction, and `namedCredentials`
  (refusing direct `oauthSessionJson` injection).
- `gdrive_integration` (`tests/integration/test_gdrive_integration.cpp`, integration): the
  production `GDriveProvider` and `putgd-gdrive-worker` against the scripted offline loopback
  fixture `tests/fixtures/gdrive_server.py`. It checks token rotation,
  multipart uploads, collisions, reconciliation, share creation, inspection
  and revocation, conditional deletion and recovery from failed resumable
  upload probes. Check the browser callback, a complete resumable transfer,
  cancellation and Test connection in shared and private modes separately.
- Settings GUI, catalog and MCP contracts: `gdriveDestinationFormDrivesCleanlyAndHidesSecrets` in
  `gui_settings_destinations` (`tests/gui/test_settings_destinations.cpp`),
  the `settings-gdrive` capture in `putgd-ui-catalog`, and MCP `drive_gdrive_destination` /
  `drive_file_dialog` (`gdriveClient`) schema rejection checks in `tests/integration/test_mcp.py`.
- `gdrive_live_probe` (`tests/performance/gdrive_live_probe.cpp`, opt-in `EXCLUDE_FROM_ALL`, not a
  CTest entry): live Google Drive API v3 acceptance probe reading Desktop OAuth client JSON and
  refresh-token JSON paths from environment variables in memory and attempting to delete every
  synthetic test file and folder it creates before exiting (if a step fails mid-run, check Google
  Drive for any residual synthetic objects).

### Catbox and Litterbox suites

The Catbox and Litterbox destinations are tested in three layers, with no live-host probe: a test
upload to Catbox could not be deleted.

- `catbox_rules` (`tests/unit/test_catbox_rules.cpp`, unit, no network or files): default
  settings, refusing any `apiUrl` but the service's own or a literal loopback fixture, expiry
  duration, the userhash's form and `namedCredentials`, file names taken from links, quoted reply
  text kept to one short line, and the file rules (`refusedTypes`, `doc*`, the `gif` limit) by
  name and size.
- `catbox_integration` (`tests/integration/test_catbox_integration.cpp`, integration, 180 s
  timeout): the production `CatboxProvider` and `putgd-catbox-worker` against the scripted
  loopback fixture `tests/fixtures/catbox_server.py`, which plays both services. The six tests
  reject untrusted links, restrict production links to the real host, distinguish lost
  replies from refusals, keep the userhash out of messages and links, refuse anonymous
  fallback when a saved userhash is missing, and check that Test connection uploads nothing.
- Settings GUI, catalog and MCP contracts: `catboxAndLitterboxFormsDiscloseAndKeepTheUserhashInside`
  in `gui_settings_destinations` (`tests/gui/test_settings_destinations.cpp`),
  the `settings-catbox`, `settings-catbox-userhash` and `settings-litterbox` captures in
  `putgd-ui-catalog`, and MCP `drive_catbox_destination` schema
  rejection checks in `tests/integration/test_mcp.py`.

### Destination limit suites

The per-file rules and the switch to another destination
([storage providers](https://github.com/putgd/put.gd-desktop/blob/nightly/docs/design/storage-providers.md#per-file-rules)) are tested where each
surface asks them:

- `file_uploads` (`tests/unit/test_file_uploads.cpp`):
  `destinationCheckNamesSizeLimitAndAlternatives` (a refused type, a file over the limit, a lower
  limit for one type, and the alternatives as encryption and private sharing allow) and
  `refusalsNameADestinationThatTakesTheFile` (`upload.files` and a capture's artifact-store check
  name the destination that takes the file, in the message and `details.alternatives`).
- `recording_service_integration` (`tests/integration/test_recording_service.cpp`):
  `reviewDestinationUsesTheAcceptedSnapshot` keeps the destination shown
  during preparation even when its label changes in Settings.
- `gui_review_window_actions` (`tests/gui/test_review_window_actions.cpp`):
  `imageHostSendsVideoToItsLinkedDestination` checks that a video follows
  the link from an image-only host to a suitable destination.
- `gui_editor_window` (`tests/gui/test_editor_window.cpp`):
  `overLimitImageOffersADestinationThatTakesIt`.
- `encrypted_uploads_integration` (`tests/integration/test_encrypted_uploads.cpp`), encrypted
  uploads judged by their page and data file (#2405): `encryptedPageOverTheLimitIsRefusedBeforeEncrypting`,
  `encryptedDataFileOverTheLimitIsRefusedBeforeEncrypting`, `encryptedPageOfARefusedTypeIsRefusedBeforeEncrypting`,
  `encryptedUploadAtTheBoundGoesOut`, `alternativesForASplitUploadMustServeIt` and
  `imageOnlyHostTakesTheImageNotItsPage`; and Retry (#2406): `retryChecksTheDestinationsFileRulesFirst`,
  `retryThatWouldEncryptIsCheckedFirst`, `retryChecksAnEncryptedPageByItsSize`,
  `retryOfAnUnknownOutcomeReconcilesAndSendsNothingRefused`,
  `refusedResendOfAnUnknownServerNamedUploadStaysUnknown` and
  `retryOfASplitUploadReconcilesItsDataFileFirst`.
- `file_uploads`: `encryptedChecksFollowWhatIsKnownAboutTheSize` (unknown sizes and a folder's
  upper bound). `editor_job_integration` (`tests/integration/test_editor_job.cpp`):
  `uploadInsteadFollowsTheEncryptToggle` checks the alternatives offered
  when encryption is switched on or off.
- `pages_integration` (`tests/integration/test_pages.cpp`): `albumPageMeetsTheDestinationsRules`
  (a built album page over the limit isn't sent, and its Retry is refused naming no alternative).
- The catalog captures `43-review-upload-limit` and `43a-review-upload-limit-light` (a clip over
  its destination's limit with a destination that takes it, dark and light), and
  `43b-review-upload-limit-none` and `43c-review-upload-limit-none-light` (an exact export refused
  with nowhere else to go, Upload off).

Check the remaining behavior separately on the desktop.

- Verify that the Add destination and service menus agree on provider order.
  With no eligible destination, **Make an album** and **Album from images…**
  should be disabled. An unfinished album should still be available.
- In Review, check that an estimated size gives a warning. When the export
  exceeds the limit, Upload should be disabled for that destination. Choose
  an eligible destination and verify that it receives the kept export without
  a second export. Check the operation, route and History.
- Use **Open in editor** after a sensitive text warning and from a file manager.
  Check the alternatives and the size of the encrypted page. An ineligible
  destination must be refused.
- Through MCP, change the editor and recording review destinations. Upload a
  synthetic export to a different eligible profile and check which destination
  received it. A pass in `tests/integration/test_mcp.py` cannot prove these
  switches work.

## Sensitive text in operation details

`sensitive_check_integration` scans the operation returned by Inspect for fragments of
the synthetic card number and key. A random preview filename can contain the same
digits ([#1889](https://github.com/putgd/put.gd-desktop/issues/1889)).
The check sets aside a preview path only when it exactly matches
`data/previews/<id>.png` under the fixture directory and the journal gives that item
a valid v4 UUID for its artifact ID.

The regression uses the real preview writer with a fixed UUID containing `4111`.
It also checks that another UUID containing those digits, a key fragment in the
filename and text hidden behind a `..` path segment all trigger the scan. Compare
the path as written. Cleaning it first can erase the very text the test looks for.

## Scrolling capture suites

The [product](https://github.com/putgd/put.gd-desktop/blob/nightly/cmake/TestsScroll.cmake)
registers three kinds of checks. None establishes desktop acceptance. See
[scrolling capture](https://github.com/putgd/put.gd-desktop/blob/nightly/docs/design/scroll-capture.md)
for the expected behavior.

- The `scroll_tracker_contract_*` groups in `tests/unit/test_scroll_tracker.cpp`
  generate scenes without a display. They exercise matching, repeated rows,
  uneven line heights, sticky content and lost wheel steps. The `video` group
  checks a capture that starts on or below a playing video. The `videofast`
  group checks that scrolling too fast does not produce a false video warning.
- `scroll_capture_service_integration` in `tests/integration/test_scroll_capture_service.cpp`
  uses a fake backend. It checks progress after Stop, notification preferences,
  invalid results and the notes and warnings for `mismatched`, `orderUnsure`,
  `foundAgain` and `lostBy: "video"`. An order warning takes priority over
  a mismatch. A recovery note can appear alongside the order warning.
- When the build includes `putgd-record`, `scroll_capture_x11` in
  `tests/integration/test_scroll_capture_x11.cpp` runs that helper against
  `tests/fixtures/scroll_page_fixture.cpp` on a private Xvfb display. It
  checks the image height and the ruler pattern at cell centers on every line.
  There is no desktop compositor or window manager.

### Input and frame rate on Xvfb

For user scrolling, the fixture moves itself. XInput 2 must see no injected
events. Done must keep the page without truncation or skipped frames.
Auto-scroll must reach the end with `scrolledBy` set to `putgd`. The test
accepts `end_of_content`, or `done` if `framesSkipped` is positive. Both
require `reachedEnd` and a correct ruler image. Only wheel and pointer motion
are allowed during auto-scroll. Injection stops while paused, after Done
or Cancel, and when the control pipe closes. Done and Cancel restore the pointer.

The user-scroll case requests 60 fps. Without fallback it must finish at 60
and deliver 48 to 62 fps. A fallback must finish at 30, deliver more than
zero and at most 62 fps, and report either a source rate of at most 48.0 fps
after rounding or a loop that missed 25 to 100 percent of frames.

On builds without sanitizers, the test also checks CPU time per frame in
the two `fallbackWindows`. For a loop fallback the budget is one 60 fps
interval, or two in an unoptimized build. For a source fallback the grab
and copy threads each get one interval. Each available measurement must be
below its budget. Missing measurements are logged and skipped.
The [wait-time checks were removed](removed-tests.md#flaky-checks-removed-later).
A fallback on an idle system can pass.

### Separate checks

The [old session and service tests](removed-tests.md#third-round) no longer run.
Follow the [desktop matrix](acceptance-matrix.md#scrolling-capture-rows)
for exact images, handoff between drivers, lost-page recovery, limits,
cancellation, notices, Settings, CLI and MCP. Aim auto-scroll only at a
window the job opened for this check. Verify that interrupted or cancelled
captures leave no unintended upload and that a corrupt image is refused.

Check the GNOME extension's 40 ms timer for a frame with `beat: true` until
the frame is hidden. Check that the installed `putgd-record.desktop` launches
the right helper and lists both `zkde_screencast_unstable_v1` and
`org_kde_kwin_fake_input` in `X-KDE-Wayland-Interfaces`.
`tests/unit/test_portable_appimage.py` checks AppRun's per-mount entry.
Inspect the actual AppImage for `libxcb-xtest.so.0` and the LGPL 2.1 text
listed in `packaging/appimage/components.json`.

The product's `test_scroll_capture_driver` (`tests/fixtures/scroll_capture_driver.cpp`)
runs one capture through the backend and helper without the resident. Choose
`--driver user` or `--driver putgd`. Use `--auto-at-ms` for handoff and
`--stop-after-ms` or `--stop-file` for Done. Keep the helper's timeline
from `PUTGD_RECORD_DEBUG_LOG` private.

The harness tool [`tools/lab/scroll_tracker_score.py`](../../tools/lab/scroll_tracker_score.py)
requires a separate replay executable. The current product no longer builds
it. Record replay as blocked when that dependency is missing.
