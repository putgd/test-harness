"""Private, exact-name #2706 trials. Run each in its own disposable Plasma container.

Use the unmodified Harbour page from the 2026-12-23 Aurora retest. Its 240
canvases use binary bars, not scroll_ruler's Gray code. The probe sets the
original pane size in a kiosk and reports the nested scroller's position.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import socket
import struct
import time

from tools.lab import desktop_lock
from ..api import Recipe, RecipeBlocked
from ..fixtures import scroll_trial as trial

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
CHAT = "aa0e5d0741083c7e13438f554b059b5b531ea454b0033248e8f3234062554442"
PROFILES = ("fedora45-kde-wayland", "kubuntu-kde-wayland")
SCREEN = [0, 0, 1920, 1080]
PANE = [120, 114, 1620, 892]
LEFT, TOP, FOOT = 225, 56, 62
ROWS, PITCH = 240, 40
HEIGHT = ROWS * PITCH
VIEW = PANE[3] - TOP - FOOT
PIN = (22, 27, 38)


def page():
    try:
        original = (FIXTURES / "chat.html").read_bytes()
        probe = (FIXTURES / "chat_probe.js").read_bytes()
    except OSError as error:
        raise RecipeBlocked("the local #2706 page or probe is missing") from error
    if hashlib.sha256(original).hexdigest() != CHAT or not probe:
        raise RecipeBlocked("the local #2706 fixture does not match the original page")
    return original + b"\n<script>\n" + probe + b"\n</script>\n"


def geometry(state, browser):
    # Only the scrollbar gutter is outside the client area. As in pin.py, use
    # the browser's measured width, never infer an offset from the saved PNG.
    width = state.get("width")
    if (state.get("pane") != PANE or state.get("body") != [345, 170, 1225, VIEW]
            or state.get("size") != [1920, 1080] or state.get("dpr") != 1
            or state.get("max") != HEIGHT - VIEW or state.get("rows") != ROWS
            or type(width) is not int or not 1200 <= width <= 1225
            or not state.get("focus") or not state.get("ready")
            or not (state.get("browser") or "").startswith(browser + "/")):
        raise RecipeBlocked("the focused 100% chat ruler and its browser could not be verified")
    return width


def _mask(image, colour, tolerance):
    """One byte per pixel, set only if all three channels are within tolerance."""
    from PIL import ImageChops
    channels = [image.getchannel(i).point(lambda v: 255 * (abs(v - c) <= tolerance))
                for i, c in enumerate(colour)]
    return ImageChops.darker(channels[0], ImageChops.darker(*channels[1:]))


def _different(image, wanted):
    from PIL import ImageChops
    return _mask(ImageChops.difference(image, wanted), (0, 0, 0), 24).histogram()[0]


def _bad_codes(image):
    """Read the 16 bar centres on each row. Dark chrome is not a black bar."""
    pixels = image.load()
    return [row for row in range(ROWS) if any(
        max(abs(v - (0 if row >> bit & 1 else 255)) for v in pixels[14 + bit * 12, row * PITCH + 20]) > 24
        for bit in range(16))]


def verify_source(body, first):
    """Reject a covered, stale, misaligned or colour-transformed reference."""
    from PIL import Image, ImageDraw
    if first.size != tuple(PANE[2:]) or body.height != HEIGHT or not 1200 <= body.width <= 1225:
        raise RecipeBlocked("wrong #2706 source dimensions")
    # Check the entire canvas except the platform-dependent label glyphs.
    expected = Image.new("RGB", body.size, "#232730")
    draw = ImageDraw.Draw(expected)
    for row in range(ROWS):
        y = row * PITCH
        draw.rectangle((0, y, 599, y + 39), "white")
        draw.line((0, y, 599, y), "black")
        for bit in range(16):
            if row >> bit & 1:
                draw.rectangle((10 + 12 * bit, y, 18 + 12 * bit, y + 39), "black")
        box = (240, y + 4, 345, y + 34)
        label = body.crop(box)
        if label.convert("L").getextrema()[0] > 64:
            raise RecipeBlocked(f"no source label at row {row}")
        expected.paste(label, box)
    if _bad_codes(body) or _different(body, expected) or _mask(body, PIN, 3).getbbox():
        raise RecipeBlocked("the source does not show the unobscured 240-row ruler")
    for y, h in ((0, TOP), (PANE[3] - FOOT, FOOT)):
        bar = first.crop((LEFT, y, LEFT + 1225, y + h))
        count = _mask(bar, PIN, 3).histogram()[255]
        if not bar.width * bar.height * .8 < count < bar.width * bar.height:
            raise RecipeBlocked("the source header or footer is missing or covered")


def score(saved, body, first, pane):
    """All counts are in body coordinates. Never score a misplaced footer as bleed."""
    from PIL import ImageChops
    size = (PANE[2], TOP + HEIGHT + FOOT) if pane else body.size
    report = dict(size=saved.size, expected=size)
    if saved.size != size:
        return report, [f"saved size {saved.size}, expected {size}, bleed unscored"]
    x, y = (LEFT, TOP) if pane else (0, 0)
    content = saved.crop((x, y, x + body.width, y + HEIGHT))
    bad = _bad_codes(content)
    pin = ImageChops.subtract(_mask(content, PIN, 3), _mask(body, PIN, 3))
    lines = pin.tobytes()
    counts = [lines.count(b"\xff", i, i + body.width) for i in range(0, len(lines), body.width)]
    report.update(readable=ROWS - len(bad), badRows=bad[:10], pinPixels=sum(counts),
                  pinRows=sum(n > 10 for n in counts), pinAt=[i for i, n in enumerate(counts) if n][:8],
                  wrongPixels=_different(content, body))
    if pane:
        for name, top, height in (("header", 0, TOP), ("footer", PANE[3] - FOOT, FOOT)):
            sy = 0 if name == "header" else TOP + HEIGHT
            report[name + "Wrong"] = _different(saved.crop((0, sy, saved.width, sy + height)),
                                                first.crop((0, top, first.width, top + height)))
    # pinRows keeps the historical >10 statistic. A single stray pixel fails.
    wrong = [f"{k}={report[k]}" for k in ("pinPixels", "wrongPixels", "headerWrong", "footerWrong") if report.get(k)]
    if bad:
        wrong.append(f"unreadable or misplaced rows {bad[:10]}")
    return report, wrong


def reference(scroll, browser, width):
    """Walk the nested scroller with no capture running. Require overlapping source frames to agree."""
    from PIL import Image
    body = Image.new("RGB", (width, HEIGHT))
    end = 0
    for top in [*range(0, HEIGHT - VIEW, VIEW - PITCH), HEIGHT - VIEW]:
        state = scroll.page("top", y=top)
        if state["y"] != top or geometry(state, browser) != width:
            raise RecipeBlocked("the browser did not reach the requested source rows")
        time.sleep(.35)
        frame = scroll.on_screen()
        if top == 0:
            first = frame
        part = frame.crop((LEFT, TOP, LEFT + width, TOP + VIEW))
        if top and _different(part.crop((0, 0, width, end - top)), body.crop((0, top, width, end))):
            raise RecipeBlocked("overlapping source frames disagree")
        body.paste(part, (0, top))
        end = top + VIEW
    verify_source(body, first)
    scroll.keep("source-body", body)
    scroll.keep("source-pane", first)
    return body, first


def native_browser(scope, browser):
    # Scroll._browser can otherwise substitute a different engine or use a
    # borrowed installation. Only the native package in these images qualifies.
    name = {"Chrome": "google-chrome-stable", "Firefox": "firefox"}[browser]
    version = scope.json(f"""import json, shutil, subprocess
