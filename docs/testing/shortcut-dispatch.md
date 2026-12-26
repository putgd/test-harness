# Testing hotkey dispatch

Run only in a disposable Kubernetes container. Use the
[lab guide](https://github.com/putgd/lab/blob/main/docs/bug-checks.md) for job commands.
If the image lacks a prerequisite or the job is unavailable, report the check as blocked.

A confirmed desktop binding proves registration, not that a capture was accepted.
An action without an upload destination is a valid saved setup state. When
`archive.keepUploads` is enabled, it saves locally. With both outputs disabled,
`OperationService::invoke` rejects it with `output_required` before creating
an operation, opening a selector, reading pixels or copying the clipboard.
Native hotkeys and tray actions share admission-error presentation. Native
`busy_selecting` and `initializing` re-entry stays quiet so feedback cannot map a
view over selection/recovery. Other native errors notify the user without opening views; repeated feedback for
the same error is limited to once per two seconds. Tray-menu errors retain their
Activity fallback.
The gate holds one error code and a monotonic clock, without a timer or payload
cache. Logs retain rejection codes without payloads.

## Current coverage

The [third round of test removals](removed-tests.md#third-round) dropped the
native rejection, tray, live rebind, KDE registration and keyboard map tests.
The product's `x11_isolated` still checks suppression of a raw shortcut in a
simulated locked session. It cannot establish delivery after rebinding,
[mapping refresh](x11-shortcut-refresh.md) or visible error feedback.
`gui_settings_general` checks that cancelling or failing to record a shortcut
releases the suspension of hotkeys. Verify dispatch on the desktop itself.

Use a new short private directory. The full resolved path including
`putgd/session.sock` must fit in 107 UTF-8 bytes.

## Desktop acceptance and diagnosis

Use an isolated local destination. For dispatch alone, cancel the selection
before capturing. Change a hotkey in Settings and let it autosave. Verify the
new chord works once per press, the old chord stops working and other actions
stay bound. Repeat with other applications in front and with alternate layouts.

Bind Ctrl+1 to the upload action, disable both outputs and close the views.
Press Ctrl+1. Expect a visible rejection with no operation or new UI helper.
Repeated presses must respect the two-second limit. Check the tray fallback,
enable a destination or local saving, retry and verify normal shutdown.
Preserve failed attempts separately from corrected driver runs. Record build
manifests, executable hashes, revisions, operation IDs, terminal outcomes and
helper lifetimes. Exclude secrets and payloads.

Run the unchanged whole-process-family memory harness after functional acceptance,
with views closed and no outside input. Keep independent graphical evidence.
Headless successes and earlier versions do not establish these desktop gates.

The original issue #8 preview had an accepted/bound Ctrl+1 but no region upload
destination; the other actions retained theirs. The preview setup script assigned
all four destinations. A clean hotkey-only GUI save preserves them. The cause
of the original assignment becoming empty is unresolved; do not attribute it to
keyboard mapping or claim this change repairs unknown settings corruption.
Activity records accepted operations only. If desktop notification support is
unavailable, a native admission error remains in the application log; the tray
menu retains its existing Activity fallback without a rejected-operation row.
This delivery limitation is distinct from a hotkey registration failure.

## KDE shifted keys and keyboard layouts

KGlobalAccel reporting a bound hotkey is insufficient proof of native delivery.
The KDE test at version 100 exposed an older registration defect: the configured
`Ctrl+Shift+1` was sent as a literal Qt key combination, while the same physical
press on the test session's US layout reached KWin as `Ctrl+!`. An explicit `Ctrl+!`
registration delivered that press; plain `Ctrl+1` also delivered. The failed
native default-key attempt remains a failure, separate from these diagnostic
controls. Earlier KDE evidence using F9–F12 did not qualify the default chords.

For printable ASCII number and punctuation keys with explicit Shift, registration derives the
effective symbol and consumed Shift from the compositor-provided XKB map and
current KDE layout. Unshifted symbols (including AltGr-produced ones), letters, special keys and
keypad/group-switch chords retain their existing
literal wire translation, including Qt/KWin handling of Latin hotkeys in non-Latin layouts.
This change does not recreate Qt's private key-conversion implementation. Settings retain the original
requested text. Diagnostics expose the effective sequence separately. The
existing private Wayland connection subscribes to its seat's keyboard map;
no graphical application, surface or clipboard ownership change is needed.
An incoming map is limited to 1 MiB, read from a checked regular descriptor and
compiled once; its text buffer is released immediately. Each replacement gets
a fresh compilation context, released with the map, so interned names from old
keyboard maps cannot accumulate in a long-lived shared context. Every incoming descriptor
is closed on success or failure. The resident retains one compiled map, shared
by reference with hotkey registration, without a per-key cache.

A client without keyboard focus cannot depend on Wayland modifier events for
its current global layout. Registration queries `org.kde.keyboard` at `/Layouts`
using `org.kde.KeyboardLayouts.getLayout` for multi-group maps. A map with one
group determines group zero directly, regardless of its language or layout-service
availability. Valid layout-change signals recompute immediately; unchanged effective
registrations remain live. Unknown multi-group state leaves bindings unavailable.
Failed discovery retries use capped backoff without repeated teardown or diagnostics
refresh. Async generation checks reject stale query and registration replies.
A returned or externally changed sequence must match the effective request before
it can be reported as bound.

An explicit Shift must reach the key that registration picks. evdev keymaps carry
one-level copies of some symbols, such as `KEY_DOLLAR` (`<I442>`) and the keypad
parentheses; Shift does nothing on them. They lose to a key whose Shift level produces
the symbol, and lower implicit cost still breaks ties. Before this rule, a saved
`Ctrl+Shift+$` registered `Ctrl+Shift+$` through `<I442>`, while KWin sends `Ctrl+$`
for Ctrl+Shift+4, so the hotkey never fired (PR #504). A copy that ignores Shift is
used only when no other key has the symbol.

The Settings recorder saves the configuration form rather than Qt's Shift-level
symbol. For a Shift press on a digit or ASCII punctuation key it stores the physical
key's unshifted symbol from the session keymap: Ctrl+Shift+4 on a US layout becomes
`Ctrl+Shift+4`, and German Shift+3 (`§`) becomes `Ctrl+Shift+3`. The keymap comes from
a private `wl_keyboard` on Qt's Wayland seat, on its own event queue (Qt 6.5 and
later), or from the X11 core key symbols. Letters, special keys, non-ASCII base
symbols such as French `é`, and anything that disagrees with the map keep Qt's key.
On Qt 6.4 under Wayland the recorder keeps Qt's key, and the registration rule above
covers KDE. The Settings status line compares the desktop's binding with the
effective chord (`Ctrl+!` for `Ctrl+Shift+1`), so a correctly bound shifted digit
shows no line.

Check US, French and German layouts, shifted punctuation and symbols that
also appear on one-level keys. Verify conflicts and layout changes during
registration. A normalization failure must keep its specific error code
and the saved draft. Malformed, truncated, unsupported and oversized maps
and descriptor cleanup need separate protocol checks. Record any gaps.

Historical Plasma results for the recorder and one-level keys on Aurora Fedora 45
(US and German) and Debian 13 appear in the
[2026-10-23 evidence](https://github.com/putgd/put.gd-evidence/blob/874703b35562c732268c6fe0bc9b42614ffda928/records/2026-10-23-kde-shortcut-504/README.md).

For native acceptance, preserve the recorded source revision and executable hash;
start with the unmodified default four hotkeys and invoke each with actual keys.
Check exactly one delivery, then edit region to `Ctrl+1` and `Ctrl+Alt+1`, verifying
old-chord removal and unchanged actions. Check the requested and effective fields
separately. Repeat a controlled layout switch while the app is unfocused, restoring
the prior layout afterward. Capture and clipboard cases retain their full-pixel
and paste oracles. Only after functional checks pass, run the unchanged serial
whole-process-family memory sampler. Keep all failed attempts and diagnostic
controls labeled separately. Do not substitute function keys for failed defaults.

Implementation references: the public [Wayland keyboard keymap protocol](https://wayland.freedesktop.org/docs/html/apa.html#protocol-spec-wl_keyboard),
[libxkbcommon consumed-modifier API](https://xkbcommon.org/doc/current/group__state.html),
and KDE's [keyboard layout D-Bus interface](https://github.com/KDE/kwin/blob/v6.6.6/src/keyboard_layout.h)
and [shortcut event processing](https://github.com/KDE/kwin/blob/v6.6.6/src/xkb.cpp).
