"""Private container fixture for a pair of independently pinned releases."""
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import socket
import stat
import struct
import threading

from tools.lab import desktop_lock
from ..api import RecipeBlocked
from . import checks_keyring, update_server


def require(ok, reason):
    if not ok:
        raise RecipeBlocked(reason, issue=682)


def guard(ctx):
    """Only the driver and its own target sharing a disposable checks pod."""
    target = ctx.target
    require(ctx.desktop == 'kubuntu-kde-wayland' and ctx.host == 'container' and ctx.placement == target.placement == 'native'
            and ctx.package == 'appimage' and ctx.destination == 'local' and not ctx.red
            and target.physical and target.physical.config.get('transport') == 'local'
            and target.physical.config.get('host') == '127.0.0.1' and target._created_root
            and desktop_lock.in_container() and os.getuid() == os.geteuid() == 1000
            and not os.path.lexists('/var/run/secrets/kubernetes.io/serviceaccount'),
            'Expected a private local AppImage checks container')
    checks_keyring.check_mounts(Path('/proc/self/mountinfo').read_text().splitlines())
    job = json.loads(Path('/lab-test/settings.json').read_text())
    require(job.get('recipes') == ctx.recipe.name and job.get('profile') == ctx.desktop
            and job.get('red') is False and not job.get('privateSource')
            and Path(checks_keyring.MARK).read_text().strip() == os.uname().nodename,
            'Use a dedicated checks job with the published baseline and its catalog')
    require(Path('/dev/fuse').is_char_device() and not shutil.which('appimageupdatetool'),
            'Expected FUSE and the built-in updater alone')


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def regular(path):
    info = path.lstat()
    require(path.resolve(strict=True) == path and stat.S_ISREG(info.st_mode)
            and info.st_uid == os.getuid() and info.st_size > 0,
            'Expected a nonempty owned regular file without symlinks')
    return info


