"""Offline contracts. No real sessions, residents, signals or desktop settings."""
from contextlib import nullcontext
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import signal
import socket
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

from tests.desktop.offline import setUpModule, tearDownModule  # noqa: F401
import suite_plan
from tools.lab.surface_driver import run
from tools.lab.surface_driver.api import REGISTRY, RecipeBlocked, RecipeFailed, Stopped
from tools.lab.surface_driver.fixtures import shell_checks as checks
from tools.lab.surface_driver.fixtures.base import Fixture, Scope
from tools.lab.surface_driver.redact import Redactor
from tools.lab.surface_driver.recipes import destinations, history, in_turn, shell_window


def recipe(name):
    return next(r for r in REGISTRY if r.name == name)


class Pod(unittest.TestCase):
    def test_original_selectors_and_placement(self):
        desktop = 'kubuntu-kde-wayland'
        drop = 'shell_window.drop_image'
        expected = [checks.LAYOUT, checks.NOTICES, drop]
        with patch.object(suite_plan.suite.desktop_lock, 'in_container', return_value=False):
            for pattern in ('shell_window', 'shell_window.*'):
                selected = suite_plan.suite.choose(pattern, desktop)
                self.assertCountEqual([r.name for r in selected], expected)
            for name in expected:
                r = recipe(name)
                self.assertEqual(run.discover(r.interactions[0]), [r])
                self.assertIsNone(suite_plan.suite.parked(name, desktop, 'guest'))
                self.assertIsNone(suite_plan.suite.parked(name, desktop, 'container'))
                self.assertEqual(bool(suite_plan.suite.parked(name, desktop, 'physical')), name != drop)
        self.assertEqual(set(suite_plan._pool(desktop)).intersection(expected), {drop})

    def test_guest_batch_needs_a_guest_and_no_host_profile(self):
        args = SimpleNamespace(host='k72', placement='guest', guest='owned', host_profile=None,
                               destination='local', recipes='shell_window.*')
        for placement in ('guest', 'boat'):
            args.placement = placement
            checks.check_placement(args)
        for wrong in (dict(placement='native'), dict(guest=None), dict(host_profile='physical'),
                      dict(destination='s3'), dict(host='container')):
            with self.subTest(wrong), patch.dict(vars(args), wrong), self.assertRaises(RecipeBlocked):
                checks.check_placement(args)

    def test_guest_batch_proves_ownership_without_reserving_a_pod(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / 'out'
            args = ['--desktop', 'mint-cinnamon-x11', '--host', 'm74', '--placement', 'guest',
                    '--guest', 'owned', '--run', folder, '--package', 'deb', '--destination', 'local',
                    '--recipes', 'shell_window.*', '--catalog', folder, '--build', 'abcdef012345',
                    '--out', str(out), '--coverage', str(out / 'coverage.json')]
            target = SimpleNamespace(physical=None, run=Path(folder), info=dict(id='owned', profile='mint'),
                                     root='/private', socket='/private/session.sock', close=Mock(return_value=[]),
                                     identity=Mock(return_value={'session_type': 'x11'}),
                                     start=Mock(side_effect=RecipeBlocked('stop at startup')))
            with patch.object(run, 'Target', return_value=target), patch.object(run, 'prove_owned_guest') as prove, \
                    patch.object(checks, 'reserve') as reserve:
                self.assertNotEqual(run.main(args), 0)
                prove.assert_called_once_with(target)
                reserve.assert_not_called()
                target.start.assert_called_once()
            ctx = SimpleNamespace(host='m74', placement='guest', destination='local', profile={'guest': 'owned'}, target=target)
            for name in checks.NEEDS:
                ctx.recipe = recipe(name)
                checks.before_fixtures(ctx)
            self.assertFalse(hasattr(target, 'shell_baseline'))
            target.physical = True
            self.assertRaises(RecipeBlocked, checks.before_fixtures, ctx)
            target.physical = None
            ctx.profile.clear()
            self.assertRaises(RecipeBlocked, checks.before_fixtures, ctx)

    def test_named_only_with_original_claims_and_breaks(self):
        for name, action in ((checks.LAYOUT, 'shell.button-layout'), (checks.NOTICES, 'confirm.in-app-notices')):
            r = recipe(name)
            self.assertEqual(((action,), ('local',), checks.NEEDS[name], in_turn.red),
                             (r.interactions, r.destinations, r.needs, r.red))
            self.assertEqual('gated', suite_plan.classify(r, 'ubuntu-gnome-wayland')[0])
        self.assertEqual('unported', suite_plan.classify(recipe(checks.LAYOUT), 'nixos-hyprland-wayland')[0])

    def test_job_refused_before_driver_start_or_capture(self):
        for name in checks.NEEDS:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as folder:
                out = Path(folder) / 'out'
                args = ['--desktop', 'mint-cinnamon-x11', '--host', 'container', '--placement', 'native',
                        '--host-profile', 'unused', '--package', 'deb', '--destination', 'local',
                        '--recipes', name, '--catalog', folder, '--build', 'abcdef012345',
                        '--out', str(out), '--coverage', str(out / 'coverage.json')]
                with patch.object(run, 'Target') as target, patch.object(run, 'guard_target'), \
                        patch.object(run, 'discover', return_value=[recipe(name)]), \
                        patch.object(checks, 'checks_job', side_effect=RecipeBlocked('refused job')) as guard:
                    target.return_value.close.return_value = []
                    target.return_value.run = Path(folder)
                    target.return_value.private_cleanup = 'not-owned-or-retained'
                    target.return_value.buffer_witness = None
                    self.assertNotEqual(run.main(args), 0)
                    guard.assert_called_once()
                    target.return_value.start.assert_not_called()
                    target.return_value.capture_image.assert_not_called()

    def test_refuses_a_host_bus_or_display_mount(self):
        with patch.dict(os.environ, XDG_RUNTIME_DIR=str(checks.RUNTIME)), patch.object(Path, 'is_file', return_value=True), \
                patch.object(Path, 'read_text') as read:
            for path in ('/run', '/run/user/1000', '/run/user/1000/bus', '/tmp/.X11-unix', '/var/tmp/ms'):
                read.side_effect = ['kubernetes', f'1 0 0:1 /host {path} rw - xfs disk rw']
                self.assertRaises(RecipeBlocked, checks._desktop)

    def test_one_exact_selection_and_one_fresh_profile(self):
        for name in (checks.NOTICES, checks.BURST):
            with self.subTest(recipe=name), patch.dict(os.environ, clear=True):
                self._admission(name)

    def _admission(self, name):
        with tempfile.TemporaryDirectory(dir='/tmp') as folder:
            home = Path(folder)
            root = home / 'work/map-suite/s/0123abcd'
            target = SimpleNamespace(root=str(root), socket=str(root / 'runtime/putgd/session.sock'),
                                     started=False, _created_root=False, _lock=None,
                                     physical=SimpleNamespace(endpoint='local'), _verify_endpoints=Mock())
            r = recipe(name)
            ctx = SimpleNamespace(host='container', desktop='mint-cinnamon-x11', profile={'session': 'x11'}, red=False,
                                  target=target, recipe=r, recipes=r.name, profiles=None, expect=Mock(), _deadline=0,
                                  shell=Mock(return_value={'returncode': 0}), fixture=Mock(), call=Mock())
            settings = dict(recipes=r.name, collectionSeconds=300, gpu='amd')
            with patch.multiple(checks, HOME=home, RUNTIME=home, _desktop=Mock(), checks_job=Mock(return_value=settings)), \
                    socket.socket(socket.AF_UNIX) as bus, socket.socket(socket.AF_UNIX) as session:
                bus.bind(str(home / 'bus'))
                if r.name == checks.BURST:
                    self.assertRaises(RecipeBlocked, checks.reserve, ctx, target, [r])
                    ctx.desktop, ctx.profile = 'kubuntu-kde-wayland', {'session': 'wayland'}
                    with patch.dict(os.environ, HTTPS_PROXY='unexpected'):
                        self.assertRaises(RecipeBlocked, checks.reserve, ctx, target, [r])
                    with patch.dict(settings, privateSource=True):
                        self.assertRaises(RecipeBlocked, checks.reserve, ctx, target, [r])
                for wrong in (dict(recipes='*'), dict(recipes=r.name + ',other'), dict(provider=True)):
                    with patch.dict(settings, wrong), self.assertRaises(RecipeBlocked):
                        checks.reserve(ctx, target, [r])
                for wrong in ([r, r], [replace(r, needs=() if r.needs else ('destinations',))],
                              [replace(r, destinations=('local', 's3'))]):
                    self.assertRaises(RecipeBlocked, checks.reserve, ctx, target, wrong)
                checks.reserve(ctx, target, [r])
                self.assertRaises(RecipeBlocked, checks.reserve, ctx, target, [r])
                root.mkdir(parents=True, mode=0o700)
                for name in ('config', 'runtime', 'runtime/putgd', 'config/putgd'):
                    (root / name).mkdir(mode=0o700)
                session.bind(target.socket)
                config = root / 'config/putgd/config.json'
                config.touch()
                target.started = target._created_root = True
                doc = dict(profiles=[{'id': 'existing'}], actions={a: {'destination': 'local'} for a in
                           ('region', 'window', 'desktop', 'clipboard', 'edit')})
                ctx.call.return_value = {'metadata': {'path': str(config)}, 'document': doc}
                self.assertRaises(RecipeBlocked, checks.before_fixtures, ctx)
                doc['profiles'] = []
                with patch.dict(doc['actions']['region'], destination='upload'):
                    self.assertRaises(RecipeBlocked, checks.before_fixtures, ctx)
                with patch.dict(ctx.call.return_value['metadata'], path='/other'):
                    self.assertRaises(RecipeBlocked, checks.before_fixtures, ctx)
                ctx.fixture.assert_not_called()
                checks.before_fixtures(ctx)
                self.assertRaises(RecipeBlocked, checks.before_fixtures, ctx)
                if r.name == checks.BURST:
                    with patch.object(Scope, 'initialize'), checks.isolated(ctx, r.name):
                        ctx.fixture.assert_not_called()
                    with self.assertRaises(RecipeBlocked), checks.isolated(ctx, r.name):
                        self.fail('the reservation was reused')
                    return
                ctx.fixture.return_value = Fixture(port=1234, private=True, isolated=True, loopback=True, profile={})
                with self.assertRaises(RecipeBlocked), checks.isolated(ctx, checks.NOTICES):
                    self.fail('missing loopback profile was accepted')

    def test_physical_target_false_guest_or_provider_cannot_use_the_recipe(self):
        for name in checks.NEEDS:
            for host, placement, destination in (('k72', 'native', 'local'), ('k72', 'guest', 'local'),
                                                 ('boat', 'boat', 'local'), ('container', 'guest', 'local'),
                                                 ('container', 'native', 's3')):
                ctx = SimpleNamespace(host=host, placement=placement, destination=destination, recipe=recipe(name),
                                      profile={'guest': 'claimed'}, blocked=Mock(side_effect=RecipeBlocked('refused')),
                                      target=SimpleNamespace(placement=placement, physical=True, shell_baseline=recipe(name)),
                                      desktop='mint-cinnamon-x11', fixture=Mock(), while_starting=nullcontext)
                with self.assertRaises(RecipeBlocked):
                    recipe(name).function(ctx)
                ctx.fixture.assert_not_called()


class Restore(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.root = self.home / 'private'
        (self.root / 'config').mkdir(parents=True)
        (self.home / '.config').mkdir()
        self.ctx = SimpleNamespace(target=SimpleNamespace(root=str(self.root)), expect=self.assertTrue, _deadline=0)
        self.scope = Scope(self.ctx)
        Path(self.scope.root).mkdir()

    def test_kwin_bytes_absence_and_private_copy_survive(self):
        native = self.home / '.config/kwinrc'
        own = self.root / 'config/kwinrc'
        own.write_bytes(b'private')
        for before in (None, b'', b'other settings\n'):
            if before is not None:
                native.write_bytes(before)
            refresh = Mock()
            with patch.object(checks, 'HOME', self.home):
                checks.kwin_backup(self.scope, refresh)
                native.write_bytes(b'layout')
                self.assertEqual(own.read_bytes(), b'layout')
                self.assertEqual([], self.scope.close())
            refresh.assert_called_once()
            self.assertEqual(native.read_bytes() if native.exists() else None, before)
            self.assertEqual(own.read_bytes(), b'private')
            self.assertFalse(own.is_symlink())

    def test_guest_kwin_backup_and_restore_use_the_target_shell(self):
        self.ctx.host = 'k72'
        self.ctx.placement = 'guest'
        self.ctx.shell = Mock(return_value={'returncode': 0})
        with patch.object(checks, 'kwin_backup') as local:
            set_to = shell_window._kwin_buttons(self.ctx, self.scope)
            set_to('XIA', '')
            self.assertEqual([], self.scope.close())
        local.assert_not_called()
        commands = self.ctx.shell.call_args_list
        self.assertIn('cp -p "$kwinrc"', commands[0].args[0])
        self.assertIn('ButtonsOnLeft XIA', commands[2].args[0])
        self.assertIn('mv -T', commands[3].args[0])
        self.assertIn('KWin.reconfigure', commands[4].args[0])
        self.assertTrue(all(c.kwargs.get('cleanup') for c in commands[3:]))

    def test_partial_link_setup_restores_the_private_directory(self):
        own = self.root / 'config/dconf'
        own.mkdir()
        (own / 'user').write_bytes(b'private')
        with patch.object(Path, 'symlink_to', side_effect=OSError), self.assertRaises(OSError):
            checks.share_setting(self.scope, 'config', 'dconf', self.home / '.config/dconf')
        self.assertEqual([], self.scope.close())
        self.assertEqual((own / 'user').read_bytes(), b'private')

    def test_no_overwriting_an_unrelated_link(self):
        native = self.home / '.config/kwinrc'
        native.symlink_to(self.home / 'unrelated')
        with patch.object(checks, 'HOME', self.home), self.assertRaises(RecipeBlocked):
            checks.kwin_backup(self.scope, Mock())
        self.assertEqual([], self.scope.close())
        self.assertTrue(native.is_symlink())

    def test_paused_resident_is_pinned_and_resumed_even_on_deadline(self):
        peer = dict(pid=123, start='5')
        proc = self.home / '123'
        proc.mkdir()
        (proc / 'exe').write_bytes(b'program')
        (proc / 'environ').write_bytes(os.fsencode('XDG_RUNTIME_DIR=' + str(self.root / 'runtime')))
        digest = hashlib.sha256(b'program').hexdigest()
        (self.home / 'package.json').write_text(json.dumps({'installedBinarySha256': {'/usr/bin/putgd': digest}}))
        self.ctx.target.run = self.home
        self.ctx.review = Mock()
        with patch.object(checks, 'Path', return_value=self.home), patch.object(checks, 'identity', return_value=peer) as identity, \
                patch.object(checks, '_state', return_value='S') as state, patch.object(checks, '_wait_state') as wait, \
                patch.object(os, 'pidfd_open', return_value=101), patch.object(os, 'close') as close, \
                patch.object(signal, 'pidfd_send_signal') as send:
            for wrong in ('T', 'Z'):
                state.return_value = wrong
                with self.assertRaises(RecipeBlocked), checks.paused(self.scope):
                    self.fail('already stopped or exited')
            state.return_value = 'S'
            identity.side_effect = [peer, dict(peer, start='6')]
            with self.assertRaises(RecipeBlocked), checks.paused(self.scope):
                self.fail('socket changed hands')
            send.assert_not_called()
            identity.side_effect = None
            with self.assertRaises(Stopped), checks.paused(self.scope):
                raise Stopped('deadline')
            self.assertEqual(send.call_args_list, [call(101, signal.SIGSTOP), call(101, signal.SIGCONT)])
            self.assertEqual(wait.call_args_list, [call(proc, '5', True), call(proc, '5', False)])
            close.assert_called_with(101)
            # The recipe deadline is installed after the runner's outer guard.
            def deadline(*args):
                raise Stopped('deadline')

            @checks.entry
            def interrupt_at_resume(*args):
                signal.getsignal(signal.SIGALRM)(signal.SIGALRM, sys._getframe())
                resume(*args)

            resume = checks._resume
            send.reset_mock()
            previous = signal.signal(signal.SIGALRM, deadline)
            try:
                with patch.object(checks, '_resume', interrupt_at_resume), self.assertRaises(Stopped), checks.paused(self.scope):
                    pass
            finally:
                signal.signal(signal.SIGALRM, previous)
            self.assertEqual(send.call_args_list, [call(101, signal.SIGSTOP), call(101, signal.SIGCONT)])
            send.reset_mock()
            receipt = self.home / 'package.json'
            receipt.rename(self.home / 'original')
            receipt.symlink_to(self.home / 'original')
            with self.assertRaises(RecipeBlocked), checks.paused(self.scope):
                self.fail('untrusted receipt')
            send.assert_not_called()


class NoticeProof(unittest.TestCase):
    def exercise(self, *, omit=None, started=False, guest=False):
        words = [shell_window.SAVING, shell_window.TOO_LONG, shell_window.UNSAVED]
        current, copies, cleanup = [], [], []
        redactor = Redactor()
        scope = SimpleNamespace(token='012345' + '6789ab', defer=lambda label, undo: cleanup.append(undo))

        def expect(ok, what):
            if not ok:
                raise RecipeFailed(what)

        def act(ctx, do, observe, *, shows, kept):
            self.assertEqual(kept, in_turn.SCREEN)
            self.assertFalse(current)
            do()
            self.assertEqual(redactor.text(shows), shows)
            observe()
            copies.extend(current)

        ctx = SimpleNamespace(profile={'windows': {}, 'session': 'x11', 'guest': guest}, note=Mock(), view=Mock(), focus=Mock(),
                              host='boat' if guest else 'container', placement='boat' if guest else 'native', destination='local',
                              target=SimpleNamespace(physical=not guest), shell=Mock(return_value={'returncode': 0}),
                              keys=Mock(), use_catalog=Mock(), type_text=lambda text: redactor.remember(text, opaque=True), expect=expect,
                              accessible=lambda query: current and current[0] != omit and query['name'] == current[0] + '*',
                              wait=lambda predicate, what, **kw: expect(predicate(), what),
                              click=Mock(side_effect=lambda *a, **kw: current.clear()),
                              call=Mock(side_effect=[{'operations': []}, {'operations': [{'id': 1}] if started else []}]))
        change = Mock()
        close = Mock(side_effect=lambda: current.append(words[len(copies)]))
        with patch.object(checks, 'isolated', return_value=nullcontext(scope)) as pod, \
                patch.object(shell_window, '_scope', return_value=nullcontext(scope)) as remote, \
                patch.object(shell_window, 'identity', return_value={'pid': 42}) as identity, \
                patch.object(checks, 'paused', side_effect=lambda scope: nullcontext()) as pause, \
                patch.object(shell_window.time, 'sleep'), patch.object(shell_window, '_closes', return_value=(change, close)), \
                patch.multiple(history, _wait_window=Mock(), _main_windows=lambda ctx: bool(current),
                               _click_history_node=lambda *_: current.append(words[2])), \
                patch.multiple(destinations, _open=Mock(), _click=Mock()), patch.multiple(in_turn, act=act, end=Mock()):
            try:
                shell_window.in_app_notices.__wrapped__(ctx)
            finally:
                for restore in cleanup:
                    restore()
                self.assertEqual(ctx.profile['windows'], {})
        self.assertEqual(copies, words)
        self.assertEqual((change.call_count, close.call_count, ctx.click.call_count), (1, 2, 3))
        self.assertEqual((remote.called, pod.called), (guest, not guest))
        if guest:
            pause.assert_not_called()
            self.assertEqual(identity.call_args_list, [call(scope), call(scope)])
            self.assertEqual(ctx.shell.call_args_list, [call('kill -STOP 42'), call('kill -CONT 42', cleanup=True)] * 2)
        else:
            self.assertEqual(pause.call_count, 2)
            identity.assert_not_called()
            ctx.shell.assert_not_called()
        ctx.keys.assert_called_once_with('Alt+F4')
        self.assertIn('untested', ctx.note.call_args.args[0])
        note = ctx.note.call_args.args[0]
        self.assertEqual(redactor.text(note), note)

    def test_guest_signals_stay_on_the_target_and_resume_after_failure(self):
        self.exercise(guest=True)
        ctx = SimpleNamespace(shell=Mock(return_value={'returncode': 0}), expect=self.assertTrue)
        with patch.object(shell_window, 'identity', return_value={'pid': 42}), self.assertRaises(Stopped):
            with shell_window._guest_paused(ctx, Mock()):
                raise Stopped('deadline')
        ctx.shell.assert_called_with('kill -CONT 42', cleanup=True)

    def test_each_notice_is_required_and_capture_must_not_start(self):
        self.exercise()
        for words in (shell_window.SAVING, shell_window.TOO_LONG, shell_window.UNSAVED):
            with self.subTest(missing=words), self.assertRaises(RecipeFailed):
                self.exercise(omit=words)
        with self.assertRaisesRegex(RecipeFailed, 'no capture was started'):
            self.exercise(started=True)
