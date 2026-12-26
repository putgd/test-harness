"""Offline contracts for the isolated X11 Check again recipe. No display or keyboard is opened."""
from contextlib import nullcontext
from copy import deepcopy
import io
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, call, patch

from tests.desktop.offline import setUpModule, tearDownModule  # noqa: F401
from tests.desktop.test_surface_fixtures import FixtureCase
from tools.lab.surface_driver.api import RecipeBlocked, RecipeFailed
from tools.lab.surface_driver.fixtures import shortcut_x11 as native
from tools.lab.surface_driver.recipes import shortcut_checks as checks


def expect(ok, reason):
    if not ok:
        raise RecipeFailed(reason)


def wait(check, reason, **_):
    value = check()
    expect(value, reason)
    return value


class Startup(FixtureCase):
    """Use the real development seed, settings and app-profile fixtures. Stop at the first frame."""
    class Started(Exception):
        pass

    def setUp(self):
        super().setUp()
        ctx = self.ctx
        ctx.host, ctx.placement, ctx.red = 'container', 'native', False
        ctx.target.run, ctx.target._created_root = self.root, True
        ctx.profile = dict(session='x11', tray=dict(shortcut_channel='x11'))
        ctx.expect, ctx.wait = expect, wait
        ctx.blocked = self.block
        ctx.frame = Mock(side_effect=self.Started)
        self.original = deepcopy(ctx.document)
        self.disk = deepcopy(ctx.document)
        self.writes = []
        self.stale_disk = self.stale_binding = False
        self.held = self.enterContext(patch.object(checks.hotkeys, 'held', return_value=set()))
        self.enterContext(patch.object(native, 'guard', side_effect=native.check_profile))
        self.enterContext(patch.object(checks.settings, 'opened', side_effect=lambda ctx, section: ctx.fixture('settings')))
        resident = ctx.call

        def command(method, params=None):
            if method == 'operation.recent':
                return dict(operations=[])
            if method == 'ui.snapshot':
                bindings = {}
                for name, action in ctx.document['actions'].items():
                    key = action['shortcut']
                    bindings[name] = (dict(bound=True, requested=key, actual=key) if key else
                                      dict(bound=False, requested='', error='disabled'))
                if self.stale_binding:
                    bindings['window'] = dict(bound=True, requested=checks.DIGIT, actual=checks.DIGIT)
                status = dict(holder='x11', available=True, keyPaths=dict(passive=True), bindings=bindings)
                return dict(diagnostics=dict(shortcuts=status))
            result = resident(method, params)
            if method == 'settings.patch':
                if any('shortcut' in action for action in params['patch'].get('actions', {}).values()):
                    self.writes.append(params)
                    if self.stale_disk:
                        return result
                self.disk = deepcopy(ctx.document)
            return result

        ctx.call = command
        self.enterContext(patch.object(type(ctx.manager.scope), 'python'))
        ctx.shell = lambda _: dict(returncode=0, stdout=json.dumps(dict(
            path=ctx.target.root + '/config/putgd/config.json', document=self.disk)))

    @staticmethod
    def block(why):
        raise RecipeBlocked(why)

    def test_refresh_clears_only_the_seed_and_restores_it(self):
        ctx = self.ctx
        seed = dict(region='Ctrl+Shift+1', window='Ctrl+Shift+2', desktop='Ctrl+Shift+3')
        with self.assertRaises(self.Started):
            checks.settings.shortcut_refresh(ctx)
        ctx.frame.assert_called_once_with('hotkeys-start', window='settings')
        self.held.assert_called_once_with(ctx, seed)
        self.assertEqual(self.writes, [dict(expectedRevision='revision', patch=dict(
            actions={name: dict(shortcut='') for name in seed}))])
        self.assertEqual(self.disk, ctx.document)
        self.assertTrue(all(a['shortcut'] == '' for a in self.disk['actions'].values()))
        self.assertEqual(ctx.manager.close(), [])
        self.assertEqual(ctx.document, self.original)

    def test_already_empty_target_needs_no_shortcut_write(self):
        for action in self.ctx.document['actions'].values():
            action['shortcut'] = ''
        with self.assertRaises(self.Started):
            checks.settings.shortcut_refresh(self.ctx)
        self.assertEqual(self.writes, [])
        self.held.assert_called_once_with(self.ctx, checks.SEED)

    def test_modified_or_foreign_profile_is_never_cleared(self):
        ctx = self.ctx
        ctx.fixture('settings')
        profile = ctx.fixture('app-profile')
        for obj, key, value in ((ctx.target, '_created_root', False), (profile, 'isolated', False),
                                (profile, 'private', False), (profile, 'config_path', '/other/config.json')):
            with patch.object(obj, key, value), self.assertRaises(RecipeBlocked):
                checks.settings.shortcut_refresh(ctx)
        for action, value in (('region', ''), ('window', 'Ctrl+Shift+8'), ('edit', 'Ctrl+Shift+9')):
            with patch.dict(ctx.document['actions'][action], shortcut=value), \
                    patch.dict(self.disk['actions'][action], shortcut=value), self.assertRaises(RecipeBlocked):
                checks.settings.shortcut_refresh(ctx)
        self.disk['actions']['window']['shortcut'] = ''
        with self.assertRaises(RecipeBlocked):
            checks.settings.shortcut_refresh(ctx)
        self.assertEqual(self.writes, [])
        ctx.frame.assert_not_called()

    def test_saved_window_binding_cannot_survive_the_reset(self):
        self.stale_disk = True
        with self.assertRaises(RecipeBlocked):
            checks.settings.shortcut_refresh(self.ctx)
        self.ctx.frame.assert_not_called()

    def test_empty_file_alone_does_not_prove_release(self):
        for action in self.ctx.document['actions'].values():
            action['shortcut'] = ''
        self.stale_binding = True
        with self.assertRaises(RecipeFailed):
            checks.settings.shortcut_refresh(self.ctx)
        self.stale_binding = False
        for name in ('region', 'window', 'desktop'):
            self.held.return_value = {name}
            with self.assertRaisesRegex(RecipeBlocked, 'X11 still has a grab'):
                checks.settings.shortcut_refresh(self.ctx)
        self.assertEqual(self.writes, [])
        self.ctx.frame.assert_not_called()


