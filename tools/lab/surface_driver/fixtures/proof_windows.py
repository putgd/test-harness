"""Two small GTK windows for the text recipes, run on the target by its own Python.

``page`` covers the first monitor with known text or a known picture, at a place it reports.
``paste`` is an ordinary application to paste into; it saves what it was given. Neither uses any
put.gd code, so what the page shows and what the paste received are independent of the app.

Commands arrive as JSON lines on a FIFO; reports leave as JSON lines on standard output.
"""
import json
import os
import sys
import time

LABWC = __name__ == '__main__' and sys.argv[4:] == ['labwc']
if LABWC:
    # Give GTK a direct connection to the same display the driver observes.
    # Keep its identity, not another reference to the socket.
    import socket
    import struct
    connection = socket.socket(socket.AF_UNIX)
    connection.connect(os.environ['WAYLAND_DISPLAY'])
    peer = struct.unpack('3i', connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    link = dict(pid=os.getpid(), peer=peer[0], fd=connection.fileno(), inode=os.fstat(connection.fileno()).st_ino)
    os.environ['WAYLAND_SOCKET'] = str(connection.detach())

import gi  # noqa: E402

gi.require_version('Gtk', '3.0')
gi.require_version('Gdk', '3.0')
if LABWC:
    from gi.repository import GLib
    GLib.set_prgname('putgd-proof-' + sys.argv[1])
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk  # noqa: E402

PAGE_TITLE = 'putgd synthetic fixture'
PASTE_TITLE = 'putgd paste target'


def say(**row):
    print(json.dumps(row), flush=True)


def stays_behind():
    """GNOME, Budgie and Plasma on Wayland let no program raise its own open window, only one that is new on the screen."""
    desktop = os.environ.get('XDG_CURRENT_DESKTOP', '')
    return any(name in desktop for name in ('GNOME', 'Budgie', 'KDE')) and 'Wayland' in type(Gdk.Display.get_default()).__name__


def hyprland():
    return 'Hyprland' in os.environ.get('XDG_CURRENT_DESKTOP', '')


def bring_up(window):
    if stays_behind():
        window.hide()
        window.show()
    window.present()


class Page:
    """White, one image pixel to one screen pixel.

    A picture sits in the middle unless asked for ``top``. Text sits near the top, where the paste window doesn't cover it:
    a full-screen page hides the panel unless another window is in front.
    """

    def __init__(self):
        self.window = Gtk.Window(title=PAGE_TITLE)
        self.window.set_decorated(False)
        self.window.override_background_color(Gtk.StateFlags.NORMAL, Gdk.RGBA(1, 1, 1, 1))
        self.area = Gtk.DrawingArea()
        self.area.connect('draw', self.draw)
        self.window.add(self.area)
        self.content, self.serial = {'lines': []}, 0
        display = Gdk.Display.get_default()
        self.monitor = display.get_monitor(0)
        self.beside, self.goal, self.draws = False, None, 0
        self.window.fullscreen_on_monitor(display.get_default_screen(), 0)
        self.window.show_all()
        self.window.present()

    def do(self, command):
        if command['do'] == 'show':
            self.content, self.serial = command, self.serial + 1
            self.pixbuf = GdkPixbuf.Pixbuf.new_from_file(command['image']) if command.get('image') else None
            if self.beside:
                self.beside = False
                self.window.fullscreen_on_monitor(Gdk.Display.get_default().get_default_screen(), 0)
            self.area.queue_draw()
            self.reach(command['ask'], front=False)
        elif command['do'] == 'beside panel':
            self.goal = None
            self.beside, self.serial = True, self.serial + 1
            # GNOME doesn't maximize a window that is still full screen: it kept its full height and slid down below the panel
            # (Fedora and Ubuntu, 2026-12-23, runs 5786 and fc21). Shown anew, it is maximized from its first moment.
            self.window.hide()
            self.window.unfullscreen()
            self.window.maximize()
            self.window.show()
            self.window.present()
            self.area.queue_draw()
        elif command['do'] == 'raise':
            drawn = self.anew() if stays_behind() else None
            self.window.present()
            # Only Hyprland is known to leave a page behind that asked to come to the front.
            self.reach(command['ask'], front=hyprland(), drawn=drawn)

    def wide(self):
        if self.beside:
            self.window.maximize()
        else:
            self.window.fullscreen_on_monitor(Gdk.Display.get_default().get_default_screen(), 0)

    def anew(self):
        """Take the window off the screen and show it as a new one. Until it is drawn again GTK tells the size that the old one had:
        this is how often the page was drawn before."""
        self.window.hide()
        self.wide()
        self.window.show()
        return self.draws

    PATIENCE = .6, 1.5      # seconds: before the page asks for the whole screen for the first time, and between two times
    GIVES_UP = 10

    def reach(self, ask, front, drawn=None):
        """Look ten times a second whether the page has the whole monitor, and with FRONT whether it is also the active window. It asks again
        until it has: another window that opens beside it takes the whole screen from it, at any moment (Omarchy, 2026-12-31). Then it tells
        the driver, which goes on only now, and asks no more: the next window beside it is one that the check opens."""
        now = time.monotonic()
        self.goal = goal = dict(ask=ask, front=front, drawn=drawn, good=0, asked=now, patience=self.PATIENCE[0], until=now + self.GIVES_UP)
        GLib.timeout_add(100, self.reached, goal)

    def reached(self, goal):
        """True as long as GTK has to call this again."""
        if goal is not self.goal:
            return False        # a newer command has taken its place
        box, now = self.monitor.get_geometry(), time.monotonic()
        there = self.window.get_mapped() and (goal['drawn'] is None or self.draws > goal['drawn'])
        # Beside the panel it is maximized, and that is all it wants.
        full = bool(there) and (self.beside or (self.area.get_allocated_width(), self.area.get_allocated_height()) == (box.width, box.height))
        active = bool(self.window.is_active())
        goal['good'] = goal['good'] + 1 if full and (active or not goal['front']) else 0
        if goal['good'] == 2 or now > goal['until']:
            self.goal = None
            say(state='there', ask=goal['ask'], active=active, full=full)
            return False
        if not goal['good'] and now - goal['asked'] >= goal['patience']:
            goal.update(asked=now, patience=self.PATIENCE[1])
            if hyprland():
                # Omarchy gives the whole screen to a window that is new, and a page behind it doesn't come back by asking.
                goal['drawn'] = self.anew()
            else:
                self.wide()
            self.window.present()
        return True

    def draw(self, area, cr):
        self.draws += 1
        box, scale = self.monitor.get_geometry(), area.get_scale_factor()
        width, height = area.get_allocated_width(), area.get_allocated_height()
        cr.set_source_rgb(1, 1, 1)
        cr.paint()
        if self.content.get('image'):
            w, h = self.pixbuf.get_width() / scale, self.pixbuf.get_height() / scale
            x, y = int((width - w) / 2), int(height * .18 if self.content.get('top') else (height - h) / 2)
            surface = Gdk.cairo_surface_create_from_pixbuf(self.pixbuf, scale, None)
            cr.set_source_surface(surface, x, y)
            cr.paint()
        else:
            from gi.repository import Pango, PangoCairo
            layout = PangoCairo.create_layout(cr)
            layout.set_font_description(Pango.FontDescription(self.content.get('font', 'Sans 22')))
            layout.set_text('\n'.join(self.content['lines']), -1)
            w, h = layout.get_pixel_size()
            x, y = int((width - w) / 2), int(height * .18)
            cr.set_source_rgb(0, 0, 0)
            cr.move_to(x, y)
            PangoCairo.show_layout(cr, layout)
        # The monitor's place plus the window's own: right only while the page covers the monitor,
        # so the report carries both sizes for the driver to check.
        # Beside GNOME's panel it lacks the panel's height at the top, and on Ubuntu the dock's width at the left.
        left, top = (box.width - width, box.height - height) if self.beside else (0, 0)
        say(state='drawn', serial=self.serial, rect=[box.x + left + x, box.y + top + y, int(w), int(h)], scale=scale,
            window=[width, height], monitor=[box.x, box.y, box.width, box.height])
        return False


class Paste:
    """A text editor that also accepts a pasted picture. Ctrl+V is handled by GTK as anywhere else."""

    def __init__(self, folder):
        self.folder, self.count = folder, 0
        self.window = Gtk.Window(title=PASTE_TITLE)
        self.window.set_default_size(560, 220)
        self.window.set_position(Gtk.WindowPosition.CENTER)
        if stays_behind():
            self.window.set_decorated(False)    # shown a second time, a window with a shadow reports the wrong size
        self.view = Gtk.TextView()
        self.view.connect('paste-clipboard', self.pasted)
        self.view.connect('key-press-event', self.key)
        # Budgie says where no window is: the driver finds this one by its pixels, and an empty page has none.
        both = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        if LABWC:
            self.area = Gtk.DrawingArea()
            self.area.set_size_request(80, 32)
            both.pack_start(self.area, False, False, 0)
        else:
            both.pack_start(Gtk.Label(label='Paste into the page below this line'), False, False, 6)
        both.pack_start(self.view, True, True, 0)
        self.window.add(both)
        self.window.connect('focus-in-event', lambda *_: say(state='focused'))
        self.window.show_all()
        self.view.grab_focus()
        self.window.present()

    def do(self, command):
        if command['do'] == 'clear':
            self.view.get_buffer().set_text('')
            say(state='cleared')
        elif command['do'] == 'raise':
            bring_up(self.window)

    def key(self, _view, event):
        paste = event.state & Gdk.ModifierType.CONTROL_MASK and Gdk.keyval_to_lower(event.keyval) == Gdk.KEY_v
        clipboard = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        if not paste or clipboard.wait_is_text_available() or not clipboard.wait_is_image_available():
            return False
        picture = clipboard.wait_for_image()
        self.save('png', lambda path: picture.savev(path, 'png', [], []), self.mark if LABWC else None)
        buffer = self.view.get_buffer()
        buffer.insert_pixbuf(buffer.get_end_iter(), picture)
        return True

    def pasted(self, _view):
        # GTK fills the buffer after this signal; read it once the paste is in.
        before = self.text()
        mark = self.mark if LABWC else None
        tries = [0]

        def check():
            tries[0] += 1
            now = self.text()
            if now == before and tries[0] < 40:
                return True
            self.save('txt', lambda path: open(path, 'x', encoding='utf-8').write(now), mark)
            return False
        GLib.timeout_add(50, check)

    def text(self):
        buffer = self.view.get_buffer()
        return buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True)

    def save(self, kind, write, mark=None):
        self.count += 1
        path = os.path.join(self.folder, 'pasted-%d.%s' % (self.count, kind))
        write(path)
        say(state='pasted', kind=kind, path=path, count=self.count, **({'mark': mark} if LABWC else {}))


