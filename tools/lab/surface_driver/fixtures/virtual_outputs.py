"""Two virtual KWin outputs in a dedicated Debian checks pod. No physical display coverage."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time

from .. import kwin_observer
from ..api import RecipeBlocked
from ..catalog import image_modules
from ..critical import critical
from . import virtual_display
from .checks_keyring import BUS, HOME, require
from .resident import identity

DESKTOP = 'debian-kde-wayland'
RECIPES = {'monitors.tab_between', 'monitors.drag_across', 'monitors.bar_other_monitor', 'monitors.display_changed'}
NAMES = ('Virtual-0', 'Virtual-1')
SIZE = (1920, 1080)
RIGHT, BELOW = (1920, 0), (0, 1080)
VERTICAL = '1920x1080+0+0,1920x1080+0+1080'


def check_job(run, settings):
    """Additional restrictions on top of shell_checks' pod, transport and private profile checks."""
    seconds = settings.get('collectionSeconds')
    require(run.desktop == DESKTOP and run.package == 'deb'
            and settings.keys() == {'profile', 'recipes', 'red', 'resultsId', 'collectionSeconds'}
            and type(seconds) is int and 0 < seconds <= 1320
            and not getattr(run, '_live_admitted', False) and not getattr(run, 'boat_id', None)
            and os.environ.get('XDG_SESSION_TYPE') == 'wayland' and os.environ.get('XDG_CURRENT_DESKTOP') == 'KDE'
            and os.environ.get('QT_QPA_PLATFORM') in (None, '', 'wayland')
            and not any(value and (name.upper().startswith('AWS_') or name.upper() in
                        ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'KUBECONFIG')) for name, value in os.environ.items()),
            'two virtual outputs require a dedicated local Debian KDE Wayland job with the published DEB')
    return virtual_display.service_display()


def _resident(scope, peer):
    from . import shell_checks
    proc = Path('/proc') / str(peer['pid'])
    env = shell_checks._verify_resident(scope, peer, proc, peer['start'])
    display = scope.ctx.target.shell_reservation[-1]
    require([v for v in env if v.startswith(b'WAYLAND_DISPLAY=')] == [b'WAYLAND_DISPLAY=' + os.fsencode(display.path)]
            and not any(v.startswith(b'WAYLAND_SOCKET=') for v in env),
            'expected the private resident on the reserved Wayland display')
    return proc


def private_session(scope):
    from . import shell_checks
    ctx = scope.ctx
    require(ctx.recipe.name in RECIPES and ctx.host == 'container' and ctx.target._virtual_outputs is None,
            'unexpected virtual output fixture')
    require(getattr(ctx.target, 'shell_baseline', None) is ctx.recipe and shell_checks._private(ctx) == [],
            'expected the reserved local session with no accounts')
    ctx.target.shell_baseline = None
    observed = ctx.environment['target']
    require(observed['os']['ID'] == 'debian' and observed['os']['VERSION_ID'] == '13'
            and observed['hostname'] == os.uname().nodename and observed['desktop'] == 'KDE'
            and observed['session_type'] == 'wayland' and ctx.profile['desktop'] == DESKTOP
            and ctx.profile['compositor']['kind'] == 'kwin-script'
            and not (ctx._input_poisoned or ctx._press_open or ctx._held_codes or ctx._popup),
            'cannot verify the isolated Debian Plasma session')
    # The suite verified the mounted release sums and installed executables.
    # Match the private socket peer to that installation receipt as well.
    peer = identity(scope)
    proc = _resident(scope, peer)
    packages = list(Path('/putgd').glob('putgd-*.deb'))
    require(len(packages) == 1 and packages[0].is_file() and not packages[0].is_symlink()
            and re.fullmatch(r'putgd-[0-9]+\.[0-9]+\.[0-9]+(-nightly)?-debian13-x86_64\.deb', packages[0].name)
            and os.path.samefile(proc / 'exe', '/usr/bin/putgd'), 'expected the installed Debian 13 release')
    return peer