class Cleanup(unittest.TestCase):
    def test_confirmed_abort_leaves_the_original_failure_and_needs_no_kill(self):
        ctx, helper = Mock(), Mock(stdin=io.BytesIO(), stdout=io.BytesIO())
        ctx._input_poisoned = False
        ctx.geometry.return_value = dict(window_id=22, pid=42)
        helper.wait.return_value = 0
        with patch.object(native, 'guard', return_value={}), patch.object(native.subprocess, 'Popen', return_value=helper), \
                self.assertRaisesRegex(RecipeBlocked, 'interrupted gesture'), native.conflict(ctx):
            raise RecipeBlocked('interrupted gesture')
        ctx._fixture_manager.scope.defer.call_args.args[1]()
        helper.wait.assert_called_once_with(timeout=4)
        helper.kill.assert_not_called()
        ctx.review.assert_not_called()
        self.assertFalse(ctx._input_poisoned)

    def test_unconfirmed_exit_blocks_further_input_even_when_reaping_times_out(self):
        timeout = native.subprocess.TimeoutExpired
        for outcome in (timeout('helper', 4), -9, 0):
            with self.subTest(outcome=outcome):
                ctx, helper = Mock(), Mock(stdin=io.BytesIO(), stdout=io.BytesIO())
                ctx._input_poisoned = False
                ctx.geometry.return_value = dict(window_id=22, pid=42)
                helper.wait.side_effect = [timeout('helper', 4), outcome]
                with patch.object(native, 'guard', return_value={}), \
                        patch.object(native.subprocess, 'Popen', return_value=helper), \
                        self.assertRaisesRegex(RecipeBlocked, 'X11 shortcut helper'), native.conflict(ctx):
                    raise RecipeBlocked('interrupted gesture')
                self.assertTrue(ctx._input_poisoned)
                self.assertTrue(helper.stdin.closed and helper.stdout.closed)
                finish = ctx._fixture_manager.scope.defer.call_args.args[1]
                finish()
                helper.kill.assert_called_once_with()
                self.assertEqual(helper.wait.call_args_list, [call(timeout=4), call(timeout=4)])
                ctx.review.assert_called_once()
                self.assertIn('discard this pod', ctx.review.call_args.args[0])


