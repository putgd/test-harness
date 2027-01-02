# Linux acceptance matrix

This is the list of required observations. See [verification](verification.md) for results and
[the lab guide](https://github.com/putgd/lab/blob/main/docs/bug-checks.md) for commands.
Run every check in a disposable Kubernetes container. A profile in the source tree, a recipe,
a CI result or a green map cell by itself establishes no release coverage.

## Distribution coverage

Pin the distribution version, session, package and checks before the run. Match the
[lab inventory](https://github.com/putgd/lab/blob/main/lab.json) to the
[driver profiles](../../tools/lab/surface_driver/profiles/). Keep missing combinations blocked.
For example, Fedora 45 cannot supply Fedora 44 evidence. Add distinct rows for each other
declared target. Use the distro's own compositor in the container. Use synthetic content and private profiles throughout. Live
checks require a separately authorized private provider job with verified cleanup.
Never change bucket policy or versioning or touch objects from another run.

| Distribution | Required sessions |
| --- | --- |
| Linux Mint 22.3 | Cinnamon on X11 |
| Ubuntu 26.04 | GNOME on Wayland, plus GNOME on native X11 on a release that ships it |
| Kubuntu 26.04 | Plasma on Wayland and native X11 |
| Ubuntu 26.10 | GNOME 51 on Wayland |
| Kubuntu 26.10 | Plasma 6.7 on Wayland |
| Fedora 44 | GNOME 50 on Wayland |
| Debian 13 | Plasma on Wayland |
| NixOS 26.11 x86_64 | Hyprland with Waybar and Plasma 6 on Wayland |

Check Aurora for the AppImage. Compare released and unstable KDE neon for changes involving
Plasma integration, KWin or portals. Neither substitutes for Kubuntu or Debian. Keep optional
adapter checks separate from the distribution baseline. A specific feature row below can still
require an adapter.

| Budgie session | Package | Expected behavior |
| --- | --- | --- |
| Fedora 44 or Ubuntu 26.04 on older labwc without window capture | RPM or DEB respectively | Window capture reports `window_unavailable` with the missing protocol. Window recording is omitted with a reason and `recording.windows` reports `recording_unsupported`. |
| Fedora 45 on labwc 0.20.2 | RPM and AppImage | Include window capture and recording. |
| Ubuntu 24.04 on X11 | DEB | Use the X11 adapter. |
| Magpie on Mir 2.29+ | AppImage or development build for diagnosis | Record the revision and check region, window, clipboard and accurate shortcut status. |

A headless integration fixture cannot prove global shortcut dispatch. Native X11 requires
an X11 session. XWayland and a forced Qt platform inside Wayland do not qualify.

## Ordering, evidence and status

1. Freeze the exact source and assets. Give Cinnamon, GNOME and Plasma separate jobs,
   in parallel where capacity permits. Run functional checks and measure idle memory
   without competing activity. Apply [the evidence rules](evidence-retention.md) to each attempt.
2. Drive the installed app through the claimed control. Keep actual frames, independent
   observations of focus and delivery, operation IDs, decoded artifacts and an independent
   paste as applicable. Compare the GUI with the session, CLI and MCP. Check cancellation,
   focus changes, clipboard images, text and files, persistence after restart and guarded
   deletion. Verify the exact package and running binaries again after an upgrade.
3. Record the actual renderer and encoder independently. Intel and AMD GPU passthrough are
   supported. For an accelerated claim retain the vendor, device, driver and evidence the
   operation used that device. Mark software rendering or encoding explicitly, including
   fallback and its cause when known. A mounted device or a capability query proves no use.
   Unknown acceleration stays unverified. Hardware the lab does not own remains **untested**.
4. Physical sessions, VMs, monitor setups (including mixed scale and rotation) and
   greeter flows are **dropped**, never passed or counted toward coverage. Preserve historical
   results at their original scope. Only exercise desktop startup via a fresh container
   session with the same isolated profile, without a greeter. Starting the app manually
   cannot prove autostart. If the required session behavior cannot run, record the gap.
5. Record each required check as `passed`, `failed` or `not run or not finished`. Give exclusions,
   missing fixtures and blocked checks a reason. Report a failure even if it predates the
   change. Recheck fixes on every declared desktop. Narrow issue evidence cannot certify
   a release. Check the [product release boundary](https://github.com/putgd/put.gd-desktop/blob/nightly/docs/release/release.md#acceptance-boundary) and use the [release runbook](https://github.com/putgd/put.gd-desktop/blob/nightly/docs/release/release-runbook.md) for stable drafts.
   Only acceptance on the exact files and explicit release-owner approval allow publication.

## Package format for issue acceptance

Acceptance for a single issue or pull request runs the exact candidate
**AppImage** on each required desktop by default. One image runs unchanged on
every distro. Keep the container’s own glibc, compositor, portals, D-Bus, AT-SPI and clipboard.

Use the matching native DEB or RPM as well, on every desktop the issue
concerns, when the change or the finding involves:

- packaging: dependencies, maintainer scripts, the apt/dnf repositories,
  signing, upgrade or removal;
- the distro's own Qt, platform theme or accessibility stack (for example the
  Qt 6.4 AT-SPI gaps on Debian);
- the distro's GStreamer or FFmpeg (recording);
- desktop integration that differs by format: the installed desktop entry,
  icons, link handlers, autostart or the update path;
- a memory budget. The AppImage maps a different set of libraries, so its
  RSS/PSS is not what a native-package user sees; keep at least one native row.

A native-only regression report is accepted on the native package where it was
reported. Record the package format and its SHA-256 in every row; never present
an AppImage result as native evidence or the reverse.

This sets the default for issue-level runs only. The release profiles below
are unchanged: the [screen recording rows](#screen-recording-rows), the
[Linux update profile](#linux-update-profile-u1u16) and the
[native package full-acceptance profile](#native-package-full-acceptance-profile)
still test each format, and the AppImage profile does not replace them.

## NixOS on Wayland

Use the environment of a fresh desktop session in each container. For cache acceptance, require a signed hit for the published tag.

| Install | Hyprland and Plasma 6 |
| --- | --- |
| Flake in a Nix profile, both AppImage modules off | Check the revision in About and the CLI, the Nix update message and fresh session startup. |
| AppImage with `nixosModules.appimage` | Check the installed file, CLI, fresh session startup and in-place zsync update. |
| AppImage with `nixosModules.appimage-run` | Repeat the AppImage checks by launching the file through binfmt. |

On each combination, check the tray, three capture hotkeys, scrolling capture,
editor and upload. Follow the link and verify the uploaded image in Firefox.
Record motion with audio and check playback. On Plasma, check that KWin grants
capture without a repeated prompt. On Hyprland use the
[documented XDG startup setup](https://github.com/putgd/put.gd-desktop/blob/nightly/docs/user/user-guide.md#launch-at-login-on-hyprland).

With a fresh reference, check that `inspectAccount` reports `authentication_required`.
A keychain error fails this check. Keep any authorized live upload in a separate private job.

## Hyprland on Omarchy

For Omarchy checks, compare the AppImage and Arch package separately. Check Folio's
per-user and packaged plugin installation, including refusal when an incompatible
resident runs. Exercise a drag immediately after the region hotkey on a settled desktop.

- With a multi-second layer animation, the selector appears in one step and is
  not in the capture.
- Region (exact pixels, no selector outline, live and screenshot-first),
  desktop, window (exact against `grim -T`), refusal of put.gd's own windows.
- Hotkeys fire from real keys; conflicts with Omarchy's `PRINT` and
  `SUPER + SHIFT + S` are reported and both still work; rebind, unbind, quit
  and an Omarchy theme change leave `j/binds` with exactly Omarchy's binds plus
  put.gd's current ones; a hotkey with no resident is harmless.
- `capture_permission` with the rule text under a deny rule; capture works
  with the documented allow rules.
- Clipboard both ways with a GTK client, PRIMARY unchanged, Omarchy's
  clipboard history unaffected.
- Recording with no picker, cursor painted, motion score from a moving
  pattern; window recording by `stableId`.
- Check the tray, notifications, file dialogs, themes and a synthetic upload from both
  the hotkey and the file manager. Open the link in a fresh browser and verify cleanup.

## Capture delay and repeat

On each adapter, check the [capture controls](https://github.com/putgd/put.gd-desktop/blob/nightly/docs/design/capture-delay.md) with the release
package. Repeat before selection must return `repeat_unavailable`. After selection, repeat
uses the same rectangle with new content. A delayed capture must include the hover state
and exclude the countdown. Check both region modes, cancel by click and by
`operation.cancel`, and verify cancellation produces no file. Hotkeys stay immediate.
Check version skew on GNOME with helper versions 25 and 28, including the
`helper_outdated` response for the new Copy image shortcut and recovery in a fresh session.

## Screen recording rows

Recording ([recording](https://github.com/putgd/put.gd-desktop/blob/nightly/docs/design/recording.md)) is accepted per package format, because
each format brings its own media stack: the DEBs and the RPM use the distro's
GStreamer and FFmpeg, while the AppImage carries its own and uses only the host's
VA-API, PipeWire and GPU drivers. Each row installs the exact package (or runs
the exact AppImage) and records a moving pattern through the production CLI:
prepare, start, pause, resume, stop, edit (a trim, a cut, a redaction over a time
selection, then undo and redo of each), preview, save copy and Upload to an isolated
local destination, for MP4, WebM, GIF and WebP. It keeps screenshots of the ready,
recording and review states, the capabilities JSON, the installed identity, and each
clip's motion score next to a static control from the same desktop. `putgd-record
--motion` is that static-control comparison only; it reports a clip-wide average and
can pass with the cut still in the clip.

**Review exports.** The export is checked as frames and sound, not by one score:

- The recorded pattern is **continuous motion** with content that identifies its moment
  (a frame counter or a timecode in the picture, and for MP4 and WebM a distinct tone in
  the part to be cut), and a cut spans part of it. The strict counter check needs that
  continuous motion; on a still or stepped pattern it proves nothing.
- Decode the exported file with a decoder that reads that format, frame by frame. For
  WebP that must be one that reads animated WebP (Pillow does; some FFmpeg `webp`
  decoders read still images only and fail every packet).
- At each join, the last frame before it and the first frame after it show the kept
  neighbours, and no counter value from inside the cut appears anywhere. The one allowed
  exception is a seam that intentionally opens on a **held picture from a cut**: where
  frames are far apart, a span that starts in a gap opens on the picture on screen at its
  start, which may come from inside the cut. Confirm from the working clip's packet
  times that the seam really lies in a gap before accepting a counter value there. A GIF
  or WebP samples at no more than 15 fps, so neighbouring pictures can merge; compare the
  nearest sampled frame.
- A cover's area is covered in every frame whose display interval overlaps the cover, or
  whose picture was captured under it (one rule, including a picture held into a kept span
  from a cover inside a cut or outside the trim), and uncovered in frames that neither
  overlap nor were captured under it. **Judge each tick by the picture it actually shows:**
  require the cover on every tick that shows a picture whose source display interval
  (its stored time to the next stored time) overlaps a cover, even when that picture's
  capture time and its exported interval lie outside the cover. The exception: where the
  exporter moves a later picture onto a span's last tick, judge that tick by that later
  picture. Allow these extra covered frames, which are not failures: a picture covered for
  its display interval stays covered for as long as it is shown, up to the next shown
  picture (there is no one-frame cap), and a capture time within the container's timestamp
  tolerance of a cover's bound counts as inside. **GIF:** times are centiseconds, so within
  a kept span require the cover wherever the ideal **or** the centisecond-rounded display
  interval overlaps it (a 66.667 ms frame stored as 70 ms is covered for both). **GIF
  allowance at a cut seam:** across a cut seam on a 66.667 ms tick the previous GIF picture
  can stay visible until 70 ms, uncovered by a cover that starts in the next span; it was
  captured before the cover, in the earlier span, so it shows nothing covered, and it
  passes. Nothing else passes just because it was captured before the cover began.
- Audio, for **MP4 and WebM with audio only** (GIF and WebP are always silent, so no
  tone check applies to them): the kept tone is present, no cut tone is heard beyond the
  allowance below, and there is no click at the join. **Audio exception:** when the source
  audio has a millisecond timestamp gap, up to about 1 ms of audio near a cut edge can
  remain, attenuated by the 4 ms fade with no guarantee of silence; a residue that short at
  the seam passes, a longer one fails.
- The decoded duration is compared with the expected number of output ticks within the
  container's timestamp precision (a GIF stores centiseconds, a Matroska file
  milliseconds). For an edit on the frame grid that is the review clock's kept time rounded
  to a tick; a GIF or WebP is
  capped at whole frames of kept time, except that the whole export keeps one tick, so an
  animation with less than one frame's worth of kept time lasts one frame, and a GIF's
  centisecond timestamps can extend it (one 15 fps tick of 66.667 ms can be stored as
  70 ms). A span of less than one frame can have zero ticks.
- Fold the window below 1180×720 and use the **Edits** overlay.

| Package | Desktop/session | What the row must show |
| --- | --- | --- |
| Ubuntu 24.04 DEB | Mint 22.3 Cinnamon/X11 | `ximagesrc` capture with the distro encoders |
| Ubuntu 26.04 DEB | Kubuntu 26.04 Plasma/X11 | `ximagesrc` capture; VA-API live encoding |
| Ubuntu 26.04 DEB | Ubuntu 26.04 and 26.10 GNOME/Wayland, Kubuntu 26.04 and 26.10 Plasma/Wayland | Mutter and KWin native streams from the installed helper; the portal path |
| Debian 13 DEB (`putgd-VERSION-debian13-x86_64.deb`) | Debian 13 Plasma/Wayland | `kde-screencast` from the installed `putgd-record.desktop`; the portal path |
| Fedora 44 RPM | Fedora 44 GNOME/Wayland | `mutter-screencast` and the portal; explicit Cisco OpenH264 installation (the one-line installer performs it when the repo is enabled); the actionable `h264_encoder_unusable` message with the `noopenh264` placeholder. Recommends alone do not replace that conflicting placeholder |
| AppImage | Kubuntu, Debian and Fedora 44 as above | every plugin loaded from the image; identify GPU encoding or bundled x264 software fallback; AppRun's KWin entry giving `kde-screencast` on Plasma/Wayland and removed on exit |

Ubuntu and Kubuntu 26.10 use the 26.04 DEB. The Ubuntu 24.04 and
26.04 DEBs require FFmpeg 6.1 and 8.0 sonames (`libavcodec60`, `libavcodec62`),
and Debian 13 ships 7.1, so Debian rows install the release `debian13` DEB, built
in a Debian 13 container against `libavcodec61` (issue #85).

## Scrolling capture rows

Scrolling capture (#1376, rebuilt in #1515, [design](https://github.com/putgd/put.gd-desktop/blob/nightly/docs/design/scroll-capture.md)) is accepted on
every adapter, from the release packages, on the exact build. Auto-scroll sends real wheel events,
so target only a window opened for this check. For “You scroll”, use an independent
input source confined to the disposable desktop, turning the wheel at a
person's pace (bursts, pauses, one way back up), never put.gd. A wrong place looks like a valid
image, so every case decodes the page: a ruler of 40 px rows, each painted with its index as a bar
code and as text, in a window the test opened, in Firefox or Chromium, and in a Qt and a GTK 4
application. Use synthetic copies of page layouts and compare against the browser's
own full-page picture in 64-row bands,
leaving out what the page pins. A capture that reaches the end of the page must show every row once, in order, at the expected
height; a row that ends earlier (the cap, Done halfway, Cancel) passes as its own **Passes when**
says. No PNG has a cursor, ring, bar or notification pixel.

Cover Mint Cinnamon/X11 (Ubuntu 24.04 DEB), Fedora 44 GNOME 50 Wayland (RPM,
packaged extension, 100% and 125% scale separately), Debian 13 Plasma (DEB and
AppImage with `org_kde_kwin_fake_input`), Plasma 6.8+ (AppImage), Fedora 45
Budgie (AppImage) and Omarchy Hyprland (AppImage and Arch package).

| Case | Passes when |
| --- | --- |
| You scroll the fixture window to its end, then Done | exact, `done`, `scrolledBy: user`; the X server or compositor saw no event from put.gd |
| Auto-scroll the fixture window, left alone | exact, `end_of_content`, finished by itself |
| Fixture window with sticky header and footer, both drivers | header once, footer once, body exact |
| You scroll down, back up past the start, down again | the image grows at both ends, every row once |
| The same ruler page in Firefox and in Chromium, both drivers | every row once, in order |
| A Qt and a GTK 4 text view of 1,500 numbered lines, wide and narrow | 1,500 distinct bands at one pitch |
| Auto-scroll from halfway down with scroll to the top first on | row 0 first, every row once, `end_of_content` |
| Auto-scroll on mid-capture, then the mouse moved, then Auto-scroll again | one exact image, `scrolledBy: both`; nothing injected from the first motion until Auto-scroll |
| Lost while the user scrolls, then found again, once and several times | `foundAgain` in helper, CLI and MCP results; History note and `scroll_found_again` notice (or existing warning), correct count, unchanged `endReason` and `truncated`; repeated rows without a hint stay lost until the place is proved |
| An image that does not match the page at the end or on the way back (the ruler of #2828, the page of #2819), or a step past the screen joined at a look-alike (#3006, only some of them) | `mismatched` above 0 in helper, CLI and MCP results; History note and `scroll_mismatch` notice; the image is kept and uploaded, `endReason` and `truncated` unchanged. Good captures of synthetic pages scrolled down, up and down again: 0 |
| One step down on a page where a piece of the first screen appears again at the bottom of the second (#2804, most of them) | the image as before, possibly reversed; `orderUnsure` above 0 in helper, CLI and MCP results; History note and `scroll_wrong_order` notice; `endReason` and `truncated` unchanged. A page without such a piece: 0 |
| A jump past the screen with the scrollbar, then back | **Lost the page**, then found again; the image exact |
| Auto-scroll on a page that rearranges itself (a GitHub pull request in Chrome) | **Auto-scroll lost the page**; scrolled back, **Found the page again**; **Auto-scroll** carries on |
| Auto-scroll in Chrome on a long page (Python's `stdtypes`, dark) | no cell of the image left unwritten (pure black on the 8-column grid) |
| Page taller than the cap | exact prefix at the cap height, `height_cap`, the warning shown and uploaded |
| The next capture right after the cap warning or an upload notice | exact: no put.gd notification in the image |
| Done halfway, in each state of the bar | exact prefix, `done` (`lost_track` when lost), uploaded |
| Cancel in each state | no history row, no staging files |
| A region that fills the screen | the bar inside its corner, Done and Cancel work, no bar pixel in the image |
| Done by the `scroll` hotkey (all desktops) and by Esc (X11) | the image kept; the bar named the key |
| Fractional scale, where the desktop has one | every row once, in order, seams at most one pixel |
| Agent-only run through MCP, both drivers | the same result with no pointer or keyboard from the driver; the PNG found by the returned SHA-256 |
| The hotkey and a real drag | the bar and ring visible beside the rectangle, an exact PNG |
| GNOME with version 25 loaded and version 28 installed | The tray and an assigned `scroll` hotkey start scrolling capture. An assigned `scrolledit` hotkey reports `helper_outdated` until the next session start |
| Synthetic replicas of web pages in Firefox and Chromium (search results, the user guide, an encyclopedia article, a documentation page, a long pull request, a reference page longer than the cap, a news front page and a long thread, a question page, an article with a cookie banner), both drivers | every page under the cap whole, with pinned parts once and the bands equal to the browser's own picture outside them; a page over the cap `height_cap` with an exact prefix; never a wrong row ([known limits](https://github.com/putgd/put.gd-desktop/blob/nightly/docs/design/scroll-capture.md#known-limits)) |
| Memory | the resident is back under the idle target after the work drains |

Hyprland shows the pointer in every frame, and Omarchy keeps closed notification cards on
screen: both are why those two cases exist.

## Text recognition and QR code rows

Exercise the [recognition pipeline](https://github.com/putgd/put.gd-desktop/blob/nightly/docs/design/text-recognition.md) on each relevant
package and desktop, including Budgie and Hyprland. On GNOME/X11 and Plasma/X11
check the hotkey, independent paste and helper exit. Score the fixed synthetic corpus
with reference transcripts separately for each shipped engine and data build, including
the AppImage. Treat all recognized text and decoded payloads as untrusted data.

| Case | Passes when |
| --- | --- |
| Every desktop, through the real hotkey, tray entry and window button | The selector opens, and an independent second application pastes the text |
| Text bars, per engine build and per target class, never pooled | Median character error rate at most 2 percent for body text of 11 px and larger and at most 5 percent for smaller interface text, after NFC and collapsed whitespace, case-sensitively. URLs and email addresses of 11 px and larger match exactly at least 90 percent of the time. A second language (German, from the distribution's package) meets the body bar on one engine build |
| Hidden and hostile content | Near-white text on white and 3 px glyphs are not copied. Control, bidirectional-override and zero-width characters are removed. A small code inside a page image is read |
| Limits and bands | A 24-megapixel image, the same with three languages loaded, a very wide image, an image over the limit, a dense image with no blank row at any cut (no line lost or doubled), a tall two-column page (one column at a time at 4 megapixels or more) and a code larger than a band, with `truncated` true where the time budget stops it |
| Quick redact | A synthetic page of fake emails, phone numbers, addresses, card numbers and tokens at 11 px and larger in four fonts, light and dark: every item is covered (all 17 items on each of the 24 pages and 30 of 30 hashes in #1463's measurement). A page of ordinary prose and a page of code with no item of any category: at most one redaction each. A page of hashes: each is redacted. The exported PNG holds no original pixel under a mark |
| Quick redact, names and patterns (#1618) | Use invented account and path labels in a terminal, file manager and browser. Check exact matches, near misses, three saved words, two patterns and a wrapped line. Move a suggestion, delete, rerun, undo and remove suggestions while retaining manual marks. No covered source pixels survive export and no words or patterns enter diagnostics. |
| Quick redact, pattern child (#1618) | A runaway pattern (`(?:(?=.*+)){3000}\w{12}` and `(?:(?=.*+).)+\d`, and `(a+)+$`) on a synthetic page is skipped and named ("Pattern N didn't finish and was skipped.") with the email, the saved word and the other patterns' marks all landing, and the matcher answers within its budget plus 1 s. PCRE2's own limit can end `(a+)+$` well before the deadline. Closing the editor while a pattern runs leaves no `putgd-ui --match-patterns` process behind (checked with `ps` after the editor ends), and the resident and the editor exit normally. A Quick redact with no patterns (every kind but `list`, `list` with words only, or no list) starts no child at all (no `--match-patterns` process at any moment). A drag started during Quick redact makes the marks wait for the drag to end, up to 20 s from the start of Quick redact, and count as their own undo step; a drag still active then makes the command answer `editor_busy` and add nothing; starting Quick redact mid-drag answers `editor_busy` at once; and an agent's `editor.apply` or `editor.view` edit during a drag answers `editor_busy`. A slow account lookup (more than 1 s) lets the other categories run and says "My username and name was not checked: the account lookup did not answer in time." with `nameUnchecked: true` |
| Editor privacy | A word under a Redact mark added, moved or restored by redo after recognition cannot be selected, copied or returned by `editor.inspect`, and a late result for an old revision is rejected |
| Codes | QR from 3 px per module to full screen, light and dark, versions 1 to 10 and one version 40, rotated, on a busy background, several in one region. Micro QR, Data Matrix and Aztec. URL, Wi-Fi, contact, plain and binary payloads. Show QR code and its saved PNG are read back by two independent decoders (ZXing's and zbar's command-line tools) for a short link, a long presigned link and the longest allowed link |
| Privacy | With debug logging on, canary strings recognized in a capture appear nowhere in the journal, the History database, logs, notifications, UI checkpoints, a diagnostics package or any file under `/tmp` and the runtime directory, and pixels of a screen capture appear in no file either. A completed text operation leaves no journal row |
| Clipboard | A user copy made during recognition is not overwritten. A pending upload link does not overwrite the text. A later explicit copy supersedes it. `copy: false` leaves the clipboard alone. Multi-line Unicode text pastes intact, PRIMARY is untouched, and the text still pastes after the editor closes, after the resident quits (through the clipboard keeper on Budgie and Hyprland) and after an AppImage is unmounted |
| Helper failures | Crash, hang past the deadline, each resource limit reached, cancel, wrong build, wrong protocol, corrupt or missing data, confinement refused and the parent killed mid-job each end in the fixed error, with the exact child and any thread of it gone and no recognized text or screen pixels on disk |
| Confinement | From a test build of the helper, opening a socket, executing a program, starting a child process, writing a file in the home directory, reading a file outside the allowed directories and reading another process's memory each fail, on a first recognition and on later bands, with the distribution's OpenMP build. The Landlock ABI is recorded for every target |
| Unavailable paths | Helper or data missing. GNOME extension version 22 loaded with 23 installed. Each source on each desktop against that adapter's capability report. A History item with no local copy |
| Packages | A clean install of each target with recommended and weak dependencies off still has the engine and English data. An upgrade from the previous nightly through the signed apt, dnf and pacman repositories. A rebuild from the extracted source archive. The recording Recommends are unchanged. The native audit and the AppImage audit cover the helper and the vendored generator's notice |
| Window sizes | The command band at the compact width (1060 × 680) and at enlarged text, in the UI catalog and on one desktop |
| Memory | The resident's `/proc/<pid>/maps` after 20 `text.recognize` single-output jobs, 5 driven region actions and a 180 second wait holds none of the idle forbidden libraries, Tesseract, Leptonica, ZXing-cpp, libcurl or libarchive (`libgomp` is allowed). Idle RSS and PSS stay under the 40 MiB target. The result cache grows the resident by under 8 MiB after 60 seconds and is gone after 120. The helper's peak stays within its budget of 320 MiB with English data plus the trimmed size of any other language's data (384 MiB at most), including a dense 24-megapixel input and three languages |
| Latency | Measure selection to clipboard acknowledgement over 30 runs on Mint per format and 5 elsewhere. Separate spawn, engine start, recognition and copy. Record times without a latency gate. |

## Agent and editor checks

Repeat representative cases through the GUI, session method, CLI and MCP. Keep each
route distinct. Start with a fresh agent and the published instructions. Exercise local
save, recovery after invalid configuration, upload, independent paste, History and
guarded deletion, including an unknown outcome. Match operation and artifact identities.
An API success cannot prove a visible control worked.

Check the editor on actual compositor frames. Use synthetic text and an image with
known pixel values. Exercise selection, drawing, blur, opaque redaction, undo, redo,
copy and explicit upload. Independently decode the saved, pasted and uploaded images.
Check the redacted area and unaffected pixels. Verify cancellation stores nothing,
a retry sends only edited bytes, and interruption cannot publish without confirmation.
Compare compact and enlarged layouts and exercise keyboard navigation.

## AppImage full-acceptance profile

Run the exact AppImage on Fedora 44 GNOME 50, Debian 13 Plasma 6.3, Kubuntu 26.04
Plasma 6.6, Ubuntu 26.04 GNOME and Aurora 45 on Wayland, plus Mint 22.3 Cinnamon
on X11. Stage the matching GNOME extension. Use an isolated home including its data
directory, since AppRun registers KWin permissions and icons there. Use the loopback
S3 fixture except for separately authorized live cases.

- **A. Identity:** the AppImage is downloaded from its GitHub release.
  - Its SHA-256 matches `SHA256SUMS`, and `--version-json` reports the release tag.
  - `--appimage-updateinformation` is `zsync|https://app.put.gd/dl/nightly/appimage.zsync` (stable releases: the stable channel).
  - The image root holds exactly one desktop entry, `putgd.desktop`, without `NoDisplay`.
  - Record the OS, desktop and compositor versions, the observed session protocol and the Qt platform plugin each put.gd process loads.
- **B. Start:** the AppImage starts from a terminal or the file manager with FUSE, with no extra installs on Aurora.
  - The resident, `putgd-ui` and `session.sock` are up, and `putgd-ui` uses the native platform on Wayland.
  - The tray icon is present, and its menu opens with a real click.
  - The put.gd icon shows in the title bar (where the window decoration draws app icons) and in the task switcher.
- **C. Idle memory:** after a 180 s idle window, the resident's RSS and PSS are under the 40 MiB budget.
  - Use a fresh private resident without forced accessibility. Record RSS, PSS, USS, library mappings, load and image page release. Repeat an over-budget run under quieter conditions if load reached available CPU capacity. A forbidden mapping fails even under load.
  - The resident unmaps its clean library pages about 32 s after going quiet, except for segments holding a private or swapped page, or when `/proc/self/pagemap` is unreadable ([architecture](https://github.com/putgd/put.gd-desktop/blob/nightly/docs/design/architecture.md)). So the window's RSS normally leaves them out and a growth in shared libraries barely moves it. The library list catches a forbidden library that gets mapped; growth inside a library that is already allowed can go unseen.
  - No GTK, KDE platform theme, `libssl` or `libQt6Network` is mapped in the resident.
    `libcrypto` is not on the list, but the bundled Qt does not link it, so a `libcrypto` mapping in the
    AppImage resident is still recorded as a finding. (The Fedora native package maps it through the
    distro's `libQt6Core`; see the native profile's C and [#1171](https://github.com/putgd/put.gd-desktop/issues/1171).)
- **D. Capture:** region, window and desktop captures each produce a PNG with a history entry.
  - **Edit & upload:** a blur and a solid redaction, checked in the uploaded pixels, then Upload.
  - **Save a copy…** opens the desktop's portal chooser (the themed fallback only where no portal FileChooser exists), and the saved file exists.
  - The link is copied according to the clipboard setting: each link on every desktop, plus the list behaviour on at least one.
- **E. Recording:** a moving pattern, recorded through the production path: prepare, start, pause, resume, stop.
  - In the Review window ([layout and rules](https://github.com/putgd/put.gd-desktop/blob/nightly/docs/design/recording/overlay-and-review.md#review-window)): a trim, a cut over identifiable content, a redaction over a time selection, and undo and redo of each. Fold the window below 1180×720 and use the **Edits** overlay.
  - Export MP4, WebM, GIF and WebP and save one copy through the chooser; check each export by the **Review exports** list under [Screen recording rows](#screen-recording-rows): frames at the join, covered frames, audio and expected duration.
  - Each clip's motion score is compared with a static control recorded on the same desktop (the only use of `--motion`).
  - Record the live encoder (VA-API or the bundled x264).
  - On Plasma Wayland, AppRun's KWin entry gives `kde-screencast`, and the entry is removed on exit.
- **F. Notifications:** the link-ready notification appears, and a real click on it opens the link in the desktop's real default browser, which loads the image.
  - For the live case use [isolated S3](live-s3.md) and a temporary default browser profile. Delete only the run's object and verify removal.
  - Keep only private synthetic frames. Withhold the frame if the address could disclose access. A recorded `x-scheme-handler/https` handler (#326's recorder) stays as a supporting check of the opener's environment.
- **G. History:** entries show with previews, including a video poster, and **Copy image** puts the same pixels on the clipboard.
  - **Delete from destination…** removes the uploaded object from the fixture, and the row shows "Deleted from destination". The local file is kept by design.
- **H. Settings:** a theme switch (System, Dark, Light) repaints the open window live.
  - **Updates** shows **Channel** on the build's own channel (*Stable* and *Nightly* are the only choices since #344), with a status from the live app.put.gd feed.
  - **Check now** works, and the nightly channel shows no notification.
- **I. Start at login.** Enable startup. Verify the desktop starts the exact AppImage in a fresh session.
- **J. Update check:** `appimageupdatetool --check-for-update` against the published zsync gives the correct answer for the feed at that moment. The full N→N+1 update is #296's check.
- **K. Clean exit and cleanup:** quit from the tray, and nothing of put.gd keeps running.
  - The AppImage, the `putgd-appimage-*` and icon entries, the autostart entry, the profile and the caches are removed.

Evidence per desktop:
- a desktops × A–K results table including blocked checks, with versions, memory numbers, encoders and motion scores;
- annotated full-desktop pictures of the tray menu, Settings, a capture in the editor, the Review window, the native **Save a copy…** chooser and the link-ready notification;
- every frame checked before it is kept.

## Linux update profile (U1–U16)

One pass proves that every Linux install format updates from one published nightly to the next,
through every route a user would take. The pass uses two consecutive published nightlies, N and N+1, as
CI and the signer published them. Neither is rebuilt.

The same rules as the AppImage profile apply:
- every item is evidenced on every desktop where it applies;
- a failed item is a finding with its own labelled issue, and the pass reports it as a fail;
- report every unrun item with its reason.

Use the published channels read-only. Label older and newer stable releases S1 and S2,
and the next distinct stable release S3. Never rewrite feeds, keys or release files.

**Inputs:**
- **N and N+1:** the published GitHub releases, each checked against its `SHA256SUMS`. Both must contain
  every change the pass accepts, and N+1 must be the newest nightly while the desktops run.

| Item | Fedora 44 GNOME | Debian 13 Plasma | Kubuntu 26.04 Plasma | Mint 22.3 Cinnamon | Ubuntu 26.04 GNOME | Aurora |
| --- | --- | --- | --- | --- | --- | --- |
| U2–U5 package updates | RPM, dnf | DEB `debian13`, apt | DEB `ubuntu26.04`, apt | DEB `ubuntu24.04`, apt | DEB `ubuntu26.04`, apt | n/a (no DEB or RPM) |
| U3 GUI updater | GNOME Software | GNOME Software (the installed updater; Discover isn't installed) | Discover | Update Manager | Software Updater (or GNOME Software if installed) | n/a |
| U6 DEB/RPM channel | live | live | live | live | live | n/a |
| U7, U8, U11 AppImage updates | yes | yes | yes | yes | yes | yes |
| U9 Gear Lever, AppImageLauncher | | | | | both | Gear Lever |
| U10 AppImage channel | live | | | live | | |
| U12 refusals | all | restart pending, folder not writable | restart pending, folder not writable | all | | |
| U13 discovery | GNOME Software | GNOME Software | Discover | Software Manager | | |
| U14 notifications | nightly, stable | nightly | nightly | nightly, stable | nightly | nightly |
| U15 idle RSS | yes | yes | yes | yes | yes | yes |

Scope updates to put.gd alone. Use an isolated browser profile and a test handler for
links. Block if the environment cannot confine a transaction or needs personal input.

Each resident runs with private `XDG_CONFIG_HOME`,
`XDG_STATE_HOME`, `XDG_CACHE_HOME` and runtime directory unless the item tests the default profile
(U5, U11).

- **U1. Live infrastructure agrees.** Check this when N+1 is published, before the desktops start, and
  again at the end:
  - `app.put.gd` and `pkg.put.gd` `update/v1/nightly.json` name N+1, and the `.minisig` verifies with the
    nightly key, with the trusted comment naming N+1. `stable.json` verifies too and names the real stable
    release, or `release: null`.
  - `/dl/nightly/<target>` resolves to N+1's asset for `appimage`, `appimage.zsync`, `ubuntu24.04`,
    `ubuntu26.04`, `debian13`, `fedora44` and `fedora45`.
  - The `pkg.put.gd/releases/<tag>/` mirror holds the AppImage, its `.zsync`, `SHA256SUMS` and
    `SHA256SUMS.minisig`, with the same SHA-256 as the GitHub release. The `.zsync` names the mirror's
    image and its SHA-1.
  - Each apt suite's `InRelease` verifies with the nightly key, and its `Packages` lists N+1 with the
    release's SHA-256. dnf's `repomd.xml` signature verifies, and `primary` lists N+1 with that SHA-256.
  - The DEP-11 and dnf AppStream catalogs name N+1.
  - Every mismatch is a finding.
- **U2. apt and dnf.** On a desktop without put.gd, install N from its release file (`apt install ./…deb`,
  `dnf install ./…rpm`), the documented way a user starts. Check the repository file it adds.
  - Then upgrade it to N+1 with `sudo apt update && sudo apt install --only-upgrade putgd`, or
    `sudo dnf upgrade --refresh putgd`.
  - apt and dnf verify the signature. N+1 installs with no conffile prompt, and the repository file is
    unchanged.
- **U3. The desktop's GUI updater.** With N installed again, the updater lists put.gd N → N+1 (picture),
  then installs it with only put.gd selected. Record any limitation. A PackageKit
  update alone proves only the backend.
- **U4. Settings on a repository install.** On N, before the upgrade:
  - Settings → Updates shows Channel *Nightly*, read-only, set by the repository file. **Check now**
    finds N+1 "from put.gd's nightly repository".
  - **Open software updates** opens the U3 updater, shown by a real click. Where none is installed, the
    message gives the command.
  - There's no **Download and install** and no notification ("doesn't nag"). After the upgrade and a
    restart of put.gd, Settings says *Up to date*.
- **U5. An upgrade keeps settings and history.** Use put.gd's default profile, with the resident running
  through the upgrade, as a user has it:
  - Beforehand, change settings (theme, clipboard, a destination) and make history: two captures, one
    uploaded to the [isolated live destination](live-s3.md) if authorized.
  - After the upgrade, put.gd restarts, or it's started again. `config.json` is byte-identical, or differs
    only by a documented migration. The history entries, previews and links are all there.
  - A real click on the uploaded entry's link opens it in the desktop's real default browser, as in
    profile item F above.
  - The object is then removed with **Delete from destination**, and the prefix is listed empty.
- **U6. DEB/RPM channel switch** ([package-repositories.md](https://github.com/putgd/put.gd-desktop/blob/nightly/docs/release/package-repositories.md#switching-channels)).
  Use the commands Settings → **Other channel** copies, run as given (`apt-get -y` only in place of the
  prompt):
  - **Live:** move N+1 to stable. While stable has no release, the stable suite is empty: the last
    command installs nothing, the nightly stays and Settings says so. Move back to nightly: no conffile
    prompt, and the file equals `putgd-nightly.*`. Then N → N+1 updates through the nightly suite
    as in U2.
  - Check a populated stable channel including downgrade, subsequent upgrade and return to nightly.
- **U7. AppImage in-app update N → N+1**, through Settings → **Download and install** with a real click
  on at least one desktop, and `update.install` elsewhere. Each leg starts from N: when both run on one
  desktop, run the fallback leg from a fresh copy of N, started with a fresh private state directory;
  otherwise the first leg's update stops it before it reaches the Range request.
  - **zsync:** put.gd's own client, with no `appimageupdatetool` installed. The mirror's `.zsync` is
    used, `install.result.zsync.used` is true and `downloadedBytes` is a small part of the image.
  - **The fallback, forced once per desktop:** `PUTGD_UPDATE_MIRROR_URL` at a loopback stand-in that
    serves N+1's authentic `SHA256SUMS.minisig`, the matching `.zsync` and the full AppImage, and
    answers the image's Range GET with HTTP 200 and the whole file. The verified full download is
    then taken and `zsync.fallbackReason` is `range_refused`. Without the real signature and
    `.zsync` the install stops earlier or falls back for another reason.
  - The new image is on the same path, with its mode kept. **Restart put.gd** runs N+1, and the hidden
    backup is gone after that first start.
  - **One runtime, one mount after restart (#1165):** record the old runtime PID, its
    `/tmp/.mount_put.gd*` mount and the resident's inherited mount descriptor before restarting.
    After N+1 starts, exactly one AppImage runtime and one FUSE mount remain for this isolated
    installation. The old runtime has exited and its mount is absent from `/proc/self/mountinfo`.
    If the old mount is still listed, capture `fuser -vm` on that mount as failure evidence.
    Save before/after process, mount and fd listings with both images' hashes and build identities.
- **U8. appimageupdatetool** (continuous build, digest recorded) on N: `--check-for-update` says yes, and
  the update writes N+1 beside N, which matches `SHA256SUMS`. On Fedora this needs
  `SSL_CERT_FILE=/etc/pki/ca-trust/extracted/pem/tls-ca-bundle.pem` ([#297](https://github.com/putgd/put.gd-desktop/issues/297)).
- **U9. Gear Lever and AppImageLauncher** (as in [#412](https://github.com/putgd/put.gd-evidence/blob/874703b35562c732268c6fe0bc9b42614ffda928/records/2026-10-22-appimage-integrators-412/README.md)):
  - Each integrates N. Then put.gd's in-app update N → N+1 runs from the integrator's menu entry.
  - The entry and the record still start N+1, with no second entry and no adopted backup.
  - Each tool's own check then reports no update. Gear Lever's own **Update** on a second copy of N goes
    to N+1 too.
- **U10. AppImage channel switch.** Check that an older stable needs `allowOlder`, a newer
  stable upgrades normally and switching back to nightly works. Reject tampering in a private fixture.
- **U11. Start at login after an update.** Enable startup on N, update without restarting
  and check a fresh session starts N+1 from the same folder. Repeat with appimageupdatetool.
- **U12. Refusals.** Each reason is shown in Settings and in `update.status`, and the image is unchanged:
  - the AppImage's folder isn't writable;
  - the file belongs to another user;
  - no room for a second copy (a small tmpfs);
  - an upload is running (`update_install_busy`);
  - an installed update still waits for its restart;
  - a DEB or RPM build (`not_appimage`);
  - a tampered image, an unsigned `SHA256SUMS` and a rewritten `SHA256SUMS` (loopback copy of N+1).
- **U13. Discovery** ([#314](https://github.com/putgd/put.gd-desktop/issues/314)). With put.gd not
  installed, add only the live nightly repository file and its key. These are the bytes the DEB or RPM
  would install, taken from N+1's package without installing it.
  - The software centre's search finds put.gd, with name, icon and summary (Mint: "Putgd", from apt;
    [#430](https://github.com/putgd/put.gd-desktop/issues/430)).
  - Installing it from there installs N+1. A later remove leaves the system as before.
- **U14. Notifications, each checked against its feed at that moment** (a `dbus-monitor` log of
  `org.freedesktop.Notifications` beside the picture):
  - **Nightly never:** an AppImage and a repository DEB/RPM on N, against the live feed naming N+1,
    through **Check now** and a scheduled check (5–15 min after start). There is no notification,
    and the tray entry follows [updates.md](https://github.com/putgd/put.gd-desktop/blob/nightly/docs/design/updates.md#who-is-told).
  - **Stable once per version**: S1 against a stable feed naming S2 gives
    exactly one notification. A restart and **Check now** don't repeat it, and S3 gives one more.
  - A real click on the notification opens the release notes in the real default browser.
  - A stable DEB from the repository never notifies.
- **U15. Idle RSS.** The resident on N+1 after each desktop's updates, quiet container, `--background`, 30 s
  settle, then RSS every second for 180 s. The median, Pss and the mapped TLS/network libraries are
  recorded, compared with N on the same desktop. Both stay under the 40 MiB budget.
- **U16. Cleanup.** Remove put.gd, the repository files and keys the pass added, the AppImages, profiles,
  autostart entries and owned test objects. Restore the browser handler. Verify cleanup.

**Evidence:**
- **Pictures:** one annotated full-desktop picture per desktop per route, whose footer names the build
  (version and commit). Check every frame for privacy.
- **A results table:** desktops × U1–U16, with versions, methods, timings and RSS. Every cell names its build
  (version and commit), profile and run name, so later passes can cite a result instead of repeating it.
- Keep the private logs and both receipts (`$OUT/runs/*/run.json` and
  `$OUT/runs/*/results.json`) with the harness revision that supplied the
  [drivers](../../tools/lab/).

## Native package full-acceptance profile

Use the exact candidate on every applicable desktop. Check the AppImage items in their
native form and the additional package lifecycle below. Steps that require already
published feeds are separate update evidence. Until publication, check the draft files
directly for fresh install, upgrade from the last published build and removal. Never
substitute a nightly for a stable asset or claim an unpublished feed worked.

| Desktop | Package |
| --- | --- |
| Linux Mint 22.3 Cinnamon X11 | `ubuntu24.04` DEB |
| Kubuntu 26.04 Plasma 6.6 Wayland | `ubuntu26.04` DEB |
| Kubuntu 26.10 Plasma 6.7 Wayland | `ubuntu26.04` DEB |
| Ubuntu 26.10 GNOME 51 Wayland | `ubuntu26.04` DEB, with the package's `putgd@put.gd` extension |
| Ubuntu 26.04 GNOME 50 Wayland | `ubuntu26.04` DEB, with the package's `putgd@put.gd` extension |
| Debian 13 Plasma 6.3 Wayland | `debian13` DEB |
| Fedora 44 GNOME 50 Wayland | `fedora44` RPM, with the package's `putgd@put.gd` extension |

**Inputs:**
- **The accepted nightly:** the exact `vYY.MDD.N-nightly` release the coordinator names (calendar versions, [#373](https://github.com/putgd/put.gd-desktop/issues/373)). Every asset is checked against the release's `SHA256SUMS`, and the `pkg.put.gd/releases/<tag>/SHA256SUMS` mirror copy against its `.minisig` and the nightly minisign key. The apt suites and the dnf repository carry only the newest nightly, so the items that install through pkg.put.gd (L and M2) run while the accepted nightly is still the newest. If a newer nightly is published mid-pass, those items stop, and the coordinator either names the newer nightly or approves rerunning them.
- **The schema-5 build:** `v0.1.1-dev.133.20261013004314+gb0ed0461c600` (`b0ed0461`), the last published build with history `user_version=5`. Every later build writes 7. It has `ubuntu24.04` and `ubuntu26.04` DEBs, a `fedora44` RPM and an AppImage, but no `debian13` DEB. It also predates [#56](https://github.com/putgd/put.gd-desktop/issues/56): its config and data live in `~/.config/putgd/putgd/` and `~/.local/share/putgd/putgd/`, which the first newer start moves to `~/.config/putgd/` and `~/.local/share/putgd/`. So this upgrade runs both migrations.
- **The old-scheme nightly:** `v0.1.1-nightly.947`, the last nightly before calendar versions. It adds the same pkg.put.gd nightly repository as the CalVer packages.
- Use synthetic payloads and loopback storage except for an authorized live check.
  Use a fresh isolated default profile for lifecycle cases and separate private
  profiles elsewhere. Only change put.gd and its intended dependencies in the container.

### Accepted-build items (A–K)

Check the candidate’s own version and channel. Nightly examples below apply to published nightlies.

- **A. Identity:**
  - The installed version is the release's, as the package manager has it: `dpkg-query -W putgd` gives `YY.MDD.N~nightly`, and `rpm -q putgd` gives `putgd-YY.MDD.N~nightly-…fc44`. `YY.MDD` is the UTC date of the tag's commit, and `N` is the commit count.
  - `putgd --version-json` reports the tag and commit that `release-builds.json` names.
  - The package file in the apt or dnf cache has the `SHA256SUMS` digest, and `dpkg --verify putgd` or `rpm -V putgd` is clean.
  - The package installs these entries:
    - `putgd.desktop`, which shows in the menu, and `putgd-record.desktop`;
    - the hicolor icon and the AppStream metainfo (`appstreamcli validate` passes);
    - the repository file and key ([package-repositories.md](https://github.com/putgd/put.gd-desktop/blob/nightly/docs/release/package-repositories.md#what-the-packages-add));
    - on GNOME, the system extension `putgd@put.gd`.
  - Record the OS, desktop and compositor versions, the observed session protocol, and the Qt platform plugin each put.gd process loads.
- **B. Start:**
  - put.gd starts from the desktop's application menu with a real click: Cinnamon's menu, Kickoff, or the GNOME overview search. The resident, `putgd-ui` and `session.sock` are up, and `putgd-ui` uses the native platform on Wayland.
  - The tray icon is present, and its menu opens with a real click.
  - The put.gd icon shows in the menu, the title bar (where the decoration draws app icons) and the task switcher.
- **C. Idle memory:** after a 180 s idle window in a quiet container, the resident's RSS and PSS are under the 40 MiB budget.
  - Follow AppImage item C for the observation window and measurements.
  - Record what the resident maps: GTK, the KDE platform theme, `libssl` and `libQt6Network`, against the AppImage's C (none).
    `libcrypto` is expected on Fedora only: Fedora's distro `libQt6Core` links it directly, so every program
    on that Qt maps it ([#1171](https://github.com/putgd/put.gd-desktop/issues/1171)); it is not a
    finding there. The Debian and Ubuntu Qt do not link it, so a mapping on those packages is recorded.
  - Record the container load beside the numbers.
- **D. Capture:**
  - Region, window and desktop captures each produce a PNG with a history entry, through the desktop's native path:
    - X11 on Cinnamon;
    - KWin's ScreenShot2 on Plasma, authorized by the installed entry;
    - the packaged extension on GNOME.
  - **Edit & upload:** a blur and a solid redaction, checked in the uploaded pixels, then Upload.
  - **Save a copy…** opens the desktop's portal FileChooser ([file-dialogs.md](https://github.com/putgd/put.gd-desktop/blob/nightly/docs/design/file-dialogs.md)). The themed fallback is used only where no portal FileChooser exists. The saved file exists.
  - The link is copied according to the clipboard setting.
- **E. Recording:** the [recording row](#screen-recording-rows) for this package, with the distro's GStreamer and FFmpeg.
  - A moving pattern, recorded through the production path: prepare, start, pause, resume, stop.
  - In the Review window ([layout and rules](https://github.com/putgd/put.gd-desktop/blob/nightly/docs/design/recording/overlay-and-review.md#review-window)): a trim, a cut over identifiable content, a redaction over a time selection, and undo and redo of each. Fold the window below 1180×720 and use the **Edits** overlay.
  - Export MP4, WebM, GIF and WebP and save one copy through the chooser; check each export by the **Review exports** list under [Screen recording rows](#screen-recording-rows): frames at the join, covered frames, audio and expected duration.
  - Each clip's motion score is compared with a static control recorded on the same desktop (the only use of `--motion`).
  - Record the capture source (`ximagesrc`, `kde-screencast`, `mutter-screencast` or the portal) and the live encoder.
  - On Plasma Wayland, `kde-screencast` comes from the installed `putgd-record.desktop`.
  - Exercise Plasma X11 and Wayland separately. On Fedora 44 compare OpenH264 with the placeholder as in the recording rows.
- **F. Notification link.** Follow the AppImage notification check. Verify an unsigned GET returns the synthetic image and delete only the owned object.
- **G. History:**
  - Entries show with previews, including a video poster, and **Copy image** puts the same pixels on the clipboard.
  - **Delete from destination…** removes an uploaded object from the fixture, and the row shows "Deleted from destination". The local file is kept by design.
- **H. Settings:**
  - A theme switch (System, Dark, Light) repaints the open window live.
  - **Updates** shows **Channel** *Nightly*, read-only, "set by the repository file", with no **Download and install** ([#428](https://github.com/putgd/put.gd-desktop/pull/428)).
  - The **Other channel** commands, copied with a real click, match [package-repositories.md](https://github.com/putgd/put.gd-desktop/blob/nightly/docs/release/package-repositories.md#switching-channels) for this distro. They're compared as clipboard text, and not run; U6 runs them.
  - **Check now** gives a status from the live feed, and there's no notification.
  - **Open software updates** opens the desktop's own updater. Compare with U3.
- **I. Start at login:** turn on **Launch at login** on the default profile.
  - Record the managed entry at `$XDG_CONFIG_HOME/autostart/putgd.desktop` and the startup script at `$XDG_DATA_HOME/putgd/login/start.sh`. With default paths these live under `~/.config` and `~/.local/share`. Check that the entry runs the script through `/bin/sh` with `--background`, both files carry `X-putgd-Managed=true`, and their startup IDs match.
  - Verify desktop startup runs the installed executable in a fresh session.
- **J. Package manager view:**
  - `apt update` verifies the live `InRelease`, and `apt-cache policy putgd` shows the installed version as pkg.put.gd nightly's candidate. On Fedora, `dnf check-update putgd` verifies `repomd.xml` and lists nothing newer.
  - Settings says *Up to date*.
  - N → N+1 through the package manager is U2's, cited as above.
- **K. Clean exit:** quit from the tray, and no put.gd process keeps running: the resident, `putgd-ui`, `putgd-record`, the S3 worker or any other helper. The run's private profile is removed.

### Lifecycle items (L–R)

Use separate fresh profiles for each upgrade source. Repeat A–K after L. Verify companion
integration after upgrades. Check startup before and after removal. Run R separately.

- **L. Fresh install from live pkg.put.gd:**
  - The system starts clean: no `putgd` package, no repository file or key, and no default profile. Record each.
  - Add the live nightly repository file and key. These are the bytes the accepted package installs, taken from it with `dpkg-deb -x` or `rpm2cpio` without installing it.
  - Install with `sudo apt update && sudo apt install putgd`, or `sudo dnf install putgd`. apt or dnf verifies the live signature, and the package comes from pkg.put.gd's pool with the release's digest. There's no conffile prompt. Record the full transaction, including the Recommends on Fedora.
  - First run on the default profile, started from the menu:
    - the first-run setup appears, and a destination is added (the loopback fixture);
    - a region capture uploads and its link is copied.
  - The README's file route (`apt install ./putgd-….deb`) is item M's, for the older builds.
- **M1. Upgrade from the schema-5 build:**
  - Install dev.133 from its release file, on the default profile, and seed it through its own CLI (`action.invoke`, `setup.storeCredentials`, `delete.prepare`/`confirm`, `history.clear`):
    - a customized `config.json` (theme, clipboard mode, a fixture destination);
    - a keychain credential reference;
    - uploaded, failed (retained operation) and deleted-from-destination entries, and cleared entries;
    - local outputs.
  - Grow the history to 10,000 entries by copying those real rows with fresh ids; nothing else changes. dev.133 reopens it, and `history.list` gives a total of 10,000.
  - Record, before and after:
    - the `config.json` digest;
    - `user_version`;
    - row counts per upload, local and remote status;
    - the deletion journals;
    - the local output digests.
  - Upgrade to the accepted package with `apt install ./putgd-….deb` (dev.133 predates the repository) or `dnf upgrade ./putgd-….rpm`. Start it:
    - #56's move: `config.json` and `history.sqlite` are now in `~/.config/putgd/` and `~/.local/share/putgd/`, the `putgd/putgd` folders are gone, and the storage report says `migrated`;
    - `PRAGMA user_version` is 7 and `integrity_check` says `ok`.
  - Every row and count is preserved, and the deletion outcomes are in `item_state`. `config.json` is byte-identical, or differs only by a documented migration. The credential reference still resolves: **Test connection** passes against the fixture.
  - History opens, searches, copies a link and an image, and deletes one entry from the destination. Record the start time with 10,000 entries.
  - **Debian 13:** dev.133 has no `debian13` DEB, and its Ubuntu DEBs need FFmpeg sonames Debian 13 doesn't have. The seed is written by the dev.133 AppImage on the same default profile, which uses the same paths. Then the accepted `debian13` DEB is installed and does the migration.
  - **Mint, Kubuntu and Ubuntu:** if a dev.133 DEB no longer installs, the same AppImage seed is used, and the reason is written down.
- **M2. Upgrade from the old-scheme nightly through pkg.put.gd:**
  - Install `0.1.1-nightly.947` from its release file. It adds the nightly repository file; record its digest.
  - Populate the default profile: settings changes, a destination, two captures, one uploaded.
  - With the resident running, upgrade it as a user would: `sudo apt update && sudo apt install --only-upgrade putgd`, or `sudo dnf upgrade --refresh putgd`.
  - Check the version ordering (`dpkg --compare-versions 0.1.1~nightly.947 lt YY.MDD.N~nightly`, `rpmdev-vercmp`). The signature is verified, the accepted version installs with no conffile prompt, and the repository file is unchanged.
  - After put.gd restarts, `config.json` and the history are as before (both entries, previews, the link).
- **O. Companion:**
  - **GNOME** (Fedora 44 and Ubuntu): after M1 the running shell still has dev.133's extension (`version` 1; 947 and 1058 ship 2, so M2 can't show it).
    - `capabilities` reports `helper.outdated: true` with both versions, screenshots keep working, and an interactive region recording is refused with `helper_outdated` and its message ([gnome.md](https://github.com/putgd/put.gd-desktop/blob/nightly/docs/desktops/gnome.md)). Verify recovery in a fresh desktop session.
    - `gnome-extensions disable putgd@put.gd` gives the documented message, and `enable` restores capture.
    - After item P, the extension is gone at the next session start. `enabled-extensions` is restored to its value before the pass.
  - **Plasma** (Kubuntu and Debian):
    - The installed `putgd.desktop` and `putgd-record.desktop` authorize KWin's ScreenShot2 and screencast: capture and recording work with no prompt.
    - After item P they're gone, and `kbuildsycoca6` no longer lists them.
  - **Cinnamon** (Mint): the package ships no applet. Record that it has none, and check the tray only.
- **P. Removal, then a fresh session:** with **Launch at login** on (from item I):
  - `sudo apt remove putgd`:
    - the package files are gone (compared with `dpkg -L` before);
    - the conffile `putgd.sources` stays (record it);
    - a resident that was running keeps running from its deleted executable until it quits or the session ends, as for any package (record it).
  - `sudo apt purge putgd`: the repository file and key are gone.
  - Fedora: `sudo dnf remove putgd`. `rpm-postun.sh` removes `putgd.repo`, and the `RPM-GPG-KEY-putgd*` files go with the package.
  - User data is preserved: the default profile's digests match the ones from before.
  - A fresh desktop session must have no put.gd process.
- **Q. Launch at login after uninstall.** Follow the [startup contract](https://github.com/putgd/put.gd-desktop/blob/nightly/docs/design/configuration.md#launch-at-login-and-uninstall-linux).
  Check cleanup while the session is active and separately after removal between sessions.
  Observe both managed files, check settings and user data digests and confirm that
  reinstalling and starting manually restores managed files when enabled.
- **R. No tray icon.** Use Fedora GNOME without AppIndicator.
  - Close put.gd's window. put.gd keeps running, and the hotkey for a region still starts a capture. With **Keep a local copy** on, or a destination set, it is kept.
  - Open put.gd from the list of apps. Its window comes back. ☰ → **Quit put.gd** ends every process.
  - With startup enabled, a fresh session opens the window after about ten seconds.
  - put.gd should also tell people that the icon is missing and how to get one. It doesn't yet: [#3921](https://github.com/putgd/put.gd-desktop/issues/3921). Add that to the check when it's repaired.

**Cleanup:**
- Remove put.gd, the repository files and keys the pass added, the private profiles and caches, the default-profile folders the run created, the keychain entry it stored (by its recorded name), the autostart entry, the temporary Firefox state and the recorder entry. Do this last, once nothing can open a link.

**Evidence:**
- **Pictures:** annotated full-desktop pictures per desktop. Each footer names the build (version and commit), and each is captured from that build during this pass. They show:
  - the menu entry and tray menu;
  - Settings → Updates (read-only channel, copied commands);
  - the updater that **Open software updates** opened;
  - a capture in the editor and the native **Save a copy…** chooser;
  - the Review window;
  - the link-ready notification, and the browser showing the live image;
  - History after the 10,000-entry migration;
  - GNOME's `helper_outdated`;
  - the startup-applications listing after removal.
- **A results table:** desktops × A–R, with versions, digests, memory numbers, encoders and motion scores. Every cell names its build, profile and run, and update-pass citations say so.
- Keep the UTC timeline, receipts, driver revision and failures with their issues.
