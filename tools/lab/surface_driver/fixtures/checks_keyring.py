"""Keyring preparation restricted to disposable local checks jobs."""
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import secrets

from tools.lab import desktop_lock
from ..api import RecipeBlocked

RECIPE = 'keyring.locked_keyring'
HISTORY_DESKTOPS = ('aurora-kde-wayland', 'debian-kde-wayland', 'fedora-gnome-wayland', 'kubuntu-kde-wayland', 'kubuntu2610-kde-wayland',
                    'neon-kde-wayland', 'neon-unstable-kde-wayland', 'nixos-hyprland-wayland', 'omarchy-hyprland-wayland', 'ubuntu-budgie-x11')
NIX_KEYRING = re.compile(r'^/nix/store/[0-9a-z]{32}-gnome-keyring-[^/]+/bin/\.?gnome-keyring-daemon(?:-wrapped)?$')
HOME = Path('/home/lab')
BUS = 'unix:path=/run/user/1000/bus'
MARK = '/etc/putgd/version-count-off'
ROOT = '/org/freedesktop/secrets'
LOGIN = ROOT + '/collection/login'
SESSION = ROOT + '/collection/session'
NAME = 'org.freedesktop.secrets'
SERVICE = 'org.freedesktop.Secret.Service'
COLLECTION = 'org.freedesktop.Secret.Collection'
INTERNAL = 'org.gnome.keyring.InternalUnsupportedGuiltRiddenInterface'
DBUS = 'org.freedesktop.DBus'


def require(ok, reason):
    if not ok:
        raise RecipeBlocked(reason)


def check_mounts(lines):
    # nightly-providers uses the same images and disables service account tokens too.
    # Its settings, keyrings and recovery directory are submounts of a persistent volume.
    found, pods = set(), set()
    for line in lines:
        fields = line.split()
        source, path, options = fields[3:6]
        kind = fields[fields.index('-') + 1]
        require(not (path in ('/home', '/var/home') or path.startswith(('/home/', '/var/home/'))
                     or path in ('/stores', '/sessions', '/access', '/runner', '/verdict')
                     or '/kubernetes.io~secret/' in source or '/kubernetes.io~projected/' in source),
                'unexpected home or provider volume')
        if path == '/' and source == '/' and kind == 'overlay':
            found.add(path)
        pod = re.search(r'/kubelet/pods/([0-9a-f-]{36})/(.*)$', source)
        if pod:
            pods.add(pod[1])
            require(path in ('/etc/hosts', '/dev/termination-log', '/lab-test', '/dev/shm', '/putgd', '/catalog'),
                    'unexpected pod volume')
            if path == '/etc/hosts' and pod[2] == 'etc-hosts':
                found.add(path)
        if 'ro' in options.split(','):
            if path == MARK and kind == 'tmpfs' and source.endswith('/version-count-off'):
                found.add(path)
            if path == '/lab-test' and pod and pod[2] == 'volumes/kubernetes.io~configmap/test':
                found.add(path)
    require(len(pods) == 1 and found == {'/', '/etc/hosts', MARK, '/lab-test'}, 'expected the disposable checks pod mounts')


def check_seed(folder):
    # The unmodified, empty GNOME image seed. Never try a password on the login collection.
    seed = {'default': b'login', 'login.keyring': b'[keyring]\ndisplay-name=login\nctime=0\nmtime=0\nlock-on-idle=false\nlock-after=false\n'}
    reason = 'expected only the unused GNOME login keyring'
    require(folder.resolve(strict=True) == folder and folder.stat().st_uid == os.getuid()
            and {p.name for p in folder.iterdir()} == seed.keys(), reason)
    for name, expected in seed.items():
        path = folder / name
        require(not path.is_symlink() and path.is_file() and path.stat().st_uid == os.getuid()
                and path.stat().st_nlink == 1 and path.stat().st_size == len(expected)
                and path.read_bytes() == expected, reason)


def guard(run, target, *, history=False):
    """Before driver startup and again before the fixture, independent of a caller's host label."""
    guard_job(run, target, RECIPE, history=history)
    try:
        home = HOME
        if history and run.desktop == 'aurora-kde-wayland':
            # The bootc image links /home to /var/home. No links below that directory are allowed.
            require(HOME.parent.resolve(strict=True) == Path('/var/home'), 'unexpected Aurora home directory')
            home = Path('/var/home') / HOME.name
        check_seed(home / '.local/share/keyrings')
    except (OSError, ValueError, IndexError):
        raise RecipeBlocked('cannot verify the unused GNOME login keyring') from None


