# Test suites

Run only in a disposable Kubernetes container. Use the
[lab guide](https://github.com/putgd/lab/blob/main/docs/bug-checks.md) for job commands.
The paths and commands below refer to the matching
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

The standard CTest suite includes old configuration compatibility, filename
templates, Unicode byte bounds, local collision preservation and actual signed S3
collision fixtures. The Settings form's help, autosave and reload feedback, capture
naming in the operation queue, image byte budgets and History thumbnail release
and paging are no longer tested; they went in the second round of
[removed tests](removed-tests.md#second-round).

The optional schema integration uses the existing locked MCP environment. It
starts a private offscreen production resident with an unsupported desktop
identity, reads actual defaults through the production CLI, and checks the
published JSON schema, custom patterns, old documents without optional fields,
and invalid tokens/budgets. It reads no desktop or cloud content:

```sh
PUTGD_APP="$PWD/build/dev/putgd" PUTGD_CLI="$PWD/build/dev/putgd-cli" \
  uv run --project tools/mcp --locked python -m unittest discover \
  -s tests/integration -p test_config_schema.py -v
```

`json_ref_lifetime_contract` scans `src/` and `tests/` for an `auto` variable that
keeps the `QJsonValueRef` returned by `operator[]` on a temporary from
`toObject()`, `toArray()`, `object()` or `array()`. `Settings::validate` had this
defect and crashed the Debian 13 resident on `settings.save`. GCC and clang both
poison the dead temporary, but only exported functions in the uninstrumented distro
libQt6Core read through the reference, so the asan preset passed with the defect in
place. The CI `sanitizers` job loads an ASan-instrumented QtCore for that reason
([ci.md](https://github.com/putgd/put.gd-desktop/blob/nightly/docs/release/ci.md#jobs)). Read through `.value(key)` or `.at(index)`, or convert in the
same expression.

Repeat the affected sanitizer contracts with
`payload_contract|archive_contract|upload_naming_contract|settings_contract|operations_contract|gui_settings_[a-z]+|gui_history_view|collision_policy_integration`
as the CTest `-R` expression, using the ASan/UBSan settings in [build.md](https://github.com/putgd/put.gd-desktop/blob/nightly/docs/release/build.md)
and the instrumented Qt environment in [thread-sanitizer.md](thread-sanitizer.md).
To run every test under ASan/UBSan, as the nightly workflow does for each new nightly
source, build
the `clang-asan` preset and run `ctest --preset clang-asan-all`
([ci.md](https://github.com/putgd/put.gd-desktop/blob/nightly/docs/release/ci.md#every-test-under-the-sanitizers-nightly)). The `clang-asan` test
preset alone runs only the core contracts the per-pull-request job runs. Both presets read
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

Four CTest entries cover Settings. `gui_settings_general` includes capture,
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
`tests/gui/SettingsGuiFixture.h`. Run all four with

```sh
ctest --preset dev -R '^gui_settings_'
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
- `dav_integration`: the production provider and `putgd-webdav-worker` against real Nextcloud and
  WebDAV servers scoped to the job. Each case skips when its server isn't named. It covers Test,
  upload, collision, share link fetched as a visitor, a changed file refused on delete, 60 MiB
  chunked upload and cancel, an untrusted certificate, Login Flow v2 sign-in and sign-out
  (`PUTGD_TEST_NEXTCLOUD_SIGNIN_URL_FILE`, completed by a browser), a missing WebDAV folder and
  Create folder, a wrong password, and with `PUTGD_TEST_NEXTCLOUD_EXPECT` a full quota, public
  links off, an enforced link password and an enforced expiry.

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
  `addDestinationAndServiceMenusMatchSingleOrderedCatalog` in `gui_settings_destination_drafts`,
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
  fixture `tests/fixtures/dropbox_server.py`. It covers PKCE sign-in with redirect port fallback
  (`45821`→`45822`), paginated `list_folder` / `list_folder/continue`, Unicode `Dropbox-API-Arg`
  single-shot uploads, multi-chunk `upload_session/{start,append_v2,finish}` with `incorrect_offset`
  recovery, `shared_link_already_exists` fallback via `list_shared_links`, share revocation,
  atomic server-side `parent_rev` race guard, shared and private `testDestination` leaving zero
  residue, expired-access-token refresh before `/2/auth/token/revoke`, shared-grant preservation
  and credential-reference detachment on sign-out, concurrent refresh serialization, rotated
  refresh-token pending-persistence retry, and re-added App folder root History resolution.
- Settings GUI, catalog and MCP contracts: `dropboxDestinationFormDrivesCleanlyAndHidesSecrets` in
  `gui_settings_destinations` (`tests/gui/test_settings_destinations.cpp`),
  `addDestinationAndServiceMenusMatchSingleOrderedCatalog` in `gui_settings_destination_drafts`,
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
  fixture `tests/fixtures/gdrive_server.py`. It covers RFC 8252 loopback PKCE sign-in and invalid
  callback resilience, token refresh and rotation persistence, shared-grant preservation on
  sign-out, `"root"` handling without calling `files.get("root")`, multipart and multi-chunk
  resumable uploads with `308` recovery probing and `DELETE` cancellation, `stat`, `reconcile`,
  two-step sharing (`create`/`inspect`/`revoke` with simulated Drive `version` increments on
  permission mutations), conditional deletion refusing modified files, and `testDestination` for
  both shared and private modes.
- Settings GUI, catalog and MCP contracts: `gdriveDestinationFormDrivesCleanlyAndHidesSecrets` in
  `gui_settings_destinations` (`tests/gui/test_settings_destinations.cpp`),
  `addDestinationAndServiceMenusMatchSingleOrderedCatalog` in `gui_settings_destination_drafts`,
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
  `anExportOverTheLimitIsKeptAndGoesToAnotherDestination` (the exact export refused, kept and sent
  to another destination without a second export, with the operation, route and History moved)
  and `anotherDestinationThatCantTakeTheUploadIsRefused`.
- `gui_review_window_actions` (`tests/gui/test_review_window_actions.cpp`):
  `overLimitClipIsSaidBeforeUploadWithADestinationThatTakesIt` (an estimate warns, an exact size
  keeps Upload off, the switcher offers only destinations that take the clip).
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
  `encryptedEditIsCheckedByItsPage`, `uploadInsteadFollowsTheEncryptToggle` and
  `encryptToggleSaysARefusalAgain`.
- `pages_integration` (`tests/integration/test_pages.cpp`): `albumPageMeetsTheDestinationsRules`
  (a built album page over the limit isn't sent, and its Retry is refused naming no alternative).
- `sensitive_check_integration` (`tests/integration/test_sensitive_check.cpp`), the editor that
  **Open in editor** opens (#2407): `openInEditorOffersOtherDestinations`,
  `openInEditorChoiceForAFileManagerUpload` and `openInEditorChecksAnEncryptedPage`.
- `native_tray_integration` (`tests/integration/test_native_tray.cpp`): **Make an album** and
  **Album from images…** turned off when no destination can show an album, and on for an
  unfinished album.
- MCP `choose_editor_destination`, `upload_recording` `profile_id` and `drive_recording_review`
  `destination` in `tests/integration/test_mcp.py`.
- The catalog captures `43-review-upload-limit` and `43a-review-upload-limit-light` (a clip over
  its destination's limit with a destination that takes it, dark and light), and
  `43b-review-upload-limit-none` and `43c-review-upload-limit-none-light` (an exact export refused
  with nowhere else to go, Upload off).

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

A wrong stitch looks like a valid image, and the feature sends input to a live desktop, so
these suites compare pixels and check what is injected. None of them is desktop proof. The
design is in [scrolling capture](https://github.com/putgd/put.gd-desktop/blob/nightly/docs/design/scroll-capture.md).

- `scroll_tracker_contract` (`tests/unit/test_scroll_tracker.cpp`, on scenes of
  `tests/fixtures/ScrollSynthetic.*`; no display): the matching engine. A frame placed at another
  offset than the page's own, a pinned part in the image more than once, a row lost or doubled at a
  seam ([#1527](https://github.com/putgd/put.gd-desktop/pull/1527)); a page's last lines above
  a blank tail under a header and a footer placed where the page is, never unmatched;
  text whose lines are 22.5 px high and drawn on whole pixels, as Kate and Konsole do at 125%, whole
  and in order over 300 lines ([#2832](https://github.com/putgd/put.gd-desktop/issues/2832)).
  Its `video` group runs whole sessions over a page that opens with a drawn film: the video is named by hand
  and with auto-scroll, also where only its lower half moves, a capture from below it is whole, and a page
  scrolled too fast, with or without a film in up to 45% of the screen, is never called a video ([#3674](https://github.com/putgd/put.gd-desktop/issues/3674)).
- `scroll_session_contract` (`tests/unit/test_scroll_session.cpp`, on the synthetic application in
  `tests/fixtures/ScrollSynthetic.*`, with the helper's spool file; no display): the session loop. A
  person's scrolling as a script (slow, fast, still, back up, to the end) gives the exact page and not
  one injected event; auto-scroll from the top and from the middle with the way to the top gives the
  whole page and ends by itself with no frame skipped, each wheel step a short visit of under half
  the frame; a switch from the user to auto-scroll, a pause by the mouse and auto-scroll again give
  one exact image with nothing injected while the user drives or has the mouse; a jump past the screen
  is lost and found again on the way back, and Done while lost keeps the image and says it ended lost;
  under auto-scroll, a jump into the page's end is found by the steps back with the image exact, and
  a jump far past the image (on text, and on plain stretches) is handed back lost, found again when
  the user scrolls back, and finished by Auto-scroll as one exact image; Done after the stream went
  stale (the same picture again and again while the page moves) keeps the rows the page shows; a
  blank stretch taller than the region stops auto-scroll without calling it the end of the page;
  one frame shown far up under auto-scroll is not taken for the user scrolling (a person's scrolling
  up still is); the tracker's expected offset stays within what a step owes when its first frames
  show the page still; a source that stalls in the first step for 150, 1,700 or 3,500 ms ends `PageEnd`
  with `reachedEnd`, every row of the image byte for byte the page's and the distance per notch
  within 10% of the fixture's; a first step still moving at its time limit ends `PageEnd` with
  every row byte for byte, and with no distance per notch or one within 10% (#1535); a blank
  stretch under a pinned header and footer is not called the end; the
  end of a page whose last lines sit above a blank tail under a header and a footer is reached, not
  lost; the way to the top over a strip that takes no wheel under the first wheel point still starts the
  image at the page's top; the cap and the idle bound end it with the image kept, and the idle bound
  in a capture where nothing ever moved ends it like Cancel; Done keeps an exact image and Cancel discards
  it in every state. It is in the contract lists of `cmake/TestPolicy.cmake`.
- `scroll_service_integration` (`tests/integration/test_scroll_service.cpp`): `ScrollCaptureService`,
  `LocalServer` and the production `putgd-cli` against a fake backend. An image finished beside a
  Cancel is never admitted (`cancelInFlightDecides`); the driver, `activity`, `paused`, `placed` and
  `skipped` reach an agent, `scroll.autoScroll` and its old names work, Done keeps an image that is not
  truncated and Cancel discards (`drivenCaptureEnds`); a capture forgotten until the idle bound ends
  cancelled with its note, nothing admitted, the Shell's ring and pointer watch gone
  (`forgottenCaptureEndsLikeCancel`); a PNG that does not match its descriptor is never
  admitted (`corruptOutputFails`); every end reason's promise is checked and a helper that breaks one is
  refused (`endReasons`), including `foundAgain` counts and recovery notes appended to existing notes. Recovery preserves `endReason` and `truncated`; the notice is `scroll_found_again` unless another warning already applies.
- `scroll_capture_service_integration` (`tests/integration/test_scroll_capture_service.cpp`) covers `mismatched`: missing
  and 0 say nothing, 1 adds the note and the `scroll_mismatch` notice, an earlier warning keeps its notice, `foundAgain`
  replaces it, and anything but a whole number from 0 up to the largest 32-bit one is refused. It covers `orderUnsure` the same way:
  its note and notice replace the ones for `mismatched`, and the note is added to the one for `foundAgain`.
  `lostBy: "video"` reaches the view and changes the note; any other value, or one without `endedLost`, is refused.
- `scroll_capture_x11` (`tests/integration/test_scroll_capture_x11.cpp`): the real `putgd-record` on a
  private Xvfb display against `tests/fixtures/scroll_page_fixture.cpp`. An XInput 2 listener shows that
  while the page scrolls by itself, as under a person's wheel, not one event is injected and Done keeps
  the exact page; that auto-scroll left alone runs to the end with every row exact and finishes
  `end_of_content`, or `done` with `framesSkipped` above 0, accepted whatever the reason for
  the skips (on a starved runner the tracker was seen to skip a frame it could not place among the
  ruler's look-alike rows, #1535); either way it requires `reachedEnd` and `scrolledBy` `putgd`,
  and it checks the image's height and samples the ruler's pattern at the cell centres of every line; on failure it prints the result (for a
  capture that never ended, its last progress), the helper's `scroll: ended` line and every time
  auto-scroll let go of the wheel, from a debug log it turns on; that under auto-scroll only wheel steps and pointer motion are injected, nothing after the
  Done or Cancel reply, and, with the test's pointer warp repeated until the capture reports paused, nothing injected from then until auto-scroll is on again,
  and the pointer is put back; the end of the control pipe stops injection at once. The user-scroll
  capture also checks its own source rate: asked for 60, and still 60 with 48 to 62 delivered when it
  kept up. On every build, a fallback must end at 30 frames a second, give a reason past its
  threshold (the source sent at most 48.0 frames a second as the reason rounds it, or the loop missed
  25 to 100% of the frames), and report more than 0 and at most 62 delivered. That is enough on a
  sanitizer build. On any other build the times of the threads that fell behind, over the two pace
  windows that made the source go down (`fallbackWindows`, not the whole session), must also show a
  busy host (#2099). Those are the loop for a loop fallback, and the source's grab and copy threads
  for a source fallback:
  - each of them used less CPU a frame than a 60 fps interval. The loop gets twice that in
    unoptimized code (the dev preset). The grab and copy threads run GStreamer's optimized code
    and get one 60 fps interval in any build;
  - when the loop caused the fallback, its CPU time plus its wait for a CPU, per frame it took, is at
    least 60% of a 60 fps interval;
  - one of them waited for a CPU for at least a tenth of the time. The waits come from the kernel's
    scheduler accounting, which CI's and the lab's kernels keep; without it they read 0 and a
    fallback fails.

  On a non-sanitizer build, a fallback on an idle host fails. There is no
  compositor or window manager, so it does not establish Cinnamon behaviour.
- `tests/releases/test_appimage_notices.py`: the native LGPL 2.1 copy is owned by the real AppImage
  component spec.
- `gnome_ui_ownership_contract`: a frame shown with `beat: true` keeps the extension's 40 ms timer
  until the resident hides it.
- Desktop entries and packages: `record_identity_contract` pins
  `X-KDE-Wayland-Interfaces=zkde_screencast_unstable_v1,org_kde_kwin_fake_input` and the first `Exec` token of
  `putgd-record.desktop`; `tests/unit/test_portable_appimage.py` pins the same list in AppRun's per-mount entry and
  that the AppImage bundles `libxcb-xtest.so.0`.

Whether captures come out right on synthetic page layouts, the notices held before a capture, the Settings
controls and the MCP tools are left to desktop acceptance and the acceptance drivers since the second
round of [removed tests](removed-tests.md#second-round).

`test_scroll_capture_driver` (`tests/fixtures/scroll_capture_driver.cpp`) is a lab tool, not a test:
it runs one capture through the production backend and helper without a resident (`--driver
user|putgd`, `--auto-at-ms`, `--stop-after-ms`, `--stop-file`), and `PUTGD_RECORD_DEBUG_LOG` gives
the helper's timeline (every frame's result and hint, every wheel step, the source's frame rate;
never pixels). `test_scroll_tracker_replay` and `tools/lab/scroll_tracker_score.py` replay recorded
frame sequences through the tracker and score them against the browsers' own pictures.
