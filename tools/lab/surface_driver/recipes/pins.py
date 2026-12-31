"""Pin to screen: open pins from a region, the editor and History; move, zoom, fade, copy and close them.

Every check judges by what a person sees or gets on the desktop: the pixels drawn above other windows
on a plain white backdrop, and the exact PNG bytes placed on the desktop clipboard. Nothing passes on
put.gd's own word alone.
"""
from __future__ import annotations

import base64
from contextlib import contextmanager
import io
import json
import random
import shlex
import time

from tools.lab.surface_driver import seen
from tools.lab.surface_driver.api import DriverFailed, RecipeBlocked, RecipeFailed, recipe
from tools.lab.surface_driver.catalog import image_modules
from tools.lab.surface_driver.fixtures.scroll import Scroll
from tools.lab.surface_driver.fixtures.uploads import TERMINAL, track
from . import editor, history, in_turn, selectors, text, tray

# A normal, undecorated, maximized pure-white GTK window. Never fullscreen: always-on-top
# pins stay above a normal/maximized window on every compositor, and desktop panels/trays
# remain reachable. Optional PNG drawing supplies a fresh capture source before clearing to white.
CANVAS = r'''import json, os, sys
import gi
gi.require_version('Gtk', '3.0')
gi.require_version('Gdk', '3.0')
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk

GLib.set_prgname('putgd-pin-canvas')

def say(**row):
    print(json.dumps(row), flush=True)

def stays_behind():
    desktop = os.environ.get('XDG_CURRENT_DESKTOP', '')
    return any(name in desktop for name in ('GNOME', 'Budgie', 'KDE')) and 'Wayland' in type(Gdk.Display.get_default()).__name__

class Canvas:
    def __init__(self):
        self.window = Gtk.Window(title='putgd pin backdrop')
        self.window.set_decorated(False)
        self.window.override_background_color(Gtk.StateFlags.NORMAL, Gdk.RGBA(1, 1, 1, 1))
        self.area = Gtk.DrawingArea()
        self.area.connect('draw', self.draw)
        self.window.add(self.area)
        self.pixbuf = None
        self.serial = 0
        self.hyprland = 'Hyprland' in os.environ.get('XDG_CURRENT_DESKTOP', '')
        if not self.hyprland:
            self.window.maximize()
        self.window.show_all()
        self.window.present()

    def do(self, command):
        action = command.get('do')
        if action == 'show':
            self.serial += 1
            self.pixbuf = GdkPixbuf.Pixbuf.new_from_file(command['image'])
            self.area.queue_draw()
        elif action == 'clear':
            self.serial += 1
            self.pixbuf = None
            self.area.queue_draw()
        elif action == 'raise':
            self.serial += 1
            if stays_behind():
                self.window.hide()
                if not self.hyprland:
                    self.window.maximize()
                self.window.show()
            self.window.present()
            self.area.queue_draw()
        elif action == 'copy':
            Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).set_text(command['text'], -1)
            say(state='copied', turn=command['turn'], focused=self.window.is_active())
        elif action == 'paste':
            clipboard = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
            words, picture = clipboard.wait_for_text(), clipboard.wait_for_image()
            if picture is not None:
                picture.savev(command['into'], 'png', [], [])
            say(state='pasted', turn=command['turn'], text=words, picture=picture is not None, focused=self.window.is_active())

    def draw(self, area, cr):
        scale = area.get_scale_factor()
        width, height = area.get_allocated_width(), area.get_allocated_height()
        cr.set_source_rgb(1, 1, 1)
        cr.paint()
        if self.pixbuf is not None:
            w, h = self.pixbuf.get_width() / scale, self.pixbuf.get_height() / scale
            x, y = int((width - w) / 2), int((height - h) / 2)
            surface = Gdk.cairo_surface_create_from_pixbuf(self.pixbuf, scale, None)
            cr.set_source_surface(surface, x, y)
            cr.paint()
        say(state='drawn', serial=self.serial, window=[width, height], scale=scale)
        return False

def main():
    fifo = sys.argv[1]
    canvas = Canvas()
    descriptor = os.open(fifo, os.O_RDWR | os.O_NONBLOCK)
    pending = [b'']

    def read(_source, _condition):
        try:
            pending[0] += os.read(descriptor, 65536)
        except BlockingIOError:
            return True
        *lines, pending[0] = pending[0].split(b'\n')
        for line in lines:
            command = json.loads(line)
            if command.get('do') == 'quit':
                Gtk.main_quit()
                return False
            canvas.do(command)
        return True

    GLib.io_add_watch(descriptor, GLib.IO_IN, read)
    canvas.window.connect('destroy', Gtk.main_quit)
    say(state='ready')
    Gtk.main()

if __name__ == '__main__':
    main()
'''

EDGE_MARGIN = 80    # keeps interior scans clear of desktop panels, docks and Waybar
PIN_INSET = 4       # excludes the 1 px QPalette::Mid border and compositor edge rounding
WHITE_MIN = 244     # pure white backdrop tolerance
NON_WHITE = 232     # threshold below which a pixel belongs to a colored pin/picture
BUTTON_OFFSETS = {'close': -80, 'copy': -48, 'opacity': -16}    # logical offset from top-right of pin


class _Canvas:
    """Controller handle for the pure-white GTK backdrop window on the target."""

    def __init__(self, ctx, scope):
        self.ctx, self.scope = ctx, scope
        folder = scope.root + '/pin-canvas'
        script, self.fifo, self.log = folder + '/pin_canvas.py', folder + '/commands', scope.root + '/pin-canvas.log'
        scope.write(script, CANVAS.encode())
        scope.python('import os\nos.mkfifo(' + repr(self.fifo) + ',0o600)')
        if ctx.shell("python3 -c 'import gi; gi.require_version(\"Gtk\",\"3.0\"); from gi.repository import Gtk'")['returncode']:
            ctx.blocked('the target has no GTK 3 for Python, which the pin backdrop needs')
        scope.launch(['python3', script, self.fifo], name='pin-canvas',
                     environment={'GTK_USE_PORTAL': '0', 'MOZ_APP_REMOTINGNAME': 'putgd-pin-canvas'})
        self.serial = 0
        self.turns = 0
        self.shown_count = 0
        ctx.wait(lambda: self._drawn(0), 'pin backdrop window drawn', timeout=10)
        scope.defer('close pin backdrop', self.quit, priority=10)

    def _rows(self):
        rows = []
        for line in self.ctx.shell('cat ' + shlex.quote(self.log))['stdout'].splitlines():
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue
        return rows

    def _drawn(self, serial):
        return any(r.get('state') == 'drawn' and r.get('serial') == serial
                   and r.get('window', [0, 0])[0] >= 400 and r.get('window', [0, 0])[1] >= 300
                   for r in self._rows())

    def _send(self, **command):
        self.scope.python('import os\nfd=os.open(' + repr(self.fifo) + ',os.O_WRONLY|os.O_NONBLOCK)\nos.write(fd,'
                          + repr((json.dumps(command) + '\n').encode()) + ');os.close(fd)')

    def show(self, image):
        self.shown_count += 1
        self.serial += 1
        path = self.scope.root + '/pin-source-%d.png' % self.shown_count
        self.scope.write(path, text.png(image))
        self._send(do='show', image=path)
        self.ctx.wait(lambda: self._drawn(self.serial), 'pin backdrop shows the picture', timeout=10)
        time.sleep(.25)

    def clear(self):
        self.serial += 1
        self._send(do='clear')
        self.ctx.wait(lambda: self._drawn(self.serial), 'pin backdrop cleared to white', timeout=10)
        time.sleep(.25)

    def up(self):
        # Put.gd's own banners (e.g. "File manager menu") can sit over this window or History's Close button.
        self.ctx._try_clear_screen()
        self.serial += 1
        self._send(do='raise')
        self.ctx.wait(lambda: self._drawn(self.serial), 'pin backdrop raised', timeout=10)
        time.sleep(.25)

    def _at_the_keyboard(self, **command):
        """Click into this window, as a person does before copying or pasting there, and have it do COMMAND."""
        self.turns += 1
        _park_pointer(self.ctx, _pins(self.ctx), button='left')
        time.sleep(.3)
        self._send(turn=self.turns, **command)
        answers = []

        def answered():
            answers[:] = [row for row in self._rows() if row.get('turn') == self.turns]
            return bool(answers)
        self.ctx.wait(answered, 'the backdrop window has done its copy or paste', timeout=15)
        if not answers[0]['focused']:
            self.ctx.blocked('the backdrop window did not get the keyboard')
        return answers[0]

    def copy(self, words):
        self._at_the_keyboard(do='copy', text=words)

    def paste(self):
        """What a person gets who pastes into this window: the text or None, and the picture's PNG or None."""
        into = self.scope.root + '/pasted-%d.png' % (self.turns + 1)
        got = self._at_the_keyboard(do='paste', into=into)
        return got['text'], base64.b64decode(self.scope.json(
            'import base64,json\nprint(json.dumps(base64.b64encode(open(' + repr(into) + ",'rb').read()).decode()))\n")) if got['picture'] else None

    def quit(self):
        try:
            self._send(do='quit')
        except Exception:
            pass


