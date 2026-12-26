"""Direct GTK input witnesses for text.three_ways on Ubuntu's labwc without toplevel capture."""
import os
from pathlib import Path
import socket
import struct

from tools.lab.wayland_toplevels import Client
from ..api import DriverFailed, RecipeBlocked, RecipeFailed


def enabled(ctx):
    compositor = ctx.profile.get('compositor') or {}
    return (getattr(getattr(ctx, 'recipe', None), 'name', None) == 'text.three_ways'
            and ctx.host == 'container' and ctx.placement == 'native' and ctx.destination == 'local'
            and ctx.desktop == ctx.profile.get('desktop') == 'ubuntu-budgie-wayland' and ctx.package == 'deb'
            and ctx.profile.get('session') == 'wayland' and ctx.profile.get('scale', 1) == 1
            and compositor.get('kind') == 'toplevel-pixels' and compositor.get('qt_buffers') is True
            and getattr(ctx.target, 'buffer_witness', None) is not None)


def locate(image, mark):
    """Find the entire 32 x 8 swatch exactly once, including the pixel to be clicked."""
    pixels = image.convert('RGB').tobytes()
    colors = bytes.fromhex(mark)
    rows = [b''.join(colors[i:i + 3] * 4 for i in range(start, start + 24, 3)) for start in (0, 24)]
    stride = image.width * 3
    start, point = 0, None
    while (at := pixels.find(rows[0], start)) >= 0:
        start = at + 1
        y, offset = divmod(at, stride)
        if at % 3 or offset + 96 > stride:
            continue
        if all(pixels.startswith(rows[j // 4], at + j * stride) for j in range(8)):
            if point is not None:
                raise RecipeBlocked('the GTK marker appears twice')
            point = (offset // 3 + 16, y + 4)
    return point


def foreground(ext, wlr, app, title, fullscreen):
    """Join the independent native lists in both directions. No activation by title."""
    def matches(row):
        return row.get('app_id') == app or row.get('title') == title

    windows = [w for w in ext if matches(w)]
    states = [w for w in wlr if matches(w)]
    if (len(windows) != 1 or len(states) != 1
            or any(w.get('app_id') != app or w.get('title') != title for w in windows + states)
            or not windows[0].get('identifier')
            or sum(w.get('identifier') == windows[0]['identifier'] for w in ext) != 1
            or [w for w in wlr if w.get('activated')] != states
            or states[0].get('minimized') is not False or states[0].get('fullscreen') is not fullscreen):
        raise RecipeBlocked('the GTK fixture is not the unique active labwc window')
    return windows[0]['identifier']


class Window:
    def __init__(self, ctx, identity, argv, log, link, send, rows):
        self.ctx, self.identity, self.argv, self.log = ctx, identity, argv, log
        self.link, self.send, self.rows = link, send, rows
        self.mode = argv[3]
        self.display = ctx.target.buffer_witness.display
        self.clicked = None
        self.owner()

    def owner(self):
        """The original launch, its private script and log, and the socket GTK took over."""
        pid = self.identity['pid']
        proc = Path('/proc') / str(pid)
        try:
            stat = (proc / 'stat').read_text().rsplit(') ', 1)[1].split()
            valid = (enabled(self.ctx) and self.ctx.target.buffer_witness.display == self.display
                     and self.link['pid'] == pid and proc.stat().st_uid == os.getuid()
                     and stat[19] == self.identity['start'] and stat[0] != 'Z'
                     and (proc / 'exe').samefile('/usr/bin/python3')
                     and (proc / 'cmdline').read_bytes() == os.fsencode('\0'.join(self.argv) + '\0')
                     and (proc / 'fd/1').samefile(self.log)
                     and type(self.link['inode']) is int and self.link['inode'] > 0
                     and os.readlink(proc / 'fd' / str(self.link['fd'])) == 'socket:[%d]' % self.link['inode'])
        except (OSError, KeyError, IndexError, ValueError):
            valid = False
        if not valid:
            raise RecipeBlocked('the private GTK process or its Wayland connection changed')

    def native(self):
        """Use a second connection to the compositor, with the same server peer as GTK."""
        self.owner()
        try:
            client = Client(self.display)
            try:
                pid, uid, _ = struct.unpack('3i', client.sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
                if (pid != self.link['peer'] or uid != os.getuid()
                        or not Path('/proc/%d/exe' % pid).samefile('/usr/bin/labwc')):
                    raise RecipeBlocked('the GTK window is not connected to this labwc')
                client.snapshot()
            finally:
                client.sock.close()
        except RecipeBlocked:
            raise
        except (OSError, RuntimeError, struct.error, KeyError):
            raise RecipeBlocked('the labwc window lists are unavailable') from None

        def current(handles):
            live = [w for w in handles.values() if not w.get('closed')]
            if any(not w['current'] or w['pending'] != w['current'] for w in live):
                raise RecipeBlocked('labwc has an unfinished window update')
            return [w['current'] for w in live]
        self.owner()
        return foreground(current(client.ext), current(client.wlr), 'putgd-proof-' + self.mode,
                          self.link['title'], self.mode == 'page')

    def wait(self, predicate, what):
        try:
            return self.ctx.wait(predicate, what, timeout=4, interval=.08)
        except DriverFailed:
            raise
        except RecipeFailed:
            raise RecipeBlocked(what + ' was not observed') from None

    def prepare(self, page_point=None, *, pointer=False):
        self.owner()
        mark = os.urandom(48).hex()
        self.send(do='mark', mark=mark, point=page_point)

        def drawn():
            row = next((r for r in reversed(self.rows('mark')) if r.get('mark') == mark), None)
            # The tray leg first raises the previous paste to expose the panel.
            # Require a cleared editor for the actual click and Ctrl+V.
            if row and row.get('active') and (not pointer or (row.get('pointer') and row.get('empty'))):
                return locate(self.ctx.target.capture_image(0), mark)
        point = self.wait(drawn, 'the active GTK ' + self.mode + ' and its fresh marker')
        if page_point is not None and point != page_point:
            raise RecipeBlocked('the GTK page marker is outside its reported place')
        handle = self.native()

        def still_drawn(image):
            return locate(image, mark) == point and self.native() == handle
        return mark, point, handle, still_drawn

    def click(self, page_point=None):
        self.clicked = None
        _, point, handle, present = self.prepare(page_point)
        self.ctx.click_drawn(*point, 0, present, button=None)
        mark, at, current, present = self.prepare(page_point, pointer=True)
        if (at, current) != (point, handle):
            raise RecipeBlocked('the GTK target moved or changed under the pointer')
        self.ctx.click_drawn(*point, 0, present)
        self.wait(lambda: any(r.get('mark') == mark for r in self.rows('pressed')), 'the GTK fixture receiving the click')
        self.clicked = point, handle

    def key(self, chord):
        if self.clicked is None:
            raise RecipeBlocked('no verified GTK click before the key')
        point, handle = self.clicked
        self.clicked = None
        mark, at, current, present = self.prepare(point if self.mode == 'page' else None, pointer=True)
        if (at, current) != (point, handle):
            raise RecipeBlocked('the clicked GTK fixture changed before the key')
        self.ctx.key_drawn(chord, 0, present)
        return mark
