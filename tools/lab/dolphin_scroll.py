"""Private #2822 reproducer. See dolphin_scroll.md for the two window states.

The fixture never registers a map result. Only 'fresh' and 'capture' use the desktop.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from PIL import Image, ImageChops

from tools.lab import dolphin_window
from tools.lab.dolphin_window import RECT

NAMES = [f"{i:04d} Test file.txt" for i in range(200)]
CONTENT = b"Test file data\n"
STAMP = int(datetime(2026, 12, 21, 12, 42, 39, tzinfo=ZoneInfo("America/Chicago")).timestamp())
WIDTH, VIEW = RECT[2:]
PITCH, HEADER, FOOTER = 52, 30, 30
HEIGHT = HEADER + len(NAMES) * PITCH + FOOTER
# Pinned from putgd/put.gd-evidence, see the recipe for the path and revision.
TRACE = Path(__file__).with_name("dolphin-wheel-replay.json").read_bytes()
if hashlib.sha256(TRACE).hexdigest() != "0e9499eeebd1d681f4fc72cc096bfcb1245f2f584bba674016cce9dfc8713c21":
    raise ValueError("the recorded 77-pulse wheel trace changed")
REPLAY = json.loads(TRACE)
# Allow at most 10% of a 240 ms notch interval for dispatch overhead,
# and less than one 60 Hz frame of variation between consecutive delays.
MAX_LATE = .024
MAX_DRIFT = .016


def contents(index, varied):
    # The archive control from the later retest. Only size varies, never the
    # number, extension, date, selection or wheel recording.
    if varied:
        return b"x" * (1229 + (index * 73 % 200) * (120 * 1024 - 1229) // 199)
    return CONTENT


def prepare(*, varied=False):
    root = Path(tempfile.mkdtemp(prefix="d28-", dir="/tmp"))
    (root / "archive").mkdir(mode=0o700)
    folder = root / "files"
    folder.mkdir(mode=0o700)
    for index, name in enumerate(NAMES):
        path = folder / name
        path.write_bytes(contents(index, varied))
        os.utime(path, (STAMP, STAMP))
    return root


def verify_folder(root, *, varied=False):
    folder = root / "files"
    if (root.parent != Path("/tmp") or not root.name.startswith("d28-") or root.is_symlink()
            or root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077
            or folder.is_symlink() or sorted(p.name for p in folder.iterdir()) != NAMES):
        raise ValueError("expected the private folder created by prepare")
    for index, name in enumerate(NAMES):
        path = folder / name
        expected = contents(index, varied)
        if (path.is_symlink() or not path.is_file() or path.stat().st_mtime != STAMP
                or path.stat().st_size != len(expected) or path.read_bytes() != expected):
            raise ValueError(f"fixture changed at {name}")


def dispatch_delay(due, sent, previous):
    if type(sent) not in (int, float) or not due <= sent <= round(due + MAX_LATE, 9):
        raise ValueError("wheel pulse outside its dispatch window")
    if previous is not None:
        last_due, _, last_sent = previous
        drift = (sent - last_sent) - (due - last_due)
        if sent <= last_sent or abs(round(drift, 9)) > MAX_DRIFT:
            raise ValueError("wheel pulse interval changed")
    return round(sent - due, 9)


def replay(wheel, guard, clock=time.monotonic, sleep=time.sleep, *, events=None, stage_probe=False):
    origin = clock() + .35
    late = 0
    previous = None
    for offset, direction in REPLAY:
        due = origin + offset
        if stage_probe:
            # Prepare the D-Bus calls and load the one-shot script early. KWin
            # must still read live focus, stacking and cursor at the pulse.
            sleep(max(0, due - MAX_DRIFT - clock()))
            def before_read():
                remaining = due - clock()
                if remaining > 0:
                    sleep(remaining)
            guard(before_read=before_read)
        else:
            sleep(max(0, due - clock()))
            guard()
        sent = round(clock() - origin, 9)
        late = max(late, dispatch_delay(offset, sent, previous))
        wheel(direction)
        previous = [offset, direction, sent]
        if events is not None:
            events.append(previous)
    sleep(.55)
    return round(late * 1000, 3)


def check_replay(out):
    events = json.loads((out / "events.json").read_text())
    if not isinstance(events, list) or len(events) != len(REPLAY):
        raise ValueError("missing or extra wheel pulses")
    previous = None
    late = 0
    for event, expected in zip(events, REPLAY):
        if (not isinstance(event, list) or len(event) != 3 or event[:2] != expected
                or type(event[0]) not in (int, float) or type(event[1]) is not int):
            raise ValueError("missing or altered wheel pulses")
        late = max(late, dispatch_delay(event[0], event[2], previous))
        previous = event
    timing = json.loads((out / "timing.json").read_text())
    reported = timing.get("maxLateMs") if isinstance(timing, dict) else None
    if type(reported) not in (int, float) or reported != round(late * 1000, 3):
        raise ValueError("timing.json disagrees with wheel dispatches")


def png(path):
    with Image.open(path, formats=["PNG"]) as im:
        if im.width != WIDTH or im.height > 20000:
            raise ValueError(f"unexpected {path.name} dimensions {im.size}")
        if "A" in im.getbands() and im.getchannel("A").getextrema() != (255, 255):
            raise ValueError(f"transparent pixels in {path.name}")
        return im.convert("RGB")


def screen(path):
    """Ask for a complete new framebuffer, never buffered deltas from before the scroll."""
    from tools.lab.rfb import RFB
    view = RFB(5900, pointer=False)
    with cleanup_after(view.close):
        w, h, data = view.frame()
        if (w, h) != (1920, 1080):
            raise ValueError("expected one 1920x1080 output at 100%")
        x, y, width, height = RECT
        Image.frombytes("RGB", (w, h), data, "raw", "BGRX").crop(
            (x, y, x + width, y + height)).save(path)


def call(method, **params):
    app = Path.home() / ".local/bin/putgd.AppImage"
    command = [str(app), "--cli"] if app.is_file() else ["putgd-cli"]
    result = subprocess.run([*command, method, json.dumps(params)], capture_output=True, timeout=55)
    if result.returncode or not (reply := json.loads(result.stdout)).get("ok"):
        raise RuntimeError(f"{method} failed")
    return reply["result"]


def local_session(root, *, configure=False):
    cap = call("scroll.capabilities")
    if cap["available"] is not True or cap["frames"] != "kde-screencast":
        raise ValueError("need Plasma Wayland scrolling capture")
    archive = root / "archive"
    if (archive.is_symlink() or not archive.is_dir() or archive.stat().st_uid != os.getuid()
            or archive.stat().st_mode & 0o077 or (archive / "images").is_symlink()):
        raise ValueError("need the private archive created by prepare")
    if configure:
        current = call("settings.get")
        call("settings.patch", expectedRevision=current["metadata"]["observedRevision"],
             patch={"actions": {"scroll": {"destination": "local"}},
                    "archive": {"root": str(archive), "keepUploads": True}})
    settings = call("settings.get")["document"]
    storage = settings["archive"]
    if (storage["root"] != str(archive) or storage["keepUploads"] is not True
            or storage["folders"] != dict.fromkeys(("images", "videos", "text", "other"))):
        raise ValueError("need a private archive without folder overrides")
    if settings["actions"]["scroll"]["destination"] != "local":
        raise ValueError("set the scroll action to local first")


def saved(out, digest, requested, operation):
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        for record in call("history.list", limit=5)["records"]:
            local = record.get("local") or {}
            if (record.get("operationId") == operation and record.get("sha256") == digest
                    and record.get("uploadStatus") == "local_only" and local.get("status") == "saved"):
                path = Path(local["path"])
                if (path.parent != out.parent / "archive" / "images"
                        or path.resolve(strict=True) != path or not path.is_file()):
                    raise ValueError("History file outside the private image archive")
                if path.stat().st_mtime_ns >= requested:
                    data = path.read_bytes()
                    if hashlib.sha256(data).hexdigest() != digest:
                        raise ValueError("History file differs from this capture")
                    (out / "saved.png").write_bytes(data)
                    return
        time.sleep(.25)
    raise RuntimeError("no new local file matching this capture")


def target(root, pid):
    """Refuse to turn the wheel outside a disposable lab session and our own Dolphin."""
    dolphin_window.pod()
    verify_folder(root)
    return dolphin_window.inspect_window(root, pid, NAMES)[2]


@contextmanager
def cleanup_after(action, *, only_on_error=False):
    """Cleanup failure invalidates a run, but keep any earlier failure primary."""
    try:
        yield
    except BaseException:
        try:
            action()
        except Exception as error:
            print(f"Cleanup also failed: {error}", file=sys.stderr)
        raise
    else:
        if not only_on_error:
            action()


def stop_dolphin(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
            raise


def fresh():
    dolphin_window.pod()
    if any(w["wm_class"] == "org.kde.dolphin" for w in dolphin_window.kwin_windows()["windows"]):
        raise ValueError("use a fresh desktop without Dolphin")
    root = prepare()
    print(root, flush=True)
    local_session(root, configure=True)
    process = dolphin_window.launch(root, NAMES[0])
    with cleanup_after(lambda: stop_dolphin(process)):
        guard = dolphin_window.align(root, process, NAMES)
        verify_folder(root)
        return capture(root, "new", process.pid, guard=guard)


def capture(root, case, pid, *, guard=None):
    from tools.lab.desktop_input import Plasma

    automatic = guard is not None
    if not automatic:
        guard = target(root, pid)
    local_session(root)
    if case == "used" and (root / "new" / "pid").read_text() != str(pid):
        raise ValueError("use the same Dolphin window after Ctrl+Home")
    out = root / case
    out.mkdir(mode=0o700)
    mouse = Plasma()
    with cleanup_after(mouse.close):
        mouse.prepare_pointer()
        if automatic:
            dolphin_window.park(mouse, guard)
        else:
            guard()
        screen(out / "start.png")
        check_start(out)
        (out / "pid").write_text(str(pid))

        requested = time.time_ns()
        guard()
        session = call("scroll.prepare", driver="user", rect=RECT, maxHeight=20000)
        token = session["id"]
        with cleanup_after(lambda: call("scroll.cancel", id=token), only_on_error=True):
            if session["driver"] != "user" or session["state"] != "ready" or session["rect"] != RECT:
                raise RuntimeError("manual session not ready")
            started = call("scroll.start", id=token)
            if started["state"] != "capturing" or started["driver"] != "user":
                raise RuntimeError("manual session did not start")
            events = []
            with cleanup_after(lambda: (out / "events.json").write_text(json.dumps(events, indent=2) + "\n")):
                late = replay(mouse.wheel, guard, events=events)
            guard()
            screen(out / "end.png")
            call("scroll.stop", id=token)
    view = call("scroll.inspect", id=token)
    (out / "inspect.json").write_text(json.dumps(view, indent=2) + "\n")
    (out / "timing.json").write_text(json.dumps({"maxLateMs": late}) + "\n")
    saved(out, view["result"]["sha256"], requested, token)
    return out


def label(image, top):
    """Isolate the ink, including any extra line in this row, on either stripe or a selection."""
    band = image.crop((113, top + 2, 237, top + PITCH - 2)).convert("L")
    background = band.crop((123, 0, 124, band.height)).resize(band.size)
    ink = ImageChops.difference(band, background)
    peak = ink.getextrema()[1]
    if peak < 75:
        return Image.new("L", band.size)
    return ink.point(lambda v: round(255 * v / peak) if v > 12 else 0)


def distance(a, b):
    return sum(ImageChops.difference(a, b).tobytes()) / 255


def digit(row, slot):
    # Tabular digits in the reference layout (Noto Sans 10 pt, 96 dpi).
    left, right = (4, 11, 19, 26, 35)[slot:slot + 2]
    return row.crop((left, 0, right, row.height)).crop((0, 0, 9, row.height))


class Reader:
    """Learn the font from Dolphin's first ten rows, never from the saved PNG."""

    def __init__(self, start):
        rows = [label(start, HEADER + i * PITCH) for i in range(10)]
        self.suffix = rows[1].crop((35, 0, 124, rows[1].height))
        box = self.suffix.getbbox()
        if not box or box[2] - box[0] < 55:
            raise ValueError("no filename suffix on the first screen")
        self.zeros = [digit(rows[1], slot) for slot in range(3)]
        self.templates = [digit(row, 3) for row in rows]
        if any(distance(a, b) < 4 for i, a in enumerate(self.templates) for b in self.templates[:i]):
            raise ValueError("indistinguishable digits at the start")

    def read(self, row):
        # Distances count the equivalent number of full-contrast ink pixels.
        # Selection tint changes the reference suffix by about four pixels.
        if distance(row.crop((35, 0, 124, row.height)), self.suffix) > 7:
            return None
        value = ""
        for slot in range(4):
            ink = digit(row, slot)
            box = ink.getbbox()
            if not box or box[3] - box[1] < 7:
                return None
            if slot < 3 and distance(ink, self.zeros[slot]) < 3:
                value += "0"
                continue
            # Each column starts at a slightly different fraction of a pixel.
            # Slide horizontally only. Vertical movement is a misplaced row.
            shifts = [ImageChops.offset(ink, dx, 0) for dx in (-1, 0, 1)]
            shifts.extend([Image.blend(a, b, .5) for a, b in zip(shifts, shifts[1:])])
            best, next_best = sorted((min(distance(s, t) for s in shifts), i)
                                     for i, t in enumerate(self.templates))[:2]
            if best[0] > 10 or next_best[0] - best[0] < 1:
                return None
            value += str(best[1])
        return value + " Test file.txt"

    def names(self, image, top, count):
        return [self.read(label(image, top + i * PITCH)) for i in range(count)]


