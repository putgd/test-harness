"""Offline refusal and outcome checks. No real display, credentials or D-Bus."""
from contextlib import nullcontext
import hashlib
import json
import os
import shlex
import signal
import sys
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from tests.desktop.offline import setUpModule, tearDownModule  # noqa: F401
import suite_plan
from tools.lab.map_suite import proof
from tools.lab.surface_driver import critical, run
from tools.lab.surface_driver.api import RecipeBlocked, RecipeFailed, Stopped
from tools.lab.surface_driver.context import DriverContext
from tools.lab.surface_driver.fixtures import checks_layout as layout, checks_lock as lock, checks_prompt, shell_checks as shell
from tools.lab.surface_driver.fixtures.checks_keyring import COLLECTION, LOGIN, ROOT, SERVICE, SESSION
from tools.lab.surface_driver.fixtures.checks_prompt import StartupRing
from tools.lab.surface_driver.recipes import events, in_turn, keyring, shorteners, tray


def expect(ok, words):
    if not ok:
        raise RecipeFailed(words)


def blocked(words):
    raise RecipeBlocked(words)


class Admission(unittest.TestCase):
    def test_exact_names_only_and_no_rotation(self):
        for name, action in ((shell.PANEL, 'event.panel-theme-changed'), (shell.KEYBOARD, 'shortcut.layout-change'),
                             (shell.PROMPT, 'event.keyring-unlock'), (shell.LOCK, 'shortcut.locked-session')):
            r, = run.discover(name)
            self.assertEqual((r.interactions, r.destinations, r.needs), ((action,), ('local',), ()))
            self.assertIs(r.red, keyring._starts_without if name == shell.PROMPT else in_turn.red)
            self.assertEqual('unsafe', suite_plan.classify(r, shell.SESSION[name])[0])
            self.assertIsNone(suite_plan.suite.parked(name, shell.SESSION[name], 'container'))
            ctx = NS(recipe=r, host='container', target=NS(), fixture=Mock(), red=False, while_starting=nullcontext)
            self.assertRaises(RecipeBlocked, r.function, ctx)
            ctx.fixture.assert_not_called()

    def test_exact_session_and_package(self):
        for desktop, package, env in (
            (shell.MINT, 'deb', dict(XDG_SESSION_TYPE='x11', XDG_CURRENT_DESKTOP='X-Cinnamon', DISPLAY=':0')),
            (shell.GNOME, 'rpm', dict(XDG_SESSION_TYPE='wayland', XDG_CURRENT_DESKTOP='GNOME'))):
            with patch.dict(os.environ, env, clear=True):
                args = NS(desktop=desktop, package=package)
                shell._session_job(args, {}, desktop)
                self.assertRaises(RecipeBlocked, shell._session_job, args, {'privateSource': False}, desktop)
                for other in [dict(package='appimage'), dict(desktop='other'), dict(boat_id='x'), dict(_live_admitted=True)]:
                    with patch.dict(vars(args), other):
                        self.assertRaises(RecipeBlocked, shell._session_job, args, {}, desktop)
                for key in ('XDG_SESSION_TYPE', 'AWS_PROFILE', 'HTTPS_PROXY', 'SECRET_SERVICE_BUS_NAME',
                            'DBUS_SYSTEM_BUS_ADDRESS', 'DCONF_PROFILE'):
                    with patch.dict(os.environ, {key: 'foreign'}):
                        self.assertRaises(RecipeBlocked, shell._session_job, args, {}, desktop)

    def test_foreign_and_wrong_uid_bus_peers_are_refused(self):
        with patch.object(shell.socket, 'socket') as connection, patch.object(Path, 'read_text', return_value='systemd'):
            peer = connection.return_value.__enter__.return_value
            for pid, uid in ((0, 1000), (123, 0)):
                peer.getsockopt.return_value = shell.struct.pack('3i', pid, uid, 1000)
                self.assertRaises(RecipeBlocked, shell.local_bus, '/pod/bus', 1000)
            peer.getsockopt.return_value = shell.struct.pack('3i', 123, 1000, 1000)
            shell.local_bus('/pod/bus', 1000)

    def test_wrong_build_bus_and_dirty_build(self):
        build = dict(gitCommit='a' * 40, dirty=False)
        scope = NS(ctx=NS(environment=dict(observed_build=build, build='a' * 40),
                          call=Mock(return_value={'build': build})))
        with patch.object(shell, 'identity', return_value=dict(pid=300, start='1')), \
                patch.object(shell, '_verify_resident'), patch.object(Path, 'read_bytes') as env:
            env.return_value = ('DBUS_SESSION_BUS_ADDRESS=' + shell.BUS).encode()
            self.assertEqual(shell.installed(scope)['pid'], 300)
            with patch.dict(build, dirty=True):
                self.assertRaises(RecipeBlocked, shell.installed, scope)
            with patch.dict(build, gitCommit='b' * 40):
                self.assertRaises(RecipeBlocked, shell.installed, scope)
            env.return_value = b'DBUS_SESSION_BUS_ADDRESS=unix:path=/outside'
            self.assertRaises(RecipeBlocked, shell.installed, scope)