class Spot:
    """A fresh click target above the text. Leave the actual paste to Gtk.TextView."""

    def __init__(self, client):
        self.client = client
        self.point = client.mark = None
        client.area.add_events(Gdk.EventMask.BUTTON_PRESS_MASK | Gdk.EventMask.POINTER_MOTION_MASK
                               | Gdk.EventMask.ENTER_NOTIFY_MASK)
        client.area.connect_after('draw', self.draw)
        client.area.connect('button-press-event', self.press)

        def redraw(*_):
            client.area.queue_draw()

        # An RFB warp into the marker can deliver only an enter event.
        client.area.connect('enter-notify-event', redraw)
        client.area.connect('motion-notify-event', redraw)
        client.window.connect('notify::is-active', redraw)
        if isinstance(client, Paste):
            client.view.connect('notify::has-focus', redraw)

    def show(self, command):
        self.client.mark = command['mark']
        self.point = command['point']
        self.client.area.queue_draw()

    def press(self, area, event):
        if self.point and event.button == 1 and self.near(event.x, event.y):
            if isinstance(self.client, Paste):
                self.client.view.grab_focus()
            say(state='pressed', mark=self.client.mark)
            return True
        return False

    def near(self, x, y):
        return abs(x - self.point[0]) <= 2 and abs(y - self.point[1]) <= 2

    def draw(self, area, cr):
        client = self.client
        if not client.mark:
            return False
        if self.point is None:
            self.point = [area.get_allocated_width() // 2, area.get_allocated_height() // 2]
        x, y = self.point
        colors = bytes.fromhex(client.mark)
        for i in range(16):
            cr.set_source_rgb(*(value / 255 for value in colors[i * 3:i * 3 + 3]))
            cr.rectangle(x - 16 + i % 8 * 4, y - 4 + i // 8 * 4, 4, 4)
            cr.fill()
        display = area.get_display()
        pointer = display.get_default_seat().get_pointer()
        under, px, py = pointer.get_window_at_position() if pointer else (None, 0, 0)
        paste = isinstance(client, Paste)
        say(state='mark', mark=client.mark,
            active=client.window.is_active() and area.get_mapped() and area.get_scale_factor() == 1
            and display.get_n_monitors() == 1 and (not paste or client.view.has_focus()),
            empty=not paste or not client.text(),
            pointer=under is not None and under == area.get_window() and self.near(px, py))
        return False


def main():
    mode, fifo, folder = sys.argv[1:4]
    GLib.set_prgname('putgd-proof-' + mode)
    window = Page() if mode == 'page' else Paste(folder)
    if LABWC:
        if 'Wayland' not in type(Gdk.Display.get_default()).__name__ or GLib.getenv('WAYLAND_SOCKET') is not None:
            raise RuntimeError('the proof window needs its own native Wayland connection')
        link['title'] = window.window.get_title() + ' ' + os.urandom(12).hex()
        window.window.set_title(link['title'])
        spot = Spot(window)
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
            if command['do'] == 'quit':
                Gtk.main_quit()
                return False
            if LABWC and command['do'] == 'mark':
                spot.show(command)
            else:
                window.do(command)
        return True
    GLib.io_add_watch(descriptor, GLib.IO_IN, read)
    window.window.connect('destroy', Gtk.main_quit)
    say(state='ready', **(link if LABWC else {}))
    Gtk.main()


if __name__ == '__main__':
    main()