def identity(item, channel):
    build = item['build']
    version = build['version']
    base = version.removesuffix('-nightly')
    require(channel in ('stable', 'nightly') and version == base + ('-nightly' if channel == 'nightly' else '')
            and re.fullmatch(r'(?:2[6-9]|[3-9]\d)\.[1-9]\d{2,3}\.[1-9]\d{0,8}', base, re.ASCII)
            and item['tag'] == 'v' + version, 'Expected matching release tag and channel')
    year, day, count = map(int, base.split('.'))
    datetime.date(2000 + year, day // 100, day % 100)
    require(build['dirty'] is False and build['sourceProvenance'] == 'git'
            and build['schemaVersion'] == 1 and build['baseVersion'] == base
            and build['packageVersion'] == version.replace('-nightly', '~nightly')
            and build['commitCount'] == count
            and all(re.fullmatch('[0-9a-f]{40}', build[k]) for k in ('gitCommit', 'gitTree')),
            'Expected an exact clean release build')
    return year, day, count


def stage(options, observed, source, root):
    """The profile pins the manifest independently. Never execute a bundle-supplied path."""
    path = Path(options['bundle'])
    regular(path)
    raw = path.read_bytes()
    require(hashlib.sha256(raw).hexdigest() == options['bundleSha256'], 'Wrong release bundle pin')
    doc = json.loads(raw)
    old = doc['current']
    new, = doc['releases']
    channel = new['channel']
    require(identity(old, channel) < identity(new, channel) and old['build'] == observed
            and old['build']['gitCommit'] != new['build']['gitCommit']
            and new['version'] == new['build']['version'], 'Expected the running build and a newer release')
    require(old['path'] == str(source) and source.name == f"putgd-{observed['version']}-x86_64.AppImage",
            'The bundle baseline must be the verified suite AppImage')
    regular(source)
    name = f"putgd-{new['version']}-x86_64.AppImage"
    assets = {a['name']: a for a in new['assets']}
    require(len(assets) == len(new['assets']) and set(assets) == {
        name, name + '.zsync', 'SHA256SUMS', 'SHA256SUMS.minisig'}, 'Expected exactly the signed AppImage release files')
    require(old['sha256'] != assets[name]['sha256'], 'Expected two different AppImages')
    folder = root / 'applications'
    folder.mkdir(mode=0o700)
    image = folder / 'put.gd.AppImage'
    shutil.copyfile(source, image)
    require(digest(image) == old['sha256'], 'Baseline AppImage digest mismatch')
    image.chmod(0o700)
    files = root / 'release'
    files.mkdir(mode=0o700)
    for filename, item in assets.items():
        original = path.parent / new['tag'] / filename
        require(item['path'] == str(original), 'Asset path must be inside its release folder')
        regular(original)
        copy = files / filename
        shutil.copyfile(original, copy)
        require(digest(copy) == item['sha256'], 'Release asset digest mismatch')
    sums = (files / 'SHA256SUMS').read_text().splitlines()
    for filename in (name, name + '.zsync'):
        listed = [line[:64] for line in sums if re.fullmatch(r'[0-9a-f]{64} [ *]' + re.escape(filename), line)]
        require(listed == [assets[filename]['sha256']], 'Missing, ambiguous or mismatched checksum')
    # Only the production installer authenticates these bytes with its compiled channel key.
    asset = dict(name=name, sha256=assets[name]['sha256'], size=(files / name).stat().st_size,
                 url=f"https://github.com/putgd/put.gd-desktop/releases/download/{new['tag']}/{name}")
    feed = dict(schema=1, channel=channel, release=dict(version=new['version'], tag=new['tag'], assets=dict(appimage=asset)))
    (files / (channel + '.json')).write_text(json.dumps(feed))
    return image, files, feed, old, new


def ranges(header, size):
    """Only the explicit, ordered byte ranges used by the production zsync client."""
    if not header or not re.fullmatch(r'bytes=[0-9]{1,20}-[0-9]{1,20}(?:, *[0-9]{1,20}-[0-9]{1,20}){0,31}', header):
        return []
    parts = []
    for pair in header[6:].split(','):
        start, end = map(int, pair.split('-'))
        if not 0 <= start <= end < size or parts and start <= parts[-1][1]:
            return []
        parts.append((start, end))
    return parts


class Handler(update_server.Handler):
    """Same loopback fixture, with a closed set of routes and bounded streaming."""
    def unsupported(self):
        with self.server.lock:
            self.server.ledger.append(('other', False, 405))
        self.reply(405, b'')

    do_HEAD = do_POST = do_PUT = do_DELETE = unsupported

    def do_GET(self):
        server = self.server
        file = server.routes.get(self.path)
        if file is None:
            return self.reply(404, b'')
        size = file.stat().st_size
        partial = 'Range' in self.headers
        parts = ranges(self.headers.get('Range'), size)
        if partial and (file != server.image or not parts):
            return self.reply(416, b'')
        status = 206 if partial and not server.whole else 200
        if file.name == 'SHA256SUMS':
            # Hold a real request while Settings draws the progress row.
            server.checking.set()
            if not server.resume.wait(35):
                status = 503
        with server.lock:
            server.ledger.append((file.name, partial, status))
        if status == 503:
            return self.reply(status, b'')
        self.send_response(status)
        multi = status == 206 and len(parts) > 1
        if status == 200:
            parts = [(0, size - 1)]
        elif multi:
            self.send_header('Content-Type', 'multipart/byteranges; boundary=putgd-range')
        else:
            self.send_header('Content-Range', 'bytes %d-%d/%d' % (*parts[0], size))
        headers = [(f'--putgd-range\r\nContent-Range: bytes {a}-{b}/{size}\r\n\r\n'.encode() if multi else b'')
                   for a, b in parts]
        tail = b'--putgd-range--\r\n' if multi else b''
        length = sum(len(h) + b - a + 1 + (2 if multi else 0) for h, (a, b) in zip(headers, parts))
        self.send_header('Content-Length', str(length + len(tail)))
        self.end_headers()
        try:
            with file.open('rb') as src:
                for header, (a, b) in zip(headers, parts):
                    self.wfile.write(header)
                    src.seek(a)
                    remaining = b - a + 1
                    while remaining:
                        chunk = src.read(min(remaining, 256 * 1024))
                        if not chunk:
                            return
                        self.wfile.write(chunk)
                        remaining -= len(chunk)
                    if multi:
                        self.wfile.write(b'\r\n')
                self.wfile.write(tail)
        except (BrokenPipeError, ConnectionResetError):
            pass  # The updater cancels a refused Range request before retrying.


class Mirror(update_server.Server):
    def __init__(self, files, feed, whole):
        name = feed['release']['assets']['appimage']['name']
        tag = feed['release']['tag']
        channel = feed['channel'] + '.json'
        self.image, self.whole = files / name, whole
        self.routes = {'/' + channel: files / channel, f'/release/{tag}/SHA256SUMS': files / 'SHA256SUMS'}
        for asset in (name, name + '.zsync', 'SHA256SUMS.minisig'):
            self.routes[f'/mirror/{tag}/{asset}'] = files / asset
        self.checking, self.resume = threading.Event(), threading.Event()
        super().__init__(files)
        self.RequestHandlerClass = Handler

    def start(self, scope):
        thread = threading.Thread(target=self.serve_forever, daemon=True)
        def stop():
            self.resume.set()
            if thread.is_alive():
                self.shutdown()
                thread.join(5)
            self.server_close()
        scope.defer('release mirror', stop, priority=-550)
        thread.start()
        url = 'http://127.0.0.1:%d/' % self.server_port
        return dict(PUTGD_UPDATE_FEED_URL=url, PUTGD_UPDATE_RELEASE_URL=url + 'release',
                    PUTGD_UPDATE_MIRROR_URL=url + 'mirror')


def image_state(image):
    info = regular(image)
    return dict(sha256=digest(image), mode=stat.S_IMODE(info.st_mode), uid=info.st_uid,
                gid=info.st_gid, inode=[info.st_dev, info.st_ino])


def mounts():
    rows = [line.split() for line in Path('/proc/self/mountinfo').read_text().splitlines()]
    return [(r[4], r[0], r[r.index('-') + 1]) for r in rows if '/.mount_' in r[4]]


def peer_pid(path):
    with socket.socket(socket.AF_UNIX) as peer:
        peer.settimeout(1)
        peer.connect(path)
        pid, uid, _ = struct.unpack('3i', peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        require(pid > 1 and uid == os.getuid(), 'Wrong private socket owner')
        return pid


def processes(mount, inode):
    runtimes, residents, helpers = [], [], []
    for proc in Path('/proc').glob('[0-9]*'):
        try:
            if proc.stat().st_uid != os.getuid():
                continue
            exe = proc / 'exe'
            name = os.readlink(exe)
            info = exe.stat()
            if [info.st_dev, info.st_ino] == inode:
                runtimes.append(int(proc.name))
            if name == mount + '/usr/bin/putgd':
                residents.append(int(proc.name))
            elif name.startswith(mount + '/'):
                helpers.append(int(proc.name))
        except (FileNotFoundError, ProcessLookupError):
            continue
        except PermissionError:
            # An unreadable process with an AppImage or resident name leaves uniqueness unknown.
            if (proc / 'comm').read_text().strip().startswith(('putgd', 'put.gd', '.mount_')):
                raise
    return runtimes, residents, helpers


def witness(ctx, image, env, disk, expected):
    """Bind the socket to the mounted resident and the runtime to the file on disk."""
    mounted = mounts()
    require(len(mounted) == 1 and mounted[0][2].split('.')[0] == 'fuse', 'Expected one real AppImage FUSE mount')
    mount, mid, kind = mounted[0]
    pid = peer_pid(ctx.target.socket)
    proc = Path('/proc') / str(pid)
    values = dict(v.split(b'=', 1) for v in (proc / 'environ').read_bytes().split(b'\0') if b'=' in v)
    wanted = dict(env, APPIMAGE=str(image), APPDIR=mount, XDG_RUNTIME_DIR=ctx.target.root + '/runtime')
    require(all(values.get(k.encode()) == v.encode() for k, v in wanted.items())
            and b'APPIMAGE_EXTRACT_AND_RUN' not in values, 'Wrong AppImage, mount, private session or loopback endpoints')
    runtimes, residents, helpers = processes(mount, disk['inode'])
    require(len(runtimes) == 1 and residents == [pid], 'Expected one matching runtime and resident')
    fd = os.readlink(proc / 'fd/1023')
    require(fd == mount and os.path.samefile(proc / 'exe', Path(mount) / 'usr/bin/putgd'),
            'Missing inherited mount descriptor or wrong resident executable')
    build = ctx.call('ui.snapshot')['build']
    ctx.expect(build == expected and peer_pid(ctx.target.socket) == pid, 'The mounted resident reports the exact release build')
    return dict(pid=pid, runtime=runtimes[0], helpers=helpers, mount=mount, mountId=mid, kind=kind, fd1023=fd,
                residentSha256=digest(proc / 'exe'), build=build, **disk)


def prepare(ctx, whole):
    options = ctx.profile.get('updates') or {}
    require(options.get('bundle') and options.get('bundleSha256'),
            'Stage the signed release pair and pin updates.bundle and updates.bundleSha256')
    try:
        guard(ctx)
        baseline = ctx.call('update.status')
        require(baseline['build']['packageTarget'] == 'appimage' and baseline['install']['image']
                and baseline['supported'] and not baseline['install']['restartRequired'],
                'Expected a supported release running from the original AppImage')
        observed = ctx.environment['observed_build']
        require(observed['gitCommit'] == ctx.environment['build'], 'Expected the full baseline commit')
        source = Path(baseline['install']['image'])
        profile = ctx.fixture('app-profile')
        scope = ctx._fixture_manager.scope
        root = Path(profile.root)
        image, files, feed, old, new = stage(options, observed, source, root)
        require(baseline['channel'] == baseline['build']['channel'] == feed['channel'],
                'The release channel must match the running AppImage')
        state = root / 'update-state'
        state.mkdir(mode=0o700)
        mirror = Mirror(files, feed, whole)
        env = dict(mirror.start(scope), XDG_STATE_HOME=str(state))
        original = ctx.target.app_executable
        # app-profile already registered the environment restart at -500.
        scope.defer('original AppImage launcher', lambda: setattr(ctx.target, 'app_executable', original), priority=-450)
        ctx.target.app_executable = str(image)
        scope.restart(env)
        disk = image_state(image)
        require(disk['sha256'] == old['sha256'] and disk['mode'] == 0o700 and image.stat().st_nlink == 1,
                'The disposable AppImage must be an independent copy of the baseline')
        before = witness(ctx, image, env, disk, observed)
        def originals():
            require(digest(source) == old['sha256'] and all(digest(Path(a['path'])) == a['sha256'] for a in new['assets']),
                    'The original release inputs changed')
        scope.defer('original AppImage inputs', originals, priority=-560)
        return mirror, image, env, feed, before, new['build']
    except (OSError, KeyError, TypeError, ValueError, IndexError, AttributeError):
        raise RecipeBlocked('Cannot verify the staged release pair, isolated pod or mounted baseline', issue=682) from None
