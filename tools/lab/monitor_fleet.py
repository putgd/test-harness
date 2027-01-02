#!/usr/bin/env python3
"""Run seeded capture checks as the session user inside a disposable lab desktop.

Copy tools/lab into the job, then run this from beside monitor_layouts.py with
--seed, --commit, and a new short --output directory. Use the installed package
in a fresh account-free profile. Keep the JSON lines and failure pictures private.
Use --only random-INDEX to replay a single generated layout. On KWin use the
virtual session and, if already registered, pass its ScreenShot2 observer.
On Omarchy hide the desktop bar before starting if its indicators animate.
For GNOME 50, start the lab Shell with its virtual monitors and stage the
observer using --stage-gnome-observer before restarting that disposable session.
Enable monitor-fleet@lab.test in that session along with putgd@put.gd.
On Plasma X11, use the lab's dodge-windows panel mode for fullscreen fixtures.
"""
import argparse
import base64
from contextlib import contextmanager
from dataclasses import asdict, replace
from datetime import datetime, timezone
import io
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageStat

from monitor_layouts import DEFAULT_SEED, FIXED, SCALES, Monitor, random_layout, region_cases
import multi_output_fixture as pattern


MAX_REFERENCE_PIXELS = 100_000_000


class Blocked(Exception):
    pass


class DesktopUnavailable(Blocked):
    pass


class Invalid(Exception):
    pass


class CaptureError(Exception):
    def __init__(self, code, message=""):
        super().__init__(code)
        self.message = message


def run(*args):
    try:
        result = subprocess.run(args, capture_output=True, timeout=15)
    except subprocess.TimeoutExpired as error:
        raise Blocked(f"{Path(args[0]).name} did not answer within 15 seconds") from error
    if result.returncode:
        lines = result.stderr.decode(errors="replace").strip().splitlines()
        detail = (lines[-1] if lines[0].startswith("Traceback") else lines[0]) if lines else ""
        raise Blocked(f"{Path(args[0]).name} exited {result.returncode}: {detail[:300]}")
    return result.stdout


def wait(predicate, message, seconds=6):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if value := predicate():
            return value
        time.sleep(.08)
    raise Blocked(message)


def hypr(*args):
    return run("hyprctl", "-i", "0", *args).decode().strip()


def outputs():
    return {m["name"]: m for m in json.loads(hypr("-j", "monitors", "all")) if not m["disabled"]}


def layout_box(rects):
    return (min(r[0] for r in rects), min(r[1] for r in rects),
            max(x + w for x, y, w, h in rects), max(y + h for x, y, w, h in rects))


def custom_pattern():
    pattern.FONT["5"] = (31, 16, 16, 30, 1, 1, 30)
    original = pattern.shapes

    def shapes(index, width, height, named, _hover, scene, monitors):
        yield from original(index, width, height, named, False, scene, monitors)
        for row, y in enumerate(range(64, height - 12, 128)):
            for col, x in enumerate(range(64, width - 24, 128)):
                yield (40 + 37 * index, 20 + 5 * col, 20 + 5 * row), x, y, 24, 12

    pattern.shapes = shapes


def screenshot(name, path=None):
    if path is None:
        data = run("grim", "-l", "1", "-o", name, "-")
        with Image.open(io.BytesIO(data)) as image:
            return image.convert("RGBA")
    run("grim", "-l", "1", "-o", name, str(path))
    with Image.open(path) as image:
        return image.convert("RGBA")


def input_driver():
    sys.path.append(str(Path(__file__).parent / "gui_fuzz"))
    import desktop_input
    return desktop_input


