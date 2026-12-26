"""Bind the two-output reservation to the checks service's local KWin listener."""
import os
from pathlib import Path
import re
import stat
import struct
from typing import NamedTuple

from ..api import RecipeBlocked
from .checks_keyring import BUS, DBUS, require

SESSION = Path('/etc/lab/session.env')
UNIT = 'plasma-kwin_wayland.service'
SYSTEMD = 'org.freedesktop.systemd1'
WRAPPER = '/usr/bin/kwin_wayland_wrapper'
KWIN = '/usr/bin/kwin_wayland'
SYS_NICE = 1 << 23
START = [WRAPPER, '--xwayland', '--virtual', '--output-count', '2', '--width', '1920', '--height', '1080']
SERVICE_ERROR = 'expected the Wayland display declared by the Debian checks service'
OWNER_ERROR = 'cannot verify the local virtual KWin service and its Wayland listener'


class Display(NamedTuple):
    path: Path
    device: int
    inode: int
    listener: int
    compositor: tuple[int, int]
    wrapper: tuple[int, int]


def service_display():
    # Only the image's simple assignments. Never interpret quoting, continuations or expansions.
    try:
        require(SESSION.resolve(strict=True) == SESSION, SERVICE_ERROR)
        with os.fdopen(os.open(SESSION, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as source:
            info = os.fstat(source.fileno())
            require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022
                    and info.st_size <= 4096, SERVICE_ERROR)
            data = source.read(4097)
        require(len(data) == info.st_size, SERVICE_ERROR)
        values = {}
        for line in data.decode('ascii').split('\n'):
            if not line or line.startswith('#'):
                continue
            key, _, value = line.partition('=')
            require(re.fullmatch('[A-Z_][A-Z_0-9]*', key) and key not in values
                    and re.fullmatch('[a-zA-Z0-9_.:/-]+', value), SERVICE_ERROR)
            values[key] = value
        name = values.get('WAYLAND_DISPLAY', '')
        require(re.fullmatch('wayland-[0-9]+', name) and name == os.environ.get('WAYLAND_DISPLAY')
                and 'WAYLAND_SOCKET' not in values and 'WAYLAND_SOCKET' not in os.environ, SERVICE_ERROR)
        return name
    except (OSError, ValueError, RuntimeError):
        raise RecipeBlocked(SERVICE_ERROR) from None


def _executable(proc, executable, status):
    link = proc / 'exe'
    try:
        actual = link.readlink()
    except PermissionError:
        # Debian's KWin can gain CAP_SYS_NICE at exec. The kernel then hides
        # the executable link from the unprivileged checks service. This
        # exception is only for the verified wrapper's direct KWin child.
        require(executable == KWIN and link.lstat().st_uid == 0, OWNER_ERROR)
        name, = [line.split()[1:] for line in status if line.startswith('Name:')]
        caps, = [line.split()[1] for line in status if line.startswith('CapPrm:')]
        binary = Path(KWIN).lstat()
        require(name == ['kwin_wayland'] and int(caps, 16) & SYS_NICE
                and stat.S_ISREG(binary.st_mode) and binary.st_uid == 0 and not binary.st_mode & 0o022
                and (proc / 'cmdline').read_bytes().split(b'\0', 1)[0] in (os.fsencode(KWIN), b'kwin_wayland'),
                OWNER_ERROR)
        return
    require(actual == Path(executable) and link.samefile(executable), OWNER_ERROR)


def _process(pid, executable, parent=None):
    proc = Path('/proc') / str(pid)
    status = (proc / 'status').read_text().splitlines()
    uids, = [line.split()[1:] for line in status if line.startswith('Uid:')]
    fields = (proc / 'stat').read_text().rsplit(') ', 1)[1].split()
    require(uids == ['1000'] * 4 and fields[0] in ('R', 'S', 'D', 'I') and int(fields[19]) > 0
            and (parent is None or int(fields[1]) == parent), OWNER_ERROR)
    _executable(proc, executable, status)
    return pid, int(fields[19])


def _owners(call, listener):
    def owner(name):
        return call(DBUS, '/org/freedesktop/DBus', DBUS, 'GetConnectionUnixProcessID', '(s)', name)

    def manager(method, signature, value):
        return call(SYSTEMD, '/org/freedesktop/systemd1', SYSTEMD + '.Manager', method, signature, value)

    kwin = owner('org.kde.KWin')
    require(kwin > 1 and kwin == owner('org.kde.KWin.ScreenShot2'), OWNER_ERROR)
    unit = manager('GetUnit', '(s)', UNIT)

    def prop(name):
        return call(SYSTEMD, unit, DBUS + '.Properties', 'Get', '(ss)', SYSTEMD + '.Service', name)

    wrapper = prop('MainPID')
    start, = prop('ExecStart')
    # SO_PEERCRED identifies the process that listened, even after handing the fd to its child.
    require(wrapper > 1 and kwin != wrapper and listener in (wrapper, kwin)
            and start[0] == WRAPPER and start[1] == START
            and manager('GetUnitByPID', '(u)', wrapper) == unit == manager('GetUnitByPID', '(u)', kwin),
            OWNER_ERROR)
    return _process(kwin, KWIN, wrapper), _process(wrapper, WRAPPER)


def _kwin(listener):
    try:
        from gi.repository import Gio, GLib
    except ImportError:
        raise RecipeBlocked(OWNER_ERROR) from None
    flags = Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION
    try:
        bus = Gio.DBusConnection.new_for_address_sync(BUS, flags, None, None)
        try:
            def call(dest, path, interface, method, signature, *values):
                return bus.call_sync(dest, path, interface, method, GLib.Variant(signature, values), None,
                                     Gio.DBusCallFlags.NO_AUTO_START, 2000, None).unpack()[0]
            return _owners(call, listener)
        finally:
            bus.close_sync(None)
    except GLib.Error:
        raise RecipeBlocked('the local bus did not confirm the virtual KWin service') from None


def verify(runtime, name):
    """Called only after shell_checks has excluded bind mounts and checked the local session bus."""
    from tools.lab.record_run import RunError, session_environment
    from ..target import checked_socket
    from .shell_checks import local_peer

    path = runtime / name
    checked_socket(str(path))
    try:
        directory = runtime.lstat()
        require(stat.S_ISDIR(directory.st_mode) and directory.st_uid == os.getuid() == 1000
                and stat.S_IMODE(directory.st_mode) == 0o700, OWNER_ERROR)
        env, process = session_environment()
        # session_environment returns a filtered client environment. The
        # service and resident are checked for FD overrides separately.
        require(process == 'plasmashell' and env.get('WAYLAND_DISPLAY') == str(path), SERVICE_ERROR)
        before = path.lstat()
        require(stat.S_ISSOCK(before.st_mode) and before.st_uid == 1000, OWNER_ERROR)
        listener = local_peer(path, 1000)
        compositor, wrapper = _kwin(listener)
        after = path.lstat()
        require(os.path.samestat(before, after) and after.st_uid == 1000, OWNER_ERROR)
        return Display(path, before.st_dev, before.st_ino, listener, compositor, wrapper)
    except (OSError, ValueError, IndexError, KeyError, TypeError, struct.error, RunError):
        raise RecipeBlocked(OWNER_ERROR) from None
