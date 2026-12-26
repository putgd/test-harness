"""Own one Details list in a disposable Kubuntu Wayland lab job (#2822)."""
import json
import os
from pathlib import Path
import subprocess
import time

from tools.lab.surface_driver.probe import kwin_windows

POINTER = [1000, 465]
# The historical crop starts nine pixels inside the list and ends before
# the scrollbar. The last 30 px are the full-width status bar.
LIST = [291, 101, 1458, 875]
RECT = [300, 101, 1418, 905]
ROWS = [300, 131, 1418, 845]
OUTPUT = [0, 0, 1920, 1080]


def pod():
    if (Path("/run/systemd/container").read_text().strip() != "kubernetes"
            or not Path("/lab-test/run").is_file()
            or Path("/var/run/secrets/kubernetes.io/serviceaccount").exists()
            or not (Path(os.environ["XDG_RUNTIME_DIR"]) / "lab-ready").is_file()
            or os.environ.get("XDG_SESSION_TYPE") != "wayland"
            or "KDE" not in os.environ.get("XDG_CURRENT_DESKTOP", "").split(":")):
        raise ValueError("expected a disposable tokenless Plasma Wayland lab pod")


def launch(root, first):
    # Keep Dolphin's preferences and view metadata out of both the login
    # profile and the 200-file directory. --select needs no synthetic click.
    config = root / "config"
    config.mkdir()
    colors = Path("/usr/share/color-schemes/BreezeDark.colors").read_text()
    (config / "kdeglobals").write_text(colors.replace(
        "[General]", "[General]\nfont=Noto Sans,10,-1,5,50,0,0,0,0,0"))
    (config / "dolphinrc").write_text(
        "[General]\nGlobalViewProps=true\nShowStatusBar=FullWidth\nShowZoomSlider=true\n"
        "[DetailsMode]\nIconSize=48\nPreviewSize=48\n")
    data = root / "data"
    props = data / "dolphin/view_properties/global"
    props.mkdir(parents=True)
    (props / ".directory").write_text(
        "[Dolphin]\nVersion=4\nViewMode=1\nPreviewsShown=false\nTimestamp=2026,12,24,12,0,0.000\n")
    state, cache = root / "state", root / "cache"
    state.mkdir(mode=0o700)
    cache.mkdir(mode=0o700)
    env = dict(os.environ, XDG_CONFIG_HOME=str(config), XDG_DATA_HOME=str(data),
               XDG_STATE_HOME=str(state), XDG_CACHE_HOME=str(cache),
               QT_QPA_PLATFORM="wayland", QT_QPA_PLATFORMTHEME="kde", QT_FONT_DPI="96",
               TZ="America/Chicago", LANG="en_US.UTF-8", QT_LINUX_ACCESSIBILITY_ALWAYS_ON="1")
    return subprocess.Popen(["dolphin", "--new-window", "--select", root / "files" / first],
                            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def owner(snapshot, pid, identity=None):
    windows = [w for w in snapshot["windows"] if w["pid"] == pid and w["normal"]]
    if len(windows) != 1:
        raise RuntimeError("expected one Dolphin window")
    w = windows[0]
    if (w["wm_class"] != "org.kde.dolphin" or w["surface_class"] != "KWin::XdgToplevelWindow"
            or not w["focus"] or w["minimized"] or w["output"] != OUTPUT
            or (identity is not None and w["id"] != identity)):
        raise RuntimeError("Dolphin window changed or lost focus")
    return w


def global_rect(window, local):
    x, y, width, height = local
    return [window["content"][0] + x, window["content"][1] + y, width, height]


def aligned_frame(window, local):
    # Move and resize by the measured difference, including actual KWin
    # decorations, Places panel, toolbar and status bar.
    current = global_rect(window, local)
    return [v + goal - got for v, goal, got in zip(window["frame"], LIST, current)]


def place(root, window, frame):
    import dbus
    script = root / "align.js"
    geometry = dict(zip(("x", "y", "width", "height"), frame))
    script.write_text(f"""
for (const w of workspace.stackingOrder) {{
    if (w.pid === {int(window["pid"])} && w.active &&
        w.internalId.toString() === {json.dumps(window["id"])}) {{
        w.frameGeometry = {json.dumps(geometry)};
    }}
}}
""")
    bus = dbus.SessionBus()
    scripting = dbus.Interface(bus.get_object("org.kde.KWin", "/Scripting"), "org.kde.kwin.Scripting")
    plugin = "putgd-" + root.name
    identifier = int(scripting.loadScript(str(script), plugin, signature="ss"))
    if identifier < 0:
        raise RuntimeError("KWin refused the fixture placement")
    try:
        obj = bus.get_object("org.kde.KWin", f"/Scripting/Script{identifier}")
        dbus.Interface(obj, "org.kde.kwin.Script").run()
    finally:
        scripting.unloadScript(plugin)


def pointer(snapshot, pid, identity, local, parked):
    w = owner(snapshot, pid, identity)
    if global_rect(w, local) != LIST:
        raise RuntimeError("Dolphin list moved")
    # The capture includes the header and status bar, even though neither
    # is a safe place to start the pointer motion.
    x, y, width, height = RECT
    left, top, wide, high = w["content"]
    if not (left <= x and top <= y and left + wide >= x + width and top + high >= y + height):
        raise RuntimeError("Dolphin content does not contain the capture")
    # Reject even partial overlaps, including popups of the same process.
    for other in snapshot["windows"]:
        if other["stack"] <= w["stack"] or other["minimized"]:
            continue
        a, b, c, d = other["frame"]
        if a < x + width and b < y + height and a + c > x and b + d > y:
            raise RuntimeError("another surface covers the Dolphin list")
    x, y, width, height = ROWS
    pos = snapshot["cursor"]
    if not pos or not (x <= pos[0] < x + width and y <= pos[1] < y + height):
        raise RuntimeError("pointer outside the Dolphin list")
    if parked and pos != POINTER:
        raise RuntimeError("pointer left the replay point")
    return pos


def file_lists(node, at):
    if node and node.getState().contains(at.STATE_SHOWING):
        role = node.getRole()
        if role == at.ROLE_LIST:
            if node.name == "files":
                yield node
        elif role not in (at.ROLE_MENU_BAR, at.ROLE_MENU, at.ROLE_TOOL_BAR):
            for child in node:
                yield from file_lists(child, at)


def locate(pid, names):
    import pyatspi as at
    desktop = at.Registry.getDesktop(0)
    frames = [frame for app in desktop if app and app.get_process_id() == pid
              for frame in app if frame and frame.getRole() == at.ROLE_FRAME]
    if len(frames) != 1:
        raise RuntimeError("expected one accessible Dolphin frame")
    lists = list(file_lists(frames[0], at))
    if len(lists) != 1 or [item.name for item in lists[0]] != names:
        raise RuntimeError("expected one ordered 200-file Details list")
    return frames[0], lists[0]


def extent(items):
    import pyatspi as at
    return list(items.queryComponent().getExtents(at.WINDOW_COORDS))


def inspect_window(root, pid, names):
    import dbus
    import pyatspi as at
    w = owner(kwin_windows(), pid)
    frame, items = locate(pid, names)
    obj = dbus.SessionBus().get_object(f"org.kde.dolphin-{pid}", "/dolphin/Dolphin_1")
    window = dbus.Interface(obj, "org.kde.dolphin.MainWindow")
    uri = (root / "files").as_uri()

    if not window.isUrlOpen(uri):
        raise RuntimeError("Dolphin has not opened the fixture")

    def guard(parked=True):
        if (not window.isUrlOpen(uri) or not frame.getState().contains(at.STATE_ACTIVE)
                or not items.getState().contains(at.STATE_SHOWING) or len(items) != len(names)):
            raise RuntimeError("fixture list gone or no longer active")
        local = extent(items)
        return pointer(kwin_windows(), pid, w["id"], local, parked)

    return w, items, guard


def align(root, process, names):
    import dbus
    import pyatspi as at
    deadline = time.monotonic() + 12
    while True:
        if process.poll() is not None:
            raise RuntimeError("the new Dolphin process exited")
        try:
            w, items, guard = inspect_window(root, process.pid, names)
            if [i for i, item in enumerate(items) if item.getState().contains(at.STATE_SELECTED)] != [0]:
                raise RuntimeError("expected only the first file selected")
            break
        except (RuntimeError, dbus.DBusException):
            if time.monotonic() >= deadline:
                raise
            time.sleep(.2)
    frame = aligned_frame(w, extent(items))
    place(root, w, frame)
    deadline = time.monotonic() + 5
    while True:
        time.sleep(.2)
        try:
            guard(False)
            break
        except RuntimeError:
            if time.monotonic() >= deadline:
                raise
    (root / "layout.json").write_text(json.dumps(
        dict(pid=process.pid, window=w["id"], frame=frame, list=LIST, pointer=POINTER,
             names=names, selected=[0]), indent=2) + "\n")
    return guard


def park(mouse, guard):
    x, y = guard(False)
    mouse.rel(POINTER[0] - x, POINTER[1] - y)
    time.sleep(.35)
    guard()
