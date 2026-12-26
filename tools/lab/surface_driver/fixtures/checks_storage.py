"""Check pre-existing, dedicated pod storage. Never mount a filesystem or write filler."""
import os
from pathlib import Path
import stat

from ..api import RecipeBlocked
from . import shell_checks
from .base import Fixture
from .checks_keyring import require

MIB = 1 << 20
RESERVE = 1024 * MIB
MINIMUM = 192 * MIB
ROOT = Path('/putgd-quota')
SIZE = 16 * MIB
MISSING = 'expected a fresh 16 MiB memory emptyDir mounted only at /putgd-quota for this check'
# Ordinary video storage is a separate prerequisite. Never run the video workload
# on the pressure fixture, the root filesystem or the desktop's shared memory.
MEDIA = Path('/putgd-media')
MEDIA_SIZE = 1792 * MIB
NO_MEDIA = 'the real video needs dedicated, bounded media storage unavailable in ordinary checks pods'


def check_mount(lines, device, fs, root, size, reason):
    """Reject the root, bind subtrees, device aliases, propagation and nested mounts."""
    rows = [line.split() for line in lines]
    matches = [row for row in rows if row[4] == str(root)]
    require(len(matches) == 1, reason)
    row = matches[0]
    require(row[2] == device and row[3] == '/' and 'rw' in row[5].split(',')
            and row[6:9] == ['-', 'tmpfs', 'tmpfs']
            and sum(other[2] == device for other in rows) == 1
            and not any(other[4].startswith(str(root) + '/') for other in rows)
            and fs.f_blocks * fs.f_frsize == size and fs.f_bavail == fs.f_blocks, reason)


def private_directory(root, size, reason):
    try:
        info = root.lstat()
        require(stat.S_ISDIR(info.st_mode) and root.resolve(strict=True) == root
                and info.st_uid == 0 and info.st_dev != Path('/').stat().st_dev, reason)
        check_mount(Path('/proc/self/mountinfo').read_text().splitlines(),
                    f'{os.major(info.st_dev)}:{os.minor(info.st_dev)}', os.statvfs(root), root, size, reason)
        require(not any(root.iterdir()), reason)
        # One use, even on interruption. Pod retirement drops the whole memory volume.
        data = root / 'data'
        data.mkdir(mode=0o700)
        made = data.lstat()
        require(stat.S_ISDIR(made.st_mode) and made.st_dev == info.st_dev
                and made.st_uid == os.getuid() and stat.S_IMODE(made.st_mode) == 0o700, reason)
        return data
    except (OSError, ValueError, IndexError):
        raise RecipeBlocked(reason) from None


def authorized(ctx, name):
    require(ctx.host == 'container' and ctx.placement == 'native' and ctx.destination == 'local'
            and ctx.desktop == 'kubuntu-kde-wayland' and ctx.recipe.name == name
            and getattr(ctx.target, 'shell_reservation', None) == (name, ctx.desktop, ctx.red, ctx.target.root),
            'this storage check needs its own verified Kubuntu Wayland pod')


def verify_resident(scope):
    """After relaunch, bind the private socket peer to the installation and original build."""
    peer = shell_checks.identity(scope)
    shell_checks._verify_resident(scope, peer, Path('/proc') / str(peer['pid']), peer['start'])
    ctx = scope.ctx
    snapshot = ctx.wait(lambda: (s if (s := ctx.call('ui.snapshot')).get('operationsReady') else None),
                        'the private journal is ready', timeout=30)
    build = snapshot['build']
    require(build == ctx.environment['observed_build'] and build.get('dirty') is False
            and build['gitCommit'] == ctx.environment['build'], 'the private resident changed builds')


def media(scope):
    ctx = scope.ctx
    require(ctx.host == 'container' and shell_checks.claim(ctx, shell_checks.ESTIMATE) == [], NO_MEDIA)
    data = private_directory(MEDIA, MEDIA_SIZE, NO_MEDIA)
    # The normal fixture saves a second copy of the MKV in the session root.
    scope.restart({'XDG_DATA_HOME': str(data), 'PUTGD_RECORD_KEEP_WORKING': ''})
    verify_resident(scope)
    disk = ctx.call('settings.get')['effectiveLimits']['disk']
    require(ctx.call('diagnostics')['locations']['data']['path'] == str(data / 'putgd')
            and disk['totalBytes'] == MEDIA_SIZE and disk['reserveBytes'] == RESERVE
            and disk['availableBytes'] >= 3 * 248 * MIB, NO_MEDIA)


def quota(scope):
    ctx = scope.ctx
    require(ctx.host == 'container' and ctx.recipe.name in (shell_checks.IMPORT, shell_checks.RECORD)
            and shell_checks.claim(ctx, ctx.recipe.name) == [], MISSING)
    data = private_directory(ROOT, SIZE, MISSING)
    ctx.fixture('app-profile')
    before = ctx.call('settings.get')['effectiveLimits']['disk']
    require(before['availableBytes'] > MINIMUM and before['totalBytes'] > RESERVE, 'no room for a control operation')

    def constrain():
        scope.restart({'XDG_DATA_HOME': str(data)})
        verify_resident(scope)
        location = ctx.call('diagnostics')['locations']['data']['path']
        disk = ctx.call('settings.get')['effectiveLimits']['disk']
        require(location == str(data / 'putgd') and disk['totalBytes'] == SIZE
                and disk['reserveBytes'] == RESERVE and disk['reservedBytes'] == disk['availableBytes'] == 0
                and SIZE // 2 < disk['freeBytes'] <= SIZE, 'the private resident did not switch to the tiny volume')
        ctx.note('Available bytes before changing storage: %d. Private storage: %d bytes, %d free, reserve %d.'
                 % (before['availableBytes'], SIZE, disk['freeBytes'], RESERVE))

    return Fixture(constrain=constrain)
