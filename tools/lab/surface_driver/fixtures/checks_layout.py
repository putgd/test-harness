"""Fixed physical Y/Z keys on the one disposable Mint X server."""
import ctypes
import hashlib
import os
from pathlib import Path
import subprocess
import time

from .. import editor_input
from ..api import RecipeBlocked
from ..critical import armed
from . import shell_checks
from .checks_keyring import require


def _run(*args):
    try:
        return subprocess.check_output(args, timeout=6, stderr=subprocess.DEVNULL,
                                       env={k: os.environ[k] for k in ('DISPLAY', 'XAUTHORITY') if k in os.environ}
                                       | {'PATH': '/usr/bin:/bin', 'HOME': '/home/lab'})
    except (OSError, subprocess.SubprocessError):
        raise RecipeBlocked('the disposable XKB map could not be read or changed') from None


def _map(layout, *, initial=False):
    names = dict(line.split(':', 1) for line in _run('setxkbmap', '-query').decode().splitlines() if ':' in line)
    actual = names.get('layout', '').strip()
    variant = names.get('variant', '').strip()
    options = names.get('options', '').strip()
    reason = 'expected a single plain ' + layout + ' keyboard'
    plain = actual == layout and not variant and not options
    if initial and not plain:
        # Only fixed descriptions may reach the receipt, even for malformed fields.
        problems = []
        if 'layout' not in names:
            problems.append('layout missing')
        elif not actual:
            problems.append('layout blank')
        elif ',' in actual:
            problems.append('multiple layout slots')
        elif actual != layout:
            problems.append('unexpected layout')
        if variant:
            problems.append('variant set')
        if options:
            problems.append('options set')
        reason += ' (' + ', '.join(problems) + ')'
    require(plain, reason)
    with editor_input._display() as device:
        device.check()
        x, d = device.x11, device.display
        codes = tuple(x.XKeysymToKeycode(d, ctypes.c_ulong(ord(letter))) for letter in 'yz')
        require(all(codes) and codes[0] != codes[1] and
                all(x.XkbKeycodeToKeysym(d, code, 0, level) == ord(letter)
                    for code, letters in zip(codes, ('yY', 'zZ')) for level, letter in enumerate(letters)),
                'the server does not map the expected lowercase and shifted keys')
    return names, _run('xkbcomp', '-xkb', os.environ['DISPLAY'], '-'), codes


class Layout:
    def __init__(self, scope):
        self.scope = scope
        self.original = self.current = _map('us', initial=True)
        self.layout = 'us'
        require(self.original[1].strip(), 'empty compiled keymap')
        scope.defer('exact XKB restoration', self.restore, priority=800)

    def german(self):
        require(self.current == _map('us'), 'the initial keyboard changed')
        self.layout = 'de'
        _run('setxkbmap', '-layout', 'de', '-variant', '')
        self.current = _map('de')
        require(self.current[2] == self.original[2][::-1], 'the German layout did not swap physical Y and Z')
        time.sleep(2)

    def restore(self):
        if self.layout != 'us':
            _run('setxkbmap', '-layout', 'us', '-variant', '')
            time.sleep(2)
        require(_map('us') == self.original, 'the original XKB map did not return exactly')
        self.layout, self.current = 'us', self.original

    def press(self, letter):
        ctx = self.scope.ctx
        require(letter in ('Y', 'Z') and not shell_checks._private(ctx) and not ctx._held_codes,
                'unexpected session or physical key')
        ctx._guard(window='settings')
        require(_map(self.layout) == self.current, 'the keyboard changed before the chord')
        code = self.original[2]['YZ'.index(letter)]
        with editor_input._display() as device, armed(ctx.review):
            device.focus = int(ctx.geometry('settings')['window_id'])
            device.check()
            device.codes['Letter'] = code
            pending = []
            ctx._input_poisoned = True
            try:
                for key in ('Ctrl', 'Shift', 'Letter'):
                    editor_input._press(device, pending, key)
                keys = (ctypes.c_ubyte * 32)()
                require(device.x11.XQueryKeymap(device.display, keys) and int.from_bytes(bytes(keys), 'little') ==
                        sum(1 << device.codes[k] for k in pending), 'XTEST did not deliver the physical chord')
            finally:
                editor_input._release(ctx, device, pending)
            ctx._input_poisoned = False
        require(_map(self.layout) == self.current, 'the keyboard changed during the chord')


def saved(operation, folder, existing, expected):
    if operation.get('state') != 'completed' or operation.get('action') != 'clipboard' or len(operation['items']) != 1:
        return False
    item, folder = operation['items'][0], Path(folder)
    path = Path(item['local']['path'])
    return (item['uploadStatus'] == 'local_only' and item['local']['status'] == 'saved'
            and path.resolve() == path and path.is_relative_to(folder) and path not in existing
            and path.is_file() and path.stat().st_size == len(expected) and path.read_bytes() == expected
            and item['artifact']['sha256'] == hashlib.sha256(expected).hexdigest())