class ScreenLock(unittest.TestCase):
    def assertRefused(self, reason, action, *args):
        with self.assertNoLogs(level='DEBUG'), self.assertRaises(RecipeBlocked) as caught:
            action(*args)
        error = caught.exception
        self.assertEqual((error.reason, str(error)), (reason, reason))
        if error.__context__ is not None:
            self.assertTrue(error.__suppress_context__)

    def test_job_refusals_only_identify_the_failed_stage(self):
        seat = lock.Seat.__new__(lock.Seat)
        seat.ctx = NS(recipe=NS(name=shell.LOCK), desktop=shell.GNOME)
        job = '0::/system.slice/lab-test.service'
        mount = '1 2 3 / /run rw - tmpfs tmpfs rw'
        with patch.object(shell, '_private', return_value=None), patch.object(lock, 'SOCKET') as sock, \
                patch.object(Path, 'read_text') as read:
            read.side_effect = ['foreign-job-marker']
            self.assertRefused('cannot verify the dedicated GNOME checks job', seat._job)
            read.side_effect = [job, OSError('mount-error-marker')]
            self.assertRefused('cannot verify private system bus mounts', seat._job)
            sock.resolve.assert_not_called()
            sock.resolve.return_value = sock
            sock.is_socket.return_value = True
            sock.stat.return_value = NS(st_uid=12345)
            read.side_effect = [job, mount]
            self.assertRefused('cannot verify the system bus socket', seat._job)
            sock.stat.side_effect = OSError('socket-error-marker')
            read.side_effect = [job, mount]
            self.assertRefused('cannot verify the system bus socket', seat._job)

    @patch.object(os, 'getuid', return_value=1000)
    def test_bus_refusals_hide_peer_service_and_query_details(self, uid):
        connect = Mock()
        gio = NS(DBusConnectionFlags=NS(AUTHENTICATION_CLIENT=1, MESSAGE_BUS_CONNECTION=2),
                 DBusConnection=NS(new_for_address_sync=connect), DBusCallFlags=NS(NO_AUTO_START=1))
        repository = NS(Gio=gio, GLib=NS(Error=ValueError, Variant=Mock()))
        scope = Mock()
        with patch.dict('sys.modules', {'gi': NS(repository=repository), 'gi.repository': repository}), \
                patch.object(lock.Seat, '_job'), patch.object(shell, 'local_bus') as peer:
            peer.side_effect = RecipeBlocked('peer-marker')
            self.assertRefused('cannot verify the system bus peer', lock.Seat, scope)
            connect.assert_not_called()
            peer.side_effect = None
            connect.side_effect = ValueError('connection-marker')
            self.assertRefused('cannot connect to the system bus', lock.Seat, scope)
            connect.side_effect = None
            connect.return_value.call_sync.side_effect = ValueError('service-marker')
            self.assertRefused('cannot verify the login service', lock.Seat, scope)
            seat = lock.Seat.__new__(lock.Seat)
            seat.bus = connect.return_value
            seat.owner = 'owner-marker'
            self.assertRefused('cannot identify the designated display session', seat._display)
            with patch.object(lock.Seat, '_call', side_effect=[('owner-marker',), (123,)]), \
                    patch.object(Path, 'stat', return_value=NS(st_uid=0)), \
                    patch.object(Path, 'read_text', return_value='process-marker'):
                self.assertRefused('cannot verify the login service', lock.Seat, scope)
            scope.ctx.target.key.assert_not_called()

    def test_no_foreign_bus_mount(self):
        tmp = '1 2 3 / /run rw - tmpfs tmpfs rw'
        lock._private_bus([tmp])
        self.assertRefused('cannot verify private system bus mounts', lock._private_bus, [])
        for path in ('/run/dbus', '/run/dbus/system_bus_socket'):
            self.assertRefused('cannot verify private system bus mounts', lock._private_bus,
                               [tmp, '1 2 3 / ' + path + ' rw - tmpfs mount-marker rw'])

    @patch.object(os, 'getuid', return_value=1000)
    def test_only_the_callers_unique_local_seat(self, uid):
        path = lock.ROOT + '/session/c1'
        sessions = [('c1', 1000, 'lab', 'seat0', path)]
        props = dict(Id='c1', Name='lab', User=(1000, '/user'), Type='wayland', Class='user',
                     Active=True, Remote=False, LockedHint=False)
        self.assertIs(lock._seat(sessions, path, props, 'c1'), False)
        identity = 'cannot verify the display session identity'
        self.assertRefused(identity, lock._seat, [('', *sessions[0][1:])], path, props | dict(Id=''), '')
        for wrong, reason in (
                (dict(Id='c2'), identity), (dict(Name='other'), identity),
                (dict(User=(1234, '/other')), identity),
                (dict(Type='tty'), 'expected a Wayland display session'),
                (dict(Class='greeter'), 'expected a user session'),
                (dict(Active=False), 'cannot verify an active display session'),
                (dict(Remote=True), 'cannot verify a local display session'),
                (dict(LockedHint='false'), 'cannot verify the session lock state')):
            with self.subTest(reason=reason):
                self.assertRefused(reason, lock._seat, sessions, path, props | wrong, 'c1')
        for rows in ([], sessions * 2):
            self.assertRefused('expected exactly one session in the checks pod', lock._seat, rows, path, props, 'c1')
        self.assertRefused(identity, lock._seat, sessions, path + '2', props, 'c1')
        self.assertRefused(identity, lock._seat, [sessions[0][:-1]], path, props, 'c1')
        self.assertRefused(identity, lock._seat, [sessions[0] + ('extra',)], path, props, 'c1')
        foreign = [('c1', 1000, 'lab', 'seat-marker', path)]
        self.assertRefused('the display session is not on the expected seat', lock._seat, foreign, path, props, 'c1')

    def test_display_is_bound_to_session_leader_not_the_driver_service(self):
        seat = lock.Seat.__new__(lock.Seat)
        seat.owner = ':1.2'
        path = lock.ROOT + '/session/c1'
        first = [('/user',), (('c1', path),), ({'Leader': 145, 'Id': 'c1'},)]
        seat._call = Mock(side_effect=first + [(path,)])
        self.assertEqual(seat._display(), (path, 145, 'c1'))
        self.assertEqual(seat._call.call_args.args[-2:], ('(u)', 145))
        seat._call = Mock(side_effect=first + [('/other',)])
        self.assertRefused('cannot verify the display session leader', seat._display)
        seat._call = Mock(side_effect=[('/user',), (('id-marker', '/path-marker'),)])
        self.assertRefused('cannot identify the designated display session', seat._display)

    def test_no_unlock_of_inherited_or_changed_session(self):
        seat = lock.Seat.__new__(lock.Seat)
        seat.unlock_sent = False
        seat.ours, seat.owner, seat.path = False, ':1.2', '/seat'
        seat.leader, seat.ident = 123, 'c1'
        seat._job, seat._owner, seat._display, seat._call = Mock(), Mock(return_value=':1.2'), Mock(return_value=('/seat', 456, 'c1')), Mock()
        seat.unlock()
        seat.ours = True
        self.assertRefused('the display session changed during the lock check', seat.unlock)
        seat._owner.return_value = ':1.3'
        self.assertRefused('the login service changed during the lock check', seat.unlock)
        self.assertEqual(seat._job.call_count, 2)
        seat._display.assert_called_once_with()
        seat._call.assert_not_called()

    def test_last_leader_check_still_blocks_input(self):
        seat = lock.Seat.__new__(lock.Seat)
        seat.ctx = NS(target=Mock())
        seat.ours, seat.owner, seat.path, seat.leader = False, ':1.2', '/seat', 123
        seat._job = Mock()
        seat._owner = Mock(return_value=seat.owner)
        seat.ident = 'c1'
        seat._display = Mock(return_value=(seat.path, seat.leader, seat.ident))
        seat._call = Mock(side_effect=[([],), ({'Leader': 456},)])
        self.assertRefused('the session leader changed during the lock check', seat.lock, ['meta_l', 'l'])
        seat.ctx.target.key.assert_not_called()

    @patch.object(os, 'getuid', return_value=1000)
    def test_session_id_stays_bound_through_the_last_read_before_lock_or_unlock(self, uid):
        path = lock.ROOT + '/session/c1'
        for ours in (False, True):
            for display, reported in (('c1', ''), ('c1', 'c2'), ('c2', 'c2')):
                with self.subTest(ours=ours, display=display, reported=reported):
                    seat = lock.Seat.__new__(lock.Seat)
                    seat.ctx = NS(target=Mock(), wait=Mock())
                    seat.ours, seat.unlock_sent = ours, False
                    seat.owner, seat.path, seat.leader, seat.ident = ':1.2', path, 123, 'c1'
                    seat._job, seat._owner = Mock(), Mock(return_value=seat.owner)
                    seat._display = Mock(return_value=(path, 123, display))
                    sessions = [(reported, 1000, 'lab', 'seat0', path)]
                    props = dict(Id=reported, Leader=123, Name='lab', User=(1000, '/user'),
                                 Type='wayland', Class='user', Active=True, Remote=False, LockedHint=ours)
                    seat._call = Mock(side_effect=[(sessions,), (props,)])
                    reason = ('cannot verify the display session identity' if display == 'c1'
                              else 'the display session changed during the lock check')
                    if ours:
                        self.assertRefused(reason, seat.unlock)
                    else:
                        self.assertRefused(reason, seat.lock, ['meta_l', 'l'])
                    self.assertEqual(seat._call.call_count, 2 if display == 'c1' else 0)
                    seat.ctx.target.key.assert_not_called()
                    seat.ctx.wait.assert_not_called()

    def test_only_unlock_after_our_verified_transition(self):
        seat = lock.Seat.__new__(lock.Seat)
        seat.unlock_sent = False
        seat.ours, seat.owner, seat.path = False, ':1.2', '/seat'
        seat.ctx = NS(wait=lambda fn, *a, **kw: self.assertTrue(fn()), target=Mock())
        seat.locked = Mock(side_effect=[True, False, True, True, False])
        seat._call = Mock()
        self.assertRaises(RecipeBlocked, seat.lock, ['meta_l', 'l'])
        seat.ctx.target.key.assert_not_called()
        seat.lock(['meta_l', 'l'])
        self.assertIs(seat.unlock(), True)
        self.assertIs(seat.unlock(), False)
        seat._call.assert_called_once_with(':1.2', '/seat', lock.LOGIN + '.Session', 'Unlock')

    def test_cleanup_confirms_an_interrupted_unlock_without_repeating_it(self):
        seat = lock.Seat.__new__(lock.Seat)
        seat.ours, seat.unlock_sent, seat.owner, seat.path = True, False, ':1.2', '/seat'
        seat.locked = Mock(side_effect=[True, False])
        seat._call = Mock()
        seat.ctx = NS(wait=Mock(side_effect=Stopped('deadline')))
        self.assertRaises(Stopped, seat.unlock)
        seat.ctx.wait = lambda fn, *a, **kw: self.assertTrue(fn())
        seat.unlock()
        self.assertFalse(seat.ours)
        seat._call.assert_called_once_with(':1.2', '/seat', lock.LOGIN + '.Session', 'Unlock')

    def test_deadline_after_observed_lock_recovers_before_bus_close(self):
        order = []
        ctx = NS(target=Mock(root='/private'), _deadline=0)
        scope = shell.Scope(ctx)
        bus = NS(close_sync=lambda arg: order.append('closed'))
        gio = NS(DBusConnectionFlags=NS(AUTHENTICATION_CLIENT=1, MESSAGE_BUS_CONNECTION=2),
                 DBusConnection=NS(new_for_address_sync=Mock(return_value=bus)))
        def wait(predicate, *args, **kwargs):
            self.assertTrue(predicate())
            if ctx._deadline == 0:
                raise Stopped('deadline')
        ctx.wait = wait
        repository = NS(Gio=gio, GLib=NS())
        with patch.dict('sys.modules', {'gi': NS(repository=repository), 'gi.repository': repository}), \
                patch.object(shell, 'local_bus'), patch.object(Path, 'stat', return_value=NS(st_uid=0)), \
                patch.object(Path, 'read_text', return_value='systemd-logind'), \
                patch.multiple(lock.Seat, _job=Mock(), _owner=Mock(return_value=':1.2'), _call=Mock(return_value=(123,)),
                               _display=Mock(return_value=('/seat', 145, 'c1')),
                               locked=Mock(side_effect=[False, False, True, True, False])):
            seat = lock.Seat(scope)
            seat._call = lambda owner, path, interface, method: order.append(method)
            self.assertRaises(Stopped, seat.lock, ['meta_l', 'l'])
            self.assertEqual(scope.close(), [])
        self.assertEqual(order, ['Unlock', 'closed'])
        self.assertFalse(seat.ours)


