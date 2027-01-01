r"""Private, headless check of an update from the current stable. Run once as root in a fresh lab pod.

Use Debian 13 (deb), Fedora 44 or 45 (rpm), Omarchy (pacman) or Ubuntu (appimage).
Use an amd64 lab desktop image with cached dependencies, no volumes,
no host namespaces, no service account token, RuntimeDefault seccomp, Never
restart and a deadline. Use generateName pkg-life-, command ["/bin/sleep",
"1800"] and Downward API env POD_UID, POD_NAMESPACE, NODE_NAME from metadata.uid,
metadata.namespace and spec.nodeName. Stage both preverified files in the pod.

python3 -IB package_lifecycle.py deb --stable FILE SHA256 VERSION COMMIT \
    --nightly FILE SHA256 VERSION-nightly COMMIT

For a stable candidate, give --candidate FILE SHA256 VERSION COMMIT in place of
--nightly.

Keep stdout private. Discard the whole pod on success or failure. This covers
local package transactions and manual AppImage replacement, without testing
repository discovery, the updater, FUSE, a desktop login or release readiness.
"""
import argparse
from contextlib import closing
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import struct
import subprocess
import tempfile
import time
import zlib


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def guard():
    env = os.environ
    uid = env.get('POD_UID', '')
    require(os.geteuid() == 0 and env.get('POD_NAMESPACE') == 'runs'
            and env.get('NODE_NAME') in ('lab66', 'lab71', 'lab74')
            and re.fullmatch(r'[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}', uid)
            and re.fullmatch(r'pkg-life-[a-z0-9-]+', os.uname().nodename)
            and Path('/etc/lab/session.env').is_file()
            and Path('/etc/hosts').read_text().startswith('# Kubernetes-managed hosts file.\n')
            and not os.path.lexists('/var/run/secrets/kubernetes.io/serviceaccount')
            and Path('/proc/1/cmdline').read_bytes() == b'/bin/sleep\x001800\x00',
            'expected a disposable, tokenless lifecycle pod in lab/runs')
    status = dict(line.split(':', 1) for line in Path('/proc/self/status').read_text().splitlines())
    require(int(status['Seccomp']) == 2 and not int(status['CapEff'], 16) & (1 << 21),
            'expected a sandboxed container without CAP_SYS_ADMIN')
    mounts = Path('/proc/self/mountinfo').read_text().splitlines()
    require(any(line.split()[4] == '/' and ' - overlay ' in line for line in mounts)
            and any(line.split()[3].endswith(f'/kubelet/pods/{uid}/etc-hosts')
                    and line.split()[4] == '/etc/hosts' for line in mounts),
            'expected a disposable pod filesystem')
    for line in mounts:
        path = line.split()[4]
        require(path in ('/', '/dev', '/dev/pts', '/dev/shm', '/dev/mqueue', '/dev/termination-log',
                         '/etc/hostname', '/etc/hosts', '/etc/resolv.conf', '/sys', '/proc')
                or path.startswith(('/proc/', '/sys/')), 'unexpected volume mount')