def check_start(out):
    start = png(out / "start.png")
    reader = Reader(start)
    if start.height != VIEW or reader.names(start, HEADER, 16) != NAMES[:16]:
        raise ValueError("expected Dolphin at 0000 with 16 full names under the header")
    first, even, odd = [start.getpixel((450, 56 + i * PITCH)) for i in (0, 2, 1)]
    if even == odd or (out.name == "new" and first[2] - first[0] < 45) or (
            out.name == "used" and first != even):
        raise ValueError("wrong alternating rows or first-file selection for this start")
    return reader


def check_terminal(out, reader):
    end = png(out / "end.png")
    if end.height != VIEW or reader.names(end, VIEW - FOOTER - 16 * PITCH, 16) != NAMES[-16:]:
        raise ValueError("terminal screen must independently show 0184 through 0199")


def check(out):
    if out.name not in ("new", "used"):
        raise ValueError("expected a new or used run directory")
    check_replay(out)
    reader = check_start(out)
    check_terminal(out, reader)
    view = json.loads((out / "inspect.json").read_text())
    path = out / "saved.png"
    if hashlib.sha256(path.read_bytes()).hexdigest() != view["result"]["sha256"]:
        raise ValueError("saved.png does not match scroll.inspect")
    return assess(out.name, reader, png(path), view)