def checks_job(run, target, reason):
    """Prove the local transport, pod identity, mounts and selection before touching the session."""
    require(getattr(target, '_verify_endpoints', None) and not os.path.lexists(target.run / 'qmp.sock'), reason)
    return checks_pod(run, target, reason)


def checks_pod(run, target, reason):
    """Identify a checks pod before endpoint admission. This alone never authorizes input."""
    require(getattr(run, 'host', None) == 'container' and run.placement == target.placement == 'native'
            and run.destination == 'local' and target.physical and desktop_lock.in_container(), reason)
    config = target.physical.config
    require(config.get('name') == 'container' and config.get('transport') == 'local'
            and config.get('host') == '127.0.0.1' and config.get('user') == 'lab'
            and config.get('vnc_port') == 5900 and target.info.get('profile') == run.desktop, reason)
    try:
        pod = os.uname().nodename
        require(re.fullmatch(r'checks-[0-9a-f]{6}-[0-9a-f]{4}-[a-z0-9]+', pod)
                and os.getuid() == os.geteuid() == 1000 and Path.home() == HOME
                and os.environ.get('DBUS_SESSION_BUS_ADDRESS') == BUS
                and not any(re.search(r'(^|_)(TOKEN|SECRET|CREDENTIALS?|PASSWORD|ACCESS_KEY|PRIVATE_KEY)(_|$)', name.upper())
                            for name in os.environ)
                and not os.path.lexists('/var/run/secrets/kubernetes.io/serviceaccount'), reason)
        check_mounts(Path('/proc/self/mountinfo').read_text().splitlines())
        require(Path(MARK).read_text().strip() == pod and re.search(
            r'^search[ \t]+runs\.svc\.cluster\.local(?:\s|$)', Path('/etc/resolv.conf').read_text(), re.M), reason)
        if getattr(run, 'inventory_sha256', None) is None:
            settings = json.loads(Path('/lab-test/settings.json').read_text())
        else:
            # Repeat the bounded, duplicate-free read of the projected ConfigMap.
            from tools.lab.map_suite import private_inventory
            try:
                settings = private_inventory.settings()
                require('inventory' in settings, reason)
            except private_inventory.CouldntRun:
                raise RecipeBlocked(reason) from None
        require(isinstance(settings, dict) and settings.get('profile') == run.desktop
                and settings.get('red') is run.red and isinstance(settings.get('recipes'), str), reason)
        return settings
    except (OSError, ValueError, IndexError):
        raise RecipeBlocked(reason) from None


def _inventory_job(run, settings, recipe, history, reason):
    """Recheck the job against the proof the driver already verified, before input or keyring setup."""
    from .. import editor_input, inventory

    if history:
        name = 'history.categories'
    else:
        require(recipe in editor_input.RECIPES and run.desktop == editor_input.DESKTOP, reason)
        name = recipe
    try:
        pin = run.inventory_sha256
        proof = settings['inventory']['proof']
        request = proof['request']
        private = request['privateSource']
        raw = json.dumps(proof, sort_keys=True, separators=(',', ':')).encode()
        require(sha256(raw).hexdigest() == pin and re.fullmatch('[0-9a-f]{32}', settings['resultsId'])
                and run.red is False and run.package in ('deb', 'rpm') and request['package'] == run.package
                and request['mode'] == 'private-inventory-v1' and request['side'] == 'after'
                and request['host'] == 'container' and request['destination'] == 'local'
                and request['desktop'] == run.desktop and request['recipe'] == name
                and request['red'] is False and request['synthetic'] is True
                and request['publish'] is False and request['release'] is False
                and private['kind'] == 'worktree' and private['comparisonTheme'] == 'dark', reason)
        inventory.exact(settings, dict(profile=run.desktop, recipes=name, red=False, resultsId=settings['resultsId'],
                                       privateSource=private, inventory=dict(proof=proof, sha256=pin)))
    except (AttributeError, KeyError, TypeError, ValueError, RecursionError):
        raise RecipeBlocked(reason) from None