class Hyprland:
    version = staticmethod(lambda: hypr("version").splitlines()[0])
    picture = staticmethod(screenshot)
    cursor_in_frame = True

    def __init__(self):
        self.original = outputs()
        if len(self.original) != 1:
            raise Blocked("start with a fresh lab desktop with one output")
        self.base = next(iter(self.original))
        self.created = []
        self.serial = 0
        self.mouse = input_driver().Wlroots()
        if hypr("eval", "hl.config({ animations = { enabled = false }, debug = { suppress_errors = true }, cursor = { no_warps = true, inactive_timeout = 0.3 } })") != "ok":
            raise Blocked("Hyprland refused to disable desktop animations")

    def name(self, i):
        return self.base if i == 0 else self.created[i - 1]

    def configure(self, layout):
        for i, monitor in enumerate(layout):
            if i > len(self.created):
                self.serial += 1
                name = f"FLEET-{os.getpid()}-{self.serial}"
                if hypr("output", "create", "headless", name) != "ok":
                    raise Blocked("Hyprland refused to add an output")
                self.created.append(name)
            name = self.name(i)
            mirror = ', mirror=""' if monitor.mirror is None else f', mirror="{self.name(monitor.mirror)}"'
            changed = hypr("eval", f'hl.monitor({{output="{name}", mode="{monitor.width}x{monitor.height}@60",'
                           f' position="{monitor.x}x{monitor.y}", scale={monitor.scale},'
                           f" transform={monitor.rotation // 90}{mirror}}})")
            if changed != "ok":
                raise Blocked("Hyprland refused a monitor rule")
        for name in self.created[len(layout) - 1:][::-1]:
            if outputs().get(name, {}).get("mirrorOf", "none") != "none":
                hypr("eval", f'hl.monitor({{output="{name}", mode="1920x1080@60", position="1920x0",'
                     ' scale=1, transform=0, mirror=""})')
            if hypr("output", "remove", name) != "ok":
                raise Blocked("Hyprland refused to remove an output")
            wait(lambda: name not in outputs(), "Hyprland kept an output after removal", 3)
            self.created.remove(name)
        expected = {self.name(i): (m.width, m.height, m.x, m.y, m.scale, m.rotation // 90)
                    for i, m in enumerate(layout) if m.mirror is None}

        def confirmed():
            actual = outputs()
            active = {name: tuple(o[k] for k in ("width", "height", "x", "y", "scale", "transform"))
                      for name, o in actual.items() if o["mirrorOf"] == "none"}
            mirrors = {self.name(i): self.name(m.mirror) for i, m in enumerate(layout) if m.mirror is not None}
            return active == expected and all(
                actual.get(k, {}).get("mirrorOf") in (v, str(actual.get(v, {}).get("id", "")))
                for k, v in mirrors.items())

        try:
            wait(confirmed, "Hyprland did not confirm requested modes, positions, scales, rotations and mirrors", 2)
        except Blocked as error:
            actual = {name: {k: o[k] for k in ("width", "height", "x", "y", "scale", "transform", "mirrorOf")}
                      for name, o in outputs().items()}
            raise Blocked(f"{error}: {actual}") from None
        # Omarchy's workspace hook can show a transient Lua banner on a
        # synthetic output change. Start the pixel checks with the banner gone.
        hypr("dismissnotify", "-1")
        self.box = layout_box([m.rect for m in layout if m.mirror is None])
        return layout

    def cursor(self):
        return tuple(map(float, hypr("cursorpos").split(",")))

    def send_absolute(self, x, y):
        left, top, right, bottom = self.box
        # Aim inside the requested pixel; exact edges can truncate one pixel early.
        self.mouse._point((1, "IIIII", self.mouse._now(), 4 * (x - left) + 1, 4 * (y - top) + 1,
                           4 * (right - left), 4 * (bottom - top)))

    def move(self, x, y):
        self.send_absolute(x, y)
        actual = self.cursor()
        if any(abs(a - b) >= .6 for a, b in zip(actual, (x, y), strict=True)):
            raise Blocked(f"pointer reached {actual}, expected {(x, y)}")

    def key(self, name):
        self.mouse.key(name, True)
        self.mouse.key(name, False)

    def close(self):
        self.mouse.close()
        original = self.original[self.base]
        self.configure((Monitor(original["width"], original["height"], original["x"], original["y"],
                                original["scale"], original["transform"] * 90),))
        hypr("reload")


class Labwc:
    version = staticmethod(lambda: run("labwc", "--version").decode().strip())
    picture = staticmethod(screenshot)
    cursor_in_frame = True

    def __init__(self):
        self.mouse = input_driver().Wlroots()
        self.names = sorted(self.outputs())
        if self.names != ["HEADLESS-1", "HEADLESS-2"]:
            raise Blocked("use the two-head labwc image")
        self.position = (0, 0)

    @staticmethod
    def outputs():
        try:
            return {o["name"]: o for o in json.loads(run("wlr-randr", "--json"))}
        except Blocked as error:
            if "failed to connect to display" in str(error):
                raise DesktopUnavailable(str(error)) from error
            raise

    def name(self, i):
        return self.names[i]

    def configure(self, layout):
        if len(layout) > len(self.names) or any(m.mirror is not None for m in layout):
            raise Blocked("this labwc session has two independent heads and no mirror control")
        args = []
        for i, m in enumerate(layout):
            args += ["--output", self.name(i), "--on", "--custom-mode", f"{m.width}x{m.height}",
                     "--pos", f"{m.x},{m.y}", "--scale", str(m.scale),
                     "--transform", str(m.rotation) if m.rotation else "normal"]
        if len(layout) == 1:
            args += ["--output", self.name(1), "--off"]

        def confirmed():
            actual = self.outputs()
            for i, m in enumerate(layout):
                head = actual[self.name(i)]
                mode = next((mode for mode in head["modes"] if mode["current"]), {})
                if not head["enabled"] or (mode.get("width"), mode.get("height")) != (m.width, m.height):
                    return False
                if (head["position"] != {"x": m.x, "y": m.y} or abs(head["scale"] - m.scale) > .01
                        or head["transform"] != (str(m.rotation) if m.rotation else "normal")):
                    return False
            return len(layout) == sum(o["enabled"] for o in actual.values())

        if not confirmed():
            run("wlr-randr", *args)
            wait(confirmed, "labwc did not confirm the requested output configuration", 3)
        self.box = layout_box([m.rect for m in layout])
        return layout

    def move(self, x, y):
        Hyprland.send_absolute(self, x, y)
        self.position = (x, y)

    def cursor(self):
        return self.position

    key = Hyprland.key

    def close(self):
        self.mouse.close()


class Xorg:
    version = staticmethod(lambda: subprocess.run(["Xorg", "-version"], capture_output=True, text=True,
                                                  timeout=5).stderr.strip().splitlines()[0])
    cursor_in_frame = False

    def __init__(self):
        self.mouse = input_driver().X11()
        query = run("xrandr", "--query").decode()
        self.names = sorted(re.findall(r"^(DUMMY[0-9]+) (?:dis)?connected", query, re.MULTILINE),
                            key=lambda name: int(name.removeprefix("DUMMY")))
        if not self.names or not self.names[0] == "DUMMY0":
            raise Blocked("use the lab Xorg dummy display")

    def name(self, i):
        return self.names[i]

    def configure(self, layout):
        if len(layout) > len(self.names) or any(m.scale != 1 or m.mirror is not None for m in layout):
            raise Blocked("Xorg dummy needs an independent unscaled output for each monitor")
        dx, dy = min(m.x for m in layout), min(m.y for m in layout)
        layout = tuple(replace(m, x=m.x - dx, y=m.y - dy) for m in layout)
        _, _, right, bottom = layout_box([m.rect for m in layout])
        arguments = ["--fb", f"{right}x{bottom}"]
        rotations = {0: "normal", 90: "left", 180: "inverted", 270: "right"}
        for i, m in enumerate(layout):
            name = self.name(i)
            mode = f"{m.width}x{m.height}"
            if i:
                run("xrandr", "--addmode", name, mode)
            arguments += ["--output", name, "--mode", mode, "--pos", f"{m.x}x{m.y}",
                          "--rotate", rotations[m.rotation]]
            if not i:
                arguments += ["--primary"]
        for name in self.names[len(layout):]:
            arguments += ["--output", name, "--off"]
        run("xrandr", *arguments)
        expected = {self.name(i): m.rect for i, m in enumerate(layout)}
        lines = run("xrandr", "--listactivemonitors").decode().splitlines()[1:]
        active = {}
        for line in lines:
            matched = re.search(r"(\d+)/\d+x(\d+)/\d+([+-]\d+)([+-]\d+)\s+(DUMMY\d+)$", line)
            if matched:
                w, h, x, y, name = matched.groups()
                active[name] = (int(x), int(y), int(w), int(h))
        if active != expected:
            raise Blocked(f"RandR did not confirm independent active outputs: {active}")
        self.rects = expected
        return layout

    def picture(self, name, path):
        from PIL import ImageGrab
        x, y, w, h = self.rects[name]
        image = ImageGrab.grab(bbox=(x, y, x + w, y + h), xdisplay=os.environ["DISPLAY"]).convert("RGBA")
        if path:
            image.save(path)
        return image

    def move(self, x, y):
        run("xdotool", "mousemove", str(x), str(y))

        def location():
            position = run("xdotool", "getmouselocation", "--shell").decode()
            coordinate = dict(line.split("=", 1) for line in position.splitlines())
            return (int(coordinate["X"]), int(coordinate["Y"])) == (x, y)

        wait(location, f"Xorg did not confirm the pointer at {(x, y)}", 2)

    key = Hyprland.key

    def close(self):
        try:
            self.mouse.close()
        finally:
            self.configure((Monitor(),))


def clients():
    return json.loads(hypr("-j", "clients"))


def layers(namespace):
    return [(name, (w["x"], w["y"], w["w"], w["h"]))
            for name, output in json.loads(hypr("-j", "layers")).items()
            for level in output["levels"].values() for w in level if w["namespace"] == namespace]


def intersects(rect, box):
    x, y, w, h = rect
    return x < box[2] and y < box[3] and x + w > box[0] and y + h > box[1]


def occupies(inner, outer):
    x, y, w, h = inner
    ox, oy, ow, oh = outer
    return w > 0 and h > 0 and ox <= x and oy <= y and x + w <= ox + ow and y + h <= oy + oh


def window_fixture():
    import gi
    gi.require_version("Gtk", "3.0")
    from gi.repository import Gtk
    window = Gtk.Window(title="Monitor fleet window")
    window.set_decorated(False)
    window.set_default_size(480, 320)
    area = Gtk.DrawingArea()

    def paint(widget, cr):
        for color, *rect in pattern.shapes(0, widget.get_allocated_width(), widget.get_allocated_height(), True):
            cr.set_source_rgb(*(v / 255 for v in color))
            cr.rectangle(*rect)
            cr.fill()
        return False

    area.connect("draw", paint)
    window.add(area)
    window.connect("destroy", Gtk.main_quit)
    window.show_all()
    Gtk.main()

def kscreen():
    return {m["name"]: m for m in json.loads(run("kscreen-doctor", "-j"))["outputs"]}


def kwin_frame(name, path):
    """Write a cursor-free native-resolution picture from KWin's lab observer."""
    from gi.repository import Gio, GLib

    service = "org.kde.KWin.ScreenShot2"
    bus = Gio.bus_get_sync(Gio.BusType.SESSION)
    read, write = os.pipe()
    descriptors = Gio.UnixFDList.new()
    try:
        descriptors.append(write)
    finally:
        os.close(write)
    with os.fdopen(read, "rb") as pixels:
        options = {"native-resolution": GLib.Variant("b", True), "include-cursor": GLib.Variant("b", False)}
        reply, _ = bus.call_with_unix_fd_list_sync(
            service, "/org/kde/KWin/ScreenShot2", service, "CaptureScreen",
            GLib.Variant("(sa{sv}h)", (name, options, 0)), GLib.VariantType("(a{sv})"),
            Gio.DBusCallFlags.NO_AUTO_START, 5000, descriptors, None)
        del descriptors
        meta, = reply.unpack()
        size = meta["height"] * meta["stride"]
        data = pixels.read(size + 1)
        if len(data) != size or meta["type"] != "raw" or meta["format"] not in (4, 5, 6):
            raise Blocked(f"KWin returned an unexpected frame or format {meta['format']}")
        Image.frombytes("RGB", (meta["width"], meta["height"]), data,
                        "raw", "BGRX", meta["stride"], 1).save(path)


class Plasma:
    version = staticmethod(lambda: run("kwin_wayland", "--version").decode().strip())
    cursor_in_frame = False
    rotations = {0: "normal", 90: "left", 180: "inverted", 270: "right"}

    def __init__(self, directory, observer=None):
        self.names = sorted(kscreen())
        if not 1 <= len(self.names) <= 5 or self.names != [f"Virtual-{i}" for i in range(len(self.names))]:
            raise Blocked("use the lab session with one to five contiguous KWin virtual outputs")
        self.mouse = input_driver().Plasma(absolute=True)
        self.entry = None
        if observer is not None:
            self.observer = observer.resolve(strict=True)
            return
        self.observer = directory / "observe"
        shutil.copyfile(sys.executable, self.observer)
        self.observer.chmod(0o700)
        apps = Path.home() / ".local/share/applications"
        apps.mkdir(parents=True, exist_ok=True)
        self.entry = apps / f"putgd-monitor-fleet-{os.getpid()}.desktop"
        with self.entry.open("x") as entry:
            entry.write("[Desktop Entry]\nType=Application\nName=Monitor Fleet Observer\nNoDisplay=true\n"
                        f'Exec={self.observer} {Path(__file__).resolve()}\n'
                        "X-KDE-DBUS-Restricted-Interfaces=org.kde.KWin.ScreenShot2\n")
        self.refresh()

    @staticmethod
    def refresh():
        subprocess.run(["kbuildsycoca6", "--noincremental"], env=dict(os.environ, XDG_MENU_PREFIX="plasma-"),
                       capture_output=True, timeout=8, check=True)

    def name(self, i):
        return self.names[i]

    def configure(self, layout):
        compatible = all(m.mirror is None and (m.width, m.height) == (1920, 1080) for m in layout)
        if len(layout) > len(self.names) or not compatible:
            raise Blocked("these KWin virtual outputs advertise one 1920×1080 mode apiece")
        dx = min(m.x for m in layout)
        dy = min(m.y for m in layout)
        normalized = tuple(replace(m, x=m.x - dx, y=m.y - dy) for m in layout)
        args = []
        for i, m in enumerate(normalized):
            head = f"output.{self.name(i)}."
            args += [head + "enable", head + f"position.{m.x},{m.y}",
                     head + f"rotation.{self.rotations[m.rotation]}", head + f"scale.{m.scale}"]
        args.extend(f"output.{name}.disable" for name in self.names[len(layout):])
        run("kscreen-doctor", *args)

        def confirmed():
            data = kscreen()
            for i, m in enumerate(normalized):
                head = data[self.name(i)]
                if (not head["enabled"] or head["pos"] != {"x": m.x, "y": m.y}
                        or head["rotation"] != 2 ** (m.rotation // 90) or head["scale"] != m.scale):
                    return False
            return len(normalized) == sum(head["enabled"] for head in data.values())

        wait(confirmed, "KScreen did not confirm the requested normalized positions, scale and rotation", 3)
        return normalized

    def picture(self, name, path):
        run(str(self.observer), "-B", str(Path(__file__).resolve()), "--kwin-frame", name, str(path))
        with Image.open(path) as image:
            return image.convert("RGBA")

    def cursor(self):
        from surface_driver.probe import kwin_windows
        return kwin_windows()["cursor"]

    def move(self, x, y):
        try:
            self.mouse.move_to(x, y)
        except input_driver().NoInput:
            pass
        for _ in range(8):
            a, b = self.cursor()
            if abs(a - x) < .1 and abs(b - y) < .1:
                return
            self.mouse._rel(x - a, y - b)
            time.sleep(.04)
        raise Blocked(f"KWin did not confirm pointer at {(x, y)}; last seen at {(a, b)}")

    key = Hyprland.key

    def close(self):
        try:
            self.mouse.close()
            self.configure((Monitor(),))
        finally:
            if self.entry is not None:
                self.entry.unlink()
                self.refresh()


GNOME_OBSERVER = "monitor-fleet@lab.test"
GNOME_OBSERVER_JS = """\
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Shell from 'gi://Shell';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

Gio._promisify(Shell.Screenshot.prototype, 'screenshot_area');
const xml = `<node><interface name="org.putgd.MonitorFleet">
<method name="Frame"><arg type="i" direction="in"/><arg type="i" direction="in"/>
<arg type="i" direction="in"/><arg type="i" direction="in"/><arg type="s" direction="out"/></method>
<method name="Pointer"><arg type="i" direction="out"/><arg type="i" direction="out"/></method>
<method name="Windows"><arg type="i" direction="in"/><arg type="a(iiii)" direction="out"/></method>
<method name="HideOverview"/>
</interface></node>`;

export default class MonitorFleet extends Extension {
    enable() {
        this.bus = Gio.DBusExportedObject.wrapJSObject(xml, this);
        this.bus.export(Gio.DBus.session, '/org/putgd/MonitorFleet');
    }
    disable() {
        this.bus.unexport();
    }
    Pointer() {
        return global.get_pointer().slice(0, 2).map(Math.round);
    }
    Windows(pid) {
        return global.get_window_actors().map(a => a.meta_window)
            .filter(w => w.get_pid() === pid).map(w => {
                const rect = w.get_frame_rect();
                return [rect.x, rect.y, rect.width, rect.height];
            });
    }
    HideOverview() {
        Main.overview.hide();
    }
    async FrameAsync([x, y, w, h], invocation) {
        const stream = Gio.MemoryOutputStream.new_resizable();
        try {
            if (Main.sessionMode.isLocked || w <= 0 || h <= 0 || w * h > 40000000)
                throw new Error('Invalid lab frame');
            await new Shell.Screenshot().screenshot_area(x, y, w, h, stream);
            stream.close(null);
            invocation.return_value(new GLib.Variant('(s)', [GLib.base64_encode(stream.steal_as_bytes().get_data())]));
        } catch (error) {
            invocation.return_dbus_error('org.putgd.MonitorFleet.Frame', String(error.message));
        }
    }
}
"""


def stage_gnome_observer():
    root = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share"))
    directory = root / "gnome-shell/extensions" / GNOME_OBSERVER
    directory.mkdir(mode=0o700, parents=True)
    metadata = {"uuid": GNOME_OBSERVER, "name": "Monitor Fleet Witness", "shell-version": ["50"],
                "description": "Reference pictures in a disposable lab desktop"}
    (directory / "metadata.json").write_text(json.dumps(metadata) + "\n")
    (directory / "extension.js").write_text(GNOME_OBSERVER_JS)


class Gnome:
    version = staticmethod(lambda: run("gnome-shell", "--version").decode().strip())
    cursor_in_frame = False

    def __init__(self):
        from gi.repository import Gio, GLib
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION)
        self.variant, self.dbus_error = GLib.Variant, GLib.Error
        self.mouse = None
        _, monitors, _, _ = self.display("GetCurrentState")
        self.modes = {spec[0]: modes for spec, modes, _ in monitors}
        self.names = sorted(self.modes)
        if not 1 <= len(self.names) <= 5 or any(not name.startswith("Meta-") for name in self.names):
            raise Blocked("use the lab GNOME session with one to five Meta virtual displays")
        self.head_modes = [tuple((w, h, scale) for _, w, h, _, _, scales, _ in self.modes[name]
                                 for scale in SCALES if scale in scales
                                 and (w / scale).is_integer() and (h / scale).is_integer())
                           for name in self.names]
        if any(not modes for modes in self.head_modes):
            raise Blocked("Mutter did not advertise a compatible mode for every virtual display")
        self.observe("HideOverview")

    def request(self, service, path, interface, method, arguments):
        try:
            return self.bus.call_sync(service, path, interface, method, arguments, None, 0, 7000, None).unpack()
        except self.dbus_error as error:
            raise Blocked(f"{method}: {error.message[-200:]}") from error

    def display(self, method, arguments=None):
        interface = "org.gnome.Mutter.DisplayConfig"
        return self.request(interface, "/org/gnome/Mutter/DisplayConfig", interface, method, arguments)

    def observe(self, method, arguments=None):
        return self.request("org.gnome.Shell", "/org/putgd/MonitorFleet", "org.putgd.MonitorFleet", method, arguments)

    def name(self, i):
        return self.names[i]

    def configure(self, layout):
        if len(layout) > len(self.names) or any(m.mirror is not None for m in layout):
            raise Blocked("the lab GNOME session has fewer independent outputs than this layout requires")
        if self.mouse:
            self.mouse.close()
            self.mouse = None
        serial, _, _, properties = self.display("GetCurrentState")
        dx, dy = min(m.x for m in layout), min(m.y for m in layout)
        layout = tuple(replace(m, x=m.x - dx, y=m.y - dy) for m in layout)
        self.rects = {self.name(i): m.rect for i, m in enumerate(layout)}
        arranged = []
        for i, m in enumerate(layout):
            name = self.name(i)
            choice = next((mode[0] for mode in self.modes[name] if tuple(mode[1:3]) == (m.width, m.height)
                           and m.scale in mode[5]), None)
            if choice is None:
                raise Blocked(f"Mutter did not advertise {m.width}×{m.height} at {m.scale} on {name}")
            arranged.append((m.x, m.y, float(m.scale), m.rotation // 90, i == 0, [(name, choice, {})]))
        flags = {"layout-mode": self.variant("u", properties["layout-mode"])}
        self.display("ApplyMonitorsConfig", self.variant("(uua(iiduba(ssa{sv}))a{sv})", (serial, 1, arranged, flags)))
        _, _, logical, _ = self.display("GetCurrentState")
        observed = {(spec[0], x, y, scale, turn) for x, y, scale, turn, _, heads, _ in logical for spec in heads}
        expected = {(self.name(i), m.x, m.y, m.scale, m.rotation // 90) for i, m in enumerate(layout)}
        if observed != expected:
            raise Blocked("Mutter did not confirm positions, rotations and scales")
        # The remote input stream belongs to the current set of logical outputs.
        time.sleep(.5)
        try:
            self.mouse = input_driver().Gnome()
        except self.dbus_error as error:
            raise DesktopUnavailable("Mutter did not open a remote input stream after the output change") from error
        return layout

    def picture(self, name, path=None):
        x, y, width, height = self.rects[name]
        frame = self.area((x, y, x + width, y + height))
        if path is not None:
            frame.save(path)
        return frame

    def area(self, bounds):
        x, y, right, bottom = bounds
        encoded, = self.observe("Frame", self.variant("(iiii)", (x, y, right - x, bottom - y)))
        with Image.open(io.BytesIO(base64.b64decode(encoded))) as image:
            return image.convert("RGBA")

    def move(self, x, y):
        for _ in range(8):
            a, b = self.observe("Pointer")
            if (a, b) == (x, y):
                return
            self.mouse.rel(x - a, y - b)
            time.sleep(.04)
        raise Blocked(f"Mutter did not confirm pointer at {(x, y)}, last saw {(a, b)}")

    def geometry(self, pid):
        windows, = self.observe("Windows", self.variant("(i)", (pid,)))
        return sorted(windows)

    key = Hyprland.key

    def close(self):
        if self.mouse:
            self.mouse.close()


@contextmanager
def fixture(directory):
    proc = subprocess.Popen([sys.executable, __file__, "--pattern", "--output", str(directory), "--named"])
    try:
        path = directory / "ready.json"
        wait(path.exists, "native GTK patterns did not cover the requested outputs", 12)
        ready = json.loads(path.read_text())
        backend = "X11" if os.environ.get("XDG_SESSION_TYPE") == "x11" else "Wayland"
        if ready["pid"] != proc.pid or backend not in ready["backend"]:
            raise Blocked(f"fixture did not identify as a native {backend} window")
        yield ready
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=5)


def compose(screens, box):
    left, top, right, bottom = box
    parts = []
    for monitor, image in screens:
        x, y, w, h = monitor.rect
        a, b, c, d = max(x, left), max(y, top), min(x + w, right), min(y + h, bottom)
        if a < c and b < d:
            parts.append((monitor, image, (a, b, c, d)))
    if not parts:
        raise Blocked("selection has no visible pixels")
    if len(parts) == 1 and parts[0][2] == box:
        m, image, _ = parts[0]
        return image.crop((math.floor((left - m.x) * m.scale), math.floor((top - m.y) * m.scale),
                           math.ceil((right - m.x) * m.scale), math.ceil((bottom - m.y) * m.scale))), None
    scale = max(m.scale for m, _, _ in parts)
    ox, oy = math.floor(left * scale), math.floor(top * scale)
    canvas = Image.new("RGBA", (math.ceil(right * scale) - ox, math.ceil(bottom * scale) - oy))
    resampled = Image.new("L", canvas.size)
    for m, image, (a, b, c, d) in parts:
        px, py = math.floor(a * scale) - ox, math.floor(b * scale) - oy
        size = (math.ceil(c * scale) - ox - px, math.ceil(d * scale) - oy - py)
        src = ((a - m.x) * m.scale, (b - m.y) * m.scale, (c - m.x) * m.scale, (d - m.y) * m.scale)
        canvas.paste(image.resize(size, Image.Resampling.NEAREST, box=src), (px, py))
        source_size = src[2] - src[0], src[3] - src[1]
        if size != source_size or any(v != round(v) for v in src):
            resampled.paste(255, (px, py, px + size[0], py + size[1]))
    return canvas, resampled if resampled.getbbox() else None


def color_delta(first, second):
    red, green, blue = ImageChops.difference(first.convert("RGB"), second.convert("RGB")).split()
    return ImageChops.lighter(ImageChops.lighter(red, green), blue)


def difference(actual, expected, resampled=None, cursor=None, noise=None):
    if actual.size != expected.size:
        return {"actualSize": actual.size, "expectedSize": expected.size}
    # Black or transparent is blank. Compare all other pixels exactly except
    # one native pixel beside color transitions on resampled outputs.
    actual_rgb = actual.convert("RGB")
    expected_rgb = expected.convert("RGB")
    bad = color_delta(actual_rgb, expected_rgb)
    if resampled is not None:
        flat = Image.new("L", expected.size, 255)
        for channel in expected_rgb.split():
            edges = ImageChops.difference(channel.filter(ImageFilter.MaxFilter(3)),
                                          channel.filter(ImageFilter.MinFilter(3)))
            flat = ImageChops.darker(flat, edges.point(lambda value: 0 if value else 255))
        bad = ImageChops.multiply(bad, ImageChops.lighter(flat, ImageChops.invert(resampled)))
    missing = ImageChops.subtract(expected.getchannel("A"), actual.getchannel("A"))
    garbage = ImageChops.multiply(actual_rgb.convert("L"),
                                  ImageChops.invert(expected.getchannel("A")))
    bad = ImageChops.lighter(bad, ImageChops.lighter(missing, garbage))
    if noise is not None:
        bad = ImageChops.multiply(bad, ImageChops.invert(noise))
    for rectangle in cursor or ():
        ImageDraw.Draw(bad).rectangle(rectangle, fill=0)
    if box := bad.getbbox():
        return {"mismatchBox": box, "pixels": sum(bad.histogram()[1:]), "maxPixelDelta": bad.getextrema()[1]}
    return {}


class Fleet:
    def __init__(self, args):
        self.args = args
        self.directory = args.output.resolve()
        self.directory.mkdir(mode=0o700)
        self.archive = self.directory / "saved"
        self.cli = ["putgd-cli"]
        appimage = Path.home() / ".local/bin/putgd.AppImage"
        if appimage.is_file():
            self.cli = [str(appimage), "--cli"]
        version = json.loads(run(*self.cli, "--version-json"))
        if version["gitCommit"] != args.commit or version["dirty"] is not False:
            raise Blocked("the installed package is a different build")
        settings = self.call("settings.get")
        if settings["document"].get("destinations") or settings["destinationStatus"].get("activeProfileId"):
            raise Blocked("use a fresh profile with no upload destinations")
        patch = {
            "archive": {"root": str(self.archive), "keepUploads": True,
                        "folders": dict.fromkeys(("images", "videos", "text", "other"))},
            "actions": {kind: {"destination": "local", "profileId": None}
                        for kind in ("monitor", "desktop", "region", "window")},
            "preferences": {"notifications": False, "regionSelectionMode": "live"},
        }
        if mib := getattr(args, "queued_image_mib", None):
            patch["limits"] = {"pendingImageBytes": mib * 1024 * 1024}
        self.call("settings.patch", expectedRevision=settings["metadata"]["observedRevision"], patch=patch)
        source = self.call("capabilities")["source"]
        desktop = os.environ["XDG_CURRENT_DESKTOP"]
        if os.environ.get("XDG_SESSION_TYPE") == "x11":
            self.desktop = Xorg()
        elif desktop == "KDE":
            self.desktop = Plasma(self.directory, getattr(args, "kwin_observer", None))
        elif "Budgie" in desktop:
            self.desktop = Labwc()
        elif "GNOME" in desktop:
            self.desktop = Gnome()
        else:
            self.desktop = Hyprland()
        capture = source["capture"]["desktop"]
        self.receipt("run", version=version, seed=args.seed, compositor=self.desktop.version(),
                     backend=source["adapter"], protocol=capture.get("protocol") or capture.get("interface"),
                     queuedImageMiB=self.call("settings.get")["document"]["limits"].get("pendingImageBytes", 64 * 1024 * 1024) // (1024 * 1024),
                     unrotated=args.unrotated, quick=args.quick, desktopCapture=not args.skip_desktop,
                     started=datetime.now(timezone.utc).isoformat())
        self.failures = 0
        self.blocked = 0
        self.invalid = 0
        self.refused = 0

    def receipt(self, kind, **result):
        line = json.dumps({"kind": kind, **result})
        print(line, flush=True)
        with (self.directory / "results.jsonl").open("a") as stream:
            stream.write(line + "\n")

    def call(self, method, **params):
        reply = subprocess.run([*self.cli, method, json.dumps(params)], capture_output=True, timeout=15)
        data = json.loads(reply.stdout)
        if not data["ok"]:
            raise CaptureError(data["error"]["code"], data["error"].get("message", ""))
        return data["result"]

    def invoke(self, action, **params):
        return self.call("action.invoke", action=action, **params)["operationId"]

    def inspect(self, id_):
        result = self.call("operation.inspect", id=id_)
        return result.get("operation", result)

    def saved(self, operation):
        terminal = ("completed", "failed", "cancelled")

        def finished():
            reply = self.inspect(operation)
            return reply if reply["state"] in terminal else None

        try:
            reply = wait(finished, "capture did not finish", 8)
        except Blocked:
            self.call("operation.cancel", id=operation)
            raise
        if reply["state"] != "completed" or len(reply["items"]) != 1:
            error = reply.get("error", {})
            raise CaptureError(error.get("code") or reply["state"], error.get("message", ""))
        path = Path(reply["items"][0]["local"]["path"]).resolve()
        if not path.is_relative_to(self.archive):
            raise Blocked("the capture did not save in the isolated archive")
        with Image.open(path) as image:
            loaded = image.convert("RGBA")
        path.unlink()
        return loaded

    def fresh(self, screens, bounds):
        """Read just the outputs that can contribute pixels to these bounds."""
        selected = []
        for i, (monitor, _) in enumerate(screens):
            x, y, w, h = monitor.rect
            if x >= bounds[2] or y >= bounds[3] or x + w <= bounds[0] or y + h <= bounds[1]:
                continue
            name = self.screen_names[i]
            path = None if not isinstance(self.desktop, Plasma) else self.case / f"live-{i + 1}.png"
            frame = self.desktop.picture(name, path)
            if frame.size != monitor.native:
                raise Invalid(f"the compositor changed monitor {i + 1} from {monitor.native} to {frame.size}")
            selected.append((monitor, frame))
        return compose(selected, bounds)

    def fixture_geometry(self):
        if isinstance(self.desktop, Hyprland):
            rows = [(*w["at"], *w["size"], w["fullscreen"]) for w in clients() if w["pid"] == self.fixture_pid]
            return sorted(rows)
        if isinstance(self.desktop, Plasma):
            from surface_driver.probe import kwin_windows
            return sorted(tuple(w["content"]) for w in kwin_windows()["windows"] if w["pid"] == self.fixture_pid)
        if isinstance(self.desktop, Gnome):
            return self.desktop.geometry(self.fixture_pid)
        return None

    def confirm_geometry(self, geometry):
        if geometry is not None and geometry != self.fixture_geometry():
            raise Invalid("the compositor moved or resized the test pattern during capture")

    def cursor_mask(self, box, scale):
        if not self.desktop.cursor_in_frame:
            return None
        x, y = self.desktop.cursor()
        x, y = (x - box[0]) * scale, (y - box[1]) * scale
        # Hyprland can bake its software cursor into a headless output frame.
        return (x - 3 * scale, y - 3 * scale, x + 23 * scale, y + 30 * scale)

    def check(self, label, action, expected=None, resampled=None, gesture=None, bounds=None, scale=1, **params):
        noise = None
        cursor = []
        if bounds:
            box = (bounds[0], bounds[1], bounds[0] + bounds[2], bounds[1] + bounds[3]) if action == "monitor" else bounds
            geometry = self.fixture_geometry()
            rect = (box[0], box[1], box[2] - box[0], box[3] - box[1])
            native_area = (isinstance(self.desktop, Gnome) and action in ("region", "repeat")
                           and any(occupies(rect, monitor.rect) for monitor, _ in self.screens))
            # Mutter can round colors differently when sampling a whole output
            # and when painting the same pixels straight into an area frame.
            expected, resampled = ((self.desktop.area(box), None) if native_area
                                   else self.fresh(self.screens, box))
            if mask := self.cursor_mask(box, scale):
                cursor.append(mask)
            if not native_area and any(frame.getchannel("R").getbbox() for _, frame in self.noise):
                noise_frame, _ = compose(self.noise, box)
                noise = noise_frame.getchannel("R")
        capture_error = None
        try:
            operation = self.invoke(action, **params)
            if gesture:
                try:
                    gesture(operation)
                except (Blocked, CaptureError, Invalid):
                    self.call("operation.cancel", id=operation)
                    raise
            actual = self.saved(operation)
        except CaptureError as error:
            capture_error = error
        except Blocked as error:
            self.blocked += 1
            self.receipt("check", layout=self.case.name, check=label, result="blocked", reason=str(error))
            return False
        if bounds:
            self.confirm_geometry(geometry)
            current = self.desktop.area(box) if native_area else self.fresh(self.screens, box)[0]
            if mask := self.cursor_mask(box, scale):
                cursor.append(mask)
            if difference(current, expected, cursor=cursor, noise=noise):
                expected.save(self.case / f"{label}-reference-before.png")
                current.save(self.case / f"{label}-reference-after.png")
                raise Invalid(f"the compositor reference changed around {label}")
        if capture_error is not None:
            refused = str(capture_error) in ("image_limit", "image_memory_limit")
            self.refused += refused
            self.failures += not refused
            if expected is not None and not refused:
                expected.save(self.case / f"{label}-expected.png")
            self.receipt("check", layout=self.case.name, check=label, result="refused" if refused else "failed",
                         reason=str(capture_error), message=capture_error.message,
                         referenceSize=expected.size if expected else None)
            return False
        detail = difference(actual, expected, resampled, cursor, noise)
        if detail:
            excess = (actual.width - expected.width, actual.height - expected.height)
            if (action in ("region", "repeat") and scale > 1 and resampled is None
                    and excess in ((1, 0), (0, 1), (1, 1))
                    and not difference(actual.crop((0, 0, expected.width, expected.height)),
                                       expected, cursor=cursor, noise=noise)):
                detail["extraEdgePixels"] = {"right": excess[0], "bottom": excess[1]}
            self.failures += 1
            actual.save(self.case / f"{label}-actual.png")
            expected.save(self.case / f"{label}-expected.png")
            if isinstance(self.desktop, Plasma):
                for frame in self.case.glob("live-*.png"):
                    shutil.copyfile(frame, self.case / f"{label}-{frame.name}")
        self.receipt("check", layout=self.case.name, check=label, result="failed" if detail else "passed", **detail)
        return not detail

    def drag(self, operation, rect):
        def ready():
            state = self.inspect(operation)
            if state["state"] in ("failed", "cancelled"):
                raise CaptureError(state["error"]["code"])
            return state["state"] == "acquiring" or state["phase"] == "acquiring"

        wait(ready, "region selector did not enter acquisition")
        time.sleep(.25)
        x, y, r, b = rect
        self.desktop.move(x, y)
        self.confirm_geometry(self.baseline_geometry)
        self.desktop.mouse.button("left", True)
        try:
            self.desktop.move(r, b)
        finally:
            self.desktop.mouse.button("left", False)

    def verdict(self, label, okay, **details):
        self.failures += not okay
        self.receipt("check", layout=self.case.name, check=label,
                     result="passed" if okay else "failed", **details)

    def try_check(self, label, exercise):
        try:
            exercise()
        except (Blocked, CaptureError) as error:
            self.blocked += 1
            self.receipt("check", layout=self.case.name, check=label, result="blocked", reason=str(error))

    def placements(self, screens):
        monitor, _ = screens[-1]
        name = self.desktop.name(len(screens) - 1)
        self.desktop.move(monitor.x + monitor.rect[2] // 2, monitor.y + monitor.rect[3] // 2)
        operation = self.invoke("monitor", delaySeconds=5)
        try:
            geometry = wait(lambda: layers("putgd-capture-countdown"), "countdown layer did not appear", 2)
            proof = self.case / "countdown.png"
            screenshot(name, proof)
            self.verdict("countdown-placement", len(geometry) == 1 and geometry[0][0] == name
                         and occupies(geometry[0][1], monitor.rect), geometry=geometry)
        finally:
            self.call("operation.cancel", id=operation)
        operation = self.invoke("region")
        try:
            wait(lambda: layers("putgd-region-selector"), "selector layers did not appear", 3)
            time.sleep(.2)
            geometry = layers("putgd-region-selector")
            wanted = {self.desktop.name(i): m.rect for i, (m, _) in enumerate(screens)}
            screenshot(name, self.case / "selector.png")
            self.verdict("selector-placement", dict(geometry) == wanted, geometry=geometry)
        finally:
            self.desktop.key("esc")
            wait(lambda: not layers("putgd-region-selector"), "selector did not close after Escape", 3)

    def settings_placement(self, screens):
        def own():
            return next((w for w in clients() if w["class"] in ("putgd", "putgd-ui") and w["title"] == "put.gd"), None)

        def close(window):
            address = window["address"]
            hypr("dispatch", f'hl.dsp.window.close({{window="address:{address}"}})')
            wait(lambda: not own(), "put.gd's Settings window did not close", 3)

        if existing := own():
            close(existing)
        index = len(screens) - 1
        m, _ = screens[index]
        self.desktop.move(m.x + m.rect[2] // 2, m.y + m.rect[3] // 2)
        self.call("ui.show", view="settings")
        window = wait(own, "Hyprland did not list put.gd's Settings window")
        try:
            geometry = (*window["at"], *window["size"])
            screenshot(self.desktop.name(index), self.case / "settings-placement.png")
            self.verdict("settings-placement", occupies(geometry, m.rect), geometry=geometry, output=m.rect)
        finally:
            close(window)

    def crossing_window(self, screens):
        rects = [m.rect for m, _ in screens]
        crossing = next((box for label, box in region_cases(rects) if label.endswith("-border")), None)
        if crossing is None:
            raise Blocked("no shared edge for a two-output window")
        a, b, c, d = crossing
        proc = subprocess.Popen([sys.executable, __file__, "--window"])
        try:
            find = lambda: next((w for w in clients() if w["pid"] == proc.pid and w["title"] == "Monitor fleet window"), None)
            original = wait(find, "Hyprland did not map the synthetic window")
            address = "address:" + original["address"]
            x, y = (a + c) // 2 - 240, (b + d) // 2 - 160
            for action in (f'float({{action="enable",window="{address}"}})',
                           f'resize({{x=480,y=320,window="{address}"}})',
                           f'move({{x={x},y={y},window="{address}"}})'):
                if hypr("dispatch", "hl.dsp.window." + action) != "ok":
                    raise Blocked("Hyprland refused to float and place the synthetic window")
            window = wait(lambda: (w := find()) and w["at"] == [x, y] and w["size"] == [480, 320] and w,
                          "Hyprland did not confirm the window geometry")
            center = ((a + c) // 2 - 12, (b + d) // 2 - 12)
            self.desktop.move(*center)
            self.desktop.mouse.button("left", True)
            self.desktop.mouse.button("left", False)
            wait(lambda: json.loads(hypr("-j", "activewindow")).get("address") == window["address"],
                 "the crossing window did not take focus through a real click")
            stable_id = str(window["stableId"])
            path = self.case / "window-reference.png"
            run("grim", "-T", stable_id, str(path))
            with Image.open(path) as image:
                expected = image.convert("RGBA")
            self.check("crossing-window", "window", expected)
            path = self.case / "window-reference-after.png"
            run("grim", "-T", stable_id, str(path))
            with Image.open(path) as image:
                if difference(image.convert("RGBA"), expected):
                    raise Invalid("the crossing window's compositor picture changed during capture")
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=5)

    def recording(self, screens, kind):
        m, _ = next(((m, image) for m, image in screens if m.rotation or m.scale != 1), screens[-1])
        index = [head for head, _ in screens].index(m)
        x, y, w, h = m.rect
        box = (x + 200, y + 200, x + 520, y + 440) if kind == "region" else (x, y, x + w, y + h)
        self.desktop.move(x + 200, y + 200)
        target = {"kind": kind}
        if kind == "monitor":
            target["identity"] = self.desktop.name(index)
        rid = self.call("recording.prepare", target=target, format="mp4", codec="h264", fps=15,
                        audio={"system": False, "microphone": False}, clickHighlights=False)["recordingId"]

        def recording_state():
            info = self.call("recording.inspect", id=rid)
            if info.get("state") == "failed":
                raise CaptureError(info.get("error", {}).get("code", "recording failed"))
            return info

        label = f"{kind}-recording"
        try:
            if kind == "region":
                wait(lambda: recording_state().get("selecting"), "recording selector did not open", 8)
                time.sleep(.25)
                self.desktop.move(*box[:2])
                self.desktop.mouse.button("left", True)
                try:
                    self.desktop.move(*box[2:])
                finally:
                    self.desktop.mouse.button("left", False)
            ready = wait(lambda: (info := recording_state())["state"] == "ready" and info,
                         "recording never became ready", 12)
            if isinstance(self.desktop, Hyprland):
                def verify_bar():
                    screen_rects = {self.desktop.name(i): screen.rect for i, (screen, _) in enumerate(screens)}
                    placed = wait(lambda: [(head, rect) for head, rect in layers("putgd-record")
                                            if head in screen_rects and 160 <= rect[2] < screen_rects[head][2]
                                            and 40 <= rect[3] <= 140],
                                  "the recording controls did not map as a layer", 3)
                    head, _ = placed[-1]
                    screenshot(head, self.case / f"{label}-bar.png")
                    outside_expected = ready.get("overlayPlacement") == "outside"
                    fits = any(occupies(rect, screen_rects[output]) and
                               (not outside_expected or not intersects(rect, box)) for output, rect in placed)
                    self.verdict(f"{label}-bar", fits, geometry=placed,
                                 placement=ready.get("overlayPlacement"))

                self.try_check(f"{label}-bar", verify_bar)
            self.call("recording.overlay", id=rid, visible=False)
            self.call("recording.start", id=rid)
            time.sleep(.35)
            geometry = self.fixture_geometry()
            expected, _ = self.fresh(screens, box)
            expected.save(self.case / f"{label}-reference.png")
            time.sleep(2.1)
            self.confirm_geometry(geometry)
            last_reference, _ = self.fresh(screens, box)
            if difference(last_reference, expected):
                raise Invalid(f"the compositor reference moved during {label}")
            self.call("recording.stop", id=rid)
            clip = self.case / f"{label}.mp4"
            self.call("recording.saveCopy", id=rid, path=str(clip), overwrite=False)

            def exported():
                report = recording_state().get("lastExport") or {}
                if report.get("status") == "failed":
                    raise CaptureError("local recording export failed")
                return report.get("status") == "saved"

            wait(exported, "recording export did not finish", 25)
            sizes, scores = [], []
            for timepoint in ("0.6", "1.4"):
                frame = self.case / f"{label}-{timepoint}.png"
                run("ffmpeg", "-nostdin", "-v", "error", "-ss", timepoint, "-i", str(clip),
                    "-frames:v", "1", str(frame))
                with Image.open(frame) as image:
                    sizes.append(image.size)
                    delta = color_delta(image.resize((64, 64), Image.Resampling.BOX),
                                        expected.resize((64, 64), Image.Resampling.BOX))
                    scores.append(round(ImageStat.Stat(delta).mean[0], 2))
            self.verdict(label, all(size == expected.size for size in sizes) and max(scores) < 10,
                         actualSizes=sizes, expectedSize=expected.size, meanColorErrors=scores,
                         target=ready.get("target"))
        finally:
            self.call("recording.cancel", id=rid)

    def transition(self, label, start, end, selecting):
        self.case = self.directory / label
        self.case.mkdir()
        settled = self.desktop.configure(start)
        operation = None
        try:
            with fixture(self.case / "fixture") as drawn:
                screens = self.prepare_fixture(settled, drawn)
                m, _ = screens[0]
                x, y = m.x + 200, m.y + 200
                box = (x, y, x + 120, y + 100)
                self.desktop.move(x, y)
                if not self.check("remember-region", "region", *compose(screens, box),
                                  gesture=lambda op: self.drag(op, box), bounds=box, scale=m.scale):
                    raise Blocked("could not establish a region to repeat before the change")
                if selecting:
                    operation = self.invoke("region")
                    wait(lambda: layers("putgd-region-selector"), "could not see the active selector", 4)
                changed = self.desktop.configure(end)
                if operation:
                    ended = wait(lambda: (r := self.inspect(operation)) and
                                 r["state"] in ("completed", "failed", "cancelled") and r,
                                 "selector did not end after the confirmed layout change", 5)
                    self.verdict("selector-after-change", ended.get("error", {}).get("code") == "display_changed"
                                 and not ended["items"], state=ended["state"], error=ended.get("error", {}).get("code"),
                                 message=ended.get("error", {}).get("message"))
                message = ""
                try:
                    stale = self.invoke("repeat")
                except CaptureError as error:
                    code, message = str(error), error.message
                else:
                    try:
                        unexpected = self.saved(stale)
                    except CaptureError as error:
                        code, message = str(error), error.message
                    else:
                        unexpected.save(self.case / "unexpected-repeat.png")
                        code = "saved"
                self.verdict("repeat-after-change", code == "repeat_layout_changed", code=code, message=message)
            with fixture(self.case / "after-fixture") as drawn:
                screens = self.prepare_fixture(changed, drawn)
                head, _ = screens[-1]
                self.desktop.move(head.x + 40, head.y + 160)
                self.check("next-monitor-after-change", "monitor", bounds=head.rect, scale=head.scale)
        finally:
            if operation and self.inspect(operation)["state"] not in ("completed", "failed", "cancelled"):
                self.call("operation.cancel", id=operation)

    def references(self, layout, drawn):
        screens = []
        self.noise = []
        time.sleep(.5)  # Hide the compositor cursor before reading the independent frames.
        for i, m in enumerate(layout):
            if m.mirror is not None:
                continue
            x, y, w, h = m.rect
            matching = [f for f in drawn if (f["x"], f["y"], f["width"], f["height"]) == m.rect]
            if len(matching) != 1:
                raise Blocked(f"monitor {i + 1} has no separately placed GTK fixture")
            order = matching[0]["index"]
            name = self.desktop.name(i)
            path = self.case / f"reference-{i + 1}.png"
            observed = self.desktop.picture(name, path)
            if observed.size != m.native:
                raise Blocked(f"monitor {i + 1} showed size {observed.size}, expected {m.native}")
            mask = Image.new("L", m.native)
            for _ in range(2):
                time.sleep(.08)
                frame = self.desktop.picture(name, path)
                if frame.size != m.native:
                    raise Blocked("the compositor frame changed size")
                mask = ImageChops.lighter(mask, color_delta(frame, observed).point(lambda n: 255 if n else 0))
                observed = frame
            unstable = mask.histogram()[255]
            if unstable > observed.width * observed.height * .0002:
                mask.save(self.case / f"reference-{i + 1}-unstable.png")
                raise Blocked(f"{unstable} compositor pixels changed between reference frames on monitor {i + 1}")
            if unstable:
                mask.save(self.case / f"reference-{i + 1}-unstable.png")
                self.receipt("reference-noise", layout=self.case.name, monitor=i + 1, pixels=unstable)
            self.noise.append((m, mask.convert("RGBA")))
            # Sample the position marks inside each tile to verify the fixture
            # covered this output independently of the put.gd capture.
            samples = [(col, row, a + 12, b + 6) for row, b in enumerate(range(64, h - 12, 128))
                       for col, a in enumerate(range(64, w - 24, 128))]
            matches = sum(all(abs(a - b) <= 4 for a, b in zip(
                observed.getpixel((int(px * m.scale), int(py * m.scale)))[:3],
                (40 + 37 * order, 20 + 5 * col, 20 + 5 * row), strict=True))
                for col, row, px, py in samples)
            if not samples or matches / len(samples) < .95:
                raise Blocked(f"monitor {i + 1} showed {matches}/{len(samples)} position marks")
            screens.append((m, observed))
        return screens

    def prepare_fixture(self, layout, drawn):
        self.fixture_pid = drawn["pid"]
        self.screen_names = [self.desktop.name(i) for i, m in enumerate(layout) if m.mirror is None]
        if isinstance(self.desktop, Xorg) and os.environ.get("XDG_CURRENT_DESKTOP") == "KDE":
            osd = "org.kde.kscreen.osdService"
            run("busctl", "--user", "call", osd, "/org/kde/kscreen/osdService", osd, "hideOsd")
        self.screens = self.references(layout, drawn["monitors"])
        self.baseline_geometry = self.fixture_geometry()
        self.receipt("reference-ready", layout=self.case.name, screens=len(self.screens))
        return self.screens

    def layout(self, name, layout):
        self.case = self.directory / name
        self.case.mkdir()
        self.receipt("layout", layout=name, monitors=[asdict(m) for m in layout])
        before, blocked, refused = self.failures, self.blocked, self.refused
        try:
            layout = self.desktop.configure(layout)
            self.receipt("confirmed-layout", layout=name, monitors=[asdict(m) for m in layout])
            for m in layout:
                if m.mirror is None:
                    self.desktop.move(m.x + 20, m.y + 70)
                    break
            with fixture(self.case / "fixture") as drawn:
                screens = self.prepare_fixture(layout, drawn)
                rects = [m.rect for m, _ in screens]
                for i, (monitor, _) in enumerate(screens):
                    self.desktop.move(monitor.x + 32, monitor.y + 72)
                    self.check(f"monitor-{i + 1}", "monitor", bounds=monitor.rect, scale=monitor.scale)
                desktop_box = layout_box(rects)
                scale = max(m.scale for m, _ in screens)
                width = math.ceil(desktop_box[2] * scale) - math.floor(desktop_box[0] * scale)
                height = math.ceil(desktop_box[3] * scale) - math.floor(desktop_box[1] * scale)
                if self.args.skip_desktop:
                    self.receipt("check", layout=name, check="desktop", result="deferred", referenceSize=[width, height])
                elif width * height > MAX_REFERENCE_PIXELS:
                    self.blocked += 1
                    self.receipt("check", layout=name, check="desktop", result="blocked",
                                 reason="reference canvas exceeds 100 megapixels")
                else:
                    self.check("desktop", "desktop", bounds=desktop_box, scale=scale)
                repeated = False
                for label, box in region_cases(rects):
                    if self.args.only_region and label != self.args.only_region:
                        continue
                    if self.args.quick and not (label.endswith("inside") or label.startswith("heads-")):
                        continue
                    if (box[2] - box[0]) * (box[3] - box[1]) * scale ** 2 > MAX_REFERENCE_PIXELS:
                        self.blocked += 1
                        self.receipt("check", layout=name, check=label, result="blocked",
                                     reason="reference canvas exceeds 100 megapixels")
                        continue
                    try:
                        self.desktop.move(*box[:2])
                    except Blocked as error:
                        self.blocked += 1
                        self.receipt("check", layout=name, check=label, result="blocked", reason=str(error))
                        continue
                    scale = max(m.scale for m, _ in screens
                                if m.x < box[2] and m.y < box[3] and
                                m.x + m.rect[2] > box[0] and m.y + m.rect[3] > box[1])
                    passed = self.check(label, "region", gesture=lambda op: self.drag(op, box),
                                        bounds=box, scale=scale)
                    if passed and not repeated and label.endswith("inside"):
                        self.check("repeat", "repeat", bounds=box, scale=scale)
                        repeated = True
                if name in self.args.record:
                    for kind in ("monitor", "region"):
                        self.try_check(f"{kind}-recording", lambda: self.recording(screens, kind))
                if self.args.extras and isinstance(self.desktop, Hyprland):
                    self.try_check("placements", lambda: self.placements(screens))
                    if len(screens) > 1:
                        self.try_check("crossing-window", lambda: self.crossing_window(screens))
                    self.try_check("settings-placement", lambda: self.settings_placement(screens))
        except Invalid as error:
            self.invalid += 1
            self.receipt("layout-result", layout=name, result="invalid", reason=str(error))
            return
        except DesktopUnavailable as error:
            self.blocked += 1
            self.receipt("layout-result", layout=name, result="blocked", reason=str(error))
            raise
        except (Blocked, CaptureError) as error:
            self.blocked += 1
            self.receipt("layout-result", layout=name, result="blocked", reason=str(error))
            return
        result = "passed"
        if self.failures > before:
            result = "failed"
        elif self.refused > refused:
            result = "refused"
        elif self.blocked > blocked:
            result = "blocked"
        self.receipt("layout-result", layout=name, result=result)


def contact_sheet(runs, output):
    """Assemble small lab-only thumbnails from the compositor witnesses."""
    output.mkdir(mode=0o700, parents=True, exist_ok=True)
    entries = {}
    for root in runs:
        rows = [json.loads(line) for line in (root / "results.jsonl").read_text().splitlines()]
        seed = next(row["seed"] for row in rows if row["kind"] == "run")
        layouts = {row["layout"]: row["monitors"] for row in rows if row["kind"] == "confirmed-layout"}
        witnessed = {row["layout"] for row in rows if row["kind"] in ("reference-ready", "check")}
        for row in rows:
            if row["kind"] != "layout-result":
                continue
            name, verdict = row["layout"], row["result"]
            path = None
            if name in witnessed and name in layouts:
                heads = [(Monitor(**data), root / name / f"reference-{i + 1}.png")
                         for i, data in enumerate(layouts[name]) if data["mirror"] is None]
                if heads and all(frame.is_file() for _, frame in heads):
                    left, top, right, bottom = layout_box([m.rect for m, _ in heads])
                    scale = min(1, 800 / max(right - left, bottom - top))
                    overview = Image.new("RGB", (min(800, math.ceil((right - left) * scale)),
                                                 min(800, math.ceil((bottom - top) * scale))), "#20242b")
                    for m, frame in heads:
                        x, y, w, h = m.rect
                        offset = round((x - left) * scale), round((y - top) * scale)
                        with Image.open(frame) as image:
                            overview.paste(image.convert("RGB").resize((round(w * scale), round(h * scale)),
                                                                        Image.Resampling.LANCZOS), offset)
                    path = output / f"seed-{seed}-{name}-{verdict}.png"
                    overview.save(path)
            entries[(seed, name)] = (verdict, path)
    if not entries:
        raise Blocked("there are no completed layout receipts for a contact sheet")

    width, height, columns = 334, 226, 3
    sheet = Image.new("RGB", (width * columns, height * math.ceil(len(entries) / columns)), "#f4f5f7")
    draw = ImageDraw.Draw(sheet)
    for index, ((seed, name), (verdict, path)) in enumerate(entries.items()):
        x, y = (index % columns) * width, (index // columns) * height
        draw.text((x + 9, y + 6), name, fill="#14181f")
        draw.text((x + 9, y + 23), f"Seed {seed} · {verdict}", fill="#414954")
        if path:
            with Image.open(path) as image:
                image.thumbnail((width - 18, height - 50), Image.Resampling.LANCZOS)
                sheet.paste(image, (x + (width - image.width) // 2, y + 43))
        else:
            draw.text((x + 9, y + 62), "No verified compositor frame", fill="#5b6068")
    sheet.save(output / "contact-sheet.png")



def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--commit")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--summarize", type=Path, nargs="+", help="make a contact sheet from completed lab runs")
    parser.add_argument("--stage-gnome-observer", action="store_true", help="stage the witness in a disposable GNOME session")
    parser.add_argument("--random", type=int, default=20)
    parser.add_argument("--kwin-observer", type=Path, help="an executable registered for KWin ScreenShot2 in the lab session")
    parser.add_argument("--queued-image-mib", type=int, choices=(128, 256, 512),
                        help="raise the disposable profile's queue budget for a separate large-image control")
    parser.add_argument("--unrotated", action="store_true", help="leave random outputs unrotated")
    parser.add_argument("--plan", type=Path, help="JSON object mapping layout names to lists of monitor descriptions")
    parser.add_argument("--only", action="append", help="fixed layout name or random-INDEX")
    parser.add_argument("--record", action="append", default=[], help="also record a monitor and an area on this layout")
    parser.add_argument("--extras", action="store_true", help="check Hyprland layer placement and crossing windows")
    parser.add_argument("--transitions", action="store_true", help="check the five Hyprland layout changes")
    parser.add_argument("--only-region", help="limit region drags to this named case in each layout")
    parser.add_argument("--quick", action="store_true", help="skip the four corner drags per monitor")
    parser.add_argument("--skip-desktop", action="store_true", help="defer full-desktop captures for this run")
    args = parser.parse_args()
    if not Path("/lab-test/settings.json").is_file():
        parser.error("run inside a disposable lab desktop")
    if args.stage_gnome_observer:
        if "GNOME" not in os.environ.get("XDG_CURRENT_DESKTOP", ""):
            parser.error("stage the observer only as the GNOME lab session user")
        stage_gnome_observer()
        return 0
    if not args.output:
        parser.error("pass a new --output directory")
    if args.summarize:
        contact_sheet(args.summarize, args.output)
        return 0
    if not Path("/run/user/1000/lab-ready").is_file():
        parser.error("wait for the lab desktop to be ready")
    if not args.commit:
        parser.error("pass the exact installed commit")
    desktop = os.environ.get("XDG_CURRENT_DESKTOP", "")
    if (desktop not in ("Hyprland", "KDE") and "GNOME" not in desktop and "Budgie" not in desktop
            and os.environ.get("XDG_SESSION_TYPE") != "x11"):
        parser.error("use a lab Hyprland, KWin, GNOME, Budgie/labwc or Xorg dummy desktop")
    planned = dict(FIXED)
    if args.plan:
        planned = {name: tuple(Monitor(**monitor) for monitor in layout)
                   for name, layout in json.loads(args.plan.read_text()).items()}
        for layout in planned.values():
            if not 1 <= len(layout) <= 5:
                parser.error("each planned layout must have one to five outputs")
            if any(m.mirror is not None and (m.mirror >= i or layout[m.mirror].mirror is not None)
                   for i, m in enumerate(layout)):
                parser.error("a mirror must refer to an earlier independent output")
    names = args.only or (list(planned) if args.plan else [*planned, *(f"random-{i}" for i in range(args.random))])
    if "Budgie" in desktop and len(names) != 1:
        parser.error("use one layout per labwc session because changing screens can stop the compositor")
    for name in names:
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", name):
            parser.error("layout names must be short lowercase identifiers")
        if name not in planned and not re.fullmatch(r"random-[0-9]+", name):
            parser.error(f"unknown layout {name}")
    fleet = Fleet(args)
    try:
        if args.transitions and isinstance(fleet.desktop, Hyprland):
            main_head, right = Monitor(), Monitor(x=1920)
            single, pair = (main_head,), (main_head, right)
            changes = {"add": (single, pair), "remove": (pair, single),
                       "move": (pair, (main_head, replace(right, x=0, y=1080))),
                       "rotate": (pair, (main_head, replace(right, rotation=90))),
                       "rescale": (pair, (main_head, replace(right, scale=1.25)))}
            for name, (start, end) in changes.items():
                for selecting in (False, True):
                    label = f"{name}-{'selecting' if selecting else 'idle'}"
                    try:
                        fleet.try_check(label, lambda: fleet.transition(label, start, end, selecting))
                    except Invalid as error:
                        fleet.invalid += 1
                        fleet.receipt("transition-result", layout=label, result="invalid", reason=str(error))
        for i, name in enumerate(names):
            limits = ({"max_monitors": len(fleet.desktop.names), "modes": ((1920, 1080),),
                       "allow_gaps": False, "allow_mirror": False}
                      if isinstance(fleet.desktop, Plasma) else {})
            if isinstance(fleet.desktop, Labwc):
                limits.update(max_monitors=2, allow_mirror=False)
            if isinstance(fleet.desktop, Gnome):
                limits.update(max_monitors=len(fleet.desktop.names), head_modes=fleet.desktop.head_modes,
                              allow_gaps=False, allow_corners=False, allow_mirror=False)
            if isinstance(fleet.desktop, Xorg):
                limits.update(max_monitors=min(5, len(fleet.desktop.names)), modes=((1920, 1080),),
                              scales=(1,), rotations=(0,), allow_mirror=False)
            if args.unrotated:
                limits["rotations"] = (0,)
            layout = planned[name] if name in planned else random_layout(args.seed, int(name.split("-")[1]), **limits)
            try:
                fleet.layout(name, layout)
            except DesktopUnavailable as error:
                fleet.receipt("desktop-unavailable", reason=str(error), unattempted=names[i + 1:])
                break
    finally:
        fleet.desktop.close()
    contact_sheet([fleet.directory], fleet.directory / "overviews")
    return int(bool(fleet.failures or fleet.blocked or fleet.refused or fleet.invalid))


if __name__ == "__main__":
    if sys.argv[1:2] == ["--pattern"]:
        del sys.argv[1]
        custom_pattern()
        pattern.main()
    elif sys.argv[1:2] == ["--window"]:
        window_fixture()
    elif sys.argv[1:2] == ["--kwin-frame"]:
        kwin_frame(sys.argv[2], Path(sys.argv[3]))
    else:
        sys.exit(main())