def assess(case, reader, image, view):
    count = min(len(NAMES), max(0, (image.height - HEADER - FOOTER + PITCH // 2) // PITCH))
    got = reader.names(image, HEADER, count)
    prefix = next((i for i, name in enumerate(got) if name != NAMES[i]), len(got))
    manual = {"state": "done", "driver": "user", "rect": RECT, "mismatched": 0, "orderUnsure": 0,
              "endReason": "done", "scrolledBy": "user", "truncated": False,
              "endedLost": False, "reachedEnd": False}
    if any(type(view.get(key)) is not type(expected) for key, expected in manual.items()):
        raise ValueError("missing or malformed scroll.inspect fields")
    problems = [key for key, expected in manual.items() if view[key] != expected]
    if image.width != WIDTH:
        problems.append("width")
    if image.height != HEIGHT:
        problems.append("height")
    if got != NAMES:
        problems.append("names")
    return {"case": case, "terminal": "0199", "height": image.height, "prefix": prefix,
            "firstUnexpected": got[prefix] if prefix < len(got) else None,
            "endReason": view.get("endReason"), "foundAgain": view.get("foundAgain"),
            "mismatched": view["mismatched"], "orderUnsure": view["orderUnsure"], "problems": problems}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("prepare")
    commands.add_parser("fresh")
    live = commands.add_parser("capture")
    live.add_argument("root", type=Path)
    live.add_argument("case", choices=["new", "used"])
    live.add_argument("pid", type=int)
    commands.add_parser("check").add_argument("out", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "prepare":
            print(prepare())
            return 0
        if args.command == "fresh":
            out = fresh()
        elif args.command == "capture":
            out = capture(args.root, args.case, args.pid)
        else:
            out = args.out
        result = check(out)
        print(json.dumps(result))
        return int(bool(result["problems"]))
    except Exception as error:
        # Only a completed check can return 1. D-Bus, AT-SPI and input
        # failures may come from modules loaded only in a live session.
        parser.exit(2, f"Unusable run: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
