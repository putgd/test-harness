"""#2822. Replay a person's wheel recording over a fresh, selected Dolphin list."""
import hashlib
import json
import shutil

from tools.lab import desktop_lock, dolphin_window as window
from ..api import Recipe, RecipeBlocked, RecipeFailed
from ..fixtures import scroll_trial as trial

PROFILE = "kubuntu-kde-wayland"


def capture(ctx, varied):
    if (ctx.host != "container" or ctx.placement != "native" or ctx.destination != "local"
            or ctx.desktop != PROFILE or not desktop_lock.in_container()):
        raise RecipeBlocked("#2822 needs the local Kubuntu Wayland checks desktop")
    trial.admit(ctx, TRIALS, single=True)
    from tools.lab import dolphin_scroll as d
    from tools.lab.desktop_input import NoInput
    from dbus import DBusException
    try:
        windows = window.kwin_windows()["windows"]
    except (OSError, RuntimeError, DBusException) as error:
        raise RecipeBlocked("cannot verify the initial Dolphin window list") from error
    if any(w["wm_class"] == "org.kde.dolphin" for w in windows):
        raise RecipeBlocked("expected a fresh desktop without Dolphin")
    s = ctx.fixture("scroll")
    ctx.fixture("app-profile")
    s.log = s.scope.root + "/record.log"
    s.scope.restart({"PUTGD_RECORD_DEBUG_LOG": s.log})
    s.scope.patch({"actions": {"scroll": {"destination": "local", "profileId": None, "shortcut": ""}},
                   "preferences": {"scrollCaptureFromTop": False, "scrollCaptureAutoScroll": False}})
    trial.archive(s)
    cap = ctx.call("scroll.capabilities")
    if cap.get("available") is not True or cap.get("frames") != "kde-screencast":
        raise RecipeBlocked("expected Plasma Wayland scrolling capture")
    s.spec = dict(zip(("left", "top", "width", "height"), d.RECT))
    root = d.prepare(varied=varied)
    with d.cleanup_after(lambda: shutil.rmtree(root)):
        process = window.launch(root, d.NAMES[0])
        with d.cleanup_after(lambda: d.stop_dolphin(process)):
            try:
                guard = window.align(root, process, d.NAMES)
                d.verify_folder(root, varied=varied)
                ctx.note(f"#2822 new Details window, 0000 selected, 200 files, variedSizes={varied}, "
                         f"mtime={d.STAMP}, selection={s.rect}, wheel trace {hashlib.sha256(d.TRACE).hexdigest()}")
                play(s, d, root, guard)
            except (RecipeFailed, RecipeBlocked):
                raise
            except (ValueError, RuntimeError, OSError, NoInput, DBusException) as error:
                raise RecipeBlocked("unverified Dolphin layout, input timing or terminal screen: " + str(error)) from error


def play(s, d, root, guard):
    from tools.lab.desktop_input import Plasma
    ctx = s.ctx
    out = root / "new"
    out.mkdir(mode=0o700)
    mouse = Plasma()
    with d.cleanup_after(mouse.close):
        mouse.prepare_pointer()
        window.park(mouse, guard)
        d.screen(out / "start.png")
        s.keep("start", d.png(out / "start.png"))
        reader = d.check_start(out)
        guard()
        s.asks()
        ready = ctx.call("scroll.prepare", dict(rect=d.RECT, driver="user", maxHeight=20000))
        s.id = ready["id"]
        with d.cleanup_after(lambda: ctx.call("scroll.cancel", {"id": s.id}), only_on_error=True):
            ctx.expect(ready.get("state") == "ready" and ready.get("rect") == d.RECT
                       and ready.get("driver") == "user", "manual capture is ready over the file list")
            guard()
            started = ctx.call("scroll.start", {"id": s.id})
            ctx.expect(started.get("state") == "capturing" and started.get("driver") == "user",
                       "manual capture started")
            events = []
            try:
                late = d.replay(mouse.wheel, guard, events=events, stage_probe=True)
                guard()
                d.screen(out / "end.png")
                ctx.call("scroll.stop", {"id": s.id})
            finally:
                ctx.note("wheel dispatches [scheduled, direction, sent] " + json.dumps(events))
    (out / "events.json").write_text(json.dumps(events))
    (out / "timing.json").write_text(json.dumps(dict(maxLateMs=late)))
    d.check_replay(out)
    s.keep("end", d.png(out / "end.png"))
    d.check_terminal(out, reader)
    ctx.note(f"terminal 0184 to 0199, {len(events)} pulses, maxLateMs={late}")
    view = s.look()
    ctx.expect(view.get("state") == "done", "manual Done finished the operation")
    image = trial.saved(s)
    report = d.assess("new", reader, image, view)
    report.update(framesSkipped=view.get("framesSkipped"), framesPlaced=view.get("framesPlaced"),
                  endedLost=view.get("endedLost"), truncated=view.get("truncated"), warning=bool(view.get("note")))
    ctx.note("#2822 " + json.dumps(report))
    errors = report["problems"]
    if errors:
        errors = [f'{report["prefix"]}/200 prefix, {image.width}x{image.height}, {view["endReason"]}', *errors]
    trial.verdict(s, "manual Done saves all 200 Dolphin names once in order at 1418x10460", errors)


def numbered(ctx):
    capture(ctx, False)


def varied_sizes(ctx):
    capture(ctx, True)


TRIALS = {r.name: r for r in (Recipe((), f, needs=("scroll",), timeout=180)
                              for f in (numbered, varied_sizes))}
