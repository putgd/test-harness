# X11 hotkey refresh regression

Run only in a disposable Kubernetes container. Use the
[lab guide](https://github.com/putgd/lab/blob/main/docs/bug-checks.md) for job commands.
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

## What still needs proof

The [third round of test removals](removed-tests.md#third-round) dropped the
mapping barrier and conflict cases. The product's
[`x11_isolated` suite](https://github.com/putgd/put.gd-desktop/blob/nightly/tests/desktop/x11/test_x11.cpp)
still checks capture, activation and suppression of a raw shortcut when a
fixture reports a locked session. A pass says nothing about delivery during
a mapping refresh.

Use a private X server for protocol checks. Keep these requirements separate
from [desktop hotkey acceptance](shortcut-dispatch.md#desktop-acceptance-and-diagnosis).

1. Bind a chord and change the keyboard mapping to the same symbols. Confirm
   that the client received `MappingNotify`. To prove uninterrupted delivery,
   the server must process the chord during the refresh, before the modifier
   query returns. Expect one activation and a binding that stays active.
   Presses before and after refresh alone leave that interval untested.
2. Change the keycode and verify the new combination works and the old one
   is free. Repeat with Caps Lock and Num Lock. Verify that region selection
   can take the keyboard while the chord is held.
3. Have another test client own a required combination. Check the conflict
   status and verify that the rejected action leaves no grabs on either
   keycode, including lock variants. Unaffected actions must still work.
   Release the conflict and retry. Check priority for duplicate bindings,
   transfer to another action and release on disable or removal.

Keep the executable hashes, event order, binding status and delivery counts for
each attempt. Record missing synchronization or a setup failure as a gap.
Xvfb can establish protocol behavior only. Verify delivery separately on a
native X11 container desktop.