def sha(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


@dataclass(frozen=True)
class Build:
    path: Path
    digest: str
    version: str
    commit: str

    def check(self, identity):
        require(identity['version'] == self.version and identity['gitCommit'] == self.commit
                and identity['dirty'] is False, 'unexpected runtime build')


def stage(kind, directory, stable, new, phase='nightly'):
    suffix = dict(deb='.deb', rpm='.rpm', pacman='.pkg.tar.zst', appimage='.AppImage')[kind]
    builds = []
    for phase, (name, digest, version, commit) in [('stable', stable), (phase, new)]:
        source = Path(name)
        require(source.is_file() and not source.is_symlink() and source.name.endswith(suffix)
                and re.fullmatch('[0-9a-f]{64}', digest) and re.fullmatch('[0-9a-f]{40}', commit)
                and re.fullmatch(r'[0-9]{2}\.[0-9]{3,4}\.[0-9]+' + ('-nightly' if phase == 'nightly' else ''), version),
                f'invalid {phase} package input')
        path = directory / (phase + suffix)
        shutil.copyfile(source, path)
        path.chmod(0o644)
        require(path.stat().st_size and sha(path) == digest, f'{phase} checksum mismatch')
        builds.append(Build(path, digest, version, commit))
    old, new = builds
    require(old.commit != new.commit and old.digest != new.digest
            and tuple(map(int, old.version.split('.'))) < tuple(map(int, new.version.split('-')[0].split('.'))),
            'expected a newer build')
    return builds


APP = Path('/usr/bin/putgd')
CLI = Path('/usr/bin/putgd-cli')
REPOS = dict(deb='/etc/apt/sources.list.d/putgd.sources', rpm='/etc/yum.repos.d/putgd.repo')
LIST = dict(deb=['dpkg-query', '-W', '-f=${Package} ${Version} ${Architecture} ${db:Status-Status}\\n'],
            rpm=['rpm', '-qa', '--qf', '%{NAME} %{VERSION}-%{RELEASE} %{ARCH}\\n'],
            pacman=['pacman', '-Q'])
FILES = dict(deb=['dpkg-query', '-L'], rpm=['rpm', '-ql'], pacman=['pacman', '-Qlq'])


def manager(*args):
    guard()
    return subprocess.check_output(args, text=True, timeout=300, stdin=subprocess.DEVNULL,
                                   env=dict(PATH='/usr/sbin:/usr/bin:/sbin:/bin', LC_ALL='C',
                                            DEBIAN_FRONTEND='noninteractive', HOME='/root'))


def registration(kind, version=None):
    # A failed query must never count as a successful uninstall.
    packages = manager(*LIST[kind]).splitlines()
    require(packages, 'empty package database')
    rows = [row for row in packages if row.startswith('putgd ')]
    if version is None:
        require(not rows, 'package still registered')
        return
    native = version.replace('-nightly', '~nightly')
    dist = manager('rpm', '-E', '%{?dist}').strip() if kind == 'rpm' else ''
    require(kind != 'rpm' or dist in ('.fc44', '.fc45'), 'unexpected Fedora release')
    expected = dict(deb=f'putgd {native} amd64 installed',
                    rpm=f'putgd {native}-1{dist} x86_64',
                    pacman='putgd ' + version.replace('-nightly', 'nightly') + '-1')
    require(rows == [expected[kind]], 'unexpected installed package identity')


def absent(paths):
    for path in paths:
        require(not os.path.lexists(path), f'unexpected file or symlink at {path}')


def install(kind, build, upgrade):
    guard()
    if kind == 'deb':
        # --no-download also blocks local .deb files. Expose only local APT methods.
        methods = build.path.parent / 'methods'
        if not upgrade:
            methods.mkdir()
            for name in ('file', 'copy', 'store'):
                (methods / name).symlink_to('/usr/lib/apt/methods/' + name)
        manager('apt-get', '-y', '-o', f'Dir::Bin::Methods={methods}/',
                '--no-install-recommends', 'install', build.path)
    elif kind == 'rpm':
        manager('dnf', '-y', '--cacheonly', '--setopt=install_weak_deps=False',
                'upgrade' if upgrade else 'install', build.path)
    else:
        # Keep the lab image's dependency cache and signature policy. Disable all transfers.
        conf = build.path.parent / 'pacman.conf'
        text = Path('/etc/pacman.conf').read_text()
        require(text.count('[options]') == 1 and 'XferCommand' not in text, 'unexpected pacman config')
        conf.write_text(text.replace('[options]', '[options]\nXferCommand = /usr/bin/false %u %o'))
        manager('pacman', '--config', conf, '--noconfirm', '-U', build.path)
    registration(kind, build.version)
    files = {Path(p) for p in manager(*FILES[kind], 'putgd').splitlines()}
    require({APP, CLI} <= files and all(p.is_absolute() for p in files), 'invalid package inventory')
    return {p for p in files if p.is_symlink() or p.is_file()}


def remove(kind):
    if kind == 'deb':
        manager('apt-get', '-y', '--no-download', 'remove', 'putgd')
        absent([APP, CLI])
        manager('apt-get', '-y', '--no-download', 'purge', 'putgd')
    elif kind == 'rpm':
        manager('dnf', '-y', '--disablerepo=*', '--setopt=clean_requirements_on_remove=False',
                'remove', 'putgd')
    else:
        manager('pacman', '--noconfirm', '-R', 'putgd')
    registration(kind)


def configuration(home):
    local = dict(destination='local', profileId=None)
    actions = {name: dict(local, shortcut='') for name in
               'region window desktop clipboard edit monitor scroll'.split()}
    for name in ('record repeat text copyimage scrolledit shorten uploadfiles uploadencrypted '
                 'regionencrypted album albumimages').split():
        actions[name] = dict(shortcut='')
    stamp = '-{yyyy}-{MM}-{dd}-{HH}-{mm}-{ss}.{ext}'
    return dict(schemaVersion=1, profiles=[], actions=actions, captureDefaults=dict(local, publicationMode='default'),
                archive=dict(keepUploads=True, root=str(home / 'archive'),
                             folders=dict.fromkeys(('images', 'videos', 'text', 'other'))),
                naming=dict(mode='original', collisionPolicy='rename', fileTemplate='{name}.{ext}',
                            captureTemplate='Screen-Capture' + stamp, imageTemplate='Image' + stamp,
                            recordingTemplate='Screen-Recording' + stamp, textTemplate='Text' + stamp),
                limits=dict(maxFiles=100, pendingOperations=8, concurrentUploads=3, maxFileBytes='auto',
                            maxBatchBytes='auto', pendingArtifactBytes='auto', pendingImageBytes=67108864,
                            recordingAnimationSeconds=60, recordingAnimationEdge=1280,
                            clipboardTextBytes=16777216, imagePixels=100000000, imageBytes=536870912),
                retention=dict(failedArtifactDays=7, recentActivityLimit=100,
                               previewCacheBytes=1073741824, historyRetentionDays=None),
                preferences=dict(scrollCaptureMaxHeight=30000, scrollCaptureFromTop=False,
                                 appearance=dict(theme='dark'), updates=dict(check=False, versionCount=False),
                                 unlockCredentialsAtStartup=False, launchAtLogin=True,
                                 notifications=False, uploadClipboardBehavior='each_link'))


def png(rgb):
    def chunk(kind, data):
        return struct.pack('!I', len(data)) + kind + data + struct.pack('!I', zlib.crc32(kind + data))

    pixels = (b'\0' + bytes(rgb) * 64) * 64
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('!IIBBBBB', 64, 64, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(pixels)) + chunk(b'IEND', b''))