class Refresh(unittest.TestCase):
    def exercise(self, early=False, dead=False, focus=True):
        state = {'taken': False, 'bound': False}
        states = iter([True, early, True])

        def step():
            state['taken'] = next(states)

        def click(ctx, name):
            self.assertEqual(name, 'refreshShortcutSupport')
            state.update(taken=not dead, bound=not dead)

        def blocked(why):
            raise RecipeBlocked(why)

        def red(ctx, do, seen, **kwargs):
            with self.assertRaisesRegex(RecipeFailed, kwargs['shows']):
                seen()
            do()
            seen()

        ctx = NS(expect=expect, wait=wait, frame=Mock(), blocked=blocked)
        status = dict(bindings=dict(desktop=dict(bound=False, requested=checks.DIGIT, error='shortcut_conflict')))
        with patch.multiple(checks, _start=Mock(), _capture=Mock(), _stored=lambda ctx: checks.DIGIT,
                            _row=lambda ctx: dict(state='conflict'), _bound=lambda *_: state['bound']), \
                patch.object(checks.time, 'sleep'), patch.object(native, 'conflict', return_value=nullcontext(step)), \
                patch.object(checks.hotkeys, 'held', lambda *_: {'desktop'} if state['taken'] else set()), \
                patch.multiple(checks.in_turn, act=red, found=Mock(), end=Mock()), \
                patch.multiple(checks.settings, patch=Mock(), saved=Mock(), live_click=click, _in_front=lambda _: focus,
                               get=lambda _: dict(document=dict(actions={})), shortcut_status=lambda _: status,
                               call=lambda *_: dict(status=dict(action='Check again', checking=False))):
            checks.refresh(ctx)

    def test_only_the_click_may_recover_the_grab(self):
        self.exercise()
        with self.assertRaises(RecipeFailed):
            self.exercise(dead=True)
        with self.assertRaises(RecipeBlocked):
            self.exercise(early=True)
        with self.assertRaises(RecipeBlocked):
            self.exercise(focus=False)


class Capture(unittest.TestCase):
    def exercise(self, folder, *, earlier=False, extra=False, stale=False, raw=False):
        path = folder / 'picture.png'
        if earlier:
            path.write_bytes(b'old')
        saved = b'new synthetic data'
        digest = checks.sha256(saved).hexdigest()
        item = dict(local=dict(path=str(path), status='saved'), uploadStatus='local_only',
                    artifact=dict(id='art', sha256=digest))
        done = dict(id='op', action='desktop', items=[item])
        last = dict(sequence=1, action='desktop', path='raw' if raw else 'passive')
        image, mark = Mock(), Mock(value=75)
        image.convert.return_value = image
        mark.check.side_effect = lambda actual, wanted: expect(not stale and wanted == 75, 'marker mismatch')
        operations = set()

        def press(ctx, page, target, visible):
            self.assertEqual(target, (22, 23))
            self.assertTrue(visible(image))
            operations.add('op')
            path.write_bytes(saved)

        def settled(*_):
            if extra:
                operations.add('second')
            return done

        ctx = NS(expect=expect, wait=wait, reviews=[])
        self.enterContext(patch.multiple(native, prepare_marker=Mock(return_value=(22, 23)), press=press))
        with patch.multiple(checks, _private=lambda _: folder, _bound=lambda *_: True, _stored=lambda _: checks.DIGIT,
                            _activation=lambda _: last if operations else {}, image_modules=lambda: [NS(open=lambda _: image)]), \
                patch.multiple(checks.marker, window=lambda *a, **k: nullcontext(), fresh=lambda *_: nullcontext(mark),
                               read=lambda _: {75: 1}), patch.object(checks.time, 'sleep'), \
                patch.multiple(checks.effects, _operations=lambda _: set(operations), _finished=settled), \
                patch.multiple(checks.in_turn, act=lambda ctx, do, seen, **kw: (do(), seen())[1],
                               look=lambda ctx, undo, seen, *a, **kw: seen(), found=Mock(), picture=Mock()), \
                patch.object(checks.outcomes, '_payload', return_value=saved), patch.object(checks.seen, 'shows'):
            self.assertEqual(checks._capture(ctx), 75)

    def test_reject_old_file_late_duplicate_wrong_marker_and_raw_fallback(self):
        with tempfile.TemporaryDirectory() as root:
            self.exercise(Path(root).resolve())
        for change in ('earlier', 'extra', 'stale', 'raw'):
            with self.subTest(change), tempfile.TemporaryDirectory() as root, self.assertRaises(RecipeFailed):
                self.exercise(Path(root).resolve(), **{change: True})


