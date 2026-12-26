# Surface driver prerequisites and cleanup

Run only in a disposable Kubernetes container. Use the
[lab guide](https://github.com/putgd/lab/blob/main/docs/bug-checks.md) for job commands.
Use the [driver](../../tools/lab/surface_driver/) with the matching catalog, app,
desktop profile and package. Check the session protocol, compositor, file manager,
browser, accessibility bus and permissions before input. Block if any needed service,
fixture or witness is missing. The following are acceptance requirements. Inspect
actual receipts before claiming a recipe satisfies them.

## Desktop shell crash detection

Record the compositor and shell identities at startup. Detect replacement, lost
observers, crash dialogs and hangs throughout the run. Preserve the first failed
frame. Stop further input and start a new attempt in a clean job.

## Desktop observation, occlusion and Wayland placement

Verify ownership, focus, visible hit target and occlusion immediately before input.
Use session-specific evidence such as a GNOME compositor witness, a KWin script
or an X11 window query. A cached accessibility rectangle alone is insufficient.
Refuse a stale or ambiguous endpoint. Release held input on the same owned target
when safe. Stop if a release cannot be confirmed. Never forward events to a node.

## Frames and clearing the screen

Keep full frames private. Check the intended control was visible, preserve before
and after frames, and attribute dialogs to their actual owner. Start with clean
clipboard and synthetic profiles. Dispose of only owned fixtures. Record cleanup,
including partial downloads, pending uploads and outstanding provider cleanup.

## Recording fixture

Use a synthetic moving pattern and an independent decoded result. Verify portal
request ownership and target before granting consent once. Block on any competing
request or unexpected dialog. Check the required GStreamer sink and available
encoder. Preserve the media digest and actual backend. See [recording proof](acceptance-matrix.md#screen-recording-rows).

## Input contracts

Plain `focus()` verifies focus with `raise_window=False`. Request
`focus(raise_window=True)` explicitly when raising is required; an unsupported
KDE raise still blocks. Accessibility rows keep the server's role spelling
(`button` remains `button`); selector matching normalizes synonymous roles such
as `button` and `push button`.

`double_click_accessible(query, button='left')` sends one guarded double-click.
`scroll_accessible(query, clicks)` sends integer wheel pulses, freshly guarding
each pulse. Both use the same foreground, occlusion, ownership and compositor
witness checks as `click_accessible` and call the existing bounded release
path. A refused or unconfirmed release withholds later input. Neither invokes an accessibility action or a menu service to synthesize
input. GNOME Shell actors must match the actual Shell PID, picked actor/subtree,
name/text, bounds and canonical ATK/AT-SPI role name; the two libraries have
different numeric role enums. A window behind a Shell surface cannot pass this
path.

The X11 native region selector can receive keyboard input only when its private
`putgd-capture` process, executable identity, focused native `Capture region`
accessible, override-redirect center hit and absence of a Shell cover jointly
prove the application's keyboard grab. A foreign override-redirect window does
not qualify.

Use `drag(start, end, require_resize=True)` when a GNOME recipe needs proof of
interactive resize. After press and the first motion, the driver requires a new
Mutter resize-begin event for the exact client window and PID, within the same
witness epoch and without lost history, before continuing. A move-begin, old
event or keyboard-resize event cannot prove it. Missing evidence blocks with a
resize-start reason and uses the existing release path. This proves initiation,
not an eventual size change or minimum-size behavior. Other compositors block
this option until they have an equivalent witness.
