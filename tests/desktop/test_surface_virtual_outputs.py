"""Offline contracts only. No compositor, credentials, display changes or input."""
from contextlib import nullcontext
from dataclasses import replace
import json
import os
from pathlib import Path
import stat
import struct
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

from tests.desktop.offline import setUpModule, tearDownModule  # noqa: F401
import suite_plan
from tools.lab.surface_driver.api import REGISTRY, RecipeBlocked, RecipeFailed
from tools.lab.surface_driver.fixtures import shell_checks, virtual_display as display, virtual_outputs as virtual
from tools.lab.surface_driver.fixtures.base import Fixture, Scope
from tools.lab.surface_driver.recipes import monitors
from tools.lab.surface_driver.target import Target


def recipe(name):
    return next(r for r in REGISTRY if r.name == name)


def kscreen(on=True, position=virtual.RIGHT):
    return {'outputs': [dict(name=name, enabled=i == 0 or on, connected=True, scale=1, rotation=1,
                             size=dict(width=1920, height=1080), pos=dict(x=x, y=y))
                        for i, (name, (x, y)) in enumerate(zip(virtual.NAMES, [(0, 0), position]))]}


def source(count=2, epoch=6):
    return dict(adapter='kde-wayland', resident='qt-core',
                outputs=dict(protocol='wl-output+xdg-output', available=True, outputs=count, revision=epoch, error=''))


class Admission(unittest.TestCase):
    def test_dedicated_only_preserves_real_recipes_and_deliberate_failures(self):
        actions = {'tab_between': 'region.key-tab', 'drag_across': 'region.multi-display',
                   'bar_other_monitor': 'bar.placement', 'display_changed': 'event.display-changed'}
        self.assertEqual(virtual.RECIPES, {'monitors.' + name for name in actions})
        for name, action in actions.items():
            r = recipe('monitors.' + name)
            self.assertEqual((r.interactions, r.needs, r.destinations, r.red),
                             ((action,), ('two-monitors',), ('local',), monitors._in_turn))
            self.assertEqual(suite_plan.classify(r, virtual.DESKTOP)[0], 'gated')
            self.assertEqual(suite_plan.classify(r, 'kubuntu-kde-wayland')[0], 'physical')
        self.assertEqual(suite_plan.classify(recipe('monitors.capture_monitor'), virtual.DESKTOP)[0], 'physical')

    def test_requires_exact_job_and_a_published_deb_before_startup(self):
        r = recipe('monitors.tab_between')
        run = SimpleNamespace(desktop=virtual.DESKTOP, package='deb', recipes=r.name, red=False, profiles=None)
        target = SimpleNamespace(_lock=None, physical=SimpleNamespace(endpoint='local'))
        settings = dict(profile=virtual.DESKTOP, recipes=r.name, collectionSeconds=1320, red=False, resultsId='id')
        env = dict(XDG_CURRENT_DESKTOP='KDE', XDG_SESSION_TYPE='wayland')
        with patch.dict(os.environ, env, clear=True), patch.object(shell_checks, 'checks_job', return_value=settings), \
                patch.object(display, 'service_display', return_value='wayland-0'), \
                patch.object(shell_checks, '_desktop', side_effect=RecipeBlocked('at desktop')) as desktop:
            for red in (False, True):
                run.red = settings['red'] = red
                with self.assertRaisesRegex(RecipeBlocked, 'at desktop'):
                    shell_checks.reserve(run, target, [r])
            desktop.reset_mock()
            for change in (dict(privateSource=None), dict(recipes='monitors.*'), dict(recipes=r.name + ',other'),
                           dict(collectionSeconds=True), dict(collectionSeconds=1321), dict(updates={})):
                with patch.dict(settings, change), self.assertRaises(RecipeBlocked):
                    shell_checks.reserve(run, target, [r])
            for change in (dict(package='appimage'), dict(desktop='kubuntu-kde-wayland'), dict(guest='guest'),
                           dict(profiles='custom'), dict(recipes='*'), dict(boat_id='id'), dict(_live_admitted=True)):
                with patch.dict(vars(run), change), self.assertRaises(RecipeBlocked):
                    shell_checks.reserve(run, target, [r])
            for change in (dict(XDG_SESSION_TYPE='x11'), dict(QT_QPA_PLATFORM='xcb'), dict(HTTPS_PROXY='set')):
                with patch.dict(os.environ, change), self.assertRaises(RecipeBlocked):
                    shell_checks.reserve(run, target, [r])
            for selection in ([r, r], [replace(r, needs=())], [replace(r, destinations=('local', 's3'))]):
                self.assertRaises(RecipeBlocked, shell_checks.reserve, run, target, selection)
            desktop.assert_not_called()

    def test_no_mutation_without_reserved_session(self):
        ctx = SimpleNamespace(recipe=recipe('monitors.display_changed'), host='container',
                              target=SimpleNamespace(_virtual_outputs=None))
        with patch.object(virtual, 'command') as command:
            self.assertRaises(RecipeBlocked, virtual.start, SimpleNamespace(ctx=ctx))
            command.assert_not_called()


