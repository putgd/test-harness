"""Editor gestures and the shared XTEST transport for dedicated Mint checks jobs."""
from contextlib import contextmanager
import ctypes as c
import os
from pathlib import Path
import socket
import struct
import subprocess
import time

from tools.lab import desktop_input
from . import probe
from .api import DriverFailed, RecipeBlocked, Stopped
from .critical import armed, critical, entry
from .fixtures.checks_keyring import check_profile, guard_job, require

RECIPE = 'editor.held_modifiers'
CURSOR = 'editor.ctrl_cursor'
PAN = 'editor.mouse_pan'
LINE = 'editor.tool_line'
RECIPES = (RECIPE, CURSOR, PAN, LINE)
DESKTOP = 'mint-cinnamon-x11'
_KEYS = {'Ctrl': (b'Control_L', 4), 'Shift': (b'Shift_L', 1), 'Space': (b'space', 0)}
_WHEEL = {'Ctrl': 4, 'Shift': 5}
_LEFT = 1


def guard(run, target, recipe=RECIPE):
    """Check the read-only, single-recipe pod settings before startup and before input."""
    require(recipe in RECIPES, "expected a held editor recipe")
    _mint_guard(run, target, recipe)


def _mint_guard(run, target, recipe):
    require(run.desktop == DESKTOP and not getattr(run, 'guest', None) and not getattr(run, 'boat_id', None)
            and not getattr(run, 'profiles', None) and not getattr(run, '_live_admitted', False)
            and callable(getattr(target, '_verify_endpoints', None)),
            'held input requires the stock Mint checks job')
    guard_job(run, target, recipe)
    require(os.environ.get('XDG_SESSION_TYPE') == 'x11' and not os.environ.get('WAYLAND_DISPLAY')
            and os.environ.get('XDG_CURRENT_DESKTOP') in ('X-Cinnamon', 'Cinnamon')
            and os.environ.get('DISPLAY') in (':0', ':0.0')
            and os.environ.get('QT_QPA_PLATFORM') in (None, '', 'xcb'),
            'held input needs a local Cinnamon X11 display')
    target._verify_endpoints()


def _private_session(ctx):
    identity = ctx.environment.get('target', {})
    release = identity.get('os', {})
    require(ctx.recipe.destinations == ('local',) and ctx.target._created_root
            and ctx.profile.get('desktop') == DESKTOP and not ctx.profile.get('guest')
            and ctx.profile.get('session') == identity.get('session_type') == 'x11'
            and identity.get('desktop') == os.environ['XDG_CURRENT_DESKTOP']
            and identity.get('hostname') == os.uname().nodename
            and release.get('ID') == 'linuxmint' and release.get('VERSION_ID') == '22.3'
            and ctx.profile.get('focus', {}).get('backend') == 'ewmh'
            and len(ctx.profile.get('screens', [])) <= 1
            and not (ctx._input_poisoned or ctx._press_open or ctx._held_codes or ctx._popup),
            'the private Mint X11 input session could not be verified')
    check_profile(ctx)
    profile = ctx.fixture('app-profile')
    require(profile.private is True and profile.isolated is True and profile.root == ctx._fixture_manager.scope.root,
            'expected the isolated app profile')


def _session(ctx, recipe=RECIPE):
    guard(ctx, ctx.target, recipe)
    require(ctx.recipe.name == recipe and ctx.recipe.needs == ('image',), 'expected the held editor recipe')
    _private_session(ctx)
    image = ctx.fixture('image')
    require(image.synthetic is True and (image.width, image.height) == (640, 320),
            'expected the isolated editor and its synthetic image')


def prepare(ctx, recipe=RECIPE):
    _session(ctx, recipe)
    with _display() as device:
        device.check()
    ctx.environment['placement_details']['editor_gesture_backend'] = 'XTEST'


