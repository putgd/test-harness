"""Private #2822 reproducer. See dolphin_scroll.md for the two window states.

The fixture never registers a map result. Only 'fresh' and 'capture' use the desktop.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from PIL import Image, ImageChops

from tools.lab import dolphin_window

NAMES = [f"{i:04d} Test file.txt" for i in range(200)]
CONTENT = b"Test file data\n"
STAMP = int(datetime(2026, 12, 21, 12, 42, 39, tzinfo=ZoneInfo("America/Chicago")).timestamp())
RECT = [300, 101, 1418, 905]
WIDTH, VIEW = RECT[2:]
PITCH, HEADER, FOOTER = 52, 30, 30
HEIGHT = HEADER + len(NAMES) * PITCH + FOOTER
# Pinned from putgd/put.gd-evidence, see the recipe for the path and revision.
TRACE = Path(__file__).with_name("dolphin-wheel-replay.json").read_bytes()
if hashlib.sha256(TRACE).hexdigest() != "0e9499eeebd1d681f4fc72cc096bfcb1245f2f584bba674016cce9dfc8713c21":
    raise ValueError("the recorded 77-pulse wheel trace changed")
REPLAY = json.loads(TRACE)


def prepare():
    root = Path(tempfile.mkdtemp(prefix="d28-", dir="/tmp"))
    folder = root / "files"
    folder.mkdir(mode=0o700)
    for name in NAMES:
        path = folder / name
        path.write_bytes(CONTENT)
        os.utime(path, (STAMP, STAMP))
    return root


def verify_folder(root):
    folder = root / "files"
    if (root.parent != Path("/tmp") or not root.name.startswith("d28-") or root.is_symlink()
            or root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077
            or folder.is_symlink() or sorted(p.name for p in folder.iterdir()) != NAMES):
        raise ValueError("expected the private folder created by prepare")
    for name in NAMES:
        path = folder / name
        if (path.is_symlink() or not path.is_file() or path.stat().st_mtime != STAMP
                or path.stat().st_size != len(CONTENT) or path.read_bytes() != CONTENT):
            raise ValueError(f"fixture changed at {name}")


def replay(wheel, guard, clock=time.monotonic, sleep=time.sleep, *, events=None):
    origin = clock() + .35
    late = 0
    for offset, direction in REPLAY:
        due = origin + offset
        sleep(max(0, due - clock()))
        guard()
        sent = clock()
        late = max(late, sent - due)
        wheel(direction)
        if events is not None:
            events.append([offset, direction, round(sent - origin, 9)])
    sleep(.55)
    return round(late * 1000, 3)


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
    try:
        w, h, data = view.frame()
        if (w, h) != (1920, 1080):
            raise ValueError("expected one 1920x1080 output at 100%")
        x, y, width, height = RECT
        Image.frombytes("RGB", (w, h), data, "raw", "BGRX").crop(
            (x, y, x + width, y + height)).save(path)
    finally:
        view.close()


def call(method, **params):
    app = Path.home() / ".local/bin/putgd.AppImage"
    command = [str(app), "--cli"] if app.is_file() else ["putgd-cli"]
    result = subprocess.run([*command, method, json.dumps(params)], capture_output=True, timeout=55)
    if result.returncode or not (reply := json.loads(result.stdout)).get("ok"):
        raise RuntimeError(f"{method} failed")
    return reply["result"]


def local_session(root=None):
    cap = call("scroll.capabilities")
    if not cap["available"] or cap["frames"] != "kde-screencast":
        raise ValueError("need Plasma Wayland scrolling capture")
    if root:
        current = call("settings.get")
        archive = root / "archive"
        archive.mkdir(mode=0o700)
        call("settings.patch", expectedRevision=current["metadata"]["observedRevision"],
             patch={"actions": {"scroll": {"destination": "local"}},
                    "archive": {"root": str(archive), "keepUploads": True}})
    settings = call("settings.get")["document"]
    if root and (settings["archive"]["root"] != str(archive) or not settings["archive"]["keepUploads"]
                 or any(settings["archive"]["folders"].values())):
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


def fresh():
    dolphin_window.pod()
    if any(w["wm_class"] == "org.kde.dolphin" for w in dolphin_window.kwin_windows()["windows"]):
        raise ValueError("use a fresh desktop without Dolphin")
    root = prepare()
    print(root, flush=True)
    local_session(root)
    process = dolphin_window.launch(root, NAMES[0])
    try:
        guard = dolphin_window.align(root, process, NAMES)
        verify_folder(root)
        return capture(root, "new", process.pid, guard=guard)
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=5)


def capture(root, case, pid, *, guard=None):
    from tools.lab.desktop_input import Plasma

    automatic = guard is not None
    if not automatic:
        guard = target(root, pid)
    local_session()
    if case == "used" and (root / "new" / "pid").read_text() != str(pid):
        raise ValueError("use the same Dolphin window after Ctrl+Home")
    out = root / case
    out.mkdir(mode=0o700)
    mouse = Plasma()
    try:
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
        try:
            if session["driver"] != "user" or session["state"] != "ready" or session["rect"] != RECT:
                raise RuntimeError("manual session not ready")
            started = call("scroll.start", id=token)
            if started["state"] != "capturing" or started["driver"] != "user":
                raise RuntimeError("manual session did not start")
            events = []
            try:
                late = replay(mouse.wheel, guard, events=events)
            finally:
                (out / "events.json").write_text(json.dumps(events, indent=2) + "\n")
            guard()
            screen(out / "end.png")
            call("scroll.stop", id=token)
        except BaseException:
            call("scroll.cancel", id=token)
            raise
    finally:
        mouse.close()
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
    reader = check_start(out)
    check_terminal(out, reader)
    view = json.loads((out / "inspect.json").read_text())
    path = out / "saved.png"
    if hashlib.sha256(path.read_bytes()).hexdigest() != view["result"]["sha256"]:
        raise ValueError("saved.png does not match scroll.inspect")
    image = png(path)
    count = min(len(NAMES), max(0, (image.height - HEADER - FOOTER + PITCH // 2) // PITCH))
    got = reader.names(image, HEADER, count)
    prefix = next((i for i, name in enumerate(got) if name != NAMES[i]), len(got))
    events = json.loads((out / "events.json").read_text())
    if [[due, direction] for due, direction, sent in events] != REPLAY:
        raise ValueError("missing or altered wheel pulses")
    manual = {"state": "done", "driver": "user", "rect": RECT, "mismatched": 0, "endReason": "done", "scrolledBy": "user", "truncated": False,
              "endedLost": False, "reachedEnd": False}
    problems = [key for key, expected in manual.items() if view.get(key) != expected]
    if image.height != HEIGHT:
        problems.append("height")
    if got != NAMES:
        problems.append("names")
    return {"case": out.name, "terminal": "0199", "height": image.height, "prefix": prefix,
            "firstUnexpected": got[prefix] if prefix < len(got) else None,
            "endReason": view.get("endReason"), "foundAgain": view.get("foundAgain"),
            "mismatched": view.get("mismatched"), "problems": problems}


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
    if args.command == "prepare":
        print(prepare())
        return 0
    try:
        if args.command == "fresh":
            out = fresh()
        elif args.command == "capture":
            out = capture(args.root, args.case, args.pid)
        else:
            out = args.out
        result = check(out)
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as error:
        parser.exit(2, f"Unusable run: {error}\n")
    print(json.dumps(result))
    return int(bool(result["problems"]))


if __name__ == "__main__":
    raise SystemExit(main())