class DisplayAdmission(unittest.TestCase):
    """Exercise reserve through enable with synthetic service, kernel and user bus replies."""

    def setUp(self):
        r = recipe('monitors.tab_between')
        root = '/home/lab/work/map-suite/s/12345678'
        self.target = SimpleNamespace(root=root, socket=root + '/runtime/putgd/session.sock', _lock=None,
                                      physical=SimpleNamespace(endpoint='local'), _verify_endpoints=Mock(),
                                      started=False, _created_root=False, start=Mock(), _virtual_outputs=None)
        self.settings = dict(profile=virtual.DESKTOP, recipes=r.name, collectionSeconds=1320, red=False, resultsId='id')
        actions = {name: dict(destination='local') for name in ('region', 'window', 'desktop', 'clipboard', 'edit')}
        config = dict(document=dict(actions=actions, profiles=[]), metadata=dict(path=root + '/config/putgd/config.json'))
        observed = dict(os=dict(ID='debian', VERSION_ID='13'), hostname=os.uname().nodename,
                        desktop='KDE', session_type='wayland')
        self.ctx = SimpleNamespace(desktop=virtual.DESKTOP, package='deb', recipe=r, recipes=r.name, red=False,
                                   profiles=None, host='container', target=self.target, _input_poisoned=False,
                                   _press_open=False, _held_codes=[], _popup=None, shell=Mock(return_value={'returncode': 0}),
                                   profile=dict(session='wayland', desktop=virtual.DESKTOP, compositor=dict(kind='kwin-script')),
                                   environment=dict(target=observed, placement_details={}), call=Mock(return_value=config))
        self.scope = Mock(ctx=self.ctx)
        self.plasma = self.enterContext(patch('tools.lab.record_run.session_environment'))
        self.enterContext(patch.dict(os.environ, dict(XDG_SESSION_TYPE='wayland', XDG_CURRENT_DESKTOP='KDE',
                                                     XDG_RUNTIME_DIR=str(shell_checks.RUNTIME)), clear=True))
        self.enterContext(patch.object(shell_checks, 'checks_job', return_value=self.settings))
        self.bus = self.enterContext(patch.object(shell_checks, 'local_bus'))
        self.enterContext(patch.object(os, 'getuid', return_value=1000))
        self.enterContext(patch.object(os.path, 'lexists', return_value=False))
        self.mkdir = self.enterContext(patch.object(Path, 'mkdir'))
        self.enterContext(patch.object(Path, 'resolve', lambda p, **kw: p))
        self.enterContext(patch.object(Path, 'is_file', return_value=True))
        self.enterContext(patch.object(Path, 'is_socket', return_value=True))
        self.enterContext(patch.object(Path, 'is_symlink', return_value=False))
        self.enterContext(patch.object(Path, 'stat', return_value=SimpleNamespace(st_uid=1000, st_nlink=1)))
        self.directory = SimpleNamespace(st_uid=1000, st_mode=stat.S_IFDIR | 0o700)
        self.sock = SimpleNamespace(st_uid=1000, st_mode=stat.S_IFSOCK, st_dev=3, st_ino=7)
        self.enterContext(patch.object(Path, 'lstat', lambda p: self.sock if p.name.startswith('wayland-') else self.directory))
        self.enterContext(patch.object(os, 'open'))
        self.file = self.enterContext(patch.object(os, 'fdopen')).return_value.__enter__.return_value
        self.info = SimpleNamespace(st_uid=0, st_mode=stat.S_IFREG | 0o644)
        self.enterContext(patch.object(os, 'fstat', return_value=self.info))
        self.resident = self.enterContext(patch.object(shell_checks, '_verify_resident'))
        self.enterContext(patch.object(virtual, 'identity', return_value=dict(pid=50, start='67')))
        self.enterContext(patch.object(Path, 'glob', return_value=[Path('/putgd/putgd-26.1.1-debian13-x86_64.deb')]))
        self.enterContext(patch.object(os.path, 'samefile', return_value=True))
        self.enterContext(patch.object(Path, 'samefile', return_value=True))
        self.peer = self.enterContext(patch.object(shell_checks.socket, 'socket')).return_value.__enter__.return_value
        self.peer.getsockopt.return_value = struct.pack('3i', 42, 1000, 1000)
        self.files = {'/run/systemd/container': 'kubernetes', '/proc/self/mountinfo': ''}
        self.programs = {41: Path(display.WRAPPER), 42: Path('/usr/bin/kwin_wayland')}
        for pid in self.programs:
            self.files[f'/proc/{pid}/status'] = 'Uid:\t1000\t1000\t1000\t1000\n'
            self.files[f'/proc/{pid}/stat'] = self.process(pid, parent=1 if pid == 41 else 41)
        self.enterContext(patch.object(Path, 'read_text', lambda p: self.files[str(p)]))
        self.enterContext(patch.object(Path, 'readlink', lambda p: self.programs[int(p.parent.name)]))
        self.replies = {'org.kde.KWin': 42, 'org.kde.KWin.ScreenShot2': 42, display.UNIT: '/unit',
                        'MainPID': 41, 'ExecStart': [(display.WRAPPER, display.START)], 41: '/unit', 42: '/unit'}
        self.enterContext(patch.object(display, '_kwin', side_effect=lambda pid: display._owners(self.ask, pid)))
        self.select('wayland-0')

    @staticmethod
    def process(pid, parent=41, ticks=123):
        return f'{pid} (name) S {parent} ' + '0 ' * 17 + str(ticks)

    def ask(self, dest, path, interface, method, signature, *args):
        return self.replies[args[-1]]

    def service(self, data):
        self.file.read.return_value = data.encode()
        self.info.st_size = len(data.encode())

    def select(self, name):
        self.service('# Checks service\nWAYLAND_DISPLAY=' + name + '\nDISPLAY=:0\nXDG_CURRENT_DESKTOP=KDE\nXDG_SESSION_TYPE=wayland\n')
        os.environ['WAYLAND_DISPLAY'] = name
        self.path = shell_checks.RUNTIME / name
        self.plasma.return_value = ({'WAYLAND_DISPLAY': str(self.path)}, 'plasmashell')
        self.resident.return_value = [b'WAYLAND_DISPLAY=' + os.fsencode(self.path)]

    def reserve(self):
        shell_checks.reserve(self.ctx, self.target, [self.ctx.recipe])

    def refused(self):
        self.assertRaises(RecipeBlocked, self.reserve)
        self.mkdir.assert_not_called()
        self.assertFalse(hasattr(self.target, 'shell_reservation'))
        self.target.start.assert_not_called()

    def baseline(self):
        self.reserve()
        self.target.started = self.target._created_root = True
        shell_checks.before_fixtures(self.ctx)

    def test_service_and_listener_agree_in_both_modes(self):
        self.check_listeners()

    def check_listeners(self):
        for red in (False, True):
            self.ctx.red = self.settings['red'] = red
            for name in ('wayland-0', 'wayland-17'):
                self.select(name)
                for pid in (41, 42):
                    with self.subTest(red=red, name=name, pid=pid):
                        self.peer.getsockopt.return_value = struct.pack('3i', pid, 1000, 1000)
                        self.baseline()
                        peer = virtual.private_session(self.scope)
                        virtual._before_enable(self.scope, peer)
                        self.bus.assert_called_with(shell_checks.RUNTIME / 'bus', 1000)
                        self.peer.connect.assert_called_with(str(self.path))
                        self.peer.settimeout.assert_called_with(2)
                        self.assertEqual(self.target.shell_reservation[-1],
                                         display.Display(self.path, 3, 7, pid, (42, 123), (41, 123)))
                        self.target.started = self.target._created_root = False
                        del self.target.shell_baseline, self.target.shell_reservation

    def test_no_display_guessing_or_fd_override(self):
        del os.environ['WAYLAND_DISPLAY']
        self.refused()
        for value in ('', 'wayland-17', '/run/user/1000/wayland-0', '../wayland-0', 'wayland-0/', 'wayland-0 ',
                      'wayland-３', 'wayland-' + '9' * 100):
            with self.subTest(value=value):
                os.environ['WAYLAND_DISPLAY'] = value
                self.refused()
                if value != 'wayland-17':
                    self.select(value)
                    self.refused()
                self.select('wayland-0')
        for override in ('', '3'):
            with patch.dict(os.environ, WAYLAND_SOCKET=override):
                self.refused()
        for path in ('wayland-0', '/run/user/1000/wayland-17', ''):
            self.plasma.return_value = ({'WAYLAND_DISPLAY': path}, 'plasmashell')
            self.refused()
        self.peer.connect.assert_not_called()

    def test_only_one_plain_assignment_from_the_image(self):
        value = 'WAYLAND_DISPLAY=wayland-0'
        for data in ('', '#' + value, value + '\n' + value, value + '\nWAYLAND_DISPLAY =wayland-0',
                     'export ' + value, 'WAYLAND_DISPLAY="wayland-0"', value + '\nWAYLAND_SOCKET=4'):
            self.service(data)
            self.refused()
        self.service(value)
        for change in (dict(st_uid=1000), dict(st_mode=stat.S_IFREG | 0o664), dict(st_mode=stat.S_IFIFO)):
            with patch.dict(vars(self.info), change):
                self.refused()
        with patch.object(Path, 'resolve', return_value=Path('/other')):
            self.refused()
        self.peer.connect.assert_not_called()

    def test_runtime_socket_mounts_and_bus(self):
        for change in (dict(st_uid=0), dict(st_mode=stat.S_IFDIR | 0o755), dict(st_mode=stat.S_IFLNK)):
            with patch.dict(vars(self.directory), change):
                self.refused()
        for change in (dict(st_uid=0), dict(st_mode=stat.S_IFREG), dict(st_mode=stat.S_IFLNK)):
            with patch.dict(vars(self.sock), change):
                self.refused()
        with patch.object(Path, 'lstat', side_effect=[self.directory, FileNotFoundError()]):
            self.refused()
        for path in (self.path, display.SESSION, display.SESSION.parent):
            with patch.dict(self.files, {'/proc/self/mountinfo': f'1 2 3 /other {path} rw - tmpfs tmpfs rw'}):
                self.refused()
        self.bus.side_effect = RecipeBlocked('outside pod')
        self.refused()
        self.peer.connect.assert_not_called()

    def test_unstable_foreign_and_unresponsive_listeners(self):
        with patch.object(Path, 'lstat', side_effect=[self.directory, self.sock, SimpleNamespace(st_dev=3, st_ino=8)]):
            self.refused()
        for pid, uid in ((0, 1000), (42, 0), (44, 1000)):
            self.peer.getsockopt.return_value = struct.pack('3i', pid, uid, 1000)
            self.refused()
        self.peer.getsockopt.return_value = struct.pack('3i', 42, 1000, 1000)
        self.peer.connect.side_effect = TimeoutError
        self.refused()

    def test_both_listener_variants_need_the_exact_unit_parent_and_compositor(self):
        for pid in (41, 42):
            self.peer.getsockopt.return_value = struct.pack('3i', pid, 1000, 1000)
            for change in ({'org.kde.KWin.ScreenShot2': 44}, {'MainPID': 40}, {'ExecStart': [(display.WRAPPER, [])]},
                           {41: '/other'}, {42: '/other'}):
                with patch.dict(self.replies, change):
                    self.refused()
            for process in (41, 42):
                with patch.dict(self.programs, {process: Path('/other')}):
                    self.refused()
                with patch.dict(self.files, {f'/proc/{process}/status': 'Uid:\t1000\t0\t1000\t1000'}):
                    self.refused()
            with patch.dict(self.files, {'/proc/42/stat': self.process(42, parent=40)}):
                self.refused()

    def hidden_kwin(self):
        def readlink(path):
            if path == Path('/proc/42/exe'):
                raise PermissionError
            return self.programs[int(path.parent.name)]

        self.link = SimpleNamespace(st_uid=0)
        self.binary = SimpleNamespace(st_uid=0, st_mode=stat.S_IFREG | 0o755)
        special = {Path('/proc/42/exe'): self.link, Path(display.KWIN): self.binary}
        original = Path.lstat
        self.enterContext(patch.object(Path, 'lstat', lambda p: special[p] if p in special else original(p)))
        self.enterContext(patch.object(Path, 'readlink', readlink))
        self.command = self.enterContext(patch.object(Path, 'read_bytes', return_value=b'/usr/bin/kwin_wayland\0'))
        self.files['/proc/42/status'] += 'Name:\tkwin_wayland\nCapPrm:\t0000000000800000\n'

    def test_hidden_priority_capable_kwin_can_serve_either_listener(self):
        self.hidden_kwin()
        self.check_listeners()
        self.command.assert_called()

    def test_hidden_executable_needs_kernel_and_image_identity(self):
        self.hidden_kwin()
        key = '/proc/42/status'
        status = self.files[key]
        for bad in (status.replace('800000', '000000'), status.replace('kwin_wayland', 'other'),
                    status.replace('1000', '0'), status.partition('CapPrm:')[0]):
            with patch.dict(self.files, {key: bad}):
                self.refused()
        for item, change in ((self.link, dict(st_uid=1000)), (self.binary, dict(st_uid=1000)),
                             (self.binary, dict(st_mode=stat.S_IFREG | 0o775)),
                             (self.binary, dict(st_mode=stat.S_IFLNK))):
            with patch.dict(vars(item), change):
                self.refused()
        with patch.object(Path, 'read_bytes', return_value=b'/tmp/kwin_wayland\0'):
            self.refused()
        with patch.object(Path, 'readlink', autospec=True, side_effect=PermissionError) as hidden:
            self.refused()
            hidden.assert_any_call(Path('/proc/41/exe'))

    def test_changed_reservation_blocks_before_observer(self):
        self.baseline()
        with patch.object(virtual, 'observer') as observer, patch.object(virtual, 'command') as command:
            for obj, change in ((vars(self.sock), dict(st_ino=8)), (self.files, {'/proc/42/stat': self.process(42, ticks=124)}),
                                (self.files, {'/proc/41/stat': self.process(41, ticks=124)}),
                                (self.replies, {'org.kde.KWin.ScreenShot2': 44})):
                with patch.dict(obj, change):
                    self.assertRaises(RecipeBlocked, virtual.start, self.scope)
            observer.assert_not_called()
            command.assert_not_called()
            self.scope.initialize.assert_not_called()

    def test_new_compositor_under_the_same_listener_fails_at_baseline(self):
        self.peer.getsockopt.return_value = struct.pack('3i', 41, 1000, 1000)
        self.reserve()
        self.target.started = self.target._created_root = True
        self.programs[43] = self.programs[42]
        self.files['/proc/43/status'] = self.files['/proc/42/status']
        self.files['/proc/43/stat'] = self.process(43)
        self.replies.update({'org.kde.KWin': 43, 'org.kde.KWin.ScreenShot2': 43, 43: '/unit'})
        self.assertRaises(RecipeBlocked, shell_checks.before_fixtures, self.ctx)
        self.assertFalse(hasattr(self.target, 'shell_baseline'))

    def test_change_after_observer_blocks_before_enable_panel_and_input(self):
        self.baseline()
        original = self.resident.return_value
        for env in ([], [b'WAYLAND_DISPLAY=wayland-0'], [b'WAYLAND_DISPLAY=/run/user/1000/wayland-17'],
                    original * 2, original + [b'WAYLAND_SOCKET=']):
            with self.subTest(environment=env):
                self.resident.return_value = env
                self.assertRaises(RecipeBlocked, virtual._resident, self.scope, {'pid': 50, 'start': '67'})
        for change in ('inode', 'resident'):
            self.target.shell_baseline = self.ctx.recipe
            self.sock.st_ino = 7
            self.resident.return_value = original

            def swap(scope):
                if change == 'inode':
                    self.sock.st_ino = 8
                else:
                    self.resident.return_value = [b'WAYLAND_DISPLAY=/run/user/1000/wayland-17']

            with patch.object(virtual, 'observer', side_effect=swap) as observer, \
                    patch.object(virtual.Outputs, 'confirm', return_value=[]), patch.object(virtual, 'command') as cmd, \
                    patch.object(virtual, '_mouse') as mouse, patch.object(virtual, 'quiet_panel') as panel:
                self.assertRaises(RecipeBlocked, virtual.start, self.scope)
                observer.assert_called_once()
                self.scope.defer.assert_not_called()
                cmd.assert_not_called()
                mouse.assert_not_called()
                panel.assert_not_called()


