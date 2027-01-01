"""Offline only. No package managers, residents, login scripts or cluster calls."""
import json
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import package_lifecycle as life


class Safety(unittest.TestCase):
    def test_refuses_before_package_command(self):
        with patch.dict(life.os.environ, {}, clear=True), patch.object(subprocess, 'check_output') as run:
            with self.assertRaisesRegex(RuntimeError, 'disposable'):
                life.manager('apt-get')
            run.assert_not_called()

    def test_uid_mount_and_sandbox_must_match(self):
        uid = '12345678-1234-1234-1234-123456789abc'
        env = dict(POD_UID=uid, POD_NAMESPACE='runs', NODE_NAME='lab71')
        mounts = f'1 2 0:1 / / rw - overlay overlay rw\n2 1 0:2 /var/lib/kubelet/pods/{uid}/etc-hosts /etc/hosts rw'
        hosts = '# Kubernetes-managed hosts file.\n'
        status = 'Seccomp: 2\nCapEff: 00000000'
        self.enterContext(patch.dict(life.os.environ, env, clear=True))
        self.enterContext(patch.object(life.os, 'geteuid', return_value=0))
        self.enterContext(patch.object(life.os, 'uname')).return_value.nodename = 'pkg-life-synthetic'
        self.enterContext(patch.object(Path, 'is_file', return_value=True))
        self.enterContext(patch.object(Path, 'read_bytes', return_value=b'/bin/sleep\x001800\x00'))
        token = self.enterContext(patch.object(life.os.path, 'lexists', return_value=False))
        read = self.enterContext(patch.object(Path, 'read_text', side_effect=[hosts, status, mounts]))
        life.guard()
        for info in (mounts.replace(uid, 'other'), mounts + '\n3 1 0:2 / /usr rw'):
            read.side_effect = [hosts, status, info]
            with self.assertRaises(RuntimeError):
                life.guard()
        read.side_effect = [hosts]
        token.return_value = True
        with self.assertRaises(RuntimeError):
            life.guard()

    def test_both_files_are_pinned_and_ordered(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        a, b = root / 'a.deb', root / 'b.deb'
        a.write_bytes(b'one')
        b.write_bytes(b'two')
        stable = [str(a), life.sha(a), '26.101.1', 'a' * 40]
        nightly = [str(b), life.sha(b), '26.102.2-nightly', 'b' * 40]
        builds = life.stage('deb', root, stable, nightly)
        for build in builds:
            ident = dict(version=build.version, gitCommit=build.commit, dirty=False)
            build.check(ident)
            for bad in (dict(version='wrong'), dict(gitCommit='c' * 40), dict(dirty=True)):
                with self.assertRaises(RuntimeError):
                    build.check(ident | bad)
        for index, value in enumerate(('https://invalid.invalid/b.deb', '0' * 64, '26.101.1-nightly', stable[3])):
            bad = nightly.copy()
            bad[index] = value
            with self.assertRaises(RuntimeError):
                life.stage('deb', root, stable, bad)
        candidate = [*nightly[:2], '26.102.2', nightly[3]]
        self.assertEqual(life.stage('deb', root, stable, candidate, 'candidate')[1].version, '26.102.2')
        for build, phase in ((candidate, 'nightly'), (nightly, 'candidate')):
            with self.assertRaises(RuntimeError):
                life.stage('deb', root, stable, build, phase)


class Lifecycle(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(life, 'guard'))
        self.enterContext(patch.object(life, 'APP', self.root / 'putgd'))
        self.enterContext(patch.object(life, 'CLI', self.root / 'putgd-cli'))
        self.enterContext(patch.object(life, 'REPOS', {'deb': self.root / 'repo', 'rpm': self.root / 'repo'}))
        process = self.enterContext(patch.object(subprocess, 'Popen')).return_value
        process.wait.return_value = process.poll.return_value = 0
        self.enterContext(patch.object(subprocess, 'check_output', self.output))
        self.enterContext(patch.object(life.os, 'chown'))
        self.builds = []
        for name, version in [('old', '26.101.1'), ('new', '26.102.2-nightly')]:
            path = self.root / name
            path.write_bytes(name.encode())
            self.builds.append(life.Build(path, life.sha(path), version, name[0] * 40))
        self.profile = life.Profile(self.root / 'home', False)
        self.records = []
        self.old_link = self.root / 'old-link'
        self.commands = []
        self.installed = None
        self.enterContext(patch.object(life, 'manager', self.manager))
        self.enterContext(patch.object(subprocess, 'run', self.run_user))
        self.fault = None
        self.refusals = {}
        self.clock = None
        self.dist = '.fc45'

    def manager(self, *args):
        self.commands.append(args)
        if args == ('rpm', '-E', '%{?dist}'):
            return self.dist + '\n'
        if list(args) == life.LIST[self.kind]:
            rows = 'base 1\n'
            if self.installed:
                suffix = '-nightly' if self.installed == self.builds[1] else ''
                version = self.installed.version.removesuffix(suffix)
                native = version + ('~nightly' if suffix else '')
                rows += 'putgd ' + dict(deb=native + ' amd64 installed', rpm=native + '-1.fc45 x86_64',
                                       pacman=version + suffix.lstrip('-') + '-1')[self.kind]
            return rows
        if list(args[:-1]) == life.FILES[self.kind]:
            return '\n'.join(map(str, [life.APP, life.CLI, self.old_link]))
        if args[-1] == 'putgd':
            life.APP.unlink(missing_ok=True)
            life.CLI.unlink(missing_ok=True)
            if self.fault == 'database':
                db = sqlite3.connect(self.profile.data / 'history.sqlite')
                db.execute('DELETE FROM history')
                db.commit()
                db.close()
            if self.fault == 'removal':
                self.profile.config.write_text('{}')
            if self.fault != 'registered':
                self.installed = None
        else:
            self.installed = next(b for b in self.builds if b.path == args[-1])
            life.APP.touch()
            life.CLI.touch()
            if self.installed == self.builds[0]:
                self.old_link.symlink_to('missing')
            elif self.fault != 'link':
                self.old_link.unlink()
            if self.fault == 'upgrade' and self.installed == self.builds[1]:
                self.preview(0).unlink()

    def run_user(self, args, **kwargs):
        self.assertEqual((kwargs['user'], kwargs['extra_groups']), (1000, []))
        if args[0] == '/usr/bin/install':
            args[-1].parent.mkdir(exist_ok=True)
            args[-1].write_bytes(args[-2].read_bytes())
        elif args[0] == '/usr/bin/mv':
            args[-2].replace(args[-1])
        elif args[0] == self.profile.app:
            self.assertEqual(args[1], '--appimage-extract')
            self.installed = next(b for b in self.builds if life.sha(self.profile.app) == b.digest)
        else:
            self.assertEqual(args, ['/bin/sh', self.profile.login, '--background'])
            self.profile.login.unlink()
            if self.fault != 'login':
                self.profile.entry.unlink()
            if self.fault == 'cleanup':
                self.profile.config.write_text('{}')

    def preview(self, index):
        return self.profile.data / 'previews' / f'{index}.png'

    def output(self, args, **kwargs):
        self.assertEqual(kwargs['user'], 1000)
        if self.clock is not None:
            self.timeouts.append(kwargs['timeout'])
            self.assertGreater(kwargs['timeout'], 0)
            self.clock += min(self.takes, kwargs['timeout'])
            if self.takes > kwargs['timeout']:
                raise subprocess.TimeoutExpired(args, kwargs['timeout'])
        if self.refusals.get(args[-2]):
            code = self.refusals[args[-2]].pop(0)
            raise subprocess.CalledProcessError(1, args, json.dumps(dict(ok=False, error=dict(code=code))).encode() if code else b'')
        if args[-1] == '--version-json':
            return json.dumps(dict(version=self.installed.version, gitCommit=self.installed.commit, dirty=False))
        return json.dumps(dict(ok=True, result=self.reply(args[-2], json.loads(args[-1]))))

    def reply(self, method, params):
        p = self.profile
        if method == 'settings.get':
            config = json.loads(p.config.read_text())
            self.assertFalse(config['preferences']['updates']['check'])
            for folder in (p.login.parent, p.entry.parent, self.preview(0).parent, p.home / 'archive'):
                folder.mkdir(parents=True, exist_ok=True)
            target = p.app if self.kind == 'appimage' else '/usr/bin/putgd-launcher'
            p.login.write_text(f"# X-putgd-Managed=true\nconfigured='{target}'\n")
            p.entry.write_text('X-putgd-Managed=true\n')
            return dict(document=config, metadata=dict(validation=dict(ok=True)))
        if method == 'editor.open':
            self.assertEqual(self.installed, self.builds[0])
            return dict(operationId=Path(params['path']).stem)
        if method == 'editor.inspect':
            return dict(ready=True)
        if method == 'editor.submit':
            key = params['id']
            path = p.home / 'archive' / f'{key}.png'
            path.write_bytes((p.home / path.name).read_bytes())
            self.preview(key).write_bytes(path.read_bytes())
            db = sqlite3.connect(p.data / 'history.sqlite')
            db.execute('CREATE TABLE IF NOT EXISTS history(id TEXT PRIMARY KEY)')
            db.execute('INSERT INTO history VALUES (?)', (key,))
            db.commit()
            db.close()
            self.records.append(dict(id=key, uploadStatus='local_only', sha256=life.sha(path),
                                     receipt=dict(directUrl=''), local=dict(status='saved', path=str(path))))
            return dict(submitted=True)
        if method == 'operation.inspect':
            return dict(state='completed')
        if method == 'history.list':
            if self.installed == self.builds[1]:
                if self.fault == 'id':
                    self.records[0]['id'] = 'changed'
                elif self.fault == 'swapped':
                    self.preview(0).write_bytes(b'other')
                elif self.fault == 'external':
                    self.records[0]['receipt']['directUrl'] = 'unexpected'
            return dict(total=len(self.records), records=self.records)
        if method == 'history.preview':
            state = 'made' if self.fault == 'remade' else 'ready'
            return dict(state=state, previewPath=str(self.preview(1 if params['id'] == '1' else 0)))
        self.assertEqual(method, 'ui.quit')
        return {}

    def check_format(self, kind):
        self.kind = kind
        result = life.lifecycle(kind, self.builds, self.profile)
        self.assertEqual(len(result['history']), 2)
        self.assertEqual(len(result['preservedFiles']), 6)
        self.assertTrue(result['managedLoginRemoved'])

    def test_deb(self):
        self.check_format('deb')
        self.assertEqual({p.name for p in (self.root / 'methods').iterdir()}, {'file', 'copy', 'store'})
        self.assertEqual([cmd[-2] for cmd in self.commands if cmd[0] == 'apt-get'],
                         ['install', 'install', 'remove', 'purge'])

    def test_rpm(self):
        self.check_format('rpm')
        self.assertEqual([cmd[-2] for cmd in self.commands if '--cacheonly' in cmd], ['install', 'upgrade'])

    def test_rpm_of_another_fedora(self):
        self.dist = '.fc44'
        with self.assertRaisesRegex(RuntimeError, 'unexpected installed package identity'):
            self.check_format('rpm')

    def test_pacman(self):
        read = Path.read_text
        with patch.object(Path, 'read_text', lambda p: '[options]\n' if p == Path('/etc/pacman.conf') else read(p)):
            self.check_format('pacman')
        self.assertIn('XferCommand = /usr/bin/false', (self.root / 'pacman.conf').read_text())

    def stop_clock(self, takes, oversleep=0):
        """A clock that only moves when the check sleeps or asks put.gd something, which takes this many seconds."""
        self.clock, self.takes, self.timeouts = 0.0, takes, []
        self.enterContext(patch.object(life.time, 'monotonic', lambda: self.clock))
        self.enterContext(patch.object(life.time, 'sleep', lambda seconds: setattr(self, 'clock', self.clock + seconds + oversleep)))

    def test_waits_while_putgd_starts(self):
        self.stop_clock(0.1)
        self.kind = 'deb'
        self.refusals = {'editor.open': ['initializing'] * 2, 'history.list': ['initializing'] * 3}
        result = life.lifecycle('deb', self.builds, self.profile)
        self.assertEqual(result['waitedWhileStarting'], [{'method': 'editor.open', 'seconds': 0.9}, {'method': 'history.list', 'seconds': 1.3}])

    def test_waits_nearly_to_the_limit(self):
        self.stop_clock(0)
        self.refusals = {'history.list': ['initializing'] * 49}
        self.records = []
        self.installed = self.builds[0]
        self.profile.call('history.list')
        self.assertEqual(self.profile.waited, [{'method': 'history.list', 'seconds': 14.7}])

    def test_one_limit_for_the_whole_call(self):
        ends = 'still starting after 15 s: history.list'
        for takes, oversleep, error, reason in ((0, 0, RuntimeError, ends), (0, 0.02, RuntimeError, ends), (14.69, 0.02, RuntimeError, ends),
                                                (1, 0, subprocess.TimeoutExpired, 'timed out')):
            self.stop_clock(takes, oversleep)
            self.refusals = {'history.list': ['initializing'] * 1000}
            with self.subTest(takes=takes, oversleep=oversleep), self.assertRaisesRegex(error, reason):
                life.until(lambda: self.profile.call('history.list'), 'history')
            self.assertLess(self.clock, 15.4)      # the last sleep may end after the limit, but nothing is asked then
            self.assertEqual(self.timeouts[0], 15)
            self.assertEqual(self.timeouts, sorted(self.timeouts, reverse=True))
            self.assertEqual(self.profile.waited, [])

    def test_any_other_refusal_counts_at_once(self):
        self.stop_clock(0)
        for code in ('database_error', ''):
            self.refusals = {'history.list': [code, 'initializing']}
            with self.subTest(code=code), self.assertRaises(subprocess.CalledProcessError):
                self.profile.call('history.list', limit=100)
            self.assertEqual(self.refusals, {'history.list': ['initializing']})

    def test_manual_appimage_replacement(self):
        self.profile.app = self.profile.home / 'Applications/putgd.AppImage'
        self.check_format('appimage')
        self.assertEqual(self.commands, [])
        self.assertFalse(self.profile.app.exists())


def rejects(fault, reason):
    def test(self):
        self.fault = fault
        with self.assertRaisesRegex(RuntimeError, reason):
            self.check_format('deb')
    return test


for fault, reason in dict(database='stored history differs', remade='required a new preview',
                          upgrade='missing archives', id='upgrade changed', swapped='upgrade changed',
                          external='invalid local', registered='still registered', link='old-link',
                          removal='removal changed', login='putgd.desktop', cleanup='cleanup changed').items():
    setattr(Lifecycle, 'test_rejects_' + fault, rejects(fault, reason))