def _before_enable(scope, peer):
    from . import shell_checks
    require(shell_checks._private(scope.ctx) == [], 'expected the original account-free virtual output session')
    _resident(scope, peer)


def command(*args):
    try:
        return subprocess.check_output(args, timeout=8, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        raise RecipeBlocked('the virtual output command failed: ' + Path(args[0]).name) from None


def layout(document, position, enabled):
    """Only the image's original layout or the two explicit unscaled layouts."""
    outputs = document.get('outputs', [])
    if len(outputs) != 2 or sorted(o.get('name', '') for o in outputs) != list(NAMES):
        return None
    screens = []
    for i, out in enumerate(sorted(outputs, key=lambda o: o['name'])):
        x, y = (0, 0) if i == 0 else position
        if (out.get('connected') is not True or out.get('enabled') is not (i == 0 or enabled)
                or type(out.get('scale')) not in (int, float) or out['scale'] != 1
                or type(out.get('rotation')) is not int or out['rotation'] != 1
                or out.get('pos') != {'x': x, 'y': y} or out.get('size') != {'width': 1920, 'height': 1080}):
            return None
        if out['enabled']:
            screens.append(dict(x=x, y=y, width=1920, height=1080))
    return screens


def revision(source, count):
    status = source.get('outputs', {})
    value = status.get('revision')
    if (source.get('adapter') == 'kde-wayland' and source.get('resident') == 'qt-core'
            and status.get('protocol') == 'wl-output+xdg-output' and status.get('available') is True
            and not status.get('error') and type(status.get('outputs')) is int and status['outputs'] == count
            and type(value) is int and value > 0):
        return value


def _panel(script):
    try:
        message = command('/usr/bin/busctl', '--user', '--json=short', 'call', 'org.kde.plasmashell',
                          '/PlasmaShell', 'org.kde.PlasmaShell', 'evaluateScript', 's',
                          script + '; print(JSON.stringify(panels().map(p => p.hiding)))')
        return json.loads(json.loads(message)['data'][0])
    except (KeyError, IndexError, TypeError, ValueError):
        raise RecipeBlocked('Plasma did not confirm its panel setting') from None


def quiet_panel(scope):
    before = _panel('')
    require(before in (['none'], ['dodgewindows']), 'unexpected Plasma panel layout')
    if before == ['none']:
        def set_mode(mode):
            require(_panel("panels()[0].hiding = '" + mode + "'") == [mode], 'Plasma panel setting did not take effect')
        scope.defer('original Plasma panel', lambda: set_mode('none'))
        set_mode('dodgewindows')


def observer(scope):
    """KWin checks the executable. Give only a private copy a temporary desktop entry."""
    root = Path(scope.root)
    program = root / 'observe'
    shutil.copyfile('/usr/bin/python3', program)
    program.chmod(0o700)
    script = root / 'screen.py'
    shutil.copyfile(Path(__file__).with_name('kwin_screen.py'), script)
    args = [str(program), '-I', '-B', str(script)]
    apps = HOME / '.local/share/applications'
    apps.mkdir(mode=0o700, parents=True, exist_ok=True)
    require(apps.resolve() == apps and apps.stat().st_uid == os.getuid(), 'expected a private Plasma application directory')
    path = apps / ('putgd-output-' + scope.token + '.desktop')
    data = ('[Desktop Entry]\nType=Application\nName=Lab virtual output observer\nNoDisplay=true\nExec='
            + ' '.join(args) + '\nX-KDE-DBUS-Restricted-Interfaces=org.kde.KWin.ScreenShot2\n').encode()
    with critical(scope.ctx.review, label='register the virtual output observer'):
        with path.open('xb') as entry:
            try:
                entry.write(data)
                entry.flush()
            except OSError:
                path.unlink()
                raise
            owner = os.fstat(entry.fileno())
            scope.defer('virtual output observer', lambda: kwin_observer.remove_entry(path, owner, data), priority=-60)
    try:
        kwin_observer.refresh()
    except (OSError, subprocess.SubprocessError) as error:
        raise RecipeBlocked('KWin observer registration failed') from error
    return args


def _mouse():
    from tools.lab.desktop_input import NoInput, Plasma
    from gi.repository import GLib
    try:
        mouse = Plasma()
        mouse.prepare_pointer()
        return mouse
    except (AttributeError, GLib.Error, NoInput, OSError):
        raise RecipeBlocked('KWin did not provide an EIS mouse for both virtual outputs') from None


def _at_pixel(cursor, point):
    # KWin reports fractional positions, but EIS moves by whole pixels.
    return all(abs(a - b) < .5 for a, b in zip(cursor, point, strict=True))


class Outputs:
    """Use named compositor frames and a single EIS pointer. VNC carries keys only."""

    def __init__(self, ctx):
        self.ctx = ctx
        self.epoch = 0
        self.moving = self.enabled = False
        self.mouse = None
        self.report = ctx.environment['placement_details']['virtual_outputs'] = {
            'kind': 'two virtual outputs', 'layouts': [], 'restored': False}

    def observe(self, position, enabled=True, *, unchanged=False):
        try:
            screens = layout(json.loads(command('/usr/bin/kscreen-doctor', '-j')), position, enabled)
        except (ValueError, TypeError, AttributeError):
            raise RecipeBlocked('invalid KScreen output list') from None
        if screens:
            epoch = revision(self.ctx.call('capabilities')['source'], len(screens))
            if epoch and (epoch == self.epoch if unchanged else epoch > self.epoch):
                return screens, epoch

    def confirm(self, position=RIGHT, enabled=True, *, restoring=False):
        end = time.monotonic() + 12
        while time.monotonic() < end:
            # Even a refused or interrupted enable may have changed the layout.
            # Restoration may also find the original state already intact.
            observation = self.observe(position, enabled)
            if not observation and restoring and not self.enabled:
                observation = self.observe(position, enabled, unchanged=True)
            if observation:
                screens, self.epoch = observation
                self.report['layouts'].append({'screens': screens, 'putgd_revision': self.epoch})
                self.position, self.enabled = position, enabled
                return screens
            time.sleep(.25)
        raise RecipeBlocked('KWin and put.gd did not confirm the requested virtual output layout')

    def restore(self):
        try:
            if self.moving:
                command('/usr/bin/kscreen-doctor', 'output.Virtual-1.position.1920,0')
        finally:
            try:
                command('/usr/bin/kscreen-doctor', 'output.Virtual-1.disable')
            finally:
                self.confirm(enabled=False, restoring=True)
        self.report['restored'] = True

    def enable(self, scope, peer):
        self.confirm(enabled=False)
        _before_enable(scope, peer)
        scope.defer('original KWin output layout', self.restore, priority=-100)
        command('/usr/bin/kscreen-doctor', 'output.Virtual-1.enable', 'output.Virtual-1.position.1920,0')
        return self.confirm()

    def place(self, spec):
        require(self.ctx.recipe.name == 'monitors.display_changed' and not self.moving
                and spec == VERTICAL and not self.ctx._press_open and not self.mouse.down
                and self.observe(RIGHT, unchanged=True), 'unexpected virtual output move')
        self.moving = True
        command('/usr/bin/kscreen-doctor', 'output.Virtual-1.position.0,1080')
        screens = self.confirm(BELOW)
        self._send('close')
        self.mouse = None
        self.mouse = _mouse()
        return screens

    def _send(self, action, *args):
        from tools.lab.desktop_input import NoInput
        try:
            self.ctx.target.io_timeout(10)
            getattr(self.mouse, action)(*args)
        except (NoInput, OSError) as error:
            raise RecipeBlocked('KWin EIS pointer unavailable during ' + action) from error

    def detach(self):
        self.ctx.target._virtual_outputs = None
        if self.mouse is not None:
            if self.mouse.down:
                self.ctx.target._verify_endpoints()
            self._send('close')
            self.mouse = None

    def image(self, head, patience):
        require(type(head) is int and head in (0, 1), 'unknown virtual output')
        try:
            rgb = subprocess.check_output([*self.reader, NAMES[head]], timeout=8 if patience is None else min(patience, 8),
                                          env={'DBUS_SESSION_BUS_ADDRESS': BUS}, stderr=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError):
            raise RecipeBlocked('KWin cannot independently capture ' + NAMES[head]) from None
        require(len(rgb) == SIZE[0] * SIZE[1] * 3, 'invalid virtual output frame')
        Image, _, _ = image_modules()
        return Image.frombytes('RGB', SIZE, rgb)

    def point(self, head, x, y, width, height):
        require(all(type(n) is int for n in (head, x, y, width, height)) and head in (0, 1)
                and (width, height) == SIZE, 'unknown virtual output input geometry')
        crossing = (self.ctx.recipe.name == 'monitors.drag_across' and self.position == RIGHT
                    and self.mouse.down and head == 0)
        require(0 <= x < (width * 2 if crossing else width) and 0 <= y < height,
                'input point outside the virtual output')
        left, top = self.position if head else (0, 0)
        return x + left, y + top

    def pointer(self, head, x, y, width, height, button, down):
        require(button == 'left', 'unexpected virtual output button')
        if down is False:
            return self.release(button)
        point = self.point(head, x, y, width, height)
        if down is True:
            require(not self.mouse.down and self.observe(self.position, unchanged=True)
                    and _at_pixel(self.ctx._cursor(), point), 'KWin did not confirm the button position')
            self._send('button', button, True)
            return
        # Plasma's edge barrier can consume some of a crossing motion. Move
        # only by the remaining distance, with a bounded readback at each step.
        for _ in range(12):
            cursor = self.ctx._cursor()
            if _at_pixel(cursor, point):
                return
            dx, dy = (round(a - b) for a, b in zip(point, cursor))
            require(dx or dy, 'KWin cursor is halfway between pixels')
            self._send('rel', dx, dy)
            time.sleep(.04)
        raise RecipeBlocked('KWin did not confirm the virtual output pointer position')

    def release(self, button):
        # Never redirect an up event to VNC or move to an unvisited endpoint.
        require(button == 'left' and self.mouse.down, 'no virtual output button to release')
        self._send('button', button, False)

    def verify(self, wall):
        # Each native fullscreen window responds visibly to its own pointer.
        # Neither a duplicate stream nor an old still of the right page suffices.
        def both_match():
            return all(wall.difference(self.ctx.target.capture_image(i), i)[0] is None for i in (0, 1))

        for head in (1, 0):
            wall.point_at_square(head)
            self.ctx.wait(both_match, 'only the pointed virtual output lights up', timeout=8)
            wall.move(head, 600, 560)
            self.ctx.wait(both_match, 'both virtual output pictures return to normal', timeout=8)
        require(self.observe(RIGHT, unchanged=True), 'virtual output layout changed during input checks')
        self.report['confirmed_input'] = list(NAMES)
        self.ctx.note('Two virtual outputs verified with distinct KWin frames and EIS pointer positions')


def start(scope):
    peer = private_session(scope)
    scope.initialize()
    outputs = Outputs(scope.ctx)
    outputs.reader = observer(scope)
    screens = outputs.enable(scope, peer)
    scope.defer('virtual output input and frames', outputs.detach, priority=-50)
    outputs.mouse = _mouse()
    scope.ctx.target._virtual_outputs = outputs
    scope.ctx.environment['placement_details'].update(input_backend='kwin-eis-pointer+vnc-keys',
                                                    frame_backend='kwin-CaptureScreen-per-virtual-output')
    quiet_panel(scope)
    return outputs, screens
