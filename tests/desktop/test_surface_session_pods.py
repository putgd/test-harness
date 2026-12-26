"""Offline refusal and outcome checks. No real display, credentials or D-Bus."""
from contextlib import nullcontext
import hashlib
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from tests.desktop.offline import setUpModule, tearDownModule  # noqa: F401
import suite_plan
from tools.lab.surface_driver import run
from tools.lab.surface_driver.api import RecipeBlocked, RecipeFailed
from tools.lab.surface_driver.fixtures import checks_layout as layout, checks_lock as lock, shell_checks as shell
from tools.lab.surface_driver.fixtures.checks_keyring import LOGIN, ROOT, SESSION
from tools.lab.surface_driver.fixtures.checks_prompt import StartupRing
from tools.lab.surface_driver.recipes import events, in_turn, keyring, tray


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
            ctx = NS(recipe=r, host='container', target=NS(), fixture=Mock(), red=False)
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
    def test_no_foreign_bus_mount(self):
        tmp = '1 2 3 / /run rw - tmpfs tmpfs rw'
        lock._private_bus([tmp])
        self.assertRaises(RecipeBlocked, lock._private_bus, [])
        for path in ('/run/dbus', '/run/dbus/system_bus_socket'):
            self.assertRaises(RecipeBlocked, lock._private_bus, [tmp, '1 2 3 / ' + path + ' rw - tmpfs tmpfs rw'])

    @patch.object(os, 'getuid', return_value=1000)
    def test_only_the_callers_unique_local_seat(self, uid):
        path = lock.ROOT + '/session/c1'
        sessions = [('c1', 1000, 'lab', 'seat0', path)]
        props = dict(Id='c1', Name='lab', User=(1000, '/user'), Type='wayland', Class='user',
                     Active=True, Remote=False, LockedHint=False)
        self.assertIs(lock._seat(sessions, path, props), False)
        for wrong in (dict(Id='c2'), dict(Active=False), dict(Remote=True), dict(Name='other'),
                      dict(Type='tty'), dict(Class='greeter'), dict(LockedHint='false')):
            self.assertRaises(RecipeBlocked, lock._seat, sessions, path, props | wrong)
        self.assertRaises(RecipeBlocked, lock._seat, sessions * 2, path, props)
        self.assertRaises(RecipeBlocked, lock._seat, sessions, path + '2', props)

    def test_display_is_bound_to_session_leader_not_the_driver_service(self):
        seat = lock.Seat.__new__(lock.Seat)
        seat.owner = ':1.2'
        path = lock.ROOT + '/session/c1'
        first = [('/user',), (('c1', path),), ({'Leader': 145, 'Id': 'c1'},)]
        seat._call = Mock(side_effect=first + [(path,)])
        self.assertEqual(seat._display(), (path, 145))
        self.assertEqual(seat._call.call_args.args[-2:], ('(u)', 145))
        seat._call = Mock(side_effect=first + [('/other',)])
        self.assertRaises(RecipeBlocked, seat._display)

    def test_no_unlock_of_inherited_or_changed_session(self):
        seat = lock.Seat.__new__(lock.Seat)
        seat.ours, seat.owner, seat.path = False, ':1.2', '/seat'
        seat.leader = 123
        seat._job, seat._owner, seat._display, seat._call = Mock(), Mock(return_value=':1.2'), Mock(return_value=('/seat', 456)), Mock()
        seat.unlock()
        seat.ours = True
        self.assertRaises(RecipeBlocked, seat.unlock)
        seat._owner.return_value = ':1.3'
        self.assertRaises(RecipeBlocked, seat.unlock)
        seat._call.assert_not_called()

    def test_only_unlock_after_our_verified_transition(self):
        seat = lock.Seat.__new__(lock.Seat)
        seat.ours, seat.owner, seat.path = False, ':1.2', '/seat'
        seat.ctx = NS(wait=lambda fn, *a, **kw: self.assertTrue(fn()), target=Mock())
        seat.locked = Mock(side_effect=[True, False, True, True, False])
        seat._call = Mock()
        self.assertRaises(RecipeBlocked, seat.lock, ['meta_l', 'l'])
        seat.ctx.target.key.assert_not_called()
        seat.lock(['meta_l', 'l'])
        seat.unlock()
        seat.unlock()
        seat._call.assert_called_once_with(':1.2', '/seat', lock.LOGIN + '.Session', 'Unlock')


class Prompt(unittest.TestCase):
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
        ring = NS(label='Garden', locked=lambda: True)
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

    def test_foreign_field_never_gets_input(self):
        ring = NS(locked=lambda: True, prompter=lambda: (':1.2', 123))
        ctx = NS(target=Mock(), accessible=lambda query: [{'pid': 999}])
        with patch.object(keyring, '_field', return_value=(1, 2, 3, 4)):
            self.assertRaises(RecipeBlocked, keyring._answer_synthetic, ctx, ring, (1, 2, 3, 4))
        ctx.target.key.assert_not_called()

    def test_changed_prompter_never_gets_input(self):
        ring = NS(locked=lambda: True, prompter=Mock(side_effect=[':1.2', ':1.3']))
        ctx = NS(target=Mock())
        self.assertRaises(RecipeBlocked, keyring._answer_synthetic, ctx, ring, (1, 2, 3, 4))
        ctx.target.key.assert_not_called()


class Mint(unittest.TestCase):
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