class Layout(unittest.TestCase):
    def setUp(self):
        self.ctx = SimpleNamespace(environment={'placement_details': {}}, call=Mock(), target=Mock(root='/tmp/virtual'),
                                   recipe=recipe('monitors.display_changed'), _press_open=False, _deadline=0)
        self.outputs = virtual.Outputs(self.ctx)

    def test_no_single_mirrored_scaled_extra_or_wrong_connector(self):
        for change in (dict(name='Virtual-0'), dict(name='DP-1'), dict(connected=False), dict(enabled=False),
                       dict(scale=1.25), dict(rotation=2), dict(pos=dict(x=0, y=0)), dict(size=dict(width=1280, height=800))):
            document = kscreen()
            document['outputs'][1].update(change)
            self.assertIsNone(virtual.layout(document, virtual.RIGHT, True), change)
        for n in (0, 1, 3):
            self.assertIsNone(virtual.layout(dict(outputs=(kscreen()['outputs'] * 2)[:n]), virtual.RIGHT, True))
        document = kscreen()
        document['outputs'].reverse()
        self.assertEqual([s['x'] for s in virtual.layout(document, virtual.RIGHT, True)], [0, 1920])
        self.assertIsNone(virtual.layout(document, virtual.RIGHT, False))

    def test_putgd_must_acknowledge_the_transition(self):
        self.outputs.epoch = 4
        with patch.object(virtual, 'command', return_value=json.dumps(kscreen())):
            for change in (dict(available=False), dict(protocol='qt-screens'), dict(outputs=1),
                           dict(outputs=True), dict(error='unknown'), dict(revision=4), dict(revision=None)):
                state = source()
                state['outputs'].update(change)
                self.ctx.call.return_value = dict(source=state)
                self.assertIsNone(self.outputs.observe(virtual.RIGHT), change)
            self.ctx.call.return_value = dict(source=source())
            self.assertEqual(self.outputs.observe(virtual.RIGHT)[1], 6)

    def test_restore_is_armed_before_a_partial_enable(self):
        scope = Scope(self.ctx)
        recheck = self.enterContext(patch.object(virtual, '_before_enable'))
        self.ctx.call.return_value = dict(source=source(1, 4))
        before = json.dumps(kscreen(False))
        with patch.object(virtual, 'command', side_effect=[before, RecipeBlocked('interrupted'), b'', before, before]) as cmd:
            with self.assertRaisesRegex(RecipeBlocked, 'interrupted'):
                self.outputs.enable(scope, 'peer')
            recheck.assert_called_once_with(scope, 'peer')
            self.assertEqual(scope.close(), [])
            self.assertEqual(cmd.call_args_list[2], call('/usr/bin/kscreen-doctor', 'output.Virtual-1.disable'))
        self.assertTrue(self.outputs.report['restored'])

    def test_move_and_return_need_fresh_layout_and_resident_receipts(self):
        scope = Scope(self.ctx)
        self.enterContext(patch.object(virtual, '_before_enable'))
        self.ctx.call.side_effect = [dict(source=source(n, epoch)) for n, epoch in [(1, 4), (2, 6), (2, 6), (2, 8), (1, 10)]]
        commands = [json.dumps(kscreen(False)), b'', json.dumps(kscreen()), json.dumps(kscreen()), b'',
                    json.dumps(kscreen(position=virtual.BELOW)), b'', b'', json.dumps(kscreen(False))]
        self.outputs.mouse = Mock(down={})
        with patch.object(virtual, 'command', side_effect=commands) as cmd, patch.object(virtual, '_mouse'):
            self.assertEqual(self.outputs.enable(scope, 'peer')[1]['x'], 1920)
            self.assertRaises(RecipeBlocked, self.outputs.place, 'unexpected')
            self.assertEqual(self.outputs.place(virtual.VERTICAL)[1]['y'], 1080)
            self.assertEqual(scope.close(), [])
        self.assertEqual([c.args[1] for c in cmd.call_args_list if c.args[1] != '-j'],
                         ['output.Virtual-1.enable', 'output.Virtual-1.position.0,1080',
                          'output.Virtual-1.position.1920,0', 'output.Virtual-1.disable'])
        self.assertEqual([r['putgd_revision'] for r in self.outputs.report['layouts']], [4, 6, 8, 10])
        self.assertTrue(self.outputs.report['restored'])

    def test_cleanup_failure_is_visible_and_disable_still_attempted(self):
        self.outputs.moving = True
        with patch.object(virtual, 'command', side_effect=[RecipeBlocked('move failed'), b'']) as cmd, \
                patch.object(self.outputs, 'confirm', side_effect=RecipeBlocked('restore failed')):
            self.assertRaisesRegex(RecipeBlocked, 'restore failed', self.outputs.restore)
            self.assertEqual(cmd.call_args.args[1], 'output.Virtual-1.disable')
        self.assertFalse(self.outputs.report['restored'])