def _canvas(ctx, path, keyboard):
    require(ctx._current_window == 'editor' and ctx._input_head == 0, 'expected the editor on the only display')
    window = ctx.geometry('editor')
    require(window.get('states', {}).get('active') is True and not window.get('override_redirect')
            and window.get('coordinate_space') == 'framebuffer' and window['scale'] == 1
            and window.get('pid') and window.get('window_id') and window['head'] == 0,
            'expected an active native editor')
    canvas = ctx._live_control('text:Image being edited', 'editor', window, [])
    require(canvas.get('owned') is True and canvas.get('pid') == window['pid']
            and canvas.get('window') == window['name'] and not canvas.get('popup')
            and canvas.get('coordinate_space') == 'desktop'
            and (not keyboard or canvas.get('states', {}).get('focused') is True),
            'expected the owned canvas and, for a keyboard gesture, its focus')
    x, y, width, height = canvas['rect']
    w, h = ctx._dimensions(0)
    for a, b in path:
        require(type(a) is type(b) is int and 0 <= a < w and 0 <= b < h
                and x <= a < x + width and y <= b < y + height,
                'the editor gesture leaves the live canvas')
        try:
            ctx._guard(window='editor', geometry=window, point=(a, b), looks_only=True)
        except Stopped:
            raise
        except DriverFailed as error:
            raise RecipeBlocked('the editor input point is obscured') from error
    return window['pid'], window['window_id'], canvas['rect']


