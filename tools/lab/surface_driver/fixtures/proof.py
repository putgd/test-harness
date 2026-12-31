"""A page of known content on screen, and a separate application to paste into (proof_windows.py)."""
import json
from pathlib import Path
import re
import shlex
import time

from ..api import DriverFailed, RecipeBlocked, RecipeFailed
from . import labwc_proof
from .base import Fixture, require_owned_session

ROLES = {'page': 'proof-page', 'paste': 'proof-paste'}
TITLES = {'page': '^putgd synthetic fixture$', 'paste': '^putgd paste target$'}


def _window(scope, mode):
    ctx = scope.ctx
    ctx.fixture('app-profile')
    require_owned_session(ctx, 'proof windows')
    scope.initialize()
    folder = scope.root + '/proof-' + mode
    script, fifo, log = folder + '/proof_windows.py', folder + '/commands', scope.root + '/proof-' + mode + '.log'
    scope.write(script, Path(__file__).with_name('proof_windows.py').read_bytes())
    scope.python('import os\nos.mkfifo(' + repr(fifo) + ',0o600)')
    if ctx.shell("python3 -c 'import gi; gi.require_version(\"Gtk\",\"3.0\"); from gi.repository import Gtk'")['returncode']:
        raise RecipeBlocked('the target has no GTK 3 for Python, which the proof windows need')
    # labwc names a window's program but not its process: the driver compares this variable, as for Firefox's profiles.
    environment = {'GTK_USE_PORTAL': '0', 'MOZ_APP_REMOTINGNAME': 'putgd-proof-' + mode}
    argv = ['python3', script, mode, fifo, folder]
    direct = labwc_proof.enabled(ctx)
    if direct:
        argv = ['/usr/bin/python3', '-I', script, mode, fifo, folder, 'labwc']
        environment.update(GDK_BACKEND='wayland', WAYLAND_DISPLAY=ctx.target.buffer_witness.display)
    identity = scope.launch(argv, name='proof-' + mode, environment=environment)
    if not direct:
        ctx.profile['windows'] = {**ctx.profile.get('windows', {}), ROLES[mode]: {'title': TITLES[mode]}}

    def rows(state=None):
        found = []
        for line in ctx.shell('cat ' + shlex.quote(log))['stdout'].splitlines():
            try:
                found.append(json.loads(line))
            except ValueError:
                continue
        return [r for r in found if state is None or r.get('state') == state]

    def send(**command):
        scope.python('import os\nfd=os.open(' + repr(fifo) + ',os.O_WRONLY|os.O_NONBLOCK)\nos.write(fd,'
                     + repr((json.dumps(command) + '\n').encode()) + ');os.close(fd)')

    try:
        ready = ctx.wait(lambda: rows('ready'), 'proof ' + mode + ' window running', timeout=10)
    except Exception as error:
        raise RecipeBlocked('the proof ' + mode + ' window did not start') from error
    if direct:
        title = ready[0].get('title') if len(ready) == 1 else None
        if not isinstance(title, str) or not re.fullmatch(TITLES[mode][1:-1] + ' [0-9a-f]{24}', title):
            raise RecipeBlocked('missing or ambiguous GTK fixture identity')
    witness = labwc_proof.Window(ctx, identity, argv, log, ready[0], send, rows) if direct else None
    return folder, rows, send, witness