class Transport(unittest.TestCase):
    def setUp(self):
        self.ctx = SimpleNamespace(environment={'placement_details': {}}, recipe=recipe('monitors.drag_across'),
                                   target=Mock(), _cursor=Mock(), note=Mock())
        self.outputs = virtual.Outputs(self.ctx)
        self.outputs.position = virtual.RIGHT
        self.outputs.mouse = Mock(down={})

    def test_point_translation_in_both_orientations_and_only_a_held_crossing(self):
        point = self.outputs.point
        self.assertEqual(point(1, 20, 30, *virtual.SIZE), (1940, 30))
        for args in [(2, 10, 20, *virtual.SIZE), (0, 1920, 30, *virtual.SIZE), (0, -1, 30, *virtual.SIZE),
                     (1, 0, 1080, *virtual.SIZE), (1, 2, 3, 3840, 1080)]:
            self.assertRaises(RecipeBlocked, point, *args)
        self.outputs.mouse.down = {1: True}
        self.assertEqual(point(0, 2340, 500, *virtual.SIZE), (2340, 500))
        self.outputs.position = virtual.BELOW
        self.assertEqual(point(1, 20, 30, *virtual.SIZE), (20, 1110))
        self.assertRaises(RecipeBlocked, point, 0, 2340, 500, *virtual.SIZE)

    def test_refuse_press_or_motion_without_real_cursor_readback(self):
        self.ctx._cursor.return_value = [20, 30]
        with patch.object(self.outputs, 'observe', return_value=True), patch.object(virtual.time, 'sleep'):
            for down in (None, True):
                self.assertRaises(RecipeBlocked, self.outputs.pointer, 1, 20, 30, *virtual.SIZE, 'left', down)
            self.outputs.mouse.button.assert_not_called()
            self.ctx._cursor.side_effect = [[20, 30], [1840, 30], [1940, 30]]
            self.outputs.pointer(1, 20, 30, *virtual.SIZE, 'left', None)
            self.assertEqual(self.outputs.mouse.rel.call_args_list[-2:], [call(1920, 0), call(100, 0)])

    def test_held_crossing_uses_only_the_remaining_distance(self):
        self.outputs.mouse.down = {1: True}
        self.ctx._cursor.side_effect = [[1874, 300], [1919, 300], [1919.25, 300], [1932.25, 300.125]]
        with patch.object(virtual.time, 'sleep'):
            self.outputs.pointer(0, 1932, 300, *virtual.SIZE, 'left', None)
        self.assertEqual(self.outputs.mouse.rel.call_args_list, [call(58, 0), call(13, 0), call(13, 0)])
        self.outputs.mouse.button.assert_not_called()

    def test_fractional_readback_must_resolve_to_one_pixel(self):
        with patch.object(self.outputs, 'observe', return_value=True):
            self.ctx._cursor.return_value = [20.5, 30]
            for down in (None, True):
                self.assertRaises(RecipeBlocked, self.outputs.pointer, 0, 20, 30, *virtual.SIZE, 'left', down)
            self.outputs.mouse.rel.assert_not_called()
            self.ctx._cursor.return_value = [19.75, 30.25]
            self.outputs.pointer(0, 20, 30, *virtual.SIZE, 'left', True)
            self.outputs.mouse.button.assert_called_once_with('left', True)

    def test_eis_loss_blocks_move_press_release_and_detach(self):
        from tools.lab.desktop_input import NoInput
        mouse = self.outputs.mouse
        mouse.rel.side_effect = mouse.button.side_effect = mouse.close.side_effect = NoInput()
        self.ctx._cursor.side_effect = [[19, 30], [20, 30]]
        with patch.object(self.outputs, 'observe', return_value=True):
            for down in (None, True):
                self.assertRaises(RecipeBlocked, self.outputs.pointer, 0, 20, 30, *virtual.SIZE, 'left', down)
        mouse.down = {1: True}
        self.assertRaises(RecipeBlocked, self.outputs.release, 'left')
        self.assertRaises(RecipeBlocked, self.outputs.detach)
        self.ctx.target._verify_endpoints.assert_called_once_with()
        self.assertEqual(mouse.button.call_args_list, [call('left', True), call('left', False)])
        self.assertIsNone(self.ctx.target._virtual_outputs)

    def test_expired_release_budget_sends_nothing(self):
        self.outputs.mouse.down = {1: True}
        self.ctx.target.io_timeout.side_effect = TimeoutError()
        self.assertRaises(RecipeBlocked, self.outputs.release, 'left')
        self.outputs.mouse.button.assert_not_called()

    def test_named_frames_refuse_short_reads_without_vnc_fallback(self):
        self.outputs.reader = ['private-reader']
        target = SimpleNamespace(_virtual_outputs=self.outputs, vnc=Mock())
        with patch.object(virtual.subprocess, 'check_output', return_value=b'') as read:
            for head in (0, 1):
                self.assertRaises(RecipeBlocked, Target._read_display, target, head, 3)
                self.assertEqual(read.call_args.args[0][-1], virtual.NAMES[head])
        target.vnc.assert_not_called()

    def test_release_uses_the_held_eis_mouse_without_moving(self):
        self.outputs.mouse.down = {1: True}
        target = SimpleNamespace(_virtual_outputs=self.outputs, vnc=Mock(), _verify_endpoints=Mock(), heartbeat=Mock())
        Target._release_pointer(target, 0, 0, *virtual.SIZE, head=1)
        target._verify_endpoints.assert_called_once()
        self.outputs.mouse.button.assert_called_once_with('left', False)
        self.outputs.mouse.rel.assert_not_called()
        target.vnc.assert_not_called()

    def test_duplicate_or_stale_frames_cannot_pass_input_setup(self):
        self.ctx.target = Mock()
        self.ctx.target.capture_image.side_effect = lambda head: head
        wall = Mock()
        wall.difference.side_effect = lambda image, head: (None if head == 0 else (1, 2, 3, 4), 0)
        def wait(predicate, message, timeout):
            if not predicate():
                raise RecipeFailed(message)
        self.ctx.wait = wait
        self.assertRaises(RecipeFailed, self.outputs.verify, wall)
        self.assertNotIn('confirmed_input', self.outputs.report)

    def test_drag_crosses_the_actual_seam_with_original_deliberate_shifts(self):
        wall = Fixture(monitors=virtual.layout(kscreen(), virtual.RIGHT, True))
        with patch.object(monitors, '_keys', return_value=nullcontext(wall)), \
                patch.object(monitors.marker, 'fresh', side_effect=lambda *args: nullcontext(Mock())), \
                patch.object(monitors, '_region') as take, patch.object(monitors, '_marked'), \
                patch.object(monitors, '_spoilt', side_effect=lambda ctx, look, *faults: look()) as spoilt:
            monitors.drag_across(SimpleNamespace())
        self.assertEqual([(c.args[2], c.args[3]) for c in take.call_args_list],
                         [([240, 200, 301, 203], 0), ([2160, 200, 301, 203], 1), ([1640, 300, 700, 200], 0)])
        self.assertEqual(len(spoilt.call_args.args[2:]), 4)
