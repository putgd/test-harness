"""Compete for exactly one passive grab in a disposable Mint Hotkeys job."""
from contextlib import contextmanager
import ctypes as c
import os
from pathlib import Path
import select
import subprocess
import sys
import time

from .. import editor_input, probe
from ..api import RecipeBlocked
from ..critical import critical
from .checks_keyring import checks_job, check_profile, require

REFRESH = 'settings.shortcut_refresh'
MINT = 'mint-cinnamon-x11'
DIGIT = 'Ctrl+Shift+2'


def admit(run, target):
    why = 'Check again requires its own local Mint Cinnamon X11 checks job'
    require(run.desktop == MINT and not getattr(run, 'guest', None) and not getattr(run, 'boat_id', None)
            and not getattr(run, 'profiles', None) and not getattr(run, '_live_admitted', False)
            and os.environ.get('XDG_SESSION_TYPE') == 'x11' and not os.environ.get('WAYLAND_DISPLAY')
            and os.environ.get('XDG_CURRENT_DESKTOP') in ('X-Cinnamon', 'Cinnamon')
            and os.environ.get('DISPLAY') in (':0', ':0.0')
            and os.environ.get('QT_QPA_PLATFORM') in (None, '', 'xcb'), why)
    job = checks_job(run, target, why)
    require(job['recipes'] == REFRESH and job.keys() <= {
        'profile', 'recipes', 'red', 'resultsId', 'gpu', 'collectionSeconds'}, why)
    if 'gpu' in job:
        require(job['gpu'] in ('intel', 'amd'), why)
    if 'collectionSeconds' in job:
        seconds = job['collectionSeconds']
        require(type(seconds) is int and 0 < seconds <= 1320, why)
    target._verify_endpoints()


def guard(ctx):
    admit(ctx, ctx.target)
    require(ctx.recipe.name == REFRESH and not ctx.profile.get('guest') and ctx.profile.get('session') == 'x11'
            and ctx.profile.get('tray', {}).get('shortcut_channel') == 'x11'
            and not (ctx._input_poisoned or ctx._press_open or ctx._held_codes or ctx._popup),
            'expected the private X11 shortcut profile and neutral input')
    check_profile(ctx)


def _worker():
    """A separate connection owns the grab until release, EOF or timeout. Never send keys."""
    window = int(sys.argv[1])
    with editor_input._display() as device:
        x, d = device.x11, device.display
        device.focus = window
        root = c.c_ulong(device.root)
        x.XkbKeycodeToKeysym.restype = c.c_ulong
        digit = x.XKeysymToKeycode(d, c.c_ulong(ord('2')))
        require(digit and x.XkbKeycodeToKeysym(d, digit, 0, 0) == ord('2'), 'unexpected digit mapping')
        require(window > 1 and x.XSelectInput(d, c.c_ulong(window), 1 << 21)
                and x.XkbSelectEvents(d, 0x100, 3, 3), 'cannot monitor focus and keyboard mapping')

        def verify():
            device.check()
            # Either a focus round trip or a layout change can itself rebind the shortcut.
            require(not x.XPending(d), 'focus or keyboard mapping changed')

        for phase in ('hold', 'release', 'observe'):
            require(select.select([sys.stdin], [], [], 40)[0], 'shortcut helper timed out')
            if not sys.stdin.buffer.read(1):
                return
            verify()
            if phase == 'hold':
                x.XGrabKey(d, digit, 5, root, 0, 1, 1)  # ControlMask | ShiftMask
            elif phase == 'release':
                x.XUngrabKey(d, digit, 5, root)
            x.XSync(d, 0)
            verify()
            print('ok', flush=True)


def _owned_marker(page):
    identity = page.identity
    windows = probe.x11_windows(dict(title='^putgd marker$', owned=False, placement_details=True))
    require(len(windows) == 1, 'expected one visible marker window')
    window, = windows
    require(identity['pid'] > 1 and identity['start'] and window['pid'] == identity['pid']
            and window['start'] == identity['start'] and int(window['window_id']) > 1
            and window['viewable'] and window['fullscreen'] and not window['override_redirect'],
            'expected the owned fullscreen marker')
    return window