def _pin_available(ctx):
    caps = ctx.call('capabilities')
    source = caps.get('source') if isinstance(caps.get('source'), dict) else caps
    capture = source.get('capture') if isinstance(source.get('capture'), dict) else {}
    pin = capture.get('pin')
    if isinstance(pin, dict) and pin.get('available') is False:
        err = pin.get('error')
        message = err.get('message') if isinstance(err, dict) else str(err or '')
        ctx.blocked('Pin to screen is not available on this desktop: ' + message)


def _pins(ctx):
    return ctx.call('pin.list').get('pins') or []


def _pin_by_id(ctx, pin_id):
    return next((p for p in _pins(ctx) if p.get('id') == pin_id), None)


def _close_all_quiet(ctx):
    try:
        ctx.call('pin.closeAll')
    except (DriverFailed, RecipeBlocked, RecipeFailed):
        pass


@contextmanager
def _lane(ctx, *, tray_needed=False):
    """Private profile with notifications off, pin availability verified, white backdrop open, and pin cleanup deferred."""
    with text.lane(ctx) as scope:
        _pin_available(ctx)
        if tray_needed:
            tray._begin(ctx, show_ui=False)
        scope.defer('close pins', lambda: _close_all_quiet(ctx), priority=20)
        _close_all_quiet(ctx)
        canvas = _Canvas(ctx, scope)
        yield scope, canvas


def _by_window(ctx):
    """GNOME gives wl-copy and wl-paste the clipboard only if their own window gets the keyboard. While another window has it,
    GNOME says "wl-clipboard is ready" instead. There the backdrop, an ordinary window, is clicked and copies and pastes."""
    return ctx.profile['session'] == 'wayland' and ctx.profile.get('notification_server') == 'gnome-shell'


def _sentinel(ctx, scope, canvas):
    """Something else on the clipboard first, so an old copy can't pass. What it is, as _copied_text() gives it back."""
    if not _by_window(ctx):
        return text.sentinel(scope)
    canvas.up()
    words = 'putgd sentinel %d, copied before the check' % canvas.turns
    canvas.copy(words)
    ctx.expect(canvas.paste() == (words, None), 'only the text copied before the check is on the clipboard')
    return words.encode()


def _copied_text(ctx, scope, canvas):
    if not _by_window(ctx):
        return text.clipboard(scope)
    words = canvas.paste()[0]
    return None if words is None else words.encode()


def _pin_picture(width=240, height=160):
    """Fresh random grid of saturated non-white tiles. Every pixel differs from white by at least 80 in every channel."""
    Image, _, _ = image_modules()
    choice = random.SystemRandom()
    cols, rows = width // 20, height // 20
    small = Image.new('RGB', (cols, rows))
    small.putdata([tuple(choice.randrange(16, 176) for _ in range(3)) for _ in range(cols * rows)])
    return small.resize((width, height), Image.NEAREST)


def _scale_origin(ctx, screen):
    """Map logical desktop coordinates from pin.list into head-0 framebuffer pixels."""
    screens = ctx.profile.get('screens', [])
    head0 = next((s for s in screens if s.get('head', 0) == 0), screens[0] if screens else None)
    if head0 and head0.get('width') and head0.get('height'):
        ox, oy = head0.get('x', 0), head0.get('y', 0)
        if ctx.profile.get('session') == 'x11':
            scale = float(ctx.profile.get('scale', 1) or 1)
            return ox, oy, scale, scale
        return ox, oy, screen.width / head0['width'], screen.height / head0['height']
    scale = float(ctx.profile.get('scale', 1) or 1)
    return 0, 0, scale, scale


def _fb_point(ctx, screen, lx, ly):
    ox, oy, sx, sy = _scale_origin(ctx, screen)
    return round((lx - ox) * sx), round((ly - oy) * sy)


def _fb_box(ctx, screen, pin):
    """Pin rectangle [x, y, w, h] in head-0 framebuffer pixels."""
    ox, oy, sx, sy = _scale_origin(ctx, screen)
    fx = max(0, round((pin['x'] - ox) * sx))
    fy = max(0, round((pin['y'] - oy) * sy))
    fw = max(1, min(screen.width - fx, round(pin['width'] * sx)))
    fh = max(1, min(screen.height - fy, round(pin['height'] * sy)))
    return [fx, fy, fw, fh]


