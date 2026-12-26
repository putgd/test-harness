"""Offline endpoint admission with synthetic pod, service, clock and process observations."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import traceback
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from tests.desktop.offline import setUpModule, tearDownModule  # noqa: F401
from tools.lab import desktop_lock
from tools.lab.surface_driver import run
from tools.lab.surface_driver.api import RecipeBlocked
from tools.lab.surface_driver.fixtures import checks_keyring


ROW = 'LISTEN 0 32 0.0.0.0:5900 0.0.0.0:* users:(("x11vnc",pid=321,fd=7))\n'
START = 'ActiveState=activating\nSubState=start-pre\n'
RAW = 'synthetic-private-detail'


class NeonEndpoints(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.args = NS(host='container', placement='native', desktop='neon-kde-wayland', package='appimage',
                       destination='local', campaign='map-suite', recipes='selectors.bar_cancel', red=False)
        self.job = dict(profile=self.args.desktop, red=False, recipes='selectors.bar_cancel,review.discard')
        config = dict(name='container', host='127.0.0.1', transport='local', user='lab', vnc_port=5900)
        self.boot = Mock(return_value='same-boot')
        self.target = NS(run=folder, placement='native', info={'profile': self.args.desktop},
                         physical=NS(config=config, endpoint='local', ssh=self.boot))
        self.enterContext(patch.object(desktop_lock, 'in_container', return_value=True))
        pod = 'checks-abcdef-ab12-abc12'
        root = '/var/lib/kubelet/pods/11111111-2222-3333-4444-555555555555'
        self.files = {
            '/proc/sys/kernel/random/boot_id': 'same-boot',
            checks_keyring.MARK: pod,
            '/etc/resolv.conf': 'search runs.svc.cluster.local',
            '/proc/self/mountinfo': '\n'.join([
                '1 0 0:1 / / rw - overlay overlay rw',
                f'2 1 0:2 {root}/etc-hosts /etc/hosts rw - xfs disk rw',
                f'3 1 0:3 {root}/volumes/kubernetes.io~configmap/test /lab-test ro - xfs disk rw',
                '4 1 0:4 /..2026/version-count-off /etc/putgd/version-count-off ro - tmpfs tmpfs rw'])}
        self.enterContext(patch.dict(os.environ, HOME='/home/lab', DBUS_SESSION_BUS_ADDRESS=checks_keyring.BUS, clear=True))
        self.enterContext(patch.object(os, 'uname', return_value=os.uname_result(('Linux', pod, '', '', 'x86_64'))))
        self.enterContext(patch.object(os, 'getuid', return_value=1000))
        self.enterContext(patch.object(os, 'geteuid', return_value=1000))
        self.enterContext(patch.object(os.path, 'lexists', return_value=False))
        self.now = 0
        self.clock = self.enterContext(patch.object(run, 'time', monotonic=lambda: self.now))
        self.clock.sleep.side_effect = self.advance
        self.ss, self.unit = Mock(return_value=ROW), Mock(return_value=START)
        self.enterContext(patch.object(subprocess, 'run', side_effect=self.probe))
        self.owner, self.exe = os.getuid(), 'x11vnc'
        stat, read, link, text = Path.stat, Path.read_bytes, Path.readlink, Path.read_text

        def metadata(path, *args, **kwargs):
            if path == Path('/proc/321'):
                if isinstance(self.owner, Exception):
                    raise self.owner
                return NS(st_uid=self.owner)
            return stat(path, *args, **kwargs)

        self.enterContext(patch.object(Path, 'stat', metadata))
        self.enterContext(patch.object(Path, 'read_bytes', lambda p:
            RAW.encode() if p == Path('/proc/321/cmdline') else read(p)))
        self.enterContext(patch.object(Path, 'readlink', lambda p:
            Path('/usr/bin') / self.exe if p == Path('/proc/321/exe') else link(p)))

        def read_text(path, *args, **kwargs):
            if str(path) == '/lab-test/settings.json':
                return json.dumps(self.job)
            if str(path) in self.files:
                return self.files[str(path)]
            return text(path, *args, **kwargs)

        self.enterContext(patch.object(Path, 'read_text', read_text))

    def advance(self, seconds):
        self.now += seconds

    def probe(self, command, *, check, capture_output, text, timeout):
        self.assertTrue(check and capture_output and text)
        self.assertGreater(timeout, 0)
        if command[0] == 'ss':
            port = self.target.physical.config['vnc_port']
            self.assertEqual(command, ['ss', '-H', '-ltnp', f'sport = :{port}'])
            value = self.ss(timeout)
        else:
            self.assertEqual(command, ['systemctl', '--user', 'show', '-p', 'ActiveState', '-p', 'SubState',
                                       'lab-vnc-share.service'])
            value = self.unit(timeout)
        return NS(stdout=value, stderr='') if isinstance(value, str) else value

    def refused(self, message):
        with self.assertRaisesRegex(RecipeBlocked, message) as blocked:
            run.guard_target(self.args, self.target)
        self.assertNotIn(RAW, ''.join(traceback.format_exception(blocked.exception)))
        self.assertFalse(hasattr(self.target, '_verify_endpoints'))

    def test_restart_then_full_proof_and_no_grace_on_the_next_operation(self):
        self.ss.side_effect = ['', '', ROW + ROW.replace('0.0.0.0', '[::]'), '']
        self.unit.side_effect = [START, START.replace('start-pre', 'auto-restart')]
        run.guard_target(self.args, self.target)
        self.assertEqual(self.now, .5)
        self.boot.assert_called_once_with(self.target.run, 'cat /proc/sys/kernel/random/boot_id', timeout=5.5)
        self.target.io_timeout = lambda default: .15
        with self.assertRaisesRegex(RecipeBlocked, 'no listener'):
            self.target._verify_endpoints()
        self.assertEqual(self.now, .5)
        self.assertEqual(self.unit.call_count, 2)
        self.ss.assert_called_with(.15)

    def test_a_ready_loopback_needs_no_wait_or_service_query(self):
        self.ss.return_value = ROW.replace('0.0.0.0:5900', '127.0.0.1:5900')
        run.guard_target(self.args, self.target)
        self.ss.assert_called_once_with(6)
        self.boot.assert_called_once()
        self.owner += 1
        with self.assertRaisesRegex(RecipeBlocked, 'wrong listener UID'):
            self.target._verify_endpoints()
        self.unit.assert_not_called()
        self.clock.sleep.assert_not_called()

    def test_empty_is_not_enough_and_a_failed_query_never_means_empty(self):
        self.ss.return_value = ''
        for state in ('ActiveState=active\nSubState=running', 'ActiveState=failed\nSubState=failed',
                      'ActiveState=inactive\nSubState=dead', START + RAW, START + 'SubState=start\n',
                      NS(stdout=START, stderr=RAW), subprocess.TimeoutExpired(RAW, 1), OSError(RAW)):
            with self.subTest(state=state):
                self.unit.side_effect = [state]
                self.refused('no listener, reflector')
        for answer in (NS(stdout='', stderr=RAW), subprocess.CalledProcessError(1, RAW),
                       subprocess.TimeoutExpired(RAW, 1), PermissionError(RAW)):
            with self.subTest(answer=answer):
                self.unit.side_effect = None
                self.ss.side_effect = [answer, ROW]
                self.refused('listener probe failed')
        self.clock.sleep.assert_not_called()
        self.boot.assert_not_called()

    def test_visible_unproven_or_mixed_owners_always_block(self):
        foreign = ROW.replace('0.0.0.0:5900', '192.0.2.1:5900')
        hidden = ROW.split('users:')[0] + '\n'
        for answer in (foreign, foreign + ROW, hidden, hidden + ROW, ROW + ROW.replace('321', '322'),
                       ROW.replace('x11vnc', RAW), ROW.replace('pid=321', 'pid=0'),
                       ROW.replace('fd=7)', 'fd=7),("other",pid=322,fd=3)'), RAW, ' \n'):
            with self.subTest(answer=answer):
                self.ss.side_effect = [answer, ROW]
                self.refused('endpoint binding')
        self.clock.sleep.assert_not_called()
        self.boot.assert_not_called()

    def test_wrong_process_or_boot_cannot_be_repaired_by_a_later_listener(self):
        for owner, exe, boot, message in (
                (os.getuid()+1, 'x11vnc', 'same-boot', 'wrong listener UID'),
                (FileNotFoundError(RAW), 'x11vnc', 'same-boot', 'process unavailable'),
                (PermissionError(RAW), 'x11vnc', 'same-boot', 'process unavailable'),
                (os.getuid(), RAW, 'same-boot', 'unexpected listener executable'),
                (os.getuid(), 'ssh', 'same-boot', 'unexpected listener executable'),
                (os.getuid(), 'x11vnc', RAW, 'boot identity')):
            with self.subTest(message=message):
                self.owner, self.exe, self.boot.return_value = owner, exe, boot
                self.ss.side_effect = ['', ROW, ROW]
                self.clock.sleep.reset_mock()
                self.refused(message)
                self.clock.sleep.assert_called_once_with(.25)

    def test_probe_exceptions_are_not_diagnostics(self):
        self.boot.side_effect = RecipeBlocked(RAW)
        self.refused('endpoint probe failed, reflector activating/start-pre')
        self.clock.sleep.assert_not_called()

    def test_a_socket_appearing_during_the_wait_blocks_before_the_next_query(self):
        self.ss.side_effect = ['', ROW]
        path = self.target.run / 'qmp.sock'
        self.clock.sleep.side_effect = lambda _: path.symlink_to(self.target.run / 'missing')
        self.refused('unexpected input socket')
        self.ss.assert_called_once()
        path.unlink()
        path.touch()
        self.refused('unexpected input socket')
        self.ss.assert_called_once()

    def test_deadline_includes_probes_and_a_late_success_never_authorizes_input(self):
        self.ss.return_value = ''
        self.refused('startup timeout')
        self.assertEqual(self.ss.call_count, 24)
        self.assertEqual(self.now, 5.75)
        self.ss.assert_called_with(.25)
        self.unit.assert_called_with(.25)
        self.ss.side_effect = lambda timeout: self.advance(5.5) or ROW
        self.boot.side_effect = lambda *a, **kw: self.advance(.5) or 'same-boot'
        self.refused('startup timeout')
        self.assertEqual(self.boot.call_args.kwargs['timeout'], .5)

    def test_no_wait_outside_the_exact_pod_and_selection(self):
        self.ss.return_value = ''
        for mapping, key, value in ((vars(self.args), 'desktop', 'neon-unstable-kde-wayland'),
                                    (vars(self.args), 'campaign', 'other'), (vars(self.args), 'package', 'deb'),
                                    (vars(self.args), 'destination', 's3'), (self.job, 'profile', 'other'),
                                    (self.files, checks_keyring.MARK, 'other'), (self.files, '/proc/self/mountinfo', ''),
                                    (self.target.physical.config, 'vnc_port', 5901),
                                    (self.job, 'recipes', 'review.discard'), (self.job, 'provider', True)):
            with self.subTest(key=key), patch.dict(mapping, {key: value}):
                self.refused('endpoint binding')
        self.unit.assert_not_called()
        self.clock.sleep.assert_not_called()

    def test_main_writes_only_safe_categories_before_desktop_use(self):
        self.exe = RAW
        self.unit.return_value = START + RAW
        target = self.target
        target.close, target.start, target.identity, target.capture_image = Mock(return_value=[]), Mock(), Mock(), Mock()
        out = target.run / 'result'
        args = ['--desktop', self.args.desktop, '--host', 'container', '--placement', 'native',
                '--host-profile', 'unused', '--package', 'appimage', '--destination', 'local',
                '--recipes', self.args.recipes, '--campaign', 'map-suite', '--catalog', str(target.run),
                '--build', 'abcdef012345', '--out', str(out), '--coverage', str(out / 'coverage.json')]
        recipe = NS(name=self.args.recipes, interactions=('bar.cancel',), timeout=300)
        with patch.object(run, 'Target', return_value=target), patch.object(run, 'discover', return_value=[recipe]):
            self.assertEqual(run.main(args), 2)
        for action in (target.start, target.identity, target.capture_image):
            action.assert_not_called()
        receipt = json.loads((out / 'receipt.json').read_text())
        self.assertIn('unexpected listener executable, reflector unknown', receipt['environment']['blocked'])
        self.assertEqual(receipt['interactions'][0]['functional'], 'blocked')
        for path in out.rglob('*'):
            if path.is_file():
                self.assertNotIn(RAW.encode(), path.read_bytes())
