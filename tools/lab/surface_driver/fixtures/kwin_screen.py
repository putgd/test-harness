"""One independent, cursor-free KWin observation. Invoked only by virtual_outputs."""
import os
import sys


def capture(name):
    from gi.repository import Gio, GLib
    from PyQt6.QtGui import QImage

    if name not in ('Virtual-0', 'Virtual-1'):
        raise ValueError('unexpected connector')
    # KWin transfers the frame asynchronously. The parent bounds this whole
    # helper including the fd transfer. No image is written to the filesystem.
    read, write = os.pipe()
    descriptors = Gio.UnixFDList.new()
    descriptors.append(write)
    os.close(write)
    options = {'include-cursor': GLib.Variant('b', False), 'native-resolution': GLib.Variant('b', True)}
    service = 'org.kde.KWin.ScreenShot2'
    bus = Gio.bus_get_sync(Gio.BusType.SESSION)
    reply, _ = bus.call_with_unix_fd_list_sync(
        service, '/org/kde/KWin/ScreenShot2', service, 'CaptureScreen',
        GLib.Variant('(sa{sv}h)', (name, options, 0)), GLib.VariantType('(a{sv})'),
        Gio.DBusCallFlags.NO_AUTO_START, 4000, descriptors, None)
    del descriptors
    meta, = reply.unpack()
    if (meta['type'] != 'raw' or meta['scale'] != 1 or (meta['width'], meta['height']) != (1920, 1080)
            or meta['stride'] != 1920 * 4):
        raise ValueError('unexpected KWin image geometry')
    with os.fdopen(read, 'rb') as pipe:
        data = pipe.read(1920 * 1080 * 4 + 1)
    if len(data) != 1920 * 1080 * 4:
        raise ValueError('wrong KWin image length')
    fmt = QImage.Format(meta['format'])
    if QImage(1, 1, fmt).depth() != 32:
        raise ValueError('unexpected KWin pixel format')
    image = QImage(data, 1920, 1080, 1920 * 4, fmt).convertToFormat(QImage.Format.Format_RGB888)
    if image.isNull() or image.bytesPerLine() != 1920 * 3:
        raise ValueError('invalid KWin image')
    sys.stdout.buffer.write(image.constBits().asstring(image.sizeInBytes()))


if __name__ == '__main__':
    capture(sys.argv[1])