from pathlib import Path
name = {name!r}
path = Path('/usr/bin') / name
version = None
if shutil.which(name) == str(path) and path.resolve().parts[1] in ('usr', 'opt'):
    result = subprocess.run([str(path), '--version'], timeout=10, capture_output=True, text=True)
    if not result.returncode:
        version = result.stdout.strip()
print(json.dumps(version))""")
    if not re.fullmatch({"Firefox": r"Mozilla Firefox [0-9.]+", "Chrome": r"Google Chrome [0-9.]+"}[browser], version or ""):
        raise RecipeBlocked(f"the container needs native {browser}")
    return version


def check_end(view, state):
    expected = dict(state="done", endReason="end_of_content", truncated=False, scrolledBy="putgd",
                    reachedEnd=True, endedLost=False, framesSkipped=0, mismatched=0)
    wrong = [f"{key} should be {value}" for key, value in expected.items() if view.get(key) != value]
    if view.get("framesPlaced", 0) < 2 or any(view.get(k) for k in ("orderUnsure", "foundAgain", "hiddenRows", "hiddenCells")):
        wrong.append("insufficient, uncertain or obscured frames")
    if state.get("y") != HEIGHT - VIEW or not state.get("wheels"):
        wrong.append("the nested scroller did not receive the wheel and reach the end")
    return wrong


def _process(pid, name, root):
    """Return parent and start ticks without exposing any process data in a receipt."""
    if type(pid) is not int or pid <= 1:
        raise RecipeBlocked("invalid recorder process identity")
    proc = Path("/proc") / str(pid)
    try:
        fields = (proc / "stat").read_text().rsplit(") ", 1)[1].split()
        if (fields[0] in ("Z", "X") or proc.stat().st_uid != os.getuid()
                or (proc / "exe").readlink() != Path("/usr/bin") / name):
            raise RecipeBlocked("unexpected recorder process")
        runtime = [v for v in (proc / "environ").read_bytes().split(b"\0") if v.startswith(b"XDG_RUNTIME_DIR=")]
        if runtime != [f"XDG_RUNTIME_DIR={root}/runtime".encode()]:
            raise RecipeBlocked("wrong recorder runtime")
        return int(fields[1]), int(fields[19])
    except (OSError, ValueError, IndexError):
        raise RecipeBlocked("unreadable recorder process") from None


def _resident(target):
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer:
            peer.settimeout(1)
            peer.connect(target.socket)
            pid, uid, _ = struct.unpack("3i", peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    except (OSError, struct.error):
        raise RecipeBlocked("unverified private resident socket") from None
    if uid != os.getuid():
        raise RecipeBlocked("wrong private resident owner")
    return pid, _process(pid, "putgd", target.root)[1]


def _bounds(rect):
    # BoundsOverlay::showBounds and addDim. All twelve surfaces are outside
    # the selection, but overlap the guarded pane for a body-only capture.
    x, y, w, h = rect
    right, bottom = x + w, y + h
    frames = {(0, 0, 1920, y), (0, bottom, 1920, 1080 - bottom),
              (0, y, x, h), (right, y, 1920 - right, h)}
    for t in (1, 3):
        frames.update(((x - t, y - t, w + 2*t, t), (x - t, bottom, w + 2*t, t),
                       (x - t, y, t, h), (right, y, t, h)))
    return frames


def _rejection(window):
    # KWin can flag LayerShellV1Window as normal. A normal xdg toplevel
    # never qualifies, even with the same name, geometry and PID.
    if window.get("notification"):
        return "notification"
    if window.get("surface_class") != "KWin::LayerShellV1Window":
        return "non-layer window"
    if window.get("wm_class") != "putgd-record":
        return "foreign layer scope"
    if not window.get("id") or type(window.get("pid")) is not int or window["pid"] <= 1:
        return "missing layer identity"
    if (window.get("title") != "" or window.get("transient_for") is not None
            or any(window.get(key) is not False for key in
                   ("focus", "popup", "notification", "desktop", "dock", "minimized"))):
        return "unexpected layer role"
    if window.get("output") != SCREEN or window.get("content") != window["frame"]:
        return "unexpected layer output or content"
    return None


class Recorder:
    """Pin one helper at ready, before allowing its auto-scroll watch."""
    def prepare(self, s):
        self.operation = s.id
        self.rect = list(s.rect)
        self.bar = s.buttons().get("bar")
        x, y, w, h = self.rect
        if (not self.bar or self.bar[:2] != (x, y + h + 10)
                or not 0 < self.bar[2] <= w or not 0 < self.bar[3] <= 1080 - self.bar[1]):
            raise RecipeBlocked("unexpected ready bar placement")
        self.resident = _resident(s.ctx.target)

    def bind(self, target, windows):
        from ..target import installed_helper_digests
        bars = [w for w in windows if not w["minimized"] and tuple(w["frame"]) == self.bar]
        if len(bars) != 1:
            raise RecipeBlocked("missing or ambiguous ready recorder layer")
        if reason := _rejection(bars[0]):
            raise RecipeBlocked("ready bar: " + reason)
        self.pid = bars[0]["pid"]
        self.start = _process(self.pid, "putgd-record", target.root)[1]
        expected = installed_helper_digests(target.run).get("putgd-record")
        try:
            with (Path("/proc") / str(self.pid) / "exe").open("rb") as binary:
                actual = hashlib.file_digest(binary, "sha256").hexdigest()
        except OSError:
            raise RecipeBlocked("unreadable recorder executable") from None
        if actual != expected:
            raise RecipeBlocked("unverified recorder executable")

    def allowed(self, s, running):
        view = s.view or {}
        phase = "capturing" if running else "ready"
        if (not self.operation or self.operation != s.id or self.operation != view.get("id")
                or self.operation != view.get("operationId")
                or view.get("state") != phase or view.get("rect") != self.rect or s.rect != self.rect):
            raise RecipeBlocked("recorder session changed during " + phase)
        root = s.ctx.target.root
        parent, start = _process(self.pid, "putgd-record", root)
        if (parent != self.resident[0] or start != self.start
                or _process(parent, "putgd", root)[1] != self.resident[1]):
            raise RecipeBlocked("recorder ancestry changed during " + phase)
        frames = _bounds(self.rect) | {self.bar}
        if running and view.get("driver") == "putgd":
            frames.add(tuple(SCREEN))
        return frames


def kiosk(s, identity=None, *, recorder=None, running=False, point=None):
    from tools.lab.surface_driver.probe import kwin_windows
    if recorder is not None and point is None and not running:
        recorder.prepare(s)
    process = s.windows[-1]
    pid = process["pid"]
    try:
        stat = (Path("/proc") / str(pid) / "stat").read_text().rsplit(") ", 1)[1].split()
        windows = kwin_windows()["windows"]
    except (OSError, RuntimeError, IndexError):
        raise RecipeBlocked("cannot identify the native browser window") from None
    owned = [w for w in windows if w["pid"] == pid and w["normal"]]
    if len(owned) != 1 or stat[0] == "Z" or stat[19] != process["start"]:
        raise RecipeBlocked("the browser process or its window changed")
    w = owned[0]
    if (not w["id"] or not w["focus"] or w["minimized"] or w["surface_class"] != "KWin::XdgToplevelWindow"
            or w["output"] != SCREEN or w["content"] != SCREEN or identity is not None and w["id"] != identity):
        raise RecipeBlocked("expected the same focused native Wayland kiosk")
    x, y, width, height = PANE if point is None else [*point, 1, 1]
    if not (0 <= x < 1920 and 0 <= y < 1080):
        raise RecipeBlocked("point outside the kiosk")
    phase = "click" if point is not None else "source"
    allowed = None
    if recorder is not None and point is None:
        phase = "capturing" if running else "ready"
    if phase == "ready":
        recorder.bind(s.ctx.target, windows)
        allowed = recorder.allowed(s, running)
    for other in windows:
        if other["minimized"] or other["stack"] <= w["stack"]:
            continue
        a, b, c, d = other["frame"]
        if a < x + width and b < y + height and a + c > x and b + d > y:
            reason = _rejection(other)
            if recorder is None or point is not None:
                reason = reason or "unexpected recorder layer"
            elif not reason and other["pid"] != recorder.pid:
                reason = "foreign recorder layer"
            elif not reason:
                if allowed is None:
                    allowed = recorder.allowed(s, running)
                frame = tuple(other["frame"])
                if frame in allowed:
                    allowed.remove(frame)
                    continue
                reason = "unexpected or duplicate recorder geometry"
            raise RecipeBlocked(f"{phase}: {reason} covers the private kiosk")
    return w["id"]


def automatic(s, identity):
    ctx = s.ctx
    kiosk(s, identity)
    try:
        ready = s.begin("putgd", max_height=30000, start=False)
        ctx.expect(ready.get("state") == "ready" and ready.get("driver") == "putgd"
                   and ready.get("rect") == s.rect, "auto-scroll is ready on exactly the selected ruler")
        recorder = Recorder()
        kiosk(s, identity, recorder=recorder)
        ctx.call("scroll.start", {"id": s.id})
        return s.by_itself(guard=lambda: kiosk(s, identity, recorder=recorder, running=True))
    except BaseException:
        if s.id and (s.view or {}).get("state") not in ("done", "failed", "cancelled"):
            try:
                ctx.call("scroll.cancel", {"id": s.id})
            except Exception as error:
                ctx.review("auto-scroll cancellation also failed: " + type(error).__name__)
        raise


def capture(ctx, browser, pane):
    if (ctx.host != "container" or ctx.placement != "native" or ctx.destination != "local"
            or ctx.desktop not in PROFILES or not desktop_lock.in_container()):
        raise RecipeBlocked("#2706 runs only on a fresh local Plasma lab container")
    html = page()
    s = ctx.fixture("scroll")
    trial.admit(ctx, TRIALS)
    version = native_browser(s.scope, browser)
    s.scope.initialize()
    s.scope.write(s.scope.root + "/page/chat.html", html)
    state = s.open(browser.lower(), rows=ROWS, left=PANE[0], top=PANE[1], width=PANE[2],
                   height=PANE[3], header=TOP, footer=FOOT, chat=True)
    width = geometry(state, browser)
    trial.archive(s)
    identity = kiosk(s)
    ctx.note(f"#2706, {version}, {ctx.desktop}, {ctx.package}, private native kiosk and loopback "
             "instead of the Aurora window and file URL, 100%, 56+9600+62, no map credit")
    body, first = reference(s, browser, width)
    state = s.page("top", y=0)
    time.sleep(.35)
    current = s.on_screen()
    if (geometry(state, browser) != width or state["y"] or state["wheels"]
            or _different(first, current) or not s.state()["focus"]):
        raise RecipeBlocked("the chat pane is no longer unobscured at the top")
    if not pane:
        s.spec.update(left=PANE[0] + LEFT, top=PANE[1] + TOP, width=width, height=VIEW)
    ctx.note(f"selection {s.rect}, body width {width}")
    view = automatic(s, identity)
    state = s.state()
    wrong = check_end(view, state)
    ctx.note("scroll result " + json.dumps({key: view.get(key) for key in (
        "state", "endReason", "framesPlaced", "framesSkipped", "truncated", "reachedEnd",
        "mismatched", "foundAgain", "recovered", "orderUnsure", "pausedBy", "scrolledBy")}))
    if view.get("state") != "done":
        if view.get("state") not in ("cancelled", "failed"):
            ctx.call("scroll.cancel", {"id": s.id})
        s.expect(False, "auto-scroll did not finish on its own", s.describe(view))
    saved = trial.saved(s)
    report, errors = score(saved, body, first, pane)
    ctx.note("#2706 " + json.dumps(report))
    trial.verdict(s, "auto-scroll preserves the chat ruler and its selection", wrong + errors)
    s.click_guard = lambda _image: kiosk(s, identity, point=s.beside_buttons())
    s.over()


def firefox(ctx):
    capture(ctx, "Firefox", True)


def firefox_body(ctx):
    capture(ctx, "Firefox", False)


def chrome(ctx):
    capture(ctx, "Chrome", True)


def chrome_body(ctx):
    capture(ctx, "Chrome", False)


# Exact requests only. No registered interactions, release checks, wildcard
# matches, automatic batches or public map claims.
TRIALS = {r.name: r for r in (Recipe((), f, needs=("scroll",), timeout=360)
                              for f in (firefox, firefox_body, chrome, chrome_body))}
