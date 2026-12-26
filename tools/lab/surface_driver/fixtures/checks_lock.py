"""Lock only the GNOME checks pod's own synthetic seat. Never enter a login."""
import os
from pathlib import Path

from ..api import RecipeBlocked
from . import shell_checks
from .checks_keyring import DBUS, require

LOGIN = 'org.freedesktop.login1'
ROOT = '/org/freedesktop/login1'
SOCKET = Path('/run/dbus/system_bus_socket')
REASON = 'cannot prove a unique disposable GNOME seat in this checks pod'
JOB = 'cannot verify the dedicated GNOME checks job'
MOUNT = 'cannot verify private system bus mounts'
SOCKET_CHECK = 'cannot verify the system bus socket'
SERVICE = 'cannot verify the login service'
DISPLAY = 'cannot identify the designated display session'
LEADER = 'cannot verify the display session leader'


def _private_bus(lines):
    private = False
    for row in lines:
        fields = row.split()
        path = fields[4]
        if path == '/run':
            private = fields[3] == '/' and fields[fields.index('-') + 1] == 'tmpfs'
        require(path != '/run/dbus' and not path.startswith('/run/dbus/'), MOUNT)
    require(private, MOUNT)


def _seat(sessions, path, props, ident):
    require(len(sessions) == 1, 'expected exactly one session in the checks pod')
    row = sessions[0]
    require(len(row) == 5 and row[1:3] == (1000, 'lab') and row[4] == path
            and path.startswith(ROOT + '/session/') and ident and props.get('Id') == row[0] == ident
            and props.get('Name') == 'lab' and props.get('User', [None])[0] == os.getuid() == 1000,
            'cannot verify the display session identity')
    require(row[3] == 'seat0', 'the display session is not on the expected seat')
    require(props.get('Type') == 'wayland', 'expected a Wayland display session')
    require(props.get('Class') == 'user', 'expected a user session')
    require(props.get('Active') is True, 'cannot verify an active display session')
    require(props.get('Remote') is False, 'cannot verify a local display session')
    require(type(props.get('LockedHint')) is bool, 'cannot verify the session lock state')
    return props['LockedHint']


class Seat:
    def __init__(self, scope):
        from gi.repository import Gio, GLib
        self.ctx = scope.ctx
        self.ours = False
        self.unlock_sent = False
        self._job()
        try:
            shell_checks.local_bus(SOCKET, 0)
        except RecipeBlocked:
            raise RecipeBlocked('cannot verify the system bus peer') from None
        flags = Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION
        try:
            self.bus = Gio.DBusConnection.new_for_address_sync('unix:path=' + str(SOCKET), flags, None, None)
        except GLib.Error:
            raise RecipeBlocked('cannot connect to the system bus') from None
        scope.defer('checks pod seat connection', lambda: self.bus.close_sync(None), priority=-2)
        self.owner = self._owner()
        pid = self._call(DBUS, '/org/freedesktop/DBus', DBUS, 'GetConnectionUnixProcessID', '(s)', self.owner)[0]
        proc = Path('/proc') / str(pid)
        try:
            require(pid > 1 and proc.stat().st_uid == 0 and (proc / 'comm').read_text().strip() == 'systemd-logind',
                    SERVICE)
        except OSError:
            raise RecipeBlocked(SERVICE) from None
        self.path, self.leader, self.ident = self._display()
        require(not self.locked(), 'the disposable desktop must start unlocked')
        # This scope has its own cleanup deadline and still owns the open bus.
        scope.defer('checks pod seat unlock', self.unlock, priority=-1)

    def _job(self):
        ctx = self.ctx
        reason = JOB
        try:
            require(ctx.recipe.name == shell_checks.LOCK and ctx.desktop == shell_checks.GNOME
                    and Path('/proc/self/cgroup').read_text().strip().endswith('/system.slice/lab-test.service')
                    and not shell_checks._private(ctx), reason)
            reason = MOUNT
            _private_bus(Path('/proc/self/mountinfo').read_text().splitlines())
            reason = SOCKET_CHECK
            require(SOCKET.resolve() == SOCKET and SOCKET.is_socket() and SOCKET.stat().st_uid == 0, reason)
        except OSError:
            raise RecipeBlocked(reason) from None

    def _call(self, dest, path, interface, method, signature=None, *values):
        from gi.repository import Gio, GLib
        try:
            args = GLib.Variant(signature, values) if signature else None
            return self.bus.call_sync(dest, path, interface, method, args, None,
                                      Gio.DBusCallFlags.NO_AUTO_START, 2000, None).unpack()
        except GLib.Error:
            # Keep bus errors and observed values out of the refusal.
            reason = {
                'GetNameOwner': SERVICE,
                'GetConnectionUnixProcessID': SERVICE,
                'GetUser': DISPLAY,
                'Get': DISPLAY,
                'GetSessionByPID': LEADER,
                'ListSessions': 'cannot list sessions in the checks pod',
                'GetAll': 'cannot read the display session',
            }.get(method, REASON)
            raise RecipeBlocked(reason) from None

    def _owner(self):
        return self._call(DBUS, '/org/freedesktop/DBus', DBUS, 'GetNameOwner', '(s)', LOGIN)[0]

    def _display(self):
        # lab-test is a system service outside the graphical session. Follow logind's
        # designated display for this pod UID, never a session selected by ordering.
        manager = LOGIN + '.Manager'
        user = self._call(self.owner, ROOT, manager, 'GetUser', '(u)', os.getuid())[0]
        ident, path = self._call(self.owner, user, DBUS + '.Properties', 'Get', '(ss)', LOGIN + '.User', 'Display')[0]
        require(ident and path.startswith(ROOT + '/session/'), DISPLAY)
        props = self._call(self.owner, path, DBUS + '.Properties', 'GetAll', '(s)', LOGIN + '.Session')[0]
        leader = props.get('Leader')
        require(props.get('Id') == ident and type(leader) is int and leader > 1
                and self._call(self.owner, ROOT, manager, 'GetSessionByPID', '(u)', leader) == (path,), LEADER)
        return path, leader, ident

    def locked(self):
        self._job()
        require(self._owner() == self.owner, 'the login service changed during the lock check')
        require(self._display() == (self.path, self.leader, self.ident), 'the display session changed during the lock check')
        sessions = self._call(self.owner, ROOT, LOGIN + '.Manager', 'ListSessions')[0]
        props = self._call(self.owner, self.path, DBUS + '.Properties', 'GetAll', '(s)', LOGIN + '.Session')[0]
        require(props.get('Leader') == self.leader, 'the session leader changed during the lock check')
        # The list and properties are separate reads. Neither may switch to a
        # different session ID after we checked the designated display.
        return _seat(sessions, self.path, props, self.ident)

    def lock(self, keys):
        require(not self.ours and not self.locked(), REASON)
        self.ctx.target.key(keys)
        def confirmed():
            self.ours = self.locked()
            return self.ours
        self.ctx.wait(confirmed, 'the pod reports its own seat locked', timeout=8)

    def unlock(self):
        if not self.ours:
            return False
        # A deadline may interrupt the wait after logind accepted Unlock.
        # Recovery must verify that transition without sending a second Unlock.
        if not self.unlock_sent:
            require(self.locked(), 'the disposable screen did not stay locked')
            self._call(self.owner, self.path, LOGIN + '.Session', 'Unlock')
            self.unlock_sent = True
        self.ctx.wait(lambda: not self.locked(), 'the test seat returned without a login', timeout=8)
        self.ours = self.unlock_sent = False
        return True