def _focused_marker(page):
    window = _owned_marker(page)
    require(window['states']['active'], 'the owned fullscreen marker lost focus')
    wid = window['window_id']
    focus = probe.x11_focus_owner()
    # GTK 3 on Cinnamon gives X keyboard focus to a direct child of its active window.
    require(int(focus) > 1 and (focus == wid or probe.x11_ancestors(focus)[1:2] == [wid]),
            'the keyboard focus is outside the marker')
    return int(wid), int(focus)


def prepare_marker(ctx, page):
    """Cinnamon can show the whole marker without giving it keyboard focus."""
    guard(ctx)
    ctx._input_poisoned = True
    with editor_input._display() as device:
        device.check(require_focus=False)
        window = _owned_marker(page)
        wid = int(window['window_id'])
        if not window['states']['active']:
            probe.run('xdotool', 'windowactivate', '--sync', str(wid))
        target = _focused_marker(page)
        require(target[0] == wid, 'the marker changed during activation')
        device.focus = target[1]
        device.check()
    ctx._input_poisoned = False
    return target


def press(ctx, page, target, visible):
    """Keep the existing complete chord transport. Verify its target and release independently."""
    guard(ctx)
    try:
        with editor_input._display() as device:
            require(_focused_marker(page) == target, 'the prepared marker changed before the keypress')
            device.focus = target[1]
            device.check()

            def ready(image):
                if not visible(image) or _focused_marker(page) != target:
                    return False
                device.check()
                return True

            ctx.key_drawn(DIGIT, 0, ready)
            # Wait through the RFB release and confirm the X server is neutral.
            time.sleep(.25)
            device.check()
            require(_focused_marker(page) == target, 'the shortcut changed the active window')
            device.check()
        ctx.note('verified marker focus and released X11 keys, modifiers and buttons')
    except BaseException:
        ctx._input_poisoned = True
        raise


@contextmanager
def conflict(ctx):
    """The helper must acknowledge the grab, release and observation through the click."""
    guard(ctx)
    steps = 3
    box = ctx.geometry('settings')
    window = int(box['window_id'])
    require(window > 1 and int(box['pid']) > 0, 'missing Settings identity')
    process = None
    finished = False

    def finish():
        nonlocal finished
        if process is None or finished:
            return
        confirmed = False
        try:
            process.stdin.close()
            try:
                confirmed = process.wait(timeout=4) == 0
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=4)  # Reaping a killed helper cannot confirm release.
        except (OSError, subprocess.TimeoutExpired) as error:
            raise RecipeBlocked('could not confirm X11 shortcut helper shutdown') from error
        finally:
            finished = True
            if not confirmed:
                ctx._input_poisoned = True
                ctx.review('X11 shortcut helper cleanup unconfirmed, discard this pod')
            process.stdout.close()
        if not confirmed:
            raise RecipeBlocked('X11 shortcut helper failed or lost focus, key state or keyboard mapping')

    def advance():
        nonlocal steps
        require(steps > 0, 'unexpected extra shortcut gesture')
        ctx.target._verify_endpoints()
        current = ctx.geometry('settings')
        require(all(current[k] == box[k] for k in ('pid', 'window_id')), 'Settings was replaced')
        ctx._guard('settings', geometry=current, looks_only=True)
        try:
            process.stdin.write(b'+')
            require(select.select([process.stdout], [], [], 5)[0] and process.stdout.readline() == b'ok\n',
                    'the native shortcut step was not acknowledged')
            steps -= 1
            ctx.note('X11 conflict confirmed, steps remaining: ' + str(steps))
        except OSError:
            raise RecipeBlocked('lost the native shortcut helper') from None

    # The scope also closes on interrupted setup, before restoring the private profile.
    ctx._fixture_manager.scope.defer('X11 shortcut helper', finish, priority=900)
    try:
        with critical(ctx.review, label='start X11 shortcut helper'):
            process = subprocess.Popen(
                ['/usr/bin/python3', '-B', '-c', 'from tools.lab.surface_driver.fixtures.shortcut_x11 import _worker; _worker()',
                 str(window)], cwd=Path(__file__).resolve().parents[4],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
        yield advance
        require(steps == 0, 'incomplete native shortcut gesture')
    finally:
        with critical(ctx.review, label='release X11 shortcut gesture'):
            finish()
