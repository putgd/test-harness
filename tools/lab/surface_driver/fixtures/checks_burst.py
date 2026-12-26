"""Pause only the native notification owner in a dedicated Kubuntu checks pod."""
from contextlib import contextmanager
import os
from pathlib import Path
import signal
import subprocess
import sys

from ..api import RecipeBlocked, RecipeFailed
from ..critical import armed, critical, entry
from . import checks_links, shell_checks
from .checks_keyring import BUS, DBUS, require

REASON = 'cannot verify the disposable desktop’s Plasma notification server'


def destination(ctx, server):
    require(shell_checks._private(ctx) == [server.profile] and checks_links.publication(ctx) is server
            and server.address == '127.0.0.1', 'expected only this run’s synthetic loopback destination')


def _connect(scope):
    try:
        from gi.repository import Gio, GLib
    except ImportError:
        raise RecipeBlocked('the checks pod needs Gio to identify the notification server') from None
    flags = Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION
    try:
        bus = Gio.DBusConnection.new_for_address_sync(BUS, flags, None, None)
    except GLib.Error:
        raise RecipeBlocked(REASON) from None
    scope.defer('notification server connection', lambda: bus.close_sync(None))
    return bus


def _owner(bus):
    from gi.repository import Gio, GLib
    def ask(method, name):
        try:
            return bus.call_sync(DBUS, '/org/freedesktop/DBus', DBUS, method, GLib.Variant('(s)', (name,)),
                                 None, Gio.DBusCallFlags.NO_AUTO_START, 1000, None).unpack()[0]
        except GLib.Error:
            raise RecipeBlocked(REASON) from None
    name = ask('GetNameOwner', 'org.freedesktop.Notifications')
    return name, ask('GetConnectionUnixProcessID', name)


def _verify(proc):
    try:
        return _plasma_start(proc)
    except (OSError, IndexError):
        raise RecipeBlocked(REASON) from None


def _plasma_start(proc):
    env = (proc / 'environ').read_bytes().split(b'\0')
    require(proc.stat().st_uid == os.getuid() == 1000
            and (proc / 'exe').readlink() == Path('/usr/bin/plasmashell')
            and (proc / 'exe').samefile('/usr/bin/plasmashell')
            and all((proc / 'ns' / ns).samefile(Path('/proc/self/ns') / ns) for ns in ('pid', 'mnt', 'user', 'net'))
            and b'XDG_RUNTIME_DIR=/run/user/1000' in env and b'XDG_SESSION_TYPE=wayland' in env
            and b'DBUS_SESSION_BUS_ADDRESS=' + BUS.encode() in env, REASON)
    fields = (proc / 'stat').read_text().rsplit(') ', 1)[1].split()
    require(fields[0] in ('R', 'S', 'D', 'I'), REASON)
    return fields[19]


# The independent child owns both signals. EOF (including driver death) or an
# eight-second timeout releases the same pidfd. Only explicit release succeeds.
PAUSE = """
import os, select, signal, sys
fd = int(sys.argv[1])
if os.read(0, 1) != b'S':
    raise SystemExit(0)
try:
    signal.pidfd_send_signal(fd, signal.SIGSTOP)
    released = select.select([0], [], [], 8)[0] and os.read(0, 1) == b'R'
finally:
    signal.pidfd_send_signal(fd, signal.SIGCONT)
raise SystemExit(0 if released else 1)
"""


@entry
def _release(ctx, child, fd, proc, start):
    with critical(ctx.review, label='resume the notification server'):
        try:
            child.communicate(b'R', timeout=2)
            if child.returncode:
                raise RecipeFailed('the notification server needed emergency release')
        except BaseException:
            try:
                if child.poll() is None:
                    child.kill()
                    child.wait(timeout=2)
            finally:
                signal.pidfd_send_signal(fd, signal.SIGCONT)
            raise
        finally:
            shell_checks._wait_state(proc, start, False)


@contextmanager
def _paused(ctx, fd, proc, start):
    with armed(ctx.review, label='resume the notification server'):
        child = subprocess.Popen([sys.executable, '-I', '-c', PAUSE, str(fd)], pass_fds=(fd,),
                                 stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 start_new_session=True)
        try:
            os.write(child.stdin.fileno(), b'S')
            shell_checks._wait_state(proc, start, True)
            yield
            require(shell_checks._state(proc, start) == 'T', 'the notification server resumed during the burst')
        finally:
            _release(ctx, child, fd, proc, start)


@contextmanager
def pinned(scope, server, still):
    ctx = scope.ctx
    destination(ctx, server)
    require(ctx.recipe.name == shell_checks.BURST and ctx.profile.get('notification_server') == 'plasmashell'
            and still is not ctx.red
            and hasattr(os, 'pidfd_open') and hasattr(signal, 'pidfd_send_signal'), REASON)
    bus = _connect(scope)
    owner, pid = _owner(bus)
    require(pid > 1 and owner == ctx._notification_server, REASON)
    proc = Path('/proc') / str(pid)
    try:
        fd = os.pidfd_open(pid)
    except OSError:
        raise RecipeBlocked(REASON) from None
    try:
        start = _verify(proc)
        require(_owner(bus) == (owner, pid), REASON)
        if still:
            with _paused(ctx, fd, proc, start):
                yield owner, pid
        else:
            yield owner, pid
        require(_verify(proc) == start and _owner(bus) == (owner, pid), REASON)
    finally:
        os.close(fd)