def _owned_server(fd):
    # A loopback VNC listener does not by itself identify the X server.
    with socket.fromfd(fd, socket.AF_UNIX, socket.SOCK_STREAM) as peer:
        pid, uid, _ = struct.unpack('3i', peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    # Mint starts the dummy server as a system unit, separate from the lab
    # user's Cinnamon session. Match the connected peer to that exact unit
    # in the pod's PID namespace. The unprivileged driver cannot read a
    # root process's /proc/PID/exe or namespace symlinks.
    why = 'expected the local Mint dummy Xorg service'
    require(pid > 1 and uid == 0, why)
    main = subprocess.check_output(
        ['/usr/bin/systemctl', '--system', 'show', '-p', 'MainPID', '--value', 'lab-xorg.service'],
        env={'PATH': '/usr/bin:/bin'}, timeout=4, stderr=subprocess.DEVNULL)
    require(main.strip() == str(pid).encode(), why)
    expected = (b'/usr/lib/xorg/Xorg :0 -config /etc/X11/xorg-lab.conf -noreset '
                b'-nolisten tcp -logfile /var/log/Xorg.0.log')
    require((Path('/proc') / str(pid) / 'cmdline').read_bytes() == b'\0'.join(expected.split()) + b'\0', why)


@contextmanager
def _display():
    try:
        device = _Display()
        try:
            device.bind()
            yield device
        finally:
            device.close()
    except (desktop_input.NoInput, OSError, AttributeError, ValueError, subprocess.SubprocessError) as error:
        raise RecipeBlocked('could not verify the Mint XTEST connection or input') from error


class _Cursor(c.Structure):
    # XFixesCursorImage through the pixel pointer. Ignore the optional name.
    _fields_ = [('x', c.c_short), ('y', c.c_short), ('width', c.c_ushort), ('height', c.c_ushort),
                ('xhot', c.c_ushort), ('yhot', c.c_ushort), ('serial', c.c_ulong), ('pixels', c.POINTER(c.c_ulong))]


class _Display(desktop_input.X11):
    """Query focus, key bitmap, pointer and button/modifier masks on the sending connection."""

    def bind(self):
        x, d = self.x11, self.display
        _owned_server(x.XConnectionNumber(d))
        x.XDefaultRootWindow.restype = c.c_ulong
        self.root = x.XDefaultRootWindow(d)
        require(x.XScreenCount(d) == 1 and self.test.XTestQueryExtension(d, *(c.byref(c.c_int()) for _ in range(4))),
                'expected one X screen with XTEST')
        self.codes = {name: x.XKeysymToKeycode(d, c.c_ulong(x.XStringToKeysym(symbol)))
                      for name, (symbol, _) in _KEYS.items()}
        require(all(self.codes.values()) and len(set(self.codes.values())) == len(_KEYS),
                'the XTEST keys are missing or ambiguous')
        self.focus = self.frame = None

    def bind_window(self, wid):
        chain = probe.x11_ancestors(wid)
        require(len(chain) >= 2 and int(chain[-1]) == self.root, 'the window has no verified X frame')
        self.focus, self.frame = int(wid), int(chain[-2])

    def check(self, point=None, key=None, button=None, *, require_focus=True):
        x, d = self.x11, self.display
        keys, focus = (c.c_ubyte * 32)(), c.c_ulong()
        root, child, mask = c.c_ulong(), c.c_ulong(), c.c_uint()
        px, py, wx, wy = (c.c_int() for _ in range(4))
        require(x.XQueryKeymap(d, keys)
                and (not require_focus or x.XGetInputFocus(d, c.byref(focus), c.byref(c.c_int())))
                and x.XQueryPointer(d, c.c_ulong(self.root), c.byref(root), c.byref(child),
                                    c.byref(px), c.byref(py), c.byref(wx), c.byref(wy), c.byref(mask)),
                'the X server did not report input state')
        expected = 0 if key is None else 1 << self.codes[key]
        wanted = 0 if key is None else _KEYS[key][1]
        if button:
            wanted |= 1 << (7 + button)
        require(root.value == self.root and int.from_bytes(bytes(keys), 'little') == expected and mask.value == wanted,
                'unexpected key, modifier or pointer button state')
        if require_focus:
            require(self.focus is None or focus.value == self.focus, 'the window lost X keyboard focus')
        require(point is None or ((px.value, py.value) == point and child.value == self.frame),
                'the pointer did not reach the X frame')

    def watch_focus(self):
        require(self.focus and self.x11.XSelectInput(self.display, c.c_ulong(self.focus), 1 << 21),
                'could not observe editor focus changes')

    def stationary(self, point, key):
        self.check(point, key)
        # Also reject a focus loss and return between two state queries.
        event = (c.c_long * 24)()
        require(not self.x11.XCheckWindowEvent(self.display, c.c_ulong(self.focus), 1 << 21, event),
                'editor focus changed during cursor observation')

    def cursor(self):
        """Compare shapes on this connection, independent of theme names and cursor IDs."""
        if not hasattr(self, 'fixes'):
            self.fixes = c.CDLL('libXfixes.so.3')
            self.fixes.XFixesGetCursorImage.restype = c.POINTER(_Cursor)
            self.fixes.XFixesGetCursorImage.argtypes = [c.c_void_p]
        image = self.fixes.XFixesGetCursorImage(self.display)
        require(bool(image), 'the X server did not report the editor cursor')
        try:
            shape = image.contents
            require(shape.pixels and 0 < shape.width <= 512 and 0 < shape.height <= 512,
                    'unexpected editor cursor dimensions')
            return (shape.width, shape.height, shape.xhot, shape.yhot,
                    tuple(pixel & 0xffffffff for pixel in shape.pixels[:shape.width * shape.height]))
        finally:
            self.x11.XFree(image)

    def move(self, point):
        require(self.test.XTestFakeMotionEvent(self.display, 0, *point, c.c_ulong(0)), 'XTEST motion refused')

    def send(self, control, down):
        if isinstance(control, str):
            event, code = self.test.XTestFakeKeyEvent, self.codes[control]
        else:
            event, code = self.test.XTestFakeButtonEvent, control
        require(event(self.display, code, int(down), c.c_ulong(0)), 'XTEST input refused')

    def flush(self):
        self.x11.XFlush(self.display)


def _press(device, pending, control):
    pending.append(control)  # Even a dispatch that raises might have reached the server.
    device.send(control, True)


def _stroke(device, pending, key, path, modified):
    """No arbitrary callback or second transport while a key is down."""
    start = path[0]
    pan = key == 'Space'
    # Choose the same direction on the control, before omitting the key.
    wheel = _WHEEL[key] if len(path) == 1 else None
    if pan:
        before = device.cursor()
        device.check(start)
    if not modified:
        key = None
    if key:
        _press(device, pending, key)
        device.check(start, key)
    if pan:
        # Space is latched by the canvas key handler, not a mouse modifier.
        # Give it a lead before button-down, identical on the no-key control.
        immediate = device.cursor()
        time.sleep(.075)
        ready = device.cursor()
        device.check(start, key)
    if len(path) == 1:
        for _ in range(2):
            device.check(start, key)
            _press(device, pending, wheel)
            device.check(start, key, wheel)
            device.send(wheel, False)
            device.check(start, key)
            pending.pop()
            time.sleep(.025)
    else:
        _press(device, pending, _LEFT)
        device.check(start, key, _LEFT)
        time.sleep(.1)  # As in DriverContext._drag_motion, let Qt consume the press.
        if pan:
            pressed = device.cursor()
        previous = start
        for step in range(1, 13):
            point = tuple(round(a + (b - a) * step / 12) for a, b in zip(*path))
            device.check(previous, key, _LEFT)
            device.move(point)
            device.check(point, key, _LEFT)
            previous = point
            time.sleep(.025)
        device.send(_LEFT, False)
        device.check(previous, key)
        pending.pop()
    if key:
        device.send(key, False)
        device.check(path[-1])
        pending.pop()
    if pan:
        return (f'XTEST Space drag (held={modified}) cursor changed at key check={immediate != before}, '
                f'before left down={ready != before}, changed again on press={pressed != ready}')


@entry
def _release(ctx, device, pending, window='editor'):
    # Queue every possible up in reverse order before waiting for any reply.
    with critical(ctx.review, label=window + ' input release'):
        failure = None
        for control in reversed(pending):
            try:
                device.send(control, False)
            except BaseException as error:
                # Retry an uncertain up, but never skip the other release or resume input.
                failure = error
                try:
                    device.send(control, False)
                except BaseException:
                    pass
        device.flush()
        if failure is not None:
            if not isinstance(failure, Exception):
                raise failure
            raise RecipeBlocked(window + ' input release could not be dispatched') from failure
    # The window may have closed. Verify the server is neutral even then.
    device.check(require_focus=False)
    ctx.note(f'XTEST {window} buttons, keys and modifiers released')


def _stable_cursor(device, point, key=None):
    # Sample twice with the same delay for the real key and its omission.
    # No motion, callback or second input transport while Ctrl is held.
    samples = []
    for delay in (.5, 1):
        time.sleep(delay)
        device.stationary(point, key)
        shape = device.cursor()
        device.stationary(point, key)
        width, height, xhot, yhot, pixels = shape
        require(xhot < width and yhot < height and any(pixel >> 24 for pixel in pixels),
                'the editor cursor is invisible or has an invalid hotspot')
        samples.append(shape)
    require(samples[0] == samples[1], 'the editor cursor did not settle')
    return samples[0]


def _perform(ctx, device, key, path, modified=True, *, cursor=False, window='editor'):
    pending = []
    with armed(ctx.review):
        ctx._input_poisoned = True
        try:
            if cursor:
                device.stationary(path[0], None)
                if modified:
                    _press(device, pending, 'Ctrl')
                    device.stationary(path[0], 'Ctrl')
                observed = _stable_cursor(device, path[0], 'Ctrl' if modified else None)
            else:
                observation = _stroke(device, pending, key, path, modified)
        except BaseException as primary:
            try:
                _release(ctx, device, pending, window)
            except Exception as cleanup:
                ctx._input_poisoned = True
                message = f'XTEST {window} input cleanup failed after interrupted gesture ({type(cleanup).__name__})'
                try:
                    ctx.note(message)
                except Exception:
                    primary.add_note(message)
            raise
        else:
            _release(ctx, device, pending, window)
        device.check(path[-1])
        if cursor:
            device.stationary(path[0], None)
            ctx._input_poisoned = False
            return observed
        if observation:
            ctx.note(observation)
        ctx._input_poisoned = False


def deliver(ctx, op, key, path, modified, *, recipe=RECIPE, line_zoom=None):
    """A complete wheel or left drag, including its otherwise identical red control."""
    _session(ctx, recipe)
    tools = {
        (RECIPE, 'Ctrl', 1): ('rectangle',),
        (RECIPE, 'Ctrl', 2): ('rectangle',),
        (RECIPE, 'Space', 2): ('rectangle',),
        (RECIPE, 'Shift', 2): ('redact', 'blur', 'rectangle', 'highlight'),
        (PAN, 'Shift', 1): ('rectangle',),
        (LINE, 'Shift', 2): ('line',),
    }.get((recipe, key, len(path)))
    require(tools and op and op == ctx._editor == ctx._ids.get('editor')
            and (modified is True or (modified is False and ctx.red is True)),
            'unexpected editor operation or gesture')
    owner = _canvas(ctx, path, key == 'Space')
    _, wid, rect = owner

    def live_tool():
        state = ctx.call('editor.inspect', {'id': op})
        view = state['view']
        require(state['phase'] == 'editing' and view['canvasSize'] == rect[2:] and view['tool'] in tools
                and (recipe == RECIPE or not state['shapes']),
                'the live editor tool, marks or canvas changed before input')
        zoom = view.get('zoomPercent')
        if recipe == PAN:
            require(view.get('fitted') is False and type(zoom) in (int, float) and zoom == 400,
                    'the live editor must stay at 400% with Fit off for Pan')
        elif recipe == LINE:
            require(view.get('fitted') is True and type(zoom) in (int, float) and type(line_zoom) in (int, float)
                    and 2 <= zoom <= 100 and zoom == line_zoom,
                    'the live editor must stay at the same Fit zoom for Line')
        return view['tool']

    tool = live_tool()
    label = f'{key}-wheel' if len(path) == 1 else f'{key}-drag-{tool}'
    if not modified:
        label += '-control'
    ctx.frame('before-' + label, window='editor')
    try:
        with _display() as device:
            device.bind_window(wid)
            device.check()
            device.move(path[0])
            device.check(path[0])
            require(_canvas(ctx, path, key == 'Space') == owner, 'the editor canvas moved before the gesture')
            if recipe in (PAN, LINE):
                require(live_tool() == tool, 'the tool changed after positioning')
            ctx.note(f'XTEST {label} on canvas {rect}, path {path}')
            device.check(path[0])
            _perform(ctx, device, key, path, modified)
        require(_canvas(ctx, path, False) == owner, 'the editor canvas changed during the gesture')
    except BaseException:
        ctx._input_poisoned = True
        raise
    action = f'two button {_WHEEL[key]} notches' if len(path) == 1 else 'left button and 12 motions'
    ctx.note(f'XTEST {label} verified focus, key state, {action} and final position')


def observe_cursor(ctx, op, point, tool, *, modified=None):
    """Move to the reference point or observe Ctrl there without moving again."""
    _session(ctx, CURSOR)
    on_mark = tool == 'mark'
    require(op and op == ctx._editor == ctx._ids.get('editor')
            and ((modified is None and tool in ('select', 'blur', 'mark'))
                 or (on_mark and (modified is True or (modified is False and ctx.red is True)))),
            'unexpected cursor observation')
    path = (point,)
    owner = _canvas(ctx, path, on_mark)
    _, wid, rect = owner
    state = ctx.call('editor.inspect', {'id': op})
    require(state['phase'] == 'editing' and state['view']['canvasSize'] == rect[2:]
            and state['view']['tool'] == ('blur' if on_mark else tool)
            and [shape['kind'] for shape in state['shapes']] == (['blur'] if on_mark else []),
            'unexpected editor tool or marks for the cursor')
    try:
        with _display() as device:
            device.bind_window(wid)
            device.watch_focus()
            device.check()
            if modified is None:
                device.move(point)
            device.stationary(point, None)
            require(_canvas(ctx, path, on_mark) == owner, 'the canvas changed before reading the cursor')
            if modified is None:
                result = _stable_cursor(device, point)
            else:
                before = _stable_cursor(device, point)
                during = _perform(ctx, device, 'Ctrl', path, modified, cursor=True)
                result = before, during, _stable_cursor(device, point)
            require(_canvas(ctx, path, on_mark) == owner, 'the canvas changed while reading the cursor')
            device.stationary(point, None)
        ctx.note(f'XTEST verified editor focus and neutral input at {point}, cursor={tool}, Ctrl={modified}')
        return result
    except BaseException:
        ctx._input_poisoned = True
        raise
