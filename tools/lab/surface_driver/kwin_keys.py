"""Observe the stock Plasma container's modifiers. All input still goes through VNC."""
from contextlib import contextmanager
import os
import re
import struct
import time

from tools.lab.wayland_toplevels import Client, message
from .api import RecipeBlocked


# org_kde_kwin_keystate v5, including AltGr so it cannot silently alter a chord.
INTERFACE = 'org_kde_kwin_keystate'
MODIFIERS = {'alt': 3, 'ctrl': 4, 'shift': 5, 'super': 6, 'alt_r': 7}
UNLOCKED, PRESSED = 0, 3


class Modifiers(Client):
    def discover(self):
        # One budget for discovery and every state change, even if unrelated
        # notifications keep arriving while input_release defers signals.
        self.deadline = time.monotonic() + 1
        self.states = {}
        self.registry = self.new_id('wl_registry')
        self.send(message(1, 1, struct.pack('<I', self.registry)))
        self.sync()
        return self.globals.get(INTERFACE, (0, 0))[1]

    def start(self):
        version = self.discover()
        if version < 5:
            reason = 'v%d' % version if version else 'interface absent'
            raise RecipeBlocked('KWin cannot report pressed modifiers (' + reason + ')')
        key_state = self.next_id
        self.bind(INTERFACE, 5, INTERFACE)
        self.send(message(key_state, 0))  # fetchStates, then changes are pushed
        self.sync()
        if self.states != dict.fromkeys(MODIFIERS.values(), UNLOCKED):
            raise RecipeBlocked('KWin did not report all modifiers released before the chord')

    def dispatch(self, object_id, opcode, r):
        if self.objects.get(object_id) == INTERFACE and opcode == 0:
            key, state = r.uint(), r.uint()
            if key in MODIFIERS.values():
                self.states[key] = state
        else:
            super().dispatch(object_id, opcode, r)

    def read(self):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        self.sock.settimeout(remaining)
        super().read()
        if time.monotonic() >= self.deadline:
            raise TimeoutError

    def wait(self, held):
        expected = {key: PRESSED if name in held else UNLOCKED for name, key in MODIFIERS.items()}
        try:
            while self.states != expected:
                self.read()
        except TimeoutError as error:
            action = 'press' if held else 'release'
            raise RecipeBlocked('KWin did not confirm modifier ' + action) from error


def display_path():
    runtime = '/run/user/%d' % os.getuid()
    display = os.path.join(runtime, os.environ.get('WAYLAND_DISPLAY', ''))
    if not re.fullmatch(runtime + r'/wayland-\d+', display):
        raise RecipeBlocked('expected the Plasma container display')
    return display


@contextmanager
def watch(names, observer=None):
    # KRFB can receive Ctrl before A and still deliver A first to the Wayland
    # client. Wait for KWin to see each modifier before sending the next key.
    if not all(name in MODIFIERS for name in names[:-1]):
        raise RecipeBlocked('expected only modifiers before the final key')
    if len(names) != len(set(names)):
        raise RecipeBlocked('duplicate modifier in Plasma chord')
    display = display_path()
    if observer is not None:
        with observer(display) as wait:
            yield wait
        return
    witness = Modifiers(display, timeout=1)
    try:
        witness.start()
        yield witness.wait
    finally:
        witness.sock.close()