class Prompt(unittest.TestCase):
    def saved(self):
        ring = StartupRing.__new__(StartupRing)
        ring.label, ring.path = 'Garden', ROOT + '/collection/testing'
        ring.item = ring.path + '/8'
        data = {(ROOT, 'Collections'): [LOGIN, ring.path], (ring.path, 'Items'): [ring.item],
                (ring.path, 'Label'): ring.label, (ring.path, 'Locked'): False}
        ring.get = lambda path, name: data.get((path, name), [])
        ring.default = Mock(return_value=ring.path)
        return ring, data

    def test_deletion_waits_for_exact_item(self):
        ring, data = self.saved()
        scope = Mock()
        def delayed(deleted, *args, **kwargs):
            scope.patch.assert_called_once_with({'preferences': {'unlockCredentialsAtStartup': False}, 'shorteners': []})
            self.assertFalse(deleted())
            self.assertEqual(ring.item, ring.path + '/8')
            data[ring.path, 'Items'] = []
            self.assertTrue(deleted())
        scope.ctx.wait.side_effect = delayed
        ring.remove(scope)
        scope.ctx.wait.assert_called_once()
        self.assertIsNone(ring.item)

    def test_delete_timeout_restores_alias_and_deletes_only_the_owned_collection(self):
        ring, data = self.saved()
        def ask(path, interface, method, *args):
            if method == 'SetAlias':
                ring.default.return_value = LOGIN
            if method == 'Delete':
                data[ROOT, 'Collections'] = [LOGIN]
                return ('/',)
        ring.ask = Mock(side_effect=ask)
        scope = shell.Scope(NS(target=NS(root='/private'), _deadline=0, wait=Mock(side_effect=RecipeFailed('timeout'))))
        scope.patch = Mock()
        scope.defer('restore', ring.restore, priority=-1)
        scope.defer('remove', lambda: ring.remove(scope))
        self.assertEqual(scope.close(), ['remove: RecipeFailed'])
        self.assertEqual([call.args for call in ring.ask.call_args_list],
                         [(ROOT, SERVICE, 'SetAlias', '(so)', 'default', LOGIN), (ring.path, COLLECTION, 'Delete')])

    def test_foreign_item_during_deletion_is_never_removed(self):
        ring, data = self.saved()
        scope = Mock()
        scope.patch.side_effect = lambda patch: data.update({(ring.path, 'Items'): [ring.path + '/9']})
        scope.ctx.wait.side_effect = lambda predicate, *a, **kw: predicate()
        ring.ask = Mock()
        self.assertRaises(RecipeBlocked, ring.remove, scope)
        self.assertRaises(RecipeBlocked, ring.restore)
        ring.ask.assert_not_called()

    def test_only_new_item_in_our_own_collection(self):
        ring = StartupRing.__new__(StartupRing)
        ring.label, ring.path, ring.item = 'Garden', ROOT + '/collection/testing', None
        ring.default = lambda: ring.path
        data = {(ROOT, 'Collections'): [LOGIN, SESSION, ring.path], (ring.path, 'Items'): [ring.path + '/8'],
                (ring.path, 'Label'): ring.label, (ring.path, 'Locked'): False}
        ring.get = lambda path, name: data.get((path, name), [])
        ring.after_store()
        self.assertFalse(ring.locked())
        for wrong in ({(LOGIN, 'Items'): ['other']}, {(ring.path, 'Items'): []}, {(ring.path, 'Label'): 'Other'},
                      {(ring.path, 'Items'): [ring.path + '/9']}, {(ROOT, 'Collections'): [LOGIN, SESSION]}):
            with patch.dict(data, wrong):
                self.assertRaises(RecipeBlocked, ring.locked)
        ring.path = LOGIN
        self.assertRaises(RecipeBlocked, ring.owned)

    def question(self, delay, words, verify=lambda: None):
        now = [0.]
        ctx = NS(blocked=blocked, expect=expect, note=Mock())
        ring = NS(label='Garden', locked=lambda: True, prompter=lambda: (':1.2', 123))
        with patch.object(keyring, 'time', NS(monotonic=lambda: now[0], sleep=lambda t: now.__setitem__(0, now[0]+t))), \
                patch.object(keyring, '_field', side_effect=lambda ctx: (1, 2, 3, 4) if now[0] >= delay else None), \
                patch.object(keyring, '_screen', return_value=(None, words)), \
                patch.object(keyring.monitors, '_proves', return_value=nullcontext()), patch.object(keyring.monitors, '_save'):
            return keyring._pod_question(ctx, ring, 0, verify)

    def test_missing_early_late_foreign_and_unreadable_prompt(self):
        words = 'Enter password to unlock the Garden keyring'
        self.assertEqual(self.question(3, words), (1, 2, 3, 4))
        self.assertRaises(RecipeBlocked, self.question, 0, words)
        self.assertRaises(RecipeBlocked, self.question, 3, words.replace('Garden', 'Other'))
        self.assertRaises(RecipeBlocked, self.question, 3, '')
        self.assertRaises(RecipeBlocked, self.question, 20, 'Clock', lambda: blocked('wrong resident'))
        self.assertRaises(RecipeFailed, self.question, 20, 'Clock')
        self.assertRaises(RecipeFailed, self.question, 8, words)

    def startup(self, *, interrupt=False, red=False):
        events = []
        screen = NS(now=0., started=False, answered=False, dismissed=False)
        def field(ctx):
            if screen.started and screen.now >= 3 and not (screen.answered or screen.dismissed):
                return (1, 2, 3, 4)
        def call(method):
            if method == 'settings.get':
                return {'document': dict(profiles=[], shorteners=[{'id': shorteners.SHORT}],
                                         preferences=dict(unlockCredentialsAtStartup=not red))}
            self.assertEqual(method, 'ui.snapshot')
            state = 'locked' if screen.started and not screen.answered else 'untested'
            events.append(state)
            return {'shortenerStatus': {shorteners.SHORT: state}}
        def restart(env, before):
            before()
            screen.started = True
        def setup(ctx, method, option, path):
            self.assertEqual((method, option), ('setup.storeShortenerKey', '--key-file'))
            self.assertEqual(Path(path).stat().st_mode & 0o777, 0o600)
            self.assertTrue(Path(path).read_bytes().endswith(b'\n'))
        def answer(ctx, ring, box):
            ctx._frames_withheld = 'typing'
            if interrupt:
                raise Stopped('deadline')
            screen.answered = True
        def key(keys):
            self.assertEqual(keys, ['esc'])
            self.assertTrue(red or ctx._frames_withheld)
            screen.dismissed = True
            events.append('escape')
        def save(ctx, label, image):
            self.assertFalse(ctx._frames_withheld)
            events.append(label)
        ctx = NS(target=NS(root='/private', key=key), _deadline=0, red=red, _frames_withheld=None,
                 call=call, blocked=blocked, expect=expect, wait=lambda fn, why, **kw: expect(fn(), why),
                 accessible=lambda query: [dict(pid=123, states=dict(focused=True))],
                 note=Mock(), clear_screen=Mock(), break_here=Mock(), _fixture_manager=NS(scope=NS(restart=restart)))
        scope = shell.Scope(ctx)
        scope.patch, scope.json = Mock(), Mock(return_value=True)
        ring = Mock(label='Garden', prompt=None, locked=lambda: not screen.answered, prompter=lambda: (':1.2', 123))
        ring.remove.side_effect = lambda scope: events.append('remove')
        clock = NS(monotonic=lambda: screen.now, sleep=lambda t: setattr(screen, 'now', screen.now + t))
        words = lambda ctx: (None, 'Enter password to unlock the Garden keyring' if field(ctx) else 'Clock')
        with tempfile.TemporaryDirectory() as root, patch.object(shell, 'session', return_value=nullcontext(scope)), \
                patch.object(shell, 'installed', side_effect=['first', 'second']), \
                patch.object(checks_prompt, 'StartupRing', return_value=ring), patch.object(shorteners, '_setup', setup), \
                patch.multiple(keyring, time=clock, _screen=words, _field=field, _answer_synthetic=answer,
                               _no_question=lambda ctx, seconds: None if field(ctx) else ['clear']), \
                patch.multiple(keyring.monitors, _proves=Mock(return_value=nullcontext()), _save=save):
            scope.root = root
            if interrupt:
                self.assertRaises(Stopped, keyring._pod_startup, ctx)
            elif red:
                self.assertRaisesRegex(RecipeBlocked, 'did not suppress', keyring._pod_startup, ctx)
            else:
                keyring._pod_startup(ctx)
            self.assertEqual(scope.close(), [])
        self.assertIsNone(ctx._frames_withheld)
        return events

    def test_startup_reads_the_untested_key_after_unlock(self):
        self.assertEqual(self.startup(), ['untested', 'locked', 'question', 'untested', 'after', 'remove'])

    def test_interrupted_entry_and_unexpected_red_prompt_close_before_removal(self):
        self.assertEqual(self.startup(interrupt=True), ['untested', 'locked', 'question', 'escape', 'remove'])
        self.assertEqual(self.startup(red=True), ['untested', 'locked', 'escape', 'remove'])

    def test_prompt_still_visible_keeps_frames_private(self):
        box = (1, 2, 3, 4)
        ring = NS(prompt=((':1.2', 123), box))
        ctx = NS(_frames_withheld='typing')
        with patch.object(keyring, '_field', return_value=None), patch.object(keyring, '_no_question', return_value=None):
            self.assertRaises(RecipeBlocked, keyring._dismiss_synthetic, ctx, ring)
        self.assertTrue(ctx._frames_withheld)

    def test_foreign_field_never_gets_input(self):
        ring = NS(locked=lambda: True, prompter=lambda: (':1.2', 123), prompt=((':1.2', 123), (1, 2, 3, 4)))
        ctx = NS(target=Mock(), accessible=lambda query: [{'pid': 999}])
        with patch.object(keyring, '_field', return_value=(1, 2, 3, 4)):
            self.assertRaises(RecipeBlocked, keyring._answer_synthetic, ctx, ring, (1, 2, 3, 4))
        ctx.target.key.assert_not_called()

    def test_the_field_may_shrink_a_little_with_its_first_letter_but_not_move_away(self):
        first = (813, 528, 1076, 549)
        ring = NS(locked=lambda: True, prompter=lambda: (':1.2', 123), prompt=((':1.2', 123), first))
        ctx = NS(accessible=lambda query: [dict(pid=123, states=dict(focused=True))])
        for now, fine in ((first, True), ((813, 530, 1076, 548), True), ((813, 548, 1076, 569), False), (None, False)):
            with self.subTest(now), patch.object(keyring, '_field', return_value=now):
                if fine:
                    self.assertTrue(keyring._same_prompt(ctx, ring, first, focused=True))
                else:
                    self.assertRaisesRegex(RecipeBlocked, 'the field was at', keyring._same_prompt, ctx, ring, first)

    def test_changed_prompter_never_gets_input(self):
        ring = NS(locked=lambda: True, prompter=lambda: (':1.3', 123), prompt=((':1.2', 123), (1, 2, 3, 4)))
        ctx = NS(target=Mock(), _frames_withheld='typing')
        self.assertRaises(RecipeBlocked, keyring._answer_synthetic, ctx, ring, (1, 2, 3, 4))
        with patch.object(keyring, '_field', return_value=(1, 2, 3, 4)):
            self.assertRaises(RecipeBlocked, keyring._dismiss_synthetic, ctx, ring)
        self.assertTrue(ctx._frames_withheld)
        ctx.target.key.assert_not_called()