def page(scope):
    """``show(lines=...)`` or ``show(png=...)`` returns the content's place on screen once it is drawn."""
    folder, rows, send, witness = _window(scope, 'page')
    shown, asked = [0], [0]

    def there(**command):
        """Send COMMAND and wait until the page says that it has the whole monitor: the next step comes only then. It is the lab's own
        window, so without it the check can't run, and that says nothing about put.gd."""
        asked[0] += 1
        send(**command, ask=asked[0])
        try:
            said = scope.ctx.wait(lambda: next((r for r in rows('there') if r['ask'] == asked[0]), None), "the lab's page is there", timeout=14)
        except DriverFailed:
            raise
        except RecipeFailed:
            raise RecipeBlocked("the lab's page did not answer") from None
        if not said['full']:
            raise RecipeBlocked("the lab's page did not get the whole first monitor")
        return said

    def show(*, lines=None, png=None, font=None, top=False):
        shown[0] += 1
        command = {'do': 'show', 'lines': lines or [], 'top': top}
        if font:
            command['font'] = font
        if png is not None:
            command['image'] = folder + '/shown-%d.png' % shown[0]
            scope.write(command['image'], png)
        there(**command)
        try:
            drawn = scope.ctx.wait(lambda: next((r for r in rows('drawn') if r['serial'] == shown[0]
                                                 and r['window'] == r['monitor'][2:]), None),
                                   'the page to be drawn over the whole first monitor', timeout=10)
        except DriverFailed:
            raise
        except RecipeFailed:
            raise RecipeBlocked("the lab's page was not drawn over the whole first monitor") from None
        x, y, w, h = drawn['rect']
        left, top, width, height = drawn['monitor']
        if witness and (left or top or drawn['scale'] != 1 or (width, height) != scope.ctx.target.capture_image(0).size):
            raise RecipeBlocked('the GTK page does not cover the unscaled output')
        if x < left or y < top or w <= 0 or h <= 0 or x + w > left + width or y + h > top + height:
            raise RecipeBlocked('the page content does not fit on the first monitor')
        return drawn['rect']

    def beside_panel():
        """The same page as a maximized window, which leaves GNOME's panel on the screen: the content's place now. SHOW makes it full screen again."""
        shown[0] += 1
        send(do='beside panel')
        fits = lambda r: r['serial'] == shown[0] and r['window'] != r['monitor'][2:] and all(a > .9 * b for a, b in zip(r['window'], r['monitor'][2:]))
        scope.ctx.wait(lambda: any(fits(r) for r in rows('drawn')), 'the page to be drawn beside the panel', timeout=10)
        time.sleep(1)
        return [r for r in rows('drawn') if fits(r)][-1]['rect']

    def now(rect):
        """Where the content is now. On Hyprland the page leaves the full screen when another window opens beside it (NixOS, Omarchy,
        2026-12-23): then it is where the compositor has the page, and where the page says that it drew inside."""
        ctx = scope.ctx
        if (ctx.profile.get('compositor') or {}).get('kind') != 'hyprctl':
            return rect
        found = []

        def settled():
            try:
                box = ctx.geometry(ROLES['page'])
            except RecipeBlocked:
                return None
            row = [r for r in rows('drawn') if r['serial'] == shown[0]][-1]
            place = [box[k] for k in ('x', 'y', 'width', 'height')]
            found.append((place, row) if row['window'] == place[2:] else None)
            return found[-1] if len(found) > 1 and found[-1] == found[-2] else None     # the same twice: nothing moves any more
        try:
            (left, top, width, height), row = ctx.wait(settled, 'the page keeps its place', timeout=10)
        except RecipeFailed:
            raise RecipeBlocked('the page did not keep one place on the screen') from None
        x, y, w, h = row['rect'][0] - row['monitor'][0], row['rect'][1] - row['monitor'][1], *row['rect'][2:]
        if [w, h] != list(rect[2:]) or x < 0 or y < 0 or x + w > width or y + h > height:
            raise RecipeBlocked('the page is too small for its content since another window opened')
        return [left + x, top + y, w, h]

    def up():
        """The page in front."""
        if not there(do='raise')['active']:
            scope.ctx.note("the lab's page has the whole monitor but is not the active window")

    return Fixture(show=show, beside_panel=beside_panel, now=now, up=up, quit=lambda: send(do='quit'),
                   role=ROLES['page'], witness=witness)


def paste_target(scope):
    """``paste()`` presses Ctrl+V in the window and returns exactly what it received."""
    folder, rows, send, witness = _window(scope, 'paste')
    ctx = scope.ctx

    def paste(kind='txt'):
        before = len(rows('pasted'))
        send(do='clear')
        send(do='raise')
        if witness:
            witness.click()
            mark = witness.key('Ctrl+V')
        else:
            # NixOS's Hyprland lets no program bring its own window forward, but does it when asked itself (2026-12-23).
            asked = ctx.profile.get('session') != 'wayland' or (ctx.profile.get('compositor') or {}).get('kind') == 'hyprctl'
            box = ctx.focus(ROLES['paste'], raise_window=asked) and ctx.geometry(ROLES['paste'])
            ctx.click_at(round(box['x'] + box['width'] / 2), round(box['y'] + box['height'] / 2))
            ctx.keys('Ctrl+V')
        got = ctx.wait(lambda: (r[before] if len(r := rows('pasted')) > before else None),
                       'the paste to arrive in the other application', timeout=10)
        if witness:
            witness.owner()
            if got.get('mark') != mark or got.get('count') != before + 1:
                raise RecipeBlocked('the GTK paste did not come from the current input')
        if got['kind'] != kind:
            return None
        if witness and got.get('path') != folder + '/pasted-%d.%s' % (before + 1, kind):
            raise RecipeBlocked('the GTK paste is outside its expected file')
        import base64
        # Straight over the target's own transport: what was pasted never enters command evidence.
        reply = ctx.target.execute('base64 -w0 -- ' + shlex.quote(got['path']), timeout=20)
        if reply['returncode']:
            raise RecipeBlocked('the pasted content could not be read back')
        data = base64.b64decode(reply['stdout'].strip())
        return data.decode('utf-8') if kind == 'txt' else data

    return Fixture(paste=paste, up=lambda: send(do='raise'), quit=lambda: send(do='quit'), role=ROLES['paste'], witness=witness)