def guard_job(run, target, recipe, *, history=False):
    """Require the read-only job settings to identify the requested check."""
    reason = ('expected a tokenless local History checks job' if history else
              'expected a tokenless lab checks job for ' + recipe + ' alone')
    settings = checks_job(run, target, reason)
    try:
        allowed = {'profile', 'recipes', 'red', 'privateSource', 'resultsId'}
        if getattr(run, 'inventory_sha256', None) is not None:
            _inventory_job(run, settings, recipe, history, reason)
            allowed.add('inventory')
        if history:
            names = settings['recipes'].split(',')
            require(run.desktop in HISTORY_DESKTOPS and settings.keys() <= allowed | {'gpu', 'collectionSeconds'}
                    and 'history.categories' in names and RECIPE not in names
                    and all(re.fullmatch(r'[a-z0-9_]+\.[a-z0-9_]+', name)
                            and ('live' not in re.split('[._]', name) or name == 'selectors.region_mode_live')
                            for name in names), reason)
        else:
            if recipe in ('editor.held_modifiers', 'editor.ctrl_cursor', 'editor.mouse_pan',
                          'editor.tool_line', 'review.viewer_covers') and 'gpu' in settings:
                require(settings['gpu'] in ('intel', 'amd'), reason)
                allowed.add('gpu')
            # Published checks include the controller's bounded transfer deadline.
            if 'collectionSeconds' in settings:
                seconds = settings['collectionSeconds']
                require(type(seconds) is int and 0 < seconds <= 1320 and 'privateSource' not in settings, reason)
                allowed.add('collectionSeconds')
            require(settings.keys() <= allowed and settings['recipes'] == recipe, reason)
    except (OSError, ValueError, IndexError):
        raise RecipeBlocked(reason) from None


def check_profile(ctx, profile=None):
    current = ctx.call('settings.get')
    doc = current['document']
    require(ctx.target._created_root and not os.path.lexists(ctx.target.run / 'qmp.sock')
            and current['metadata']['path'] == ctx.target.root + '/config/putgd/config.json'
            and not doc.get('shorteners') and doc.get('profiles') == ([] if profile is None else [profile]),
            'expected the private profile with no saved accounts')
    if profile is not None:
        action = doc['actions']['desktop']
        require(action.get('destination') == 'upload' and action.get('profileId') == profile['id'],
                'the desktop hotkey must use only the made-up account')


def _is_gnome_keyring(exe):
    return exe == Path('/usr/bin/gnome-keyring-daemon') or bool(NIX_KEYRING.fullmatch(str(exe)))


class _Service:
    """Pin the GNOME service and verify its owner on each request."""

    def __init__(self, scope, *, activate=False):
        from gi.repository import Gio, GLib
        flags = Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION
        try:
            self.bus = Gio.DBusConnection.new_for_address_sync(BUS, flags, None, None)
        except GLib.Error:
            raise RecipeBlocked('cannot connect to the lab session bus') from None
        scope.defer('private keyring connection', lambda: self.bus.close_sync(None), priority=-2)
        # Some images activate this service on the first request after login.
        if activate and not self.bus_query('NameHasOwner', NAME):
            self.call(DBUS, '/org/freedesktop/DBus', DBUS, 'StartServiceByName', '(su)', NAME, 0)
        self.owner = self.bus_query('GetNameOwner', NAME)
        pid = self.bus_query('GetConnectionUnixProcessID', self.owner)
        process = Path('/proc') / str(pid)
        try:
            require(process.stat().st_uid == os.getuid() and _is_gnome_keyring(process.joinpath('exe').readlink()),
                    'expected GNOME Secret Service running as the lab user')
        except OSError:
            raise RecipeBlocked('cannot verify the GNOME Secret Service') from None

    def call(self, dest, path, interface, method, signature=None, *values):
        from gi.repository import Gio, GLib
        try:
            args = GLib.Variant(signature, values) if signature else None
            return self.bus.call_sync(dest, path, interface, method, args, None,
                                      Gio.DBusCallFlags.NO_AUTO_START, 5000, None).unpack()
        except GLib.Error:
            raise RecipeBlocked('the disposable keyring did not answer ' + method) from None

    def bus_query(self, method, name):
        return self.call(DBUS, '/org/freedesktop/DBus', DBUS, method, '(s)', name)[0]

    def ask(self, path, interface, method, *args):
        require(self.bus_query('GetNameOwner', NAME) == self.owner, 'the Secret Service owner changed')
        return self.call(self.owner, path, interface, method, *args)

    def get(self, path, key):
        return self.ask(path, DBUS + '.Properties', 'Get', '(ss)', SERVICE if path == ROOT else COLLECTION, key)[0]

    def default(self):
        return self.ask(ROOT, SERVICE, 'ReadAlias', '(s)', 'default')[0]

    def empty(self, expected):
        paths = set(self.get(ROOT, 'Collections'))
        require(expected <= paths <= expected | {SESSION} and all(not self.get(p, 'Items') for p in paths),
                'expected only empty lab collections')