START_LIMIT = 15  # seconds


def until(read, description):
    deadline = time.monotonic() + 35
    while time.monotonic() < deadline:
        try:
            if result := read():
                return result
        except subprocess.CalledProcessError:
            pass
        time.sleep(0.3)
    raise RuntimeError(f'timed out waiting for {description}')


def starting(output):
    """Whether this answer only says that put.gd is still starting."""
    try:
        return json.loads(output)['error']['code'] == 'initializing'
    except (ValueError, KeyError, TypeError):
        return False


def user_dir(path):
    path.mkdir(mode=0o700)
    os.chown(path, 1000, 1000)
    return path


class Profile:
    def __init__(self, home, portable):
        self.home = home
        self.data = home / '.local/share/putgd'
        self.config = home / '.config/putgd/config.json'
        self.login = self.data / 'login/start.sh'
        self.entry = home / '.config/autostart/putgd.desktop'
        self.app = home / 'Applications/putgd.AppImage' if portable else APP
        self.cli = [CLI]
        self.waited = []
        self.env = dict(PATH='/usr/bin:/bin', HOME=str(home), XDG_RUNTIME_DIR=str(home / 'run'),
                        QT_QPA_PLATFORM='offscreen', PUTGD_VERSION_COUNT='0')
        self.user = dict(user=1000, group=1000, extra_groups=[], stdin=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, cwd=home, env=self.env)

    def prepare(self):
        require(len(os.fsencode(self.home / 'run/putgd/session.sock')) <= 107, 'socket path too long')
        for path in (self.home, self.home / 'run', self.config.parent.parent, self.config.parent):
            user_dir(path)
        self.config.write_text(json.dumps(configuration(self.home)) + '\n')
        os.chown(self.config, 1000, 1000)
        for index, rgb in enumerate(((28, 95, 142), (211, 76, 19))):
            image = self.home / f'{index}.png'
            image.write_bytes(png(rgb))
            os.chown(image, 1000, 1000)

    def replace_image(self, build):
        temp = self.app.with_suffix('.new')
        subprocess.run(['/usr/bin/install', '-D', '-m', '700', build.path, temp],
                       **self.user, check=True, timeout=30)
        subprocess.run(['/usr/bin/mv', '-T', temp, self.app], **self.user, check=True, timeout=10)
        require(sha(self.app) == build.digest, 'installed image mismatch')
        self.env['APPIMAGE_EXTRACT_AND_RUN'] = '1'
        folder = user_dir(self.home / build.version)
        subprocess.run([self.app, '--appimage-extract'], **dict(self.user, cwd=folder),
                       stdout=subprocess.DEVNULL, check=True, timeout=90)
        root = folder / 'squashfs-root'
        self.cli = ['/usr/bin/env', f'APPDIR={root}', f'APPIMAGE={self.app}', root / 'AppRun', '--cli']

    def call(self, method, **params):
        # Right after its start put.gd refuses with "initializing" until it has read its history. Any other refusal counts at once.
        # The limit covers the whole call, and until() doesn't try again after it.
        begun = time.monotonic()
        refused = False
        while True:
            left = begun + START_LIMIT - time.monotonic()
            try:
                output = subprocess.check_output([*self.cli, method, json.dumps(params)], timeout=left, **self.user)
                break
            except subprocess.CalledProcessError as error:
                if not starting(error.output):
                    raise
            refused = True
            require(time.monotonic() + 0.3 < begun + START_LIMIT, f'put.gd was still starting after {START_LIMIT} s: {method}')
            time.sleep(0.3)
        if refused:
            self.waited.append({'method': method, 'seconds': round(time.monotonic() - begun, 1)})
        body = json.loads(output)
        require(body['ok'] is True, f'{method} failed')
        return body['result']

    def seed(self, index):
        op = self.call('editor.open', source='file', path=str(self.home / f'{index}.png'))['operationId']
        until(lambda: self.call('editor.inspect', id=op), 'editor')
        require(self.call('editor.submit', id=op)['submitted'] is True, 'editor refused input')

        def finished():
            state = self.call('operation.inspect', id=op)['state']
            return state if state in ('completed', 'failed', 'partial', 'cancelled') else None

        require(until(finished, 'local save') == 'completed', 'local save failed')

    def history(self, seed):
        page = self.call('history.list', limit=100)
        require(page['total'] == len(page['records']) == 2, 'expected two history entries')
        rows = {}
        for record in page['records']:
            key = record['id']
            require(key and key not in rows and record['uploadStatus'] == 'local_only'
                    and record['local']['status'] == 'saved'
                    and (record.get('receipt') or {}).get('directUrl') in (None, ''),
                    'invalid local history entry')
            path = Path(record['local']['path'])
            reply = self.call('history.preview', id=key)
            require(seed or reply['state'] == 'ready', 'upgrade required a new preview')
            preview = Path(reply['previewPath'])
            for file, root in [(path, self.home / 'archive'), (preview, self.data / 'previews')]:
                require(file.resolve() == file and file.is_relative_to(root) and file.is_file(),
                        'file outside synthetic profile or missing')
            require(sha(path) == record['sha256'], 'archived bytes differ from history')
            rows[key] = (str(path), record['sha256'], str(preview), sha(preview))
        require(len({row[1] for row in rows.values()}) == len({row[3] for row in rows.values()}) == 2,
                'expected two distinct archives and previews')
        return sha(self.config), rows

    def managed(self):
        target = self.app if self.app != APP else '/usr/bin/putgd-launcher'
        script = self.login.read_text().splitlines()
        require('# X-putgd-Managed=true' in script and f"configured='{target}'" in script
                and 'X-putgd-Managed=true' in self.entry.read_text().splitlines(),
                'wrong managed startup files')

    def exercise(self, build, seed):
        for command in ([self.app], self.cli):
            build.check(json.loads(subprocess.check_output([*command, '--version-json'], **self.user, timeout=45)))
        process = subprocess.Popen([self.app, '--background'], stdout=subprocess.DEVNULL, **self.user)
        try:
            settings = until(lambda: self.call('settings.get'), 'resident')
            doc = settings['document']
            prefs = doc['preferences']
            require(settings['metadata']['validation']['ok'] is True and doc['profiles'] == []
                    and doc['actions']['edit']['destination'] == 'local'
                    and prefs['appearance']['theme'] == 'dark' and prefs['launchAtLogin'] is True
                    and prefs['updates']['check'] is False, 'synthetic settings rejected or changed')
            until(lambda: self.entry.is_file() and self.login.is_file(), 'login setup')
            self.managed()
            if seed:
                for index in range(2):
                    self.seed(index)
            snapshot = self.history(seed)
            self.call('ui.quit')
            require(process.wait(timeout=20) == 0, 'resident failed to exit cleanly')
            return snapshot
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()

    def stopped(self, rows):
        db = self.data / 'history.sqlite'
        # Never open a writable journal as root in the test user's home.
        require(db.is_file() and db.stat().st_size > 0, 'history database missing')
        wal = db.with_suffix('.sqlite-wal')
        require(not wal.exists() or not wal.stat().st_size, 'history not checkpointed')
        with closing(sqlite3.connect(db.as_uri() + '?mode=ro&immutable=1', uri=True)) as connection:
            require(connection.execute('PRAGMA integrity_check').fetchall() == [('ok',)], 'damaged history')
            ids = {key for key, in connection.execute('SELECT id FROM history')}
            require(ids == rows.keys(), 'stored history differs from resident')
        files = {db, self.config}
        for root in (self.home / 'archive', self.data / 'previews'):
            paths = {p for p in root.rglob('*') if p.is_file()}
            require(len(paths) >= 2, 'missing archives or previews')
            files.update(paths)
        require(all(p == p.resolve() for p in files), 'unexpected symlink in saved files')
        hashes = {str(p): sha(p) for p in files}
        for path, digest, preview, thumb in rows.values():
            require(hashes.get(path) == digest and hashes.get(preview) == thumb,
                    'archive or preview changed after shutdown')
        return hashes

    def cleanup_login(self):
        self.managed()
        subprocess.run(['/bin/sh', self.login, '--background'], **self.user,
                       stdout=subprocess.DEVNULL, check=True, timeout=20)
        absent([self.login, self.entry])


