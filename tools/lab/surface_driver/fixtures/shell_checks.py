"""Admission and native pod fixtures for disruptive shell checks."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import stat
import time

from ..api import RecipeBlocked, RecipeFailed
from ..critical import armed, critical, entry
from .base import Scope
from .checks_keyring import BUS, HOME, checks_job, require
from .resident import identity
from . import virtual_outputs

LAYOUT = 'shell_window.button_layout'
NOTICES = 'shell_window.in_app_notices'
BURST = 'tray.in_flight_limit'
NEEDS = {LAYOUT: (), NOTICES: ('destinations',), BURST: ()}
RUNTIME = Path('/run/user/1000')
REASON = 'expected a fresh local checks pod dedicated to this shell check'


IMPORT = 'events.disk_full_import'
RECORD = 'events.disk_full_record'
ESTIMATE = 'upload_estimate.upload_estimate'
STORAGE = {IMPORT: ('events.import-storage',), RECORD: ('events.record-storage',), ESTIMATE: ('selector-desktop',)}
NEEDS.update(STORAGE)


def _require_guest(run, guest, physical):
    require(run.placement in ('boat', 'guest') and guest and not physical and run.destination == 'local',
            'expected a disposable guest for this shell check')


def check_placement(args):
    """Reject physical desktops before startup. guard_target still proves the actual transport."""
    if args.host == 'container':
        require(args.placement == 'native' and args.destination == 'local', REASON)
    else:
        _require_guest(args, args.guest, args.host_profile)


def _desktop():
    try:
        require(Path('/run/systemd/container').read_text().strip() == 'kubernetes'
                and Path('/lab-test/run').is_file() and (RUNTIME / 'lab-ready').is_file()
                and os.environ.get('XDG_RUNTIME_DIR') == str(RUNTIME), REASON)
        # Refuse a host session or socket bound into an otherwise plausible pod.
        for line in Path('/proc/self/mountinfo').read_text().splitlines():
            fields = line.split()
            source, path = fields[3:5]
            if path in ('/run', '/run/user', str(RUNTIME), '/tmp', '/var', '/var/tmp'):
                require(source == '/' and fields[fields.index('-') + 1] == 'tmpfs', REASON)
            require(not path.startswith(('/run/user/1000/bus', '/run/user/1000/wayland-',
                                         '/run/user/1000/dconf', '/tmp/.X11-unix', '/var/tmp/ms')), REASON)
    except (OSError, ValueError, IndexError):
        raise RecipeBlocked(REASON) from None


def _job(run, target, recipe):
    settings = checks_job(run, target, REASON)
    if recipe.name == BURST:
        require(run.desktop == 'kubuntu-kde-wayland' and 'privateSource' not in settings
                and not getattr(run, '_live_admitted', False) and not getattr(run, 'boat_id', None)
                and not any(value and (name.upper().startswith('AWS_') or name.upper() in
                            ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'KUBECONFIG')) for name, value in os.environ.items()),
                'the notification burst needs a dedicated Kubuntu Wayland job without provider or proxy settings')
    if recipe.name in virtual_outputs.RECIPES:
        virtual_outputs.check_job(run, settings)
        needs = ('two-monitors',)
    else:
        needs = NEEDS.get(recipe.name)
    require(needs is not None and recipe.needs == needs and recipe.destinations == ('local',)
            and settings.keys() <= {'profile', 'recipes', 'red', 'resultsId', 'privateSource', 'gpu', 'collectionSeconds'}
            and settings['recipes'] == recipe.name and type(run.red) is bool
            and not getattr(run, 'guest', None) and not target._lock and target.physical.endpoint == 'local', REASON)
    if recipe.name in STORAGE:
        require(run.desktop == 'kubuntu-kde-wayland' and run.package == 'deb' and 'privateSource' not in settings
                and os.environ.get('XDG_SESSION_TYPE') == 'wayland'
                and not getattr(run, '_live_admitted', False) and not getattr(run, 'boat_id', None)
                and not any(value and (name.upper().startswith('AWS_') or name.upper() in
                            ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'KUBECONFIG')) for name, value in os.environ.items()),
                'storage checks need a dedicated Kubuntu Wayland DEB job without provider or proxy settings')
    _desktop()
    target._verify_endpoints()
    root = Path(target.root)
    short = '-hyprland-' in run.desktop
    require(root.parent == (Path('/var/tmp/ms') if short else HOME / 'work/map-suite/s')
            and re.fullmatch('[0-9a-f]{4}' if short else '[0-9a-f]{8}', root.name)
            and root.resolve() == root and target.socket == str(root / 'runtime/putgd/session.sock')
            and HOME.resolve() == HOME and RUNTIME.resolve() == RUNTIME
            and (RUNTIME / 'bus').is_socket() and not (RUNTIME / 'bus').is_symlink()
            and (RUNTIME / 'bus').stat().st_uid == os.getuid(), REASON)
    return recipe.name, run.desktop, run.red, target.root


def reserve(args, target, recipes):
    """After transport verification, before startup. A second driver needs another pod."""
    require(len(recipes) == 1 and args.recipes == recipes[0].name and not args.profiles, REASON)
    reservation = _job(args, target, recipes[0])
    require(not target.started and not target._created_root and not os.path.lexists(target.root), REASON)
    try:
        # Deliberately lives until pod retirement, including after a failed attempt.
        (HOME / '.putgd-shell-check').mkdir(mode=0o700)
    except OSError:
        raise RecipeBlocked(REASON) from None
    target.shell_reservation = reservation


def _private(ctx):
    target = ctx.target
    require(_job(ctx, target, ctx.recipe) == getattr(target, 'shell_reservation', None)
            and target.started and target._created_root and not ctx.profile.get('guest')
            and ctx.profile.get('session') in ('x11', 'wayland')
            and ctx.profile['session'] == ctx.desktop.rsplit('-', 1)[-1], REASON)
    root = Path(target.root)
    for path in (root, root / 'config', root / 'runtime'):
        info = path.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077, REASON)
    config = root / 'config/putgd/config.json'
    sock = Path(target.socket)
    require(config.resolve() == config and config.is_file() and config.stat().st_nlink == 1
            and sock.resolve() == sock and sock.is_socket()
            and config.stat().st_uid == sock.stat().st_uid == os.getuid(), REASON)
    require(ctx.shell('test "$HOME" = /home/lab && test "$PIPEWIRE_RUNTIME_DIR" = /run/user/1000'
                      ' && test "$DBUS_SESSION_BUS_ADDRESS" = ' + BUS +
                      ' && test "$XDG_SESSION_TYPE" = ' + ctx.profile['session'] +
                      ' && test "$XDG_CONFIG_HOME" = ' + str(root / 'config') +
                      ' && test "$XDG_RUNTIME_DIR" = ' + str(root / 'runtime'))['returncode'] == 0, REASON)
    settings = ctx.call('settings.get')
    doc = settings['document']
    require(settings['metadata']['path'] == str(config) and not doc.get('shorteners')
            and all(doc['actions'][name].get('destination') == 'local' and not doc['actions'][name].get('profileId')
                    for name in ('region', 'window', 'desktop', 'clipboard', 'edit')), REASON)
    return doc['profiles']


def before_fixtures(ctx):
    if ctx.host != 'container':
        _require_guest(ctx, ctx.profile.get('guest'), ctx.target.physical)
        return
    require(not hasattr(ctx.target, 'shell_baseline') and _private(ctx) == [], 'expected a fresh profile without accounts')
    ctx.target.shell_baseline = ctx.recipe


def claim(ctx, name):
    require(ctx.recipe.name == name and getattr(ctx.target, 'shell_baseline', None) is ctx.recipe, REASON)
    ctx.target.shell_baseline = None
    return _private(ctx)


@contextmanager
def isolated(ctx, name):
    profiles = claim(ctx, name)
    if name == NOTICES:
        f = ctx.fixture('destinations')
        endpoint = 'http://127.0.0.1:' + str(f.port)
        require(type(f.port) is int and 0 < f.port < 65536
                and f.private is True and f.isolated is True and f.loopback is True and profiles == [f.profile]
                and f.profile['provider'] == 's3' and f.profile['settings']['endpoint'] == endpoint
                and f.profile['settings']['publicUrlBase'] == endpoint + '/surface-fixture'
                and f.profile['credentials']['reference'] == f.keyring.reference, REASON)
    else:
        require(profiles == [], REASON)
    scope = Scope(ctx)
    scope.initialize()
    try:
        yield scope
    finally:
        errors = scope.close()
        ctx.expect(not errors, 'the isolated shell settings are restored' + (': ' + str(errors) if errors else ''))


def _state(proc, start):
    fields = (proc / 'stat').read_text().rsplit(') ', 1)[1].split()
    require(fields[19] == start, 'private resident changed identity')
    return fields[0]


def _wait_state(proc, start, stopped):
    end = time.monotonic() + 3
    while time.monotonic() < end:
        state = _state(proc, start)
        if state in (('T',) if stopped else ('R', 'S', 'D', 'I')):
            return
        time.sleep(.02)
    raise RecipeFailed('private resident did not ' + ('stop' if stopped else 'resume'))


@entry
def _resume(ctx, fd, proc, start):
    with critical(ctx.review, label='resume the private resident'):
        signal.pidfd_send_signal(fd, signal.SIGCONT)
        _wait_state(proc, start, False)


def _verify_resident(scope, peer, proc, start):
    ctx = scope.ctx
    try:
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(ctx.target.run / 'package.json', flags), 'rb') as receipt:
            info = os.fstat(receipt.fileno())
            require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_size <= 1024 * 1024,
                    'expected an owned installation receipt')
            expected = json.loads(receipt.read(1024 * 1024 + 1))['installedBinarySha256']['/usr/bin/putgd']
            require(re.fullmatch('[a-f0-9]{64}', expected), 'invalid installed binary digest')
        with (proc / 'exe').open('rb') as program:
            digest = hashlib.file_digest(program, 'sha256').hexdigest()
        runtime = b'XDG_RUNTIME_DIR=' + os.fsencode(ctx.target.root + '/runtime')
        require(proc.stat().st_uid == os.getuid() and digest == expected and identity(scope) == peer
                and runtime in (proc / 'environ').read_bytes().split(b'\0')
                and _state(proc, start) in ('R', 'S', 'D', 'I'), 'expected the running private resident of this build')
    except (OSError, ValueError, KeyError, TypeError, IndexError):
        raise RecipeBlocked('cannot verify the installed private resident') from None


@contextmanager
def paused(scope):
    """Pin the private socket peer across both signals, even when input or the deadline fails."""
    ctx = scope.ctx
    peer = identity(scope)
    pid, start = peer['pid'], peer['start']
    require(pid > 1 and hasattr(os, 'pidfd_open') and hasattr(signal, 'pidfd_send_signal'),
            'the private resident needs pidfd support')
    proc = Path('/proc') / str(pid)
    try:
        fd = os.pidfd_open(pid)
    except OSError:
        raise RecipeBlocked('cannot pin the private resident') from None
    try:
        _verify_resident(scope, peer, proc, start)
        with armed(ctx.review, label='resume the private resident'):
            try:
                signal.pidfd_send_signal(fd, signal.SIGSTOP)
                _wait_state(proc, start, True)
                yield
            finally:
                _resume(ctx, fd, proc, start)
        ctx.expect(identity(scope) == peer, 'the same private resident resumed')
    finally:
        os.close(fd)


def share_setting(scope, folder, name, source):
    """Replace only a private copy, restoring it even if creating the link fails."""
    link = Path(scope.ctx.target.root) / folder / name
    saved = Path(scope.root) / (folder + '-' + name)
    require(source.resolve() == source and not link.is_symlink() and not os.path.lexists(saved),
            'unexpected link or backup in the shell settings')
    original = link.lstat() if link.exists() else None

    def restore():
        if link.is_symlink() and link.readlink() == source:
            link.unlink()
        if original and saved.exists():
            require(not os.path.lexists(link) and os.path.samestat(saved.lstat(), original),
                    'private shell setting was replaced')
            saved.rename(link)
        scope.ctx.expect(os.path.samestat(link.lstat(), original) if original else not os.path.lexists(link),
                         'the private copy of ' + name + ' is restored')

    scope.defer('private ' + name, restore, priority=20)
    if original:
        link.rename(saved)
    link.symlink_to(source)


def kwin_backup(scope, refresh):
    """Keep absence distinct from an empty file. Never write through a link."""
    path = HOME / '.config/kwinrc'

    def read():
        require(path.resolve() == path and not path.is_symlink(), 'indirect KWin configuration')
        if not path.exists():
            return None
        info = path.stat()
        require(path.is_file() and info.st_nlink == 1 and info.st_uid == os.getuid(), 'unexpected KWin configuration')
        return path.read_bytes(), stat.S_IMODE(info.st_mode)

    before = read()

    def restore():
        if read() != before:
            if before is None:
                path.unlink()
            else:
                saved = Path(scope.root) / 'original-kwinrc'
                with saved.open('xb') as output:
                    output.write(before[0])
                saved.chmod(before[1])
                saved.replace(path)
        refresh()
        scope.ctx.expect(read() == before, 'the original KWin configuration is restored')

    scope.defer('desktop window buttons', restore, priority=10)
    share_setting(scope, 'config', 'kwinrc', path)