class Boundaries(unittest.TestCase):
    def test_only_the_named_native_job_before_input(self):
        target = NS(_verify_endpoints=Mock())
        run = NS(desktop=native.MINT)
        env = dict(XDG_SESSION_TYPE='x11', XDG_CURRENT_DESKTOP='X-Cinnamon', DISPLAY=':0')
        job = dict(recipes=native.REFRESH, profile=native.MINT, red=False, collectionSeconds=300)
        with patch.dict(native.os.environ, env, clear=True), patch.object(native, 'checks_job', return_value=job) as pod:
            native.admit(run, target)
            pod.assert_called_once()
            for obj, update in ((job, dict(recipes='shortcuts-page.refresh')), (job, dict(recipes='*')),
                                (job, dict(recipes=native.REFRESH + ',editor.undo')), (job, dict(privateSource={})),
                                (job, dict(gpu='unknown')), (job, dict(collectionSeconds=1321)),
                                (vars(run), dict(guest='vm')), (vars(run), dict(desktop='ubuntu-gnome-x11')),
                                (native.os.environ, dict(DISPLAY='other:0')), (native.os.environ, dict(WAYLAND_DISPLAY='w'))):
                with self.subTest(update=update), patch.dict(obj, update), self.assertRaises(RecipeBlocked):
                    native.admit(run, target)
            target._verify_endpoints.assert_called_once()

    def test_no_helper_on_host_guest_or_remote(self):
        for host, place in (('m74', 'native'), ('container', 'guest'), ('container', 'boat')):
            ctx = NS(host=host, placement=place, desktop=native.MINT, target=NS(
                placement=place, _verify_endpoints=Mock(), run=Path('/unused')))
            env = dict(XDG_SESSION_TYPE='x11', XDG_CURRENT_DESKTOP='Cinnamon', DISPLAY=':0')
            with patch.dict(native.os.environ, env, clear=True), patch.object(native.subprocess, 'Popen') as start:
                with self.assertRaises(RecipeBlocked), native.conflict(ctx):
                    self.fail('no helper may start')
                start.assert_not_called()

    def test_foreign_window_or_changed_pid_start_is_not_the_marker(self):
        page = NS(identity=dict(pid=42, start='991'))
        row = dict(window_id='22', pid=42, start='991', states=dict(active=True),
                   viewable=True, fullscreen=True, override_redirect=False)
        with patch.object(native.probe, 'x11_windows', return_value=[row]) as windows, \
                patch.object(native.probe, 'x11_focus_owner', return_value='22'):
            self.assertEqual(native._focused_marker(page), (22, 22))
            for change in (dict(pid=43), dict(start='992'), dict(states=dict(active=False)),
                           dict(viewable=False), dict(fullscreen=False), dict(override_redirect=True)):
                with patch.dict(row, change), self.assertRaises(RecipeBlocked):
                    native._focused_marker(page)
            windows.return_value = [row, row]
            self.assertRaises(RecipeBlocked, native._focused_marker, page)

    def test_prepare_only_the_owned_marker_and_pin_its_keyboard_child(self):
        page = NS(identity=dict(pid=42, start='991'))
        inactive = dict(window_id='22', pid=42, start='991', states=dict(active=False),
                        viewable=True, fullscreen=True, override_redirect=False)
        active = dict(inactive, states=dict(active=True))
        ctx, device = Mock(), Mock()
        with patch.object(native, 'guard'), patch.object(native.editor_input, '_display', return_value=nullcontext(device)), \
                patch.object(native.probe, 'x11_windows') as windows, patch.object(native.probe, 'run') as run, \
                patch.object(native.probe, 'x11_focus_owner', return_value='23') as focus, \
                patch.object(native.probe, 'x11_ancestors', return_value=['23', '22', '10']) as chain:
            windows.side_effect = [[inactive], [active]]
            target = native.prepare_marker(ctx, page)
            run.assert_called_once_with('xdotool', 'windowactivate', '--sync', '22')
            self.assertFalse(ctx._input_poisoned)
            self.assertEqual(target, (22, 23))
            self.assertEqual(device.focus, 23)
            self.assertEqual(device.check.call_args_list, [call(require_focus=False), call()])
            run.reset_mock()
            windows.side_effect = None
            windows.return_value = [active]
            self.assertEqual(native.prepare_marker(ctx, page), target)
            for change in (dict(pid=43), dict(start='992'), dict(fullscreen=False), dict(override_redirect=True)):
                windows.return_value = [dict(inactive, **change)]
                self.assertRaises(RecipeBlocked, native.prepare_marker, ctx, page)
            run.assert_not_called()
            for after in (inactive, dict(active, window_id='24'), dict(active, start='992')):
                windows.side_effect = [[inactive], [after]]
                self.assertRaises(RecipeBlocked, native.prepare_marker, ctx, page)
                self.assertTrue(ctx._input_poisoned)
            windows.side_effect = None
            run.reset_mock()
            for window, keyboard, parent in ((inactive, '23', '22'), (active, '23', '99'),
                                             (active, '24', '22'), (active, '1', '22')):
                windows.return_value = [window]
                focus.return_value = keyboard
                chain.return_value = [keyboard, parent, '10']
                self.assertRaises(RecipeBlocked, native.press, ctx, page, target, bool)
            ctx.key_drawn.assert_not_called()
            run.assert_not_called()

    def test_sends_one_chord_only_with_confirmed_focus_and_release(self):
        for fail in (None, 0, 1, 2, 3):
            device = Mock()
            device.check.side_effect = [RecipeBlocked('unknown state') if i == fail else None for i in range(4)]
            sent = []

            def key(chord, head, visible):
                self.assertTrue(visible('frame'))
                sent.append(chord)

            ctx = NS(key_drawn=key, note=Mock(), _input_poisoned=False)
            with patch.object(native.editor_input, '_display', return_value=nullcontext(device)), \
                    patch.object(native.time, 'sleep'), patch.object(native, '_focused_marker', return_value=(22, 23)), \
                    patch.object(native, 'guard'):
                if fail is None:
                    native.press(ctx, 'page', (22, 23), bool)
                else:
                    self.assertRaises(RecipeBlocked, native.press, ctx, 'page', (22, 23), bool)
                self.assertEqual(sent, [] if fail in (0, 1) else [native.DIGIT])
                self.assertEqual(ctx._input_poisoned, fail is not None)


class Worker(unittest.TestCase):
    def exercise(self, pending=None, steps=3):
        self.device = Mock(root=1)
        x = self.device.x11
        x.XKeysymToKeycode.return_value = 11
        x.XkbKeycodeToKeysym.return_value = ord('2')
        x.XPending.side_effect = [int(i == pending) for i in range(6)]
        output = io.StringIO()
        with patch.object(native.editor_input, '_display', return_value=nullcontext(self.device)), \
                patch.object(native.select, 'select', return_value=([1], [], [])), \
                patch.multiple(sys, argv=['test', '22'], stdin=NS(buffer=io.BytesIO(b'+' * steps)), stdout=output):
            native._worker()
        return output.getvalue().splitlines()

    def test_monitoring_covers_the_entire_click_and_never_types(self):
        self.assertEqual(self.exercise(), ['ok'] * 3)
        self.device.x11.XGrabKey.assert_called_once()
        self.device.x11.XUngrabKey.assert_called_once()
        self.device.send.assert_not_called()
        for pending in range(6):
            self.assertRaises(RecipeBlocked, self.exercise, pending)
            self.device.send.assert_not_called()
        self.assertEqual(self.exercise(steps=1), ['ok'])