def lifecycle(kind, builds, profile):
    guard()
    portable = kind == 'appimage'
    owned = {profile.app} if portable else {APP, CLI}
    if kind in REPOS:
        owned.add(Path(REPOS[kind]))
    absent(owned | {APP, CLI})
    if not portable:
        registration(kind)

    def apply(build, upgrade):
        if portable:
            profile.replace_image(build)
        else:
            owned.update(install(kind, build, upgrade))

    stable, nightly = builds
    profile.prepare()
    apply(stable, False)
    settings, rows = profile.exercise(stable, seed=True)
    files = profile.stopped(rows)
    require(files[str(profile.config)] == settings, 'settings changed on exit')
    apply(nightly, True)
    require(profile.stopped(rows) == files, 'upgrade changed saved files before launch')
    require(profile.exercise(nightly, seed=False) == (settings, rows), 'upgrade changed settings or history')
    files = profile.stopped(rows)
    require(files[str(profile.config)] == settings, 'settings changed on exit')

    if portable:
        profile.app.unlink()
        for build in builds:
            shutil.rmtree(profile.home / build.version)
    else:
        remove(kind)
    absent(owned | {APP, CLI})
    require(profile.stopped(rows) == files, 'removal changed saved files')
    profile.cleanup_login()
    require(profile.stopped(rows) == files, 'login cleanup changed saved files')
    return dict(scope='private-headless', package=kind, removedPaths=len(owned),
                builds=[dict(version=b.version, commit=b.commit, sha256=b.digest) for b in builds],
                settingsSha256=settings, history=rows, preservedFiles=files, managedLoginRemoved=True,
                waitedWhileStarting=profile.waited)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('kind', choices=('deb', 'rpm', 'pacman', 'appimage'))
    build = dict(nargs=4, metavar=('FILE', 'SHA256', 'VERSION', 'COMMIT'))
    parser.add_argument('--stable', required=True, **build)
    new = parser.add_mutually_exclusive_group(required=True)
    new.add_argument('--nightly', **build)
    new.add_argument('--candidate', **build)
    args = parser.parse_args()
    guard()
    os.umask(0o022)
    root = Path(tempfile.mkdtemp(prefix='pl-', dir='/tmp'))
    builds = stage(args.kind, root, args.stable, args.nightly or args.candidate,
                   'nightly' if args.nightly else 'candidate')
    root.chmod(0o755)
    profile = Profile(root / 'home', args.kind == 'appimage')
    print(json.dumps(lifecycle(args.kind, builds, profile), sort_keys=True))


if __name__ == '__main__':
    main()