class Mint(unittest.TestCase):
    @staticmethod
    def _popup(fill=(46, 46, 51)):
        # A dim upper wallpaper and darker lower band. Only the last few rows and
        # part of the width form a panel-adjacent change at the usual threshold.
        panel, icon = (0, 460, 640, 500), [450, 470, 16, 18]
        before = Image.new('RGB', (640, 500), (47, 48, 50))
        before.paste((18, 18, 20), (0, 320, 540, 460))
        after = before.copy()
        box = (400, 121, 580, 460)
        after.paste((32, 32, 35), box)
        after.paste(fill, (401, 122, 579, 459))
        for row in range(13):
            y = 132 + row * 26
            after.paste('white' if fill[0] < 128 else 'black', (424, y, 510, y + 5))
        after.paste((32, 32, 35), (401, 276, 579, 277))
        return before, after, panel, icon, box

    def test_mint_dividers_must_span_the_popup_without_gaps(self):
        pixels = tray.tray_pixels
        edge, divider = (200, 200, 206), (223, 223, 223)
        before, after, panel, icon, box = self._popup((255, 255, 255))
        for strip in ((400, 121, 580, 122), (400, 459, 580, 460),
                      (400, 121, 401, 460), (579, 121, 580, 460)):
            after.paste(edge, strip)
        for row in (276, 332, 389):
            after.paste(divider, (400, row, 580, row + 1))

        def recover(image):
            seed = pixels.menu_box(before, image, panel, icon)
            self.assertIsNotNone(seed)
            return pixels.mint_panel_menu(before, image, panel, icon, seed)

        self.assertEqual(recover(after), box)
        for x, y, colour in ((400, 276, edge), (579, 332, edge), (490, 389, edge),
                             (400, 276, None), (579, 332, None), (490, 389, None),
                             (400, 277, divider), (401, 275, edge), (450, 121, divider)):
            with self.subTest(x=x, y=y, colour=colour):
                broken = after.copy()
                broken.putpixel((x, y), colour or before.getpixel((x, y)))
                self.assertIsNone(recover(broken))
        # Dark dividers match the edge, so a fill-colored gap could look
        # like an ordinary row even when both endpoints are still intact.
        dark_before, dark_after, _, _, _ = self._popup()
        for x in (401, 490, 578):
            with self.subTest(dark_gap=x):
                broken = dark_after.copy()
                broken.putpixel((x, 276), (46, 46, 51))
                seed = pixels.menu_box(dark_before, broken, panel, icon)
                self.assertIsNotNone(seed)
                self.assertIsNone(pixels.mint_panel_menu(dark_before, broken, panel, icon, seed))
        # Even a solid line cannot borrow a matching pixel from the wallpaper.
        before.putpixel((490, 276), divider)
        self.assertIsNone(recover(after))

    def test_mint_menu_recovers_only_one_framed_popup_anchored_to_the_icon(self):
        pixels = tray.tray_pixels
        for colour in ((255, 255, 255), (46, 46, 51)):
            before, after, panel, icon, box = self._popup(colour)
            seed = pixels.menu_box(before, after, panel, icon)
            self.assertIsNotNone(seed)
            self.assertEqual(pixels.mint_panel_menu(before, after, panel, icon, seed), box)
        self.assertGreater(seed[1], box[1])
        self.assertLess(seed[2], box[2])
        self.assertIsNone(pixels.mint_panel_menu(before, after, panel, [220, 470, 16, 18], seed))
        self.assertIsNone(pixels.mint_panel_menu(before, after, panel, icon, None))
        for fault, rect, colour in (
                ('second faint popup', (175, 300, 310, 460), (20, 20, 22)),
                ('nearby surface', (245, 220, 394, 459), (46, 46, 51)),
                ('same fill touching top', (401, 50, 579, 122), (46, 46, 51)),
                ('missing side', (400, 150, 401, 152), (47, 48, 50)),
                ('split menu', (400, 200, 580, 205), (47, 48, 50)),
                ('joined frames', (401, 170, 579, 172), (32, 32, 35)),
                ('blank panel neighbour', box, (46, 46, 51))):
            with self.subTest(fault=fault):
                other = after.copy()
                other.paste(colour, rect)
                found = pixels.menu_box(before, other, panel, icon)
                self.assertIsNotNone(found)
                self.assertIsNone(pixels.mint_panel_menu(before, other, panel, icon, found))

    def test_mint_panel_requires_the_same_icon_and_clear_desktop_before_the_click(self):
        before, after, panel, icon, _ = self._popup()
        faint = before.copy()
        faint.paste((20, 20, 22), (175, 300, 310, 460))
        two = after.copy()
        two.paste('white', (175, 300, 310, 460))
        for fault, current, rect in (('faint', faint, icon), ('two', two, icon),
                                     ('moved', before, [480, 470, 16, 18])):
            ctx = NS(host='container', desktop=shell.MINT, recipe=NS(name=shell.PANEL),
                     _input_poisoned=False, _press_open=False, _app_started=lambda: None, shell_failure=lambda **kw: None,
                     _dimensions=lambda head: before.size, _pointer_click=Mock(),
                     target=NS(capture_image=lambda head: current, pointer=Mock()))
            ctx.click_drawn = lambda *a, **kw: DriverContext.click_drawn(ctx, *a, **kw)
            with self.subTest(fault=fault), patch.object(tray.tray_pixels, 'locate', return_value=dict(rect=rect)), \
                    patch.object(tray, '_pixel_icon', return_value=(dict(rect=icon), panel, before)), \
                    patch.object(tray, '_menu_activity', return_value={}):
                with self.assertRaisesRegex(RecipeBlocked, 'before the input'):
                    tray._pixel_menu(ctx, [], [])
                ctx._pointer_click.assert_not_called()

    def test_mint_panel_reads_once_after_the_upper_rows_settle(self):
        from tools.lab.surface_driver.recipes import outcomes
        before, after, panel, icon, box = self._popup()
        partial = after.copy()
        partial.paste(before.crop((400, 121, 580, 319)), (400, 121))
        partial.paste((32, 32, 35), (400, 319, 580, 320))
        early = partial.copy()
        early.paste('white', (375, 320, 425, 460))  # the initial animation extends past the final left edge
        layout = outcomes.tray_layout()
        names = [label.replace('*', 'none') for label in layout]

        def wait(predicate, what, **kw):
            for _ in range(2):
                if result := predicate():
                    return result
            raise RecipeFailed(what)

        def read(final, text, *, rows=names, recipe=shell.PANEL, host='container', desktop=shell.MINT):
            # First detection, after parking, then two samples a quarter second apart.
            # Only the upper rows move between the first pair of settling samples.
            frames = [before, early, early, partial, final, final, final, before]
            served = dict(shows=1, rows=[dict(visible=True, label=name) for name in rows])
            ctx = NS(host=host, desktop=desktop, recipe=NS(name=recipe), profile={},
                     target=NS(capture_image=Mock(side_effect=frames)), wait=wait, expect=expect,
                     click_drawn=Mock(), key_drawn=Mock(), frame=Mock(), note=Mock(),
                     blocked=lambda reason, issue: blocked(reason))
            mint = (recipe, host, desktop) == (shell.PANEL, 'container', shell.MINT)
            if not mint:
                ctx.key_drawn.side_effect = RecipeBlocked('popup gone')
            lines = [dict(text=s, rect=[24, 11 + i * 26, 86, 5]) for i, s in enumerate(text or [])]
            entered = False
            with patch.multiple(tray, _published_glyphs=lambda ctx: ([], None), _tray_shown=lambda *a: nullcontext(),
                                _pixel_icon=lambda *a: (dict(rect=icon), panel, before),
                                _menu_activity=Mock(side_effect=[{}, served])), \
                    patch('time.sleep'), patch.object(tray, '_ocr', return_value=lines) as ocr:
                if text is None:
                    ocr.side_effect = RecipeBlocked('OCR failed')
                try:
                    with tray._drawn_menu(ctx) as opened:
                        entered = True
                        self.assertIs(opened['image'], after)
                        self.assertEqual(opened['box'], box)
                        self.assertTrue(opened['escape_only'])
                        self.assertIsNone(opened['showing'](partial))
                        self.assertIsNotNone(opened['showing'](after))
                        self.assertEqual(ocr.call_args.args[1].tobytes(), after.crop(box).tobytes())
                finally:
                    self.assertEqual([call.kwargs['button'] for call in ctx.click_drawn.call_args_list],
                                     [None, 'right', None])
                    if mint:
                        self.assertEqual(ctx.click_drawn.call_args.args[:2], (320, 250))
                    if mint and not entered:
                        ctx.key_drawn.assert_not_called()
                    else:
                        ctx.key_drawn.assert_called_once()
                    ocr.assert_called_once()

        read(after, names)
        with self.assertRaisesRegex(RecipeFailed, 'agreed rows'):
            read(after, names, rows=names[::-1])
        for fault, final, text in (
                ('OCR failed', after, None), ('blank', after, []),
                ('partial', partial, names[-5:]), ('missing', after, names[1:]),
                ('out of order', after, names[::-1]), ('unknown', after, names + ['Extra']),
                ('duplicate', after, names + names[-1:])):
            with self.subTest(fault=fault), self.assertRaises(RecipeBlocked):
                read(final, text)
        for other in (dict(recipe=shell.KEYBOARD), dict(host='guest'), dict(desktop='other')):
            with self.subTest(other=other), patch.object(tray.tray_pixels, 'mint_panel_menu') as refine:
                with self.assertRaises(RecipeBlocked):
                    read(after, names[-5:], **other)
                refine.assert_not_called()

    def test_mint_panel_escape_requires_the_verified_view_and_restored_desktop(self):
        from tools.lab.surface_driver.recipes import outcomes
        before, after, panel, icon, _ = self._popup()
        names = [label.replace('*', 'none') for label in outcomes.tray_layout()]
        served = dict(shows=1, rows=[dict(visible=True, label=name) for name in names])
        changed = after.copy()
        changed.putpixel((5, 5), (46, 48, 50))  # outside the menu, above the panel
        residue = before.copy()
        residue.putpixel((5, 5), (46, 48, 50))
        clock, closed = after.copy(), before.copy()
        for image in (clock, closed):
            image.putpixel((600, 480), (255, 255, 255))

        def wait(predicate, what, *, timeout):
            self.assertGreater(timeout, 0)
            for _ in range(2):
                if result := predicate():
                    return result
            raise RecipeFailed(what)

        for fault, at_key, last, error in (
                ('delayed close and clock tick', clock, closed, None),
                ('changed before Esc', changed, before, 'before the key'),
                ('ignored Esc', after, after, 'did not return'),
                ('changed but open', after, changed, 'did not return'),
                ('menu gone but desktop changed', after, residue, 'did not return'),
                ('body failure', after, after, 'original error')):
            # Size, initial move, click guard, detection, move guard, detection after parking,
            # two settled samples, key guard and up to two closure samples.
            frames = [before, before, closed, after, after, after, after, after, at_key, after, last]
            target = NS(capture_image=Mock(side_effect=frames), pointer=Mock(), key=Mock())
            ctx = NS(host='container', desktop=shell.MINT, recipe=NS(name=shell.PANEL), profile={},
                     target=target, wait=wait, expect=expect, frame=Mock(), note=Mock(),
                     blocked=lambda reason, issue: blocked(reason), review=Mock(), shell_failure=lambda **kw: None,
                     _dimensions=lambda head: before.size, _pointer_click=Mock(),
                     _input_poisoned=False, _press_open=False, _held_codes=set(), _app_started=lambda: None)
            ctx.click_drawn = lambda *a, **kw: DriverContext.click_drawn(ctx, *a, **kw)
            ctx.key_drawn = lambda *a: DriverContext.key_drawn(ctx, *a)
            lines = [dict(text=s, rect=[24, 11 + i * 26, 86, 5]) for i, s in enumerate(names)]
            kind = RecipeFailed if fault == 'body failure' else RecipeBlocked
            with self.subTest(fault=fault), patch('time.sleep'), \
                    patch.object(tray.tray_pixels, 'locate', return_value=dict(rect=icon)), \
                    patch.multiple(tray, _published_glyphs=lambda ctx: ([], None), _tray_shown=lambda *a: nullcontext(),
                                   _pixel_icon=lambda *a: (dict(rect=icon), panel, before),
                                   _menu_activity=Mock(side_effect=[{}, served]), _ocr=Mock(return_value=lines)):
                with self.assertRaisesRegex(kind, error) if error else nullcontext():
                    with tray._drawn_menu(ctx):
                        if fault == 'body failure':
                            raise RecipeFailed('original error')
                if at_key is changed:
                    target.key.assert_not_called()
                else:
                    target.key.assert_called_once_with(['esc'])
                    self.assertEqual(target.capture_image.call_count, len(frames))
                ctx._pointer_click.assert_called_once_with(458, 479, 'right', 0, guarded=True)
                self.assertEqual([c.args[:2] for c in target.pointer.call_args_list], [(320, 250)] * 2)

    def test_ambiguous_mint_menu_never_gets_another_click_or_dismissal(self):
        before, after, panel, icon, _ = self._popup()
        for fault, colour in (('two ordinary candidates', 'white'), ('second faint candidate', (20, 20, 22))):
            other = after.copy()
            other.paste(colour, (175, 300, 310, 460))

            def wait(predicate, what, **kw):
                if result := predicate():
                    return result
                raise RecipeFailed(what)

            ctx = NS(host='container', desktop=shell.MINT, recipe=NS(name=shell.PANEL),
                     target=NS(capture_image=lambda head: other), wait=wait, click_drawn=Mock(), key_drawn=Mock(),
                     frame=Mock(), note=Mock(), blocked=lambda reason, issue: blocked(reason))
            with self.subTest(fault=fault), patch('time.sleep'), \
                    patch.multiple(tray, _pixel_icon=lambda *a: (dict(rect=icon), panel, before),
                                   _menu_activity=Mock(side_effect=[{}, dict(shows=1, rows=[])])), \
                    patch.object(tray, '_ocr') as ocr:
                with self.assertRaises(RecipeBlocked):
                    tray._pixel_menu(ctx, [], [])
                buttons = [c.kwargs['button'] for c in ctx.click_drawn.call_args_list]
                self.assertEqual([button for button in buttons if button], ['right'])
                ocr.assert_not_called()
                ctx.key_drawn.assert_not_called()

    def test_gtk_snapshot_must_be_usable_before_writing(self):
        for status, output in [(1, ''), (0, 'bad'), (0, '[]'), (0, '[null, null]'), (0, '["Mint-Y", 1]')]:
            with self.subTest(output=output):
                ctx = NS(shell=Mock(return_value=dict(returncode=status, stdout=output)))
                scope = Mock()
                with self.assertRaisesRegex(RecipeBlocked, 'session GTK theme'):
                    with events._MintMenuTheme(ctx, scope):
                        self.fail('accepted an unusable snapshot')
                ctx.shell.assert_called_once()
                scope.defer.assert_not_called()

    def test_gtk_faults_block_and_restore_without_hiding_product_or_driver_errors(self):
        key = ['org.cinnamon.desktop.interface', 'gtk-theme']
        target = 'Mint-Y-Dark'
        for fault, kind, reason in (
                ('set', RecipeBlocked, 'set the session GTK theme'),
                ('read', RecipeBlocked, 'read the session GTK theme'),
                ('invalid', RecipeBlocked, 'invalid session GTK theme'),
                ('ignored', RecipeBlocked, 'Cinnamon did not take'),
                ('probe', RecipeBlocked, 'read the GTK 3 theme'),
                ('timeout', RecipeBlocked, 'GTK 3 did not receive'),
                ('timeout and restore', RecipeBlocked, 'GTK 3 did not receive'),
                ('deadline', Stopped, 'deadline'),
                ('restore', RecipeBlocked, 'restore the session GTK theme'),
                ('verify', RecipeBlocked, 'read the session GTK theme'),
                ('override', RecipeBlocked, 'override were not restored'),
                ('menu and restore', RecipeFailed, 'stale menu')):
            for saved in (None, "'Mint-Y-Aqua'"):
                with self.subTest(fault=fault, saved=saved):
                    scope = Mock()
                    writes = []
                    original = ['Mint-Y-Aqua', saved]

                    def command(script, *, cleanup):
                        args = shlex.split(script)
                        if 'gsettings' in args:
                            scope.defer.assert_called_once()
                            writes.append((args[args.index('gsettings') + 1:], cleanup))
                            failed = fault.endswith('restore') if cleanup else fault == 'set'
                            return dict(returncode=int(failed), stdout='')
                        if 'Gtk.Settings' in script:
                            self.assertFalse(cleanup)
                            theme = 'old' if fault.startswith('timeout') else target
                            return dict(returncode=int(fault == 'probe'), stdout=theme)
                        if not writes:
                            return dict(returncode=0, stdout=json.dumps(original))
                        if cleanup:
                            # The effective name alone cannot prove the override was restored.
                            state = [original[0], None if saved else repr(original[0])] if fault == 'override' else original
                            return dict(returncode=int(fault == 'verify'), stdout=json.dumps(state))
                        state = original if fault == 'ignored' else [target, repr(target)]
                        return dict(returncode=int(fault == 'read'), stdout='bad' if fault == 'invalid' else json.dumps(state))

                    def wait(predicate, words):
                        if fault == 'deadline':
                            raise Stopped('deadline')
                        expect(predicate(), words)

                    ctx = NS(shell=command, wait=wait, note=Mock(), review=Mock())
                    with self.assertRaisesRegex(kind, reason):
                        with events._MintMenuTheme(ctx, scope) as select:
                            select(target)
                            if fault == 'menu and restore':
                                raise RecipeFailed('stale menu')
                    scope.defer.call_args.args[1]()  # The session finalizer must not repeat a completed cleanup.
                    restore = ['reset', *key] if saved is None else ['set', *key, saved]
                    self.assertEqual(writes, [(['set', *key, target], False), (restore, True)])
                    self.assertEqual(ctx.review.called, fault.endswith('and restore'))

    def test_gtk_exit_defers_the_current_recipe_alarm_and_keeps_the_first_error(self):
        def deadline(signum, frame):
            order.append('alarm')
            raise Stopped('deadline')

        def at_exit(frame, event, arg):
            if event == 'call' and frame.f_code is events._MintMenuTheme.__exit__.__code__:
                # A pending Python handler runs in the entering frame, before its first line.
                signal.getsignal(signal.SIGALRM)(signal.SIGALRM, frame)

        def command(script, *, cleanup):
            if cleanup:
                if 'gsettings' in shlex.split(script):
                    order.append('restore')
                    if when == 'restore':
                        signal.raise_signal(signal.SIGALRM)
                    if broken:
                        return dict(returncode=1, stdout='')
                else:
                    order.append('verified')
            return dict(returncode=0, stdout='Mint-Y' if 'Gtk.Settings' in script else '["Mint-Y", null]')

        with critical.armed():
            previous = signal.signal(signal.SIGALRM, deadline)  # run.py sets this after arming.
            try:
                for when in ('entry', 'restore'):
                    for primary, broken in ((None, False), (None, True), (RecipeBlocked, False),
                                            (RecipeBlocked, True), (RecipeFailed, True)):
                        with self.subTest(when=when, primary=primary, broken=broken):
                            order, reviews = [], []
                            ctx = NS(target=NS(root='/private'), _deadline=0, shell=command, review=reviews.append,
                                     wait=lambda predicate, words: expect(predicate(), words), note=Mock())
                            scope = shell.Scope(ctx)
                            kind = primary or (RecipeBlocked if broken else Stopped)
                            words = 'first error' if primary else ('restore the session' if broken else 'deadline')
                            tracer = sys.gettrace()
                            try:
                                with self.assertRaisesRegex(kind, words), events._MintMenuTheme(ctx, scope) as select:
                                    select('Mint-Y')
                                    if when == 'entry':
                                        sys.settrace(at_exit)
                                    if primary:
                                        raise primary('first error')
                            finally:
                                sys.settrace(tracer)
                            self.assertIs(signal.getsignal(signal.SIGALRM), deadline)
                            self.assertFalse(critical.pending())
                            self.assertEqual(scope.close(), [])
                            self.assertEqual(order, ['restore'] + ([] if broken else ['verified']) + ['alarm'])
                            self.assertEqual(any('deadline' in text for text in reviews), broken or primary is not None)
                            self.assertEqual(any('GTK cleanup also failed' in text for text in reviews),
                                             broken and primary is not None)
            finally:
                signal.signal(signal.SIGALRM, previous)

    def test_abandoned_gtk_restore_does_not_fail_the_isolated_scope(self):
        for primary in (RecipeBlocked, RecipeFailed):
            with self.subTest(primary=primary):
                ctx = NS(target=NS(root='/private'), _deadline=0, review=Mock(), note=Mock(), expect=expect,
                         wait=lambda predicate, words: expect(predicate(), words))
                ctx.shell = Mock(side_effect=[
                    dict(returncode=0, stdout='["Mint-Y", null]'), dict(returncode=0, stdout=''),
                    dict(returncode=0, stdout='["Mint-Y", null]'), dict(returncode=0, stdout='Mint-Y'),
                    OSError('restore failed')])
                with patch.object(shell, 'claim', return_value=[]), patch.object(shell.Scope, 'initialize'), \
                        self.assertRaisesRegex(primary, 'original error'), shell.isolated(ctx, shell.PANEL) as scope:
                    theme = events._MintMenuTheme(ctx, scope)
                    select = theme.__enter__()  # Simulate an abandoned transaction without __exit__.
                    select('Mint-Y')
                    raise primary('original error')
                self.assertEqual(ctx.shell.call_count, 5)
                ctx.review.assert_called_with('GTK cleanup also failed: OSError')

    def test_red_menu_waits_for_tint_panel_and_icon_in_both_directions(self):
        icon = 'the tray icon has the colour for the new panel'
        menu = 'the readable menu changed to the new panel colour'
        recipe, = run.discover(shell.PANEL)
        for fault, kind, words in (
                (None, None, ''),
                ('baseline', RecipeBlocked, 'aligned with the original panel'),
                ('baseline tint', RecipeBlocked, 'aligned with the original panel'),
                ('baseline pixels', RecipeBlocked, 'aligned with the original panel'),
                ('unreadable', RecipeBlocked, 'drawn tray menu could not be read'),
                ('rows', RecipeFailed, 'agreed rows'),
                ('old icon', RecipeFailed, 'colour for the old one'),
                ('panel', RecipeBlocked, 'panel did not become light'),
                ('new icon', RecipeFailed, icon),
                ('icon after GTK', RecipeFailed, icon),
                ('menu', RecipeFailed, menu)):
            for red in (False, True):
                with self.subTest(fault=fault, red=red), tempfile.TemporaryDirectory() as root:
                    self._panel_run(Path(root), recipe, red, fault, kind, words, [icon, menu])

    def _panel_run(self, root, recipe, red, fault, kind, words, assertions):
        light, dark = 'Mint-Y', 'Mint-Y-Dark'
        white, black = (255, 255, 255), (0, 0, 0)
        # Mint can start with a light GTK menu above a dark Cinnamon panel.
        desktop = NS(theme=dark, gtk=light, tick=3)
        selections, changes = [], []
        home, profile = root / 'home', root / 'profile'
        (home / '.config/dconf').mkdir(parents=True)
        private = profile / 'config/dconf'
        private.mkdir(parents=True)
        saved = private.stat()
        host = dict(hostname=os.uname().nodename, session_type='x11', qt_platform='xcb',
                    desktop='X-Cinnamon', os=dict(ID='linuxmint', VERSION_ID='22.3'))
        env = dict(host='container', desktop=shell.MINT, placement='native', target=host,
                   destination='local', package='deb')
        target = NS(root=str(profile), shell_baseline=recipe, capture_image=lambda head: Image.new('RGB', (20, 20), white))
        ctx = DriverContext(target, env, dict(session='x11'), root, root / 'out')
        ctx.begin(recipe)
        ctx.red = red
        scope = shell.Scope(ctx)
        Path(scope.root).mkdir()
        ctx._fixture_manager = NS(scope=scope)
        ctx.fixture = Mock(return_value=NS(private=True, isolated=True, root=scope.root))

        def command(script, timeout=None, cleanup=False):
            self.assertTrue(private.is_symlink())
            args = shlex.split(script)
            self.assertEqual(args[:3], ['env', '-u', 'XDG_CONFIG_HOME'])
            if args[3] == 'gsettings':
                self.assertEqual(args[5:7], ['org.cinnamon.theme', 'name'])
                if args[4] == 'set':
                    desktop.theme, desktop.tick = args[7], 0
                    if not cleanup:
                        changes.append(desktop.theme)
                return dict(returncode=0, stdout=repr(desktop.theme))
            self.assertEqual(args[3], 'XDG_RUNTIME_DIR=/run/user/1000')
            if args[4] == 'gsettings':
                self.assertEqual(args[5:8], ['set', 'org.cinnamon.desktop.interface', 'gtk-theme'])
                if cleanup:
                    self.assertEqual(args[8], repr(light))
                    desktop.gtk = light
                else:
                    self.assertEqual(drawn(), (args[8] == light,) * 3)
                    selections.append(args[8])
                    desktop.gtk = args[8]
                return dict(returncode=0, stdout='')
            self.assertEqual(args[4:6], ['python3', '-c'])
            state = json.dumps([desktop.gtk, repr(desktop.gtk)])
            return dict(returncode=0, stdout=desktop.gtk if 'Gtk.Settings' in script else state)

        def drawn():
            # Each row is the resident tint, panel and icon (True for the light theme).
            if desktop.theme == dark:
                return [(True, False, False), (False, True, False), (False, False, True),
                        (False, False, False)][desktop.tick]
            return [(False, False, False), (False, True, False), (True, True, False), (True, True, True)][desktop.tick]

        def snapshot(*args):
            tint = dict(source='cinnamon-theme', panel='light' if drawn()[0] else 'dark',
                        color='#000000' if drawn()[0] else '#ffffff')
            return {'diagnostics': {'trayTint': tint}}

        def pixels(ctx, box):
            _, panel, icon = drawn()
            if fault in ('baseline tint', 'baseline pixels'):
                panel = True
            if fault == 'panel':
                panel = False
            if fault == 'old icon':
                icon = True
            if fault == 'new icon' or (fault == 'icon after GTK' and desktop.theme == desktop.gtk == light):
                icon = False
            return NS(panel=white if panel else black, solid=True, main_colour=lambda: black if icon else white)

        def wait(predicate, words, **kw):
            for _ in range(5):
                if result := predicate():
                    ctx._prove(words)
                    return result
                desktop.tick = min(3, desktop.tick + 1)
            ctx.expect(False, 'timeout: ' + words)

        def menu(ctx, layout, glyphs):
            self.assertEqual(drawn(), (desktop.theme == light,) * 3)
            pale = fault in ('baseline', 'baseline tint', 'old icon') or (desktop.gtk == light and fault != 'menu')
            return dict(image=Image.new('RGB', (20, 20), white if pale else black), box=(2, 2, 18, 18),
                        rows=[] if fault == 'rows' else [dict(label=row) for row in layout],
                        read={row: fault != 'unreadable' for row in layout})

        ctx.call, ctx.shell, ctx.wait, ctx.clear_screen = snapshot, command, wait, Mock()
        with patch.dict(os.environ, XDG_CURRENT_DESKTOP='X-Cinnamon'), \
                patch.multiple(shell, HOME=home, _private=Mock(return_value=[]), installed=Mock()), \
                patch.object(shell.Scope, 'initialize'), \
                patch.multiple(tray, _published_glyphs=lambda ctx: ([], None), _on_bar=lambda *args: [()],
                               _look=pixels, _tray_shown=lambda *args: nullcontext(), _pixel_menu=menu,
                               _dismiss_drawn_menu=Mock()):
            try:
                if fault:
                    with self.assertRaisesRegex(RecipeBlocked if red else kind, words) as raised:
                        recipe.function(ctx)
                    self.assertFalse(getattr(raised.exception, 'every_break', False))
                    if fault == 'unreadable':
                        self.assertEqual(raised.exception.issue, 670)
                elif red:
                    with self.assertRaisesRegex(RecipeFailed, '2 broken in turn, each one missed') as raised:
                        recipe.function(ctx)
                    self.assertTrue(raised.exception.every_break)
                    self.assertEqual(ctx.missed, assertions)
                else:
                    recipe.function(ctx)
                self.assertEqual(desktop.gtk, light)
                if not fault:
                    self.assertEqual(desktop.theme, dark)
                    self.assertEqual(selections, [dark, light] * (2 if red else 1))
                    self.assertEqual(changes, [light] * (2 if red else 1))
                    records = proof.read(ctx.out)['missed' if red else 'shown']
                    self.assertEqual([row['shown_by'] for row in records], assertions)
                elif fault.startswith('baseline') or fault in ('unreadable', 'rows', 'old icon'):
                    self.assertEqual((selections, changes), ([dark], []))
                    self.assertFalse(proof.used(ctx.out))
                elif fault in ('panel', 'new icon'):
                    self.assertEqual(selections, [dark])
                if not fault or fault in ('icon after GTK', 'menu'):
                    labels = [frame.label for frame in ctx.frames if frame.label.endswith('-menu')]
                    self.assertEqual(labels, ['original-menu'] + (['unchanged-menu'] if red else []) + ['changed-menu'])
            finally:
                self.assertEqual(scope.close(), [])
                self.assertEqual(desktop.theme, dark)
                self.assertFalse(private.is_symlink())
                self.assertTrue(os.path.samestat(private.stat(), saved))

    def test_wrong_and_stale_local_result(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'result'
            data = b'made up'
            path.write_bytes(data)
            item = dict(uploadStatus='local_only', local=dict(path=str(path), status='saved'),
                        artifact=dict(sha256=hashlib.sha256(data).hexdigest()))
            op = dict(state='completed', action='clipboard', items=[item])
            self.assertTrue(layout.saved(op, root, set(), data))
            self.assertFalse(layout.saved(op, root, {path}, data))
            self.assertFalse(layout.saved(op, root, set(), b'changed'))
            self.assertFalse(layout.saved(op | dict(items=[item, item]), root, set(), data))
            self.assertFalse(layout.saved(op | dict(action='desktop'), root, set(), data))
            item['uploadStatus'] = 'uploaded'
            self.assertFalse(layout.saved(op, root, set(), data))

    def test_initial_keyboard_refuses_only_with_fixed_reasons(self):
        extra = b'rules: synthetic-rules\nmodel: synthetic-model\nunknown: synthetic-detail\n'
        for fields, problems in (
                (b'layout synthetic-text', 'layout missing'),
                (b'layout:  \t', 'layout blank'),
                (b'layout: synthetic-other', 'unexpected layout'),
                (b'layout: us,synthetic-other', 'multiple layout slots'),
                (b'layout: us\nvariant: synthetic-variant', 'variant set'),
                (b'layout: us\noptions: synthetic:option', 'options set'),
                (b'layout: us,synthetic-other\nvariant: synthetic-variant\noptions: ' + b'x' * 4096,
                 'multiple layout slots, variant set, options set')):
            scope = Mock()
            with self.subTest(problems=problems), patch.object(layout, '_run', return_value=extra + fields) as query, \
                    patch.object(layout.editor_input, '_display') as display:
                with self.assertRaises(RecipeBlocked) as caught:
                    layout.Layout(scope)
                self.assertEqual(str(caught.exception), 'expected a single plain us keyboard (' + problems + ')')
                query.assert_called_once_with('setxkbmap', '-query')
                display.assert_not_called()
                scope.defer.assert_not_called()

    def test_initial_keyboard_query_error_stays_private(self):
        with patch.object(layout.subprocess, 'check_output', side_effect=OSError('synthetic-error')), \
                patch.object(layout.editor_input, '_display') as display:
            with self.assertRaises(RecipeBlocked) as caught:
                layout.Layout(Mock())
            self.assertEqual(str(caught.exception), 'the disposable XKB map could not be read or changed')
            display.assert_not_called()

    def test_plain_initial_keyboard_still_requires_display_check(self):
        for fields in (b'layout: us', b'layout:  us \t\nvariant: \t\noptions:  '):
            with patch.object(layout, '_run', return_value=fields) as query, \
                    patch.object(layout.editor_input, '_display') as display:
                device = display.return_value.__enter__.return_value
                device.check.side_effect = RecipeBlocked('synthetic display refusal')
                with self.assertRaisesRegex(RecipeBlocked, '^synthetic display refusal$'):
                    layout.Layout(Mock())
                query.assert_called_once_with('setxkbmap', '-query')
                device.check.assert_called_once_with()

    def test_no_swap_and_inexact_restoration(self):
        us = ({}, b'original', (29, 52))
        scope = Mock()
        with patch.object(layout, '_map', side_effect=[us, us, us, ({}, b'wrong', (29, 52)), us]), \
                patch.object(layout, '_run') as run_map, patch.object(layout.time, 'sleep'):
            keys = layout.Layout(scope)
            self.assertRaises(RecipeBlocked, keys.german)
            self.assertRaises(RecipeBlocked, keys.restore)
            scope.defer.call_args.args[1]()
            self.assertEqual(run_map.call_args.args, ('setxkbmap', '-layout', 'us', '-variant', ''))

    def test_read_the_menu_interior_only(self):
        ctx = Mock()
        for colour, light in [('white', True), ('black', False)]:
            image = Image.new('RGB', (90, 90), 'black')
            image.paste(colour, (15, 15, 44, 44))
            with patch.object(tray, '_drawn_menu', return_value=nullcontext(dict(image=image, box=(15, 15, 44, 44)))), \
                    patch.object(in_turn, 'picture') as picture:
                self.assertIs(events._menu_light(ctx, 'result'), light)
                picture.assert_called_once_with(ctx, 'result', image)
