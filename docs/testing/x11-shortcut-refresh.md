# X11 hotkey refresh regression

Run only in a disposable Kubernetes container. Use the
[lab guide](https://github.com/putgd/lab/blob/main/docs/bug-checks.md) for job commands.
The paths and commands below refer to the matching
[product tree](https://github.com/putgd/put.gd-desktop/tree/nightly) inside the job.
If the image lacks a prerequisite or the job is unavailable, report the check as blocked.

X11 hotkeys must remain active when a keyboard mapping notification leaves
their native keycode/modifier combinations unchanged. The original implementation
removed every passive grab, flushed those removals, then queried the modifier map
and installed replacement grabs. A chord processed between removal and replacement
never reached the hotkey connection. Waiting longer could not recover it.

`X11Shortcuts::bind()` now reconciles native combinations. It retains existing
combinations, installs missing ones, and removes obsolete ones after resolving all
actions. A rejected action rolls back only its newly installed combinations; the
final cleanup releases its retained combinations unless another accepted action
owns them. Sorted action precedence, status errors, lock variants, mapping changes,
and release of the active keyboard grab before region selection remain unchanged.

## Reproduce with ordinary tools

Use the system dependencies and SDK setup in [build.md](https://github.com/putgd/put.gd-desktop/blob/nightly/docs/release/build.md). No new package,
alternate compiler, production hook, or live desktop is required. Run from the
repository root:

```sh
cmake --preset dev
cmake --build --preset dev --target test_x11
mkdir -p work/x11-shortcut-refresh
ctest --preset dev -R '^x11_isolated$' \
  --output-junit "$PWD/work/x11-shortcut-refresh/ctest.xml"
```

For the deterministic regression alone:

```sh
dbus-run-session -- xvfb-run -a env QT_QPA_PLATFORM=xcb \
  build/dev/test_x11 mappingRefreshKeepsUnchangedChordGrabbed \
  -o "$PWD/work/x11-shortcut-refresh/regression.xml,junitxml" -o -,txt
```

These commands create an isolated Xvfb display and session bus. Environments that
block local Unix sockets cannot run this check. Use only the isolated X server.

## Why this test is deterministic

The test binds a hotkey, changes an X server keyboard mapping to the same
symbols, and processes the resulting real `MappingNotify`. The scoped
`X11MappingBarrier` intercepts the modifier-map request in the test executable,
then forwards it to the distro's real libxcb through `QLibrary`. The fixture has
no effect outside its scope or on another thread.

At that boundary, a server roundtrip on the hotkey connection confirms earlier
requests have completed. A separate X11 client then sends one real XTEST chord
and completes another roundtrip before the mapping request proceeds. Thus the
server processes the chord during refresh without relying on sleep duration,
thread scheduling, test warmup, or retries. The test checks delivery of the
action, the refresh signal, and the bound status. It does not merely count grab
function calls or mock keyboard events.

`mappingConflictReleasesRejectedGrabsAndPreservesOtherActions` adds a native
keycode whose base combination is already owned by another client. It checks
the conflict result and attempts every Control-containing modifier mask on both
the retained and added keycodes, catching incomplete rollback without assuming
which modifier holds Num Lock. It also covers retry after conflict removal,
unaffected action delivery, native-combination transfer to another action,
duplicate-action precedence, disabled actions, and release on removal.

The existing tests still cover actual changed-keycode delivery, Caps Lock and
Num Lock, conflicts between clients, and handing a held hotkey chord to the
region selector.

## Evidence and limits

Keep red and green receipts, executable hashes and diagnostics from the mapping
barrier. A setup failure cannot establish a delivery failure. Xvfb proves the
isolated protocol behavior only. Confirm delivery on each real desktop separately.