def _park_pointer(ctx, pins=(), button=None):
    """Move the pointer away from open pins and away from GNOME's top-left hot corner so hover controls hide."""
    screen = seen.screen(ctx)
    boxes = [_fb_box(ctx, screen, p) for p in pins]
    sw, sh = screen.size
    candidates = ((sw - 40, sh - 60), (100, sh - 60), (sw - 40, 60), (sw // 2, sh - 60))
    chosen = candidates[0]
    for cx, cy in candidates:
        if all(not (bx - 40 <= cx <= bx + bw + 40 and by - 40 <= cy <= by + bh + 40) for bx, by, bw, bh in boxes):
            chosen = (cx, cy)
            break
    ctx.click_drawn(chosen[0], chosen[1], 0, lambda _: True, button=button)
    time.sleep(.25)


def _alike(first, second, near=seen.NEAR):
    from PIL import ImageChops
    red, green, blue = ImageChops.difference(first, second).split()
    worst = ImageChops.lighter(ImageChops.lighter(red, green), blue).histogram()
    return sum(worst[:near + 1]) / max(1, first.width * first.height)


def _white_share(screen, box, *, inset=PIN_INSET):
    """Share of pixels inside BOX (inset on every side) that are pure white backdrop."""
    x, y, w, h = box
    left, top = max(0, x + inset), max(0, y + inset)
    right, bottom = min(screen.width, x + w - inset), min(screen.height, y + h - inset)
    if right <= left or bottom <= top:
        return 0.0
    crop = screen.crop((left, top, right, bottom))
    red, green, blue = crop.split()
    from PIL import ImageChops
    darkest = ImageChops.darker(ImageChops.darker(red, green), blue).histogram()
    return sum(darkest[WHITE_MIN:]) / max(1, crop.width * crop.height)


def _non_overlapping_box(old_box, new_box):
    """The largest horizontal strip of OLD_BOX that does not overlap NEW_BOX, or OLD_BOX if disjoint."""
    ox, oy, ow, oh = old_box
    nx, ny, nw, nh = new_box
    if nx >= ox + ow or nx + nw <= ox or ny >= oy + oh or ny + nh <= oy:
        return old_box
    left_w = max(0, nx - ox)
    right_x = min(ox + ow, nx + nw)
    right_w = max(0, (ox + ow) - right_x)
    if left_w >= right_w and left_w >= 20:
        return [ox, oy, left_w, oh]
    if right_w >= 20:
        return [right_x, oy, right_w, oh]
    return old_box


def _non_white_bbox(screen, area=None):
    """Bounding box [x, y, w, h] of non-white pixels inside AREA (default: safe interior away from panels)."""
    if area is None:
        area = (EDGE_MARGIN, EDGE_MARGIN, screen.width - EDGE_MARGIN, screen.height - EDGE_MARGIN)
    x0, y0, x1, y1 = area
    if x1 <= x0 or y1 <= y0:
        return None
    crop = screen.crop((x0, y0, x1, y1))
    red, green, blue = crop.split()
    from PIL import ImageChops
    darkest = ImageChops.darker(ImageChops.darker(red, green), blue)
    bbox = darkest.point(lambda v: 255 if v < NON_WHITE else 0).getbbox()
    if not bbox:
        return None
    return [x0 + bbox[0], y0 + bbox[1], bbox[2] - bbox[0], bbox[3] - bbox[1]]


def _match_pin_interior(screen, box, expected, *, opacity=100, inset=PIN_INSET, near=8):
    """Best pixel-similarity share comparing SCREEN inside BOX against EXPECTED (resized & alpha-blended over white)."""
    Image, _, _ = image_modules()
    x, y, w, h = box
    if w <= 2 * inset + 10 or h <= 2 * inset + 10:
        return 0.0, None
    target = expected if expected.size == (w, h) else expected.resize((w, h), Image.BILINEAR)
    want = target.crop((inset, inset, w - inset, h - inset))
    if opacity < 100:
        want = Image.blend(Image.new('RGB', want.size, (255, 255, 255)), want, opacity / 100.0)
    best, best_crop = -1.0, None
    for dy in (-2, -1, 0, 1, 2):
        for dx in (-2, -1, 0, 1, 2):
            left, top = x + inset + dx, y + inset + dy
            right, bottom = left + want.width, top + want.height
            if left < 0 or top < 0 or right > screen.width or bottom > screen.height:
                continue
            sample = screen.crop((left, top, right, bottom))
            share = _alike(want, sample, near=near)
            if share > best:
                best, best_crop = share, sample
    return max(0.0, best), best_crop


def _mean_rgb(image):
    from PIL import ImageStat
    return [round(v, 1) for v in ImageStat.Stat(image).mean[:3]]


@contextmanager
def _open_editor(ctx, path):
    """Open PATH in the image editor without requiring the 640x320 four-quadrant fixture, and close it on exit."""
    op = history._result(ctx.call('editor.open', {'source': 'file', 'path': path}))['operationId']
    try:
        def ready():
            response = ctx.cli('editor.inspect', json.dumps({'id': op}))
            reply = json.loads(response['stdout'])
            if reply.get('ok') is False and reply.get('error', {}).get('code') == 'editor_starting':
                return None
            return history._result(reply)
        state = ctx.wait(ready, 'editor ready for pin picture', timeout=30)
        ctx.expect(state['phase'] == 'editing', 'editor opened in editing phase')
        ctx.call('editor.raise', {'id': op})
        ctx.focus('editor', raise_window=False)
        yield op
    finally:
        try:
            operation = history._result(ctx.call('operation.inspect', {'id': op}))
            if operation['state'] == 'editing':
                ctx.call('editor.cancel', {'id': op})
                ctx.wait(lambda: editor._closed(ctx), 'editor closed', timeout=15)
        except (DriverFailed, RecipeBlocked, RecipeFailed):
            pass


def _open_pin(ctx, scope, image, tag):
    """Open a real PinWindow for IMAGE via editor.open -> editor.pin -> editor.cancel, leaving History and disk untouched."""
    path = scope.root + '/pin-open-%s.png' % tag
    scope.write(path, text.png(image))
    op = history._result(ctx.call('editor.open', {'source': 'file', 'path': path}))['operationId']
    try:
        ctx.wait(lambda: ctx.call('editor.inspect', {'id': op}), 'editor ready to pin ' + tag, timeout=30)
        reply = history._result(ctx.call('editor.pin', {'id': op}))
        pin_id = reply.get('pinId') or reply.get('id')
        ctx.expect(bool(pin_id), 'editor.pin returned a pin id')
        pin = ctx.wait(lambda: _pin_by_id(ctx, pin_id), 'the pinned window is reported open', timeout=15)
    finally:
        try:
            ctx.call('editor.cancel', {'id': op})
            ctx.wait(lambda: editor._closed(ctx), 'helper editor closed', timeout=15)
        except (DriverFailed, RecipeBlocked, RecipeFailed):
            pass
    return pin


def _save_to_history(ctx, scope, path):
    """Save the picture at PATH into History with a local copy, returning its History detail dict."""
    operation = history._result(ctx.call('editor.open', {'source': 'file', 'path': path}))['operationId']
    track(scope, 'editor.cancel', operation)
    ctx.wait(lambda: ctx.call('editor.inspect', {'id': operation}), 'the editor loaded the picture', timeout=30)
    ctx.call('editor.submit', {'id': operation})
    done = ctx.wait(lambda: (o if (o := history._result(ctx.call('operation.inspect', {'id': operation})))['state'] in TERMINAL else None),
                    'the picture is saved in History', timeout=60)
    ctx.expect(done['state'] == 'completed', 'the picture saved cleanly in History')
    rows = history._result(ctx.call('history.list', {'limit': 100}))['records']
    return history._result(ctx.call('history.detail', {'id': next(r['id'] for r in rows if r.get('operationId') == operation)}))


def _place_side_by_side(ctx, first, second):
    """Place two open pins side by side with clear white separation between them."""
    w = max(first['width'], second['width'])
    gap = 30
    left_x = max(100, first['x'] - (w // 2 + gap))
    right_x = left_x + w + 2 * gap
    top_y = first['y']
    ctx.call('pin.set', {'id': first['id'], 'x': left_x, 'y': top_y})
    ctx.call('pin.set', {'id': second['id'], 'x': right_x, 'y': top_y})
    p1 = ctx.wait(lambda: (p if (p := _pin_by_id(ctx, first['id'])) and abs(p['x'] - left_x) <= 20 else None),
                  'first pin placed on the left', timeout=10)
    p2 = ctx.wait(lambda: (p if (p := _pin_by_id(ctx, second['id'])) and abs(p['x'] - right_x) <= 20 else None),
                  'second pin placed on the right', timeout=10)
    time.sleep(.25)
    return p1, p2


def _pin_body_still_drawn(ctx, pin):
    """Predicate for click_drawn/drag_drawn/key_drawn: the pin's body below its 32 px hover bar stays non-white."""
    def check(image):
        box = _fb_box(ctx, image, pin)
        _, _, _, sy = _scale_origin(ctx, image)
        bar_h = round(38 * sy)
        body = [box[0], box[1] + bar_h, box[2], max(12, box[3] - bar_h)]
        return _white_share(image, body, inset=PIN_INSET) < .2
    return check


def _pin_body_point(ctx, screen, pin):
    """Safe framebuffer point on the pin body, left of and below the top-right hover buttons."""
    return _fb_point(ctx, screen, pin['x'] + pin['width'] * .25, pin['y'] + pin['height'] * .6)


def _hover_click_button(ctx, pin, slot):
    """Hover the pin to reveal its top-right toolbar, then click SLOT ('close', 'copy', or 'opacity')."""
    screen = seen.screen(ctx)
    still = _pin_body_still_drawn(ctx, pin)
    bx, by = _pin_body_point(ctx, screen, pin)
    tx, ty = _fb_point(ctx, screen, pin['x'] + pin['width'] + BUTTON_OFFSETS[slot], pin['y'] + 16)
    ctx.click_drawn(bx, by, 0, still, button=None)
    time.sleep(.25)
    ctx.click_drawn(tx, ty, 0, still, button='left')


def _click_beside_pins(ctx, box, point, *, button='left'):
    """Click POINT on History while LayerTop pins are open (their full-output transparent surface
    has an input mask only around each pin rect, so KWin flags History as obscured even outside pins)."""
    screen = seen.screen(ctx)
    px, py = round(point[0]), round(point[1])
    for pin in _pins(ctx):
        bx, by, bw, bh = _fb_box(ctx, screen, pin)
        if bx - 4 <= px <= bx + bw + 4 and by - 4 <= py <= by + bh + 4:
            ctx.blocked('an open pin covers the target control at (%d, %d)' % (px, py))
    ctx.click_drawn(px, py, box.get('head', 0), lambda _: True, button=button)


def _close_history(ctx):
    """Close put.gd's main window so the maximized white backdrop fills the workspace cleanly."""
    title = ctx.profile['window_titles']['history']
    if not ctx.windows({'title': title}):
        return
    ctx._try_clear_screen()
    box = history._wait_window(ctx, 'history')
    has_close = ctx.accessible({'role': 'push button', 'name': 'Close window', 'pid': box['pid'],
                                'owned': True, 'visible': True, 'showing': True})
    if has_close and _pins(ctx):
        box, _, point = history._window_node(ctx, 'history', {'name': 'Close window', 'role': 'push button'})
        _click_beside_pins(ctx, box, point)
    elif has_close:
        history._click_history_node(ctx, {'name': 'Close window', 'role': 'push button'})
    elif _pins(ctx):
        ctx.call('ui.close')
    else:
        ctx.focus('history', raise_window=False)
        ctx.keys('Alt+F4')
    ctx.wait(lambda: not ctx.windows({'title': title}), 'main window closed', timeout=10)


def _pick_copy_text_menu(ctx, label):
    """Right-click Copy text in the main window and click LABEL in its menu."""
    ctx.view('ui.show', {'view': 'history'})
    history._wait_window(ctx, 'history')
    if text._hyprland(ctx):
        places = []
        ctx.wait(lambda: places.append({k: v for k, v in ctx.geometry('history').items() if k in ('x', 'y', 'width', 'height')})
                 or len(places) > 1 and places[-1] == places[-2],
                 "put.gd's window keeps its place", interval=.3)
    ctx._try_clear_screen()
    box, _, point = history._window_node(ctx, 'history', {'name': 'Copy text from region'})
    if _pins(ctx):
        _click_beside_pins(ctx, box, point, button='right')
        history._wait_menu(ctx, label)
        ctx.frame('copy-text-menu-' + label.lower().replace(' ', '-'))
        node = ctx.wait(lambda: next(iter(history._nodes(ctx, name=label + '*')), None), 'menu row ' + label)
        _click_beside_pins(ctx, box, history._node_point(ctx, box, node))
        return
    ctx.focus('history', raise_window=False)
    ctx.click_at(*point, button='right', head=box.get('head', 0))
    history._wait_menu(ctx, label)
    ctx.frame('copy-text-menu-' + label.lower().replace(' ', '-'))
    ctx.click('text:' + label, window='historyRowMenu')


def _wait_clipboard_png(ctx, scope, canvas, *, timeout=6.0):
    """Poll the independent desktop clipboard reader for image/png bytes; returns bytes or None."""
    deadline = time.monotonic() + timeout
    while True:
        data = canvas.paste()[1] if _by_window(ctx) else text.clipboard(scope, target='image/png')
        if data:
            return data
        if time.monotonic() >= deadline:
            return None
        time.sleep(.25)


def _decode_png(data):
    Image, _, _ = image_modules()
    try:
        image = Image.open(io.BytesIO(data))
        image.load()
        return image if image.format == 'PNG' else None
    except OSError:
        return None


def _pixels_exact(first, second):
    from PIL import ImageChops
    return first.size == second.size and ImageChops.difference(first.convert('RGB'), second.convert('RGB')).getbbox() is None


def _wait_pin_disappears(ctx, pin_id, old_box, *, timeout=5.0):
    """Wait until PIN_ID is gone from pin.list and its old box on screen is white again."""
    deadline = time.monotonic() + timeout
    last_white = 0.0
    while True:
        gone = _pin_by_id(ctx, pin_id) is None
        screen = seen.screen(ctx)
        last_white = _white_share(screen, old_box)
        if gone and last_white >= .98:
            return True, last_white, screen
        if time.monotonic() >= deadline:
            return False, last_white, screen
        time.sleep(.25)


# ------------------------------------------------------------------ 1. Open from main window, tray, and hotkey

@recipe('shell.copy-menu-pin', 'tray.menu-pin', 'shortcut.pin', desktop_drawn=True, timeout=420, red=in_turn.red)
@in_turn.check
def open_three_ways(ctx):
    """Pin to screen from the main window's Copy text menu, the tray's Copy from region submenu, and its hotkey:
    each opens a real floating window showing the selected pixels even after the source picture clears to white,
    without adding a History row, saving a file, or changing the clipboard. Red: closes the pin before checking."""
    with _lane(ctx, tray_needed=True) as (scope, canvas):
        rows_count = lambda: len(ctx.call('history.list', {'limit': 100}).get('records', []))
        archive_count = lambda: int(ctx.shell('find ' + shlex.quote(ctx.call('settings.get')['document']['archive']['root'])
                                              + ' -type f 2>/dev/null | wc -l')['stdout'])
        initial_rows, initial_files = rows_count(), archive_count()
        # Run window and tray BEFORE binding the hotkey so no shortcut suffix alters menu labels/OCR.
        routes = (('window', 'shell.copy-menu-pin'), ('tray', 'tray.menu-pin'), ('hotkey', 'shortcut.pin'))
        for way, name in routes:
            picture = _pin_picture(240, 160)
            before_clip = _sentinel(ctx, scope, canvas)
            canvas.up()
            canvas.show(picture)
            _park_pointer(ctx)
            source_screen = seen.screen(ctx)
            src_box = _non_white_bbox(source_screen)
            ctx.expect(bool(src_box) and src_box[2] >= 100 and src_box[3] >= 80, 'the source picture is drawn on the backdrop')
            src_share, _ = _match_pin_interior(source_screen, src_box, picture, inset=2, near=8)
            ctx.expect(src_share >= .98, 'the source picture matches the generated pattern')

            before_ids = {p['id'] for p in _pins(ctx)}
            if way == 'hotkey':
                text.bind(ctx, scope, 'pin', text.CHORD)
            with selectors._portal_scope(ctx):
                if way == 'window':
                    _pick_copy_text_menu(ctx, 'Pin to screen')
                elif way == 'tray':
                    text.pick_from_tray(ctx, 'Pin to screen')
                else:
                    # Click a clean white spot on the backdrop to ensure focus before firing the global shortcut.
                    still_src = lambda img: _non_white_bbox(img) is not None
                    ctx.click_drawn(EDGE_MARGIN + 20, EDGE_MARGIN + 20, 0, still_src, button='left')
                    time.sleep(.2)
                    ctx.key_drawn(text.CHORD, 0, still_src)
                selectors._focus_selector(ctx, 'region')
                ctx.frame('selector-' + way)
                sx, sy, sw, sh = src_box
                ctx.drag((sx - 12, sy - 12), (sx + sw + 12, sy + sh + 12))
                pin = ctx.wait(lambda: next((p for p in _pins(ctx) if p['id'] not in before_ids), None),
                               'a new pin opens after ' + way, timeout=30)

            # Clear the backdrop and close any main window: only the floating always-on-top pin can show the pixels.
            _close_history(ctx)
            canvas.clear()
            canvas.up()
            _park_pointer(ctx, [pin])
            pin_box = _fb_box(ctx, seen.screen(ctx), pin)
            shows = 'the pinned window stays visible on screen with the selected pixels after ' + way

            def close_and_wait():
                _close_all_quiet(ctx)
                _wait_pin_disappears(ctx, pin['id'], pin_box)

            def visible():
                screen = seen.screen(ctx)
                open_now = _pin_by_id(ctx, pin['id']) is not None
                inner = (max(0, pin_box[0] + PIN_INSET), max(0, pin_box[1] + PIN_INSET),
                         min(screen.width, pin_box[0] + pin_box[2] - PIN_INSET),
                         min(screen.height, pin_box[1] + pin_box[3] - PIN_INSET))
                found_box = _non_white_bbox(screen, inner)
                share = _match_pin_interior(screen, found_box, picture, inset=2, near=10)[0] if found_box else 0.0
                no_side_effects = (rows_count() == initial_rows and archive_count() == initial_files
                                   and _copied_text(ctx, scope, canvas) == before_clip)
                in_turn.found(ctx, route=way, pin_listed=open_now, matched_percent=round(share * 100, 2),
                              found_box=found_box, no_side_effects=no_side_effects)
                ctx.expect(open_now and found_box is not None and share >= .98 and no_side_effects, shows)
                ctx.frame('pinned-' + way)

            in_turn.look(ctx, close_and_wait, visible, shows=shows, names=[name])
            close_and_wait()
    in_turn.end(ctx)


# ------------------------------------------------------------------ 2. Pin from Image Editor and History

@recipe('editor.pin', 'history.inspector-pin', desktop_drawn=True, timeout=360, red=in_turn.red)
@in_turn.check
def from_editor_and_history(ctx):
    """Pin to screen from the image editor footer button and from History's More file actions menu:
    both open a real visible pinned window showing the exact image above other windows.
    Red: checked before pressing each Pin to screen button."""
    with _lane(ctx) as (scope, canvas):
        # --- Part A: Image editor footer button
        pic_ed = _pin_picture(240, 160)
        path_ed = scope.root + '/from-editor.png'
        scope.write(path_ed, text.png(pic_ed))
        shows_ed = 'clicking Pin to screen in the editor opens a visible pinned window with the image'

        with _open_editor(ctx, path_ed):
            def press_editor_pin():
                ctx.click('text:Pin to screen', window='editor')
                ctx.wait(lambda: _pins(ctx), 'editor pin opened', timeout=15)

            def seen_editor_pin():
                _park_pointer(ctx, _pins(ctx))
                pins = _pins(ctx)
                share = 0.0
                if pins:
                    screen = seen.screen(ctx)
                    share, _ = _match_pin_interior(screen, _fb_box(ctx, screen, pins[0]), pic_ed)
                in_turn.found(ctx, source='editor', open_pins=len(pins), matched_percent=round(share * 100, 2))
                ctx.expect(len(pins) == 1 and share >= .98, shows_ed)
                ctx.frame('pinned-from-editor')

            in_turn.act(ctx, press_editor_pin, seen_editor_pin, shows=shows_ed, names=['editor.pin'])

        # Editor is now closed; confirm the pin remains visible above the plain white backdrop.
        canvas.up()
        _park_pointer(ctx, _pins(ctx))
        still_screen = seen.screen(ctx)
        still_pin = _pins(ctx)[0]
        ctx.expect(_match_pin_interior(still_screen, _fb_box(ctx, still_screen, still_pin), pic_ed)[0] >= .98,
                   'editor pin remains visible on screen after the editor closes')
        _close_all_quiet(ctx)
        ctx.wait(lambda: not _pins(ctx), 'editor pin closed', timeout=10)

        # --- Part B: History More file actions menu
        pic_hist = _pin_picture(240, 160)
        path_hist = scope.root + '/from-history.png'
        scope.write(path_hist, text.png(pic_hist))
        item = _save_to_history(ctx, scope, path_hist)
        history._open(ctx)
        ctx.view('ui.history', {'select': item['id']})
        ctx.wait(lambda: history._state(ctx)['selectedIds'] == [item['id']], 'the saved picture is selected in History')
        shows_hist = 'Pin to screen in History opens a visible pinned window with the saved image'

        def press_history_pin():
            ctx.click('historyInspectorMore', window='history')
            history._wait_menu(ctx, 'Pin to screen')
            ctx.frame('history-more-menu')
            ctx.click('text:Pin to screen', window='historyRowMenu')
            ctx.wait(lambda: _pins(ctx), 'history pin opened', timeout=15)

        def seen_history_pin():
            _park_pointer(ctx, _pins(ctx))
            pins = _pins(ctx)
            share = 0.0
            if pins:
                screen = seen.screen(ctx)
                share, _ = _match_pin_interior(screen, _fb_box(ctx, screen, pins[0]), pic_hist)
            in_turn.found(ctx, source='history', open_pins=len(pins), matched_percent=round(share * 100, 2))
            ctx.expect(len(pins) == 1 and share >= .98, shows_hist)
            ctx.frame('pinned-from-history')

        in_turn.act(ctx, press_history_pin, seen_history_pin, shows=shows_hist, names=['history.inspector-pin'])
        _close_history(ctx)
        canvas.up()
        _park_pointer(ctx, _pins(ctx))
        after_screen = seen.screen(ctx)
        after_pin = _pins(ctx)[0]
        ctx.expect(_match_pin_interior(after_screen, _fb_box(ctx, after_screen, after_pin), pic_hist)[0] >= .98,
                   'history pin remains visible on screen after closing History')
    in_turn.end(ctx)


# ------------------------------------------------------------------ 3. Move a pinned window by dragging

@recipe('pin.drag', desktop_drawn=True, timeout=300, red=in_turn.red)
@in_turn.check
def drag_move(ctx):
    """Drag a pinned window with the real mouse and verify its rendered pixels leave the old spot
    and appear at the new position on screen. Red: checked before dragging."""
    with _lane(ctx) as (scope, canvas):
        pic = _pin_picture(200, 140)
        pin = _open_pin(ctx, scope, pic, 'drag')
        canvas.up()
        _park_pointer(ctx, [pin])
        before_screen = seen.screen(ctx)
        before_box = _fb_box(ctx, before_screen, pin)
        ctx.expect(_match_pin_interior(before_screen, before_box, pic)[0] >= .98,
                   'the pinned image is drawn at its initial position')
        ctx.frame('before-drag')

        sw, sh = before_screen.size
        bx, by = _pin_body_point(ctx, before_screen, pin)
        want_dx = before_box[2] + 30
        room_right = sw - EDGE_MARGIN - (before_box[0] + before_box[2])
        room_left = before_box[0] - EDGE_MARGIN
        if room_right >= room_left:
            dx = max(120, min(want_dx, room_right))
        else:
            dx = -max(120, min(want_dx, room_left))
        want_dy = max(100, before_box[3] // 2 + 30)
        room_down = sh - EDGE_MARGIN - (before_box[1] + before_box[3])
        room_up = before_box[1] - EDGE_MARGIN
        dy = max(60, min(want_dy, room_down)) if room_down >= room_up else -max(60, min(want_dy, room_up))
        shows = 'dragging the pinned window moves its image to the new place on screen'

        def do_drag():
            ctx.drag_drawn((bx, by), (bx + dx, by + dy), 0, _pin_body_still_drawn(ctx, pin), steps=20)
            time.sleep(.35)

        def moved():
            _park_pointer(ctx, _pins(ctx))
            now_pin = _pin_by_id(ctx, pin['id'])
            screen = seen.screen(ctx)
            now_box = _fb_box(ctx, screen, now_pin) if now_pin else [0, 0, 1, 1]
            moved_x, moved_y = now_box[0] - before_box[0], now_box[1] - before_box[1]
            same_dir = (moved_x * dx > 0 and abs(moved_x) >= abs(dx) * .5
                        and moved_y * dy > 0 and abs(moved_y) >= abs(dy) * .5)
            cleared_box = _non_overlapping_box(before_box, now_box)
            old_white = _white_share(screen, cleared_box)
            new_share = _match_pin_interior(screen, now_box, pic)[0] if now_pin else 0.0
            in_turn.found(ctx, before_box=before_box, after_box=now_box, target_delta=[dx, dy],
                          old_spot_white_percent=round(old_white * 100, 2),
                          new_spot_match_percent=round(new_share * 100, 2))
            ctx.expect(bool(now_pin) and same_dir and old_white >= .98 and new_share >= .98, shows)
            ctx.frame('after-drag')

        in_turn.act(ctx, do_drag, moved, shows=shows)
    in_turn.end(ctx)


def _left_behind(screen, box, pointer, edge):
    """How many pixels are not the white backdrop outside the pin's BOX, and where. POINTER is the parked mouse arrow."""
    from PIL import ImageDraw
    rest, (x, y, w, h), (px, py) = screen.copy(), box, pointer
    draw = ImageDraw.Draw(rest)
    draw.rectangle((x - 5, y - 5, x + w + 5, y + h + 5), fill='white')
    draw.rectangle((px - 30, py - 30, px + 90, py + 120), fill='white')
    # The lines are only a little darker than white.
    dark = rest.crop((edge, edge, rest.width - edge, rest.height - edge)).convert('L').point(lambda v: 255 if v < 254 else 0)
    return dark.histogram()[255], dark.getbbox()


@recipe('pin.drag', desktop_drawn=True, timeout=300, red=in_turn.red)
@in_turn.check
def drag_scaled(ctx):
    """On KDE Wayland at 150 %, drag a pin about and see that nothing of it stays where it was (put.gd-desktop #4521)."""
    if not ctx.environment['desktop'].endswith('kde-wayland'):
        ctx.blocked('this check sets the scale of a KDE Wayland display')
    Image, _, _ = image_modules()
    from PIL import ImageDraw
    scale = 1.5
    with _lane(ctx) as (scope, canvas):
        Scroll(scope).scale(scale)
        canvas.up()
        picture = _pin_picture(240, 160)
        pin = _open_pin(ctx, scope, picture, 'scaled')
        canvas.up()
        edge = round(EDGE_MARGIN * scale)
        parked = edge + 40, edge + 40
        # The lab's pointer counts in the desktop's own units, the screen's picture in pixels.
        own = lambda x, y: (round(x / scale), round(y / scale))
        moves = 'the pin is drawn at its new place'
        clears = 'nothing of the pin is left where it was'

        def box():
            now = _pin_by_id(ctx, pin['id'])
            return now and [round(now[side] * scale) for side in ('x', 'y', 'width', 'height')]

        def look():
            ctx.click_drawn(*own(*parked), 0, lambda _: True, button=None)
            time.sleep(.4)
            return seen.screen(ctx), box()

        def moved(before, by):
            screen, now = look()
            drawn = _match_pin_interior(screen, now, picture, inset=6, near=18)[0] if now else 0
            in_turn.found(ctx, before=before, dragged_by=by, now=now, drawn_there=round(drawn, 3))
            ctx.expect(now and drawn >= .90 and all(abs(now[side] - before[side] - by[side]) <= 3 for side in (0, 1)), moves)

        def clean():
            screen, now = look()
            left, where = _left_behind(screen, now, parked, edge) if now else (None, None)
            in_turn.found(ctx, now=now, pixels_left=left, where=where)
            ctx.expect(left == 0, clears)

        def drag(before, by):
            start = before[0] + before[2] * .25, before[1] + before[3] * .6
            ctx.drag_drawn(own(*start), own(start[0] + by[0], start[1] + by[1]), 0, lambda _: True, steps=9)
            time.sleep(.3)

        for by in ((151, 97), (-133, 89), (-151, -97)):
            before = box()
            drag(before, by)
            moved(before, by)
            clean()
        before, by = box(), (133, -89)
        in_turn.act(ctx, lambda: drag(before, by), lambda: moved(before, by), shows=moves)
        ctx.frame('after-four-drags')

        def line():
            backdrop = Image.new('RGB', (600, 300), 'white')
            ImageDraw.Draw(backdrop).line((20, 10, 580, 10), fill=(250, 250, 250), width=2)
            canvas.show(backdrop)
        in_turn.look(ctx, line, clean, canvas.clear, shows=clears)
    in_turn.end(ctx)


drag_scaled.made_for = lambda desktop, having: desktop.endswith('-kde-wayland')   # suite.py asks


# ------------------------------------------------------------------ 4. Resize a pinned window with the mouse wheel

@recipe('pin.zoom', desktop_drawn=True, timeout=300, red=in_turn.red)
@in_turn.check
def wheel_resize(ctx):
    """Mouse wheel over a pinned window zooms it larger (wheel up) and smaller (wheel down),
    verified by the rendered bounding box and scaled pixels on screen. Red: checked before each wheel gesture."""
    with _lane(ctx) as (scope, canvas):
        pic = _pin_picture(200, 140)
        pin = _open_pin(ctx, scope, pic, 'zoom')
        canvas.up()
        _park_pointer(ctx, [pin])
        base_screen = seen.screen(ctx)
        base_box = _non_white_bbox(base_screen)
        ctx.expect(bool(base_box) and _match_pin_interior(base_screen, base_box, pic)[0] >= .98,
                   'the pin is drawn at 100% before zooming')
        ctx.frame('zoom-100')

        def wheel_steps(notches):
            direction = 1 if notches > 0 else -1
            for _ in range(abs(notches)):
                cur = _pin_by_id(ctx, pin['id'])
                ctx.expect(cur is not None, 'the pin is still open while zooming')
                before_zoom = cur['zoom']
                screen = seen.screen(ctx)
                px, py = _pin_body_point(ctx, screen, cur)
                ctx.click_drawn(px, py, 0, _pin_body_still_drawn(ctx, cur), wheel=direction)
                # Pace one notch at a time so GNOME's async PlacePin finishes before the next wheel event.
                ctx.wait(lambda: (p := _pin_by_id(ctx, pin['id'])) and p['zoom'] != before_zoom,
                         'pin zoom stepped after wheel notch', timeout=5)
                time.sleep(.15)

        shows_up = 'scrolling up over the pinned window makes it visibly larger on screen'

        def larger():
            _park_pointer(ctx, _pins(ctx))
            cur = _pin_by_id(ctx, pin['id'])
            screen = seen.screen(ctx)
            now_box = _non_white_bbox(screen)
            grew = bool(now_box and now_box[2] >= base_box[2] * 1.25 and now_box[3] >= base_box[3] * 1.25)
            share = _match_pin_interior(screen, now_box, pic, inset=6, near=18)[0] if now_box else 0.0
            in_turn.found(ctx, step='zoom-in', base_size=base_box[2:], rendered_size=now_box and now_box[2:],
                          zoom=cur and cur['zoom'], match_percent=round(share * 100, 2))
            ctx.expect(bool(cur) and cur['zoom'] >= 130 and grew and share >= .90, shows_up)
            ctx.frame('zoom-larger')

        in_turn.act(ctx, lambda: wheel_steps(4), larger, shows=shows_up)

        shows_down = 'scrolling down over the pinned window makes it visibly smaller than at 100%'

        def smaller():
            _park_pointer(ctx, _pins(ctx))
            cur = _pin_by_id(ctx, pin['id'])
            screen = seen.screen(ctx)
            now_box = _non_white_bbox(screen)
            shrank = bool(now_box and now_box[2] <= base_box[2] * .90 and now_box[3] <= base_box[3] * .90)
            share = _match_pin_interior(screen, now_box, pic, inset=6, near=18)[0] if now_box else 0.0
            in_turn.found(ctx, step='zoom-out', base_size=base_box[2:], rendered_size=now_box and now_box[2:],
                          zoom=cur and cur['zoom'], match_percent=round(share * 100, 2))
            ctx.expect(bool(cur) and cur['zoom'] <= 90 and shrank and share >= .90, shows_down)
            ctx.frame('zoom-smaller')

        in_turn.act(ctx, lambda: wheel_steps(-6), smaller, shows=shows_down)
    in_turn.end(ctx)


# ------------------------------------------------------------------ 5. Change pin opacity

@recipe('pin.opacity', desktop_drawn=True, timeout=300, red=in_turn.red)
@in_turn.check
def opacity(ctx):
    """Clicking the Change opacity hover button cycles 100% -> 75% -> 50% -> 25% -> 100%, visibly
    fading the pinned image over the white backdrop and restoring full opacity on wrap-around.
    Red: checked before each opacity button click."""
    with _lane(ctx) as (scope, canvas):
        pic = _pin_picture(240, 160)
        pin = _open_pin(ctx, scope, pic, 'opacity')
        canvas.up()
        _park_pointer(ctx, [pin])
        base_screen = seen.screen(ctx)
        base_box = _fb_box(ctx, base_screen, pin)
        base_share, base_crop = _match_pin_interior(base_screen, base_box, pic)
        ctx.expect(base_share >= .98 and base_crop is not None, 'pin starts at full 100% opacity')
        base_mean = _mean_rgb(base_crop)
        ctx.frame('opacity-100')

        def click_opacity(want):
            cur = _pin_by_id(ctx, pin['id'])
            ctx.expect(cur is not None, 'pin open before opacity click')
            _hover_click_button(ctx, cur, 'opacity')
            ctx.wait(lambda: (p := _pin_by_id(ctx, pin['id'])) and p['opacity'] == want,
                     'pin opacity updated to %d%%' % want, timeout=8)
            _park_pointer(ctx, _pins(ctx))

        means = {'100': base_mean}

        def check_level(want, brighter_than, shows):
            cur = _pin_by_id(ctx, pin['id'])
            screen = seen.screen(ctx)
            box = _fb_box(ctx, screen, cur) if cur else base_box
            share, crop = _match_pin_interior(screen, box, pic, opacity=want, near=16)
            mean = _mean_rgb(crop) if crop is not None else [0, 0, 0]
            means[str(want)] = mean
            if want < 100:
                lighter = all(mean[i] >= brighter_than[i] + 15 for i in range(3))
                ok = bool(cur) and cur['opacity'] == want and lighter and share >= .92
            else:
                restored = all(abs(mean[i] - base_mean[i]) <= 8 for i in range(3))
                ok = bool(cur) and cur['opacity'] == 100 and restored and share >= .98
            in_turn.found(ctx, target_opacity=want, reported_opacity=cur and cur['opacity'],
                          mean_rgb=mean, baseline_rgb=base_mean, blend_match_percent=round(share * 100, 2))
            ctx.expect(ok, shows)
            ctx.frame('opacity-%d' % want)

        shows_75 = 'clicking the opacity button lowers opacity to 75% and visibly fades the pin'
        in_turn.act(ctx, lambda: click_opacity(75), lambda: check_level(75, base_mean, shows_75), shows=shows_75)

        mean_75 = list(means['75'])
        shows_50 = 'clicking the opacity button again lowers opacity to 50% and fades the pin further'
        in_turn.act(ctx, lambda: click_opacity(50), lambda: check_level(50, mean_75, shows_50), shows=shows_50)

        # Step through 25%, then verify the wrap-around click returns to full 100% opacity.
        click_opacity(25)
        shows_100 = 'clicking the opacity button at 25% returns the pin to full 100% opacity'
        in_turn.act(ctx, lambda: click_opacity(100), lambda: check_level(100, base_mean, shows_100), shows=shows_100)
    in_turn.end(ctx)


# ------------------------------------------------------------------ 6. Copy image from a pinned window

@recipe('pin.copy', desktop_drawn=True, timeout=300, red=in_turn.red)
@in_turn.check
def copy_image(ctx):
    """Copy the pinned image using the hover Copy button and using Ctrl+C on the focused pin:
    each puts the exact original PNG pixels onto the desktop clipboard. Red: checked before each copy."""
    with _lane(ctx) as (scope, canvas):
        pic = _pin_picture(240, 160)
        pin = _open_pin(ctx, scope, pic, 'copy')
        canvas.up()
        _park_pointer(ctx, [pin])
        screen = seen.screen(ctx)
        ctx.expect(_match_pin_interior(screen, _fb_box(ctx, screen, pin), pic)[0] >= .98,
                   'the pinned image is visible before copying')

        def verify_clipboard(how, shows):
            raw = _wait_clipboard_png(ctx, scope, canvas, timeout=6.0)
            got = _decode_png(raw) if raw else None
            exact = bool(got and _pixels_exact(got, pic))
            if got is not None:
                in_turn.picture(ctx, 'clipboard-' + how, got)
            in_turn.found(ctx, method=how, got_png=got is not None,
                          copied_size=got and list(got.size), exact_pixels=exact)
            ctx.expect(exact, shows)
            ctx.frame('copied-' + how)

        # Step 1: Hover Copy button
        _sentinel(ctx, scope, canvas)
        shows_btn = 'clicking Copy image on the pinned window puts the exact image on the clipboard'
        in_turn.act(ctx, lambda: (_hover_click_button(ctx, pin, 'copy'), _park_pointer(ctx, [pin])),
                    lambda: verify_clipboard('button', shows_btn), shows=shows_btn)

        # Step 2: Click pin to focus, then press Ctrl+C
        _sentinel(ctx, scope, canvas)
        shows_key = 'pressing Ctrl+C on the focused pinned window puts the exact image on the clipboard'

        def press_ctrl_c():
            now_screen = seen.screen(ctx)
            still = _pin_body_still_drawn(ctx, pin)
            bx, by = _pin_body_point(ctx, now_screen, pin)
            ctx.click_drawn(bx, by, 0, still, button='left')
            time.sleep(.3)
            ctx.key_drawn('Ctrl+C', 0, still)

        in_turn.act(ctx, press_ctrl_c, lambda: verify_clipboard('ctrl-c', shows_key), shows=shows_key)
    in_turn.end(ctx)


# ------------------------------------------------------------------ 7. Close one pinned window (button, middle-click, Esc)

@recipe('pin.close', desktop_drawn=True, timeout=360, red=in_turn.red)
@in_turn.check
def close_one(ctx):
    """Close a single pinned window via its hover Close button, middle-click, and Esc:
    each removes that pin from screen while leaving another open pin untouched.
    Red: checked before each close gesture."""
    with _lane(ctx) as (scope, canvas):
        pic_keep = _pin_picture(200, 140)
        pic_one = _pin_picture(200, 140)
        keeper = _open_pin(ctx, scope, pic_keep, 'close-keeper')
        victim1 = _open_pin(ctx, scope, pic_one, 'close-btn')
        keeper, victim1 = _place_side_by_side(ctx, keeper, victim1)
        canvas.up()
        _park_pointer(ctx, [keeper, victim1])
        screen0 = seen.screen(ctx)
        keep_box = _fb_box(ctx, screen0, keeper)
        v1_box = _fb_box(ctx, screen0, victim1)
        ctx.expect(_match_pin_interior(screen0, keep_box, pic_keep)[0] >= .98
                   and _match_pin_interior(screen0, v1_box, pic_one)[0] >= .98,
                   'both pins are visible side by side before closing one')
        ctx.frame('two-pins-open')

        def closed_only(target_id, target_box, other_pin, other_pic, how, shows):
            _park_pointer(ctx, _pins(ctx))
            gone, white, now_screen = _wait_pin_disappears(ctx, target_id, target_box)
            other_ok = True
            other_share = None
            if other_pin is not None:
                other_now = _pin_by_id(ctx, other_pin['id'])
                other_share = _match_pin_interior(now_screen, _fb_box(ctx, now_screen, other_now), other_pic)[0] if other_now else 0.0
                other_ok = other_now is not None and other_share >= .98
            in_turn.found(ctx, method=how, closed_gone=gone, closed_spot_white_percent=round(white * 100, 2),
                          other_pin_match_percent=round(other_share * 100, 2) if other_share is not None else None)
            ctx.expect(gone and other_ok, shows)
            ctx.frame('after-close-' + how)

        # Step 1: Hover Close button
        shows_btn = 'clicking Close on one pin removes only that pin from screen'
        in_turn.act(ctx, lambda: _hover_click_button(ctx, victim1, 'close'),
                    lambda: closed_only(victim1['id'], v1_box, keeper, pic_keep, 'button', shows_btn),
                    shows=shows_btn)

        # Step 2: Middle-click on a second victim pin
        pic_two = _pin_picture(200, 140)
        victim2 = _open_pin(ctx, scope, pic_two, 'close-mid')
        keeper, victim2 = _place_side_by_side(ctx, keeper, victim2)
        canvas.up()
        _park_pointer(ctx, [keeper, victim2])
        screen1 = seen.screen(ctx)
        v2_box = _fb_box(ctx, screen1, victim2)
        ctx.expect(_match_pin_interior(screen1, v2_box, pic_two)[0] >= .98, 'second pin is visible before middle-click')
        shows_mid = 'middle-clicking one pin removes only that pin from screen'

        def middle_click_victim2():
            now_screen = seen.screen(ctx)
            bx, by = _pin_body_point(ctx, now_screen, victim2)
            ctx.click_drawn(bx, by, 0, _pin_body_still_drawn(ctx, victim2), button='middle')

        in_turn.act(ctx, middle_click_victim2,
                    lambda: closed_only(victim2['id'], v2_box, keeper, pic_keep, 'middle-click', shows_mid),
                    shows=shows_mid)

        # Step 3: Click keeper to focus, then press Esc
        keep_box = _fb_box(ctx, seen.screen(ctx), keeper)
        shows_esc = 'pressing Esc on the focused pin removes it from screen'

        def press_esc_keeper():
            now_screen = seen.screen(ctx)
            still = _pin_body_still_drawn(ctx, keeper)
            bx, by = _pin_body_point(ctx, now_screen, keeper)
            ctx.click_drawn(bx, by, 0, still, button='left')
            time.sleep(.3)
            ctx.key_drawn('Esc', 0, still)

        in_turn.act(ctx, press_esc_keeper,
                    lambda: closed_only(keeper['id'], keep_box, None, None, 'esc', shows_esc),
                    shows=shows_esc)
    in_turn.end(ctx)


# ------------------------------------------------------------------ 8. Close all pinned windows (main window & tray)

@recipe('shell.copy-menu-close-pins', 'tray.menu-close-pins', desktop_drawn=True, timeout=360, red=in_turn.red)
@in_turn.check
def close_all(ctx):
    """With two pins open, Close all pins from the main window's Copy text menu and from the tray's
    Copy from region submenu removes every pin from screen. Red: checked before each Close all pins click."""
    with _lane(ctx, tray_needed=True) as (scope, canvas):

        def open_pair(tag):
            pic_a, pic_b = _pin_picture(200, 140), _pin_picture(200, 140)
            first = _open_pin(ctx, scope, pic_a, tag + '-a')
            second = _open_pin(ctx, scope, pic_b, tag + '-b')
            first, second = _place_side_by_side(ctx, first, second)
            canvas.up()
            _park_pointer(ctx, [first, second])
            screen = seen.screen(ctx)
            box_a, box_b = _fb_box(ctx, screen, first), _fb_box(ctx, screen, second)
            ctx.expect(_match_pin_interior(screen, box_a, pic_a)[0] >= .98
                       and _match_pin_interior(screen, box_b, pic_b)[0] >= .98,
                       'both pins are visibly drawn on screen before Close all pins')
            ctx.frame('before-close-all-' + tag)
            return (first, box_a), (second, box_b)

        def all_gone(pair, tag, shows):
            _park_pointer(ctx, _pins(ctx))
            deadline = time.monotonic() + 6.0
            whites = [0.0, 0.0]
            remaining = len(_pins(ctx))
            while True:
                remaining = len(_pins(ctx))
                screen = seen.screen(ctx)
                whites = [_white_share(screen, box) for _, box in pair]
                if remaining == 0 and all(w >= .98 for w in whites):
                    break
                if time.monotonic() >= deadline:
                    break
                time.sleep(.25)
            in_turn.found(ctx, route=tag, remaining_pins=remaining,
                          cleared_white_percents=[round(w * 100, 2) for w in whites])
            ctx.expect(remaining == 0 and all(w >= .98 for w in whites), shows)
            ctx.frame('after-close-all-' + tag)

        # Part A: Main window Copy text menu -> Close all pins
        pair_win = open_pair('window')
        shows_win = 'Close all pins from the main window removes every open pin from screen'

        def do_window_close_all():
            _pick_copy_text_menu(ctx, 'Close all pins')
            _close_history(ctx)
            canvas.up()

        in_turn.act(ctx, do_window_close_all, lambda: all_gone(pair_win, 'window', shows_win),
                    shows=shows_win, names=['shell.copy-menu-close-pins'])

        # Part B: Tray Copy from region -> Close all pins
        pair_tray = open_pair('tray')
        shows_tray = 'Close all pins from the tray removes every open pin from screen'

        def do_tray_close_all():
            if tray._by_pixels(ctx):
                text.pick_from_tray(ctx, 'Close all pins')
                return
            icon = tray._icon(ctx)
            ix, iy = tray._point(ctx, icon)
            _click_beside_pins(ctx, {'head': 0}, (ix, iy), button='right')
            sub = tray._node(ctx, tray.CONTROLS['copy-sources'], 'menu item', timeout=15)
            sx, sy = tray._point(ctx, sub)
            _click_beside_pins(ctx, {'head': 0}, (sx, sy), button='left')
            entry = tray._node(ctx, 'Close all pins', 'menu item', timeout=15)
            ex, ey = tray._point(ctx, entry)
            _click_beside_pins(ctx, {'head': 0}, (ex, ey), button='left')

        in_turn.act(ctx, do_tray_close_all,
                    lambda: all_gone(pair_tray, 'tray', shows_tray),
                    shows=shows_tray, names=['tray.menu-close-pins'])
    in_turn.end(ctx)