@contextmanager
def history_login(ctx, keyring):
    """The resident checks the desktop login after it writes to the fixture's separate service."""
    if ctx.host != 'container' or ctx.desktop not in HISTORY_DESKTOPS:
        yield
        return
    scope = ctx._fixture_manager.scope
    guard(ctx, ctx.target, history=True)
    require(ctx.recipe.name == 'history.categories' and ctx.target._created_root and keyring.bus_name.startswith(':')
            and scope._environment.get('SECRET_SERVICE_BUS_NAME') == keyring.bus_name
            and scope._environment.get('QTKEYCHAIN_BACKEND') == 'libsecret', 'expected the private keyring backend')
    service = _Service(scope, activate=True)
    require(service.owner != keyring.bus_name, 'the fixture must have a separate Secret Service')
    require(service.call(keyring.bus_name, ROOT, SERVICE, 'ReadAlias', '(s)', 'default') == (keyring.collection,),
            'the private default must be the fixture collection')
    service.empty({LOGIN})
    require(service.default() == LOGIN, 'unexpected default keyring')
    alias = ROOT + '/aliases/default'
    if service.get(alias, 'Locked') is True:
        # Like the Ubuntu checks image, these images ship an empty login with no password.
        # Never answer a prompt or change the desktop's default alias.
        ctx.note('the empty image login was locked before shortener setup')
        require(service.ask(ROOT, SERVICE, 'Unlock', '(ao)', [LOGIN]) == ([LOGIN], '/'),
                'the empty image login did not open without a prompt')
    require(service.default() == LOGIN and service.get(alias, 'Locked') is False,
            'the empty image login is still locked')
    service.empty({LOGIN})
    ctx.note('the empty image login is open and the shortener uses a separate fixture default')
    yield
    service.empty({LOGIN})


class TemporaryKeyring(_Service):
    """Address only the new, empty collection, even during cleanup."""

    def __init__(self, scope):
        super().__init__(scope, activate=True)
        self.label = 'putgd-check-' + scope.token
        self.password = secrets.token_hex(24).encode()

    def prepare(self, scope):
        from gi.repository import GLib
        self.empty({LOGIN})
        require(self.default() == LOGIN, 'unexpected default keyring')
        session = self.ask(ROOT, SERVICE, 'OpenSession', '(sv)', 'plain', GLib.Variant('s', ''))[1]
        self.secret = (session, b'', self.password, 'text/plain')
        self.path = self.ask(ROOT, INTERNAL, 'CreateWithMasterPassword', '(a{sv}(oayays))',
                             {COLLECTION + '.Label': GLib.Variant('s', self.label)}, self.secret)[0]
        scope.defer('temporary default collection', self.restore, priority=-1)
        self.owned()
        self.ask(ROOT, SERVICE, 'SetAlias', '(so)', 'default', self.path)
        require(self.default() == self.path, 'the test keyring did not become the default')
        require(self.ask(ROOT, SERVICE, 'Lock', '(ao)', [self.path]) == ([self.path], '/')
                and self.locked(), 'the temporary collection did not lock')

    def owned(self):
        require(self.path.startswith(ROOT + '/collection/') and self.path not in (SESSION, LOGIN)
                and self.get(self.path, 'Label') == self.label and not self.get(self.path, 'Items'),
                'the temporary keyring identity or contents changed')

    def locked(self):
        self.owned()
        self.empty({LOGIN, self.path})
        require(self.default() == self.path, 'the default keyring changed')
        return self.get(self.path, 'Locked')

    def unlock(self):
        if self.locked():
            self.ask(ROOT, INTERNAL, 'UnlockWithMasterPassword', '(o(oayays))', self.path, self.secret)
        require(not self.locked(), 'the temporary collection did not unlock')

    def restore(self):
        self.owned()
        if self.default() == self.path:
            self.ask(ROOT, SERVICE, 'SetAlias', '(so)', 'default', LOGIN)
        require(self.default() == LOGIN, 'the login alias was not restored')
        if self.get(self.path, 'Locked'):
            self.ask(ROOT, INTERNAL, 'UnlockWithMasterPassword', '(o(oayays))', self.path, self.secret)
        require(self.ask(self.path, COLLECTION, 'Delete') == ('/',), 'could not delete the temporary collection')
        self.empty({LOGIN})
