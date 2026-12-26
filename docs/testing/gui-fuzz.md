# Finding GUI failures with a seeded random walk

**Live walk blocked.** The [driver](../../tools/lab/gui_fuzz/main.py) creates a
[keyboard and mouse](../../tools/lab/gui_fuzz/uinput.py) through `/dev/uinput`.
Those devices can send input outside a container. Never expose them to a job.
A live walk needs an input source confined to a fresh Kubernetes desktop.
The file-list action also points at a system file. Replace it with a file
created by the run before enabling the walk. See the
[lab's isolation rules](https://github.com/putgd/lab/blob/main/docs/fixture-checks.md#gui-fuzzing).
Never use GUI `--replay`. It bypasses both target and key checks, reissues
logged commands and cannot reconstruct all clipboard changes.

The [snapshot tests](../../tests/desktop/test_gui_fuzz.py) and
[input rules](../../tests/desktop/test_gui_fuzz_rules.py) exercise decisions on
synthetic state. A live walk would cover only the actions actually delivered.
Neither satisfies the [desktop acceptance matrix](acceptance-matrix.md).

## What to exercise

Use an empty private profile, local destinations for every action and synthetic
clipboard text, images and file lists. Limit scrolling to a window the run
opened. Record the package, running binaries, harness revision, bundle
manifest, session, seed, time and step limits, and actual action sequence.
Timing and window state change the choices even with the same seed.

The [walk](../../tools/lab/gui_fuzz/walk.py) mixes put.gd hotkeys, tray menu
actions, selector drags, clicks, wheel events, held and repeated keys, typing,
window moves and resizes, clipboard changes and session calls. Odd seeds
normally favor rapid repeats and display changes. Keep unsupported display
changes out of coverage.

## When to deny input

Stop input whenever the target, focus or topmost surface is uncertain. Review
[the actor](../../tools/lab/gui_fuzz/actor.py) and [window ownership](../../tools/lab/gui_fuzz/world.py)
against these rules.

- Require a fresh snapshot within 300 ms, even for a global hotkey. Reject
  cached focus and late replies. Check where the pointer actually landed
  after a move and again before every press in a multi-click and every wheel
  notch. A gap between outputs can stop a move short. Target a visible point
  at least one pixel inside the topmost put.gd window or its transient.
  A parentless portal chooser is outside the target.
- Allow ordinary keys and text only with put.gd focus. Only the assigned
  put.gd global shortcuts (Ctrl+Shift with a digit) may bypass
  app focus. Exclude desktop switching, Meta, Alt+Tab, Alt+F4, Ctrl+Alt
  combinations and Ctrl+Q.
- The current checks have limits. A window class can count as ownership,
  a drag can continue outside the window, and typing checks focus once per
  string. A permitted action alone cannot establish safe delivery.

| Session | What the observer can tell |
| --- | --- |
| Plasma Wayland | A KWin script reports stacking, layers and cursor position. While a selector is visible, the driver admits every output and assumes focus. Verify the actual topmost target independently. |
| GNOME Wayland | A test extension reports Shell actors and modal grabs. The selector must hold the top grab. A foreign grab blocks targeting it and the overview also blocks global shortcuts. Reply timestamps can conceal sample delay. |
| Cinnamon X11 | Use X input focus, including override-redirect windows. Unresolved focus grants no keys to the app. X cannot see the panel and notifications. The observer excludes areas outside the work area and both 420×200 right corners per output, or the entire output when the work area is unknown. |

## Investigate a finding

1. Preserve [private evidence](evidence-retention.md) before retrying. Match
   `marks.log` times and `findings/NNN-kind.json` to recent frames and
   `actions.jsonl`. Each finding includes up to 60 recent records. Check
   `summary.json` for denials, harness errors and repeated findings, and
   `memory.jsonl` for app and shell RSS sampled every 15 seconds.
2. Check the [watchdog](../../tools/lab/gui_fuzz/watch.py) for a slow
   `ui.viewState` ping (over 5 seconds), critical logs, lost focus, Shell
   script errors or a missing tray item after a Plasma restart. Inspect grab
   holders if GNOME stays modal for over 8 seconds without an overlay or
   overview. A portal dialog can explain the grab. After six seconds of
   foreign focus, check for `focus_left_putgd` before any close request.
   GNOME and Cinnamon may request closure of an ordinary window first seen
   shortly after input. Timing alone cannot prove ownership. Never close
   another session's windows. Count a close only after the window disappears.
3. At a checkpoint release held input, cancel active recording, scroll and
   edit operations, then allow Escape to dismiss selectors and popups. Waiting
   for Start can legitimately keep a bar visible. Use the operation ID in
   `editor_active` if the bounded recent list omits it. For up to 200 History
   entries, compare the count with the list length. Check accepted against
   observed settings revisions. Flag recent operations still running,
   acquiring or uploading after 180 seconds. If imports stop, check the data
   directory's free space for `disk_space_insufficient`.
4. Identify new dumps by PID and time, excluding pre-run dumps. Separate app,
   panel and compositor failures. Repeat a suspect display change on a fresh
   idle desktop and then with only the resident. Missing logs or dumps leave
   attribution open. Check the clip before treating encoder probes as failures.
5. Stop on unexpected resident exit (even exit zero), session loss or a stale
   observer. Preserve fatal findings even at the time limit. Check the final
   poll, interruption and cleanup separately from the exit code. Verify input
   release, restored settings, stopped helpers and removal of the GNOME test
   marker and extension access.
