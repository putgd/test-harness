"""Exercise the real drop recipe and proof writer with a simulated Kubuntu desktop."""
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

from tests.desktop.offline import setUpModule, tearDownModule  # noqa: F401
from tools.lab import desktop_lock
from tools.lab.map_suite import proof
from tools.lab.surface_driver.api import DriverFailed, RecipeBlocked, RecipeFailed, REGISTRY
from tools.lab.surface_driver.context import DriverContext
from tools.lab.surface_driver.fixtures.base import Scope
from tools.lab.surface_driver.profiles import load_profile
from tools.lab.surface_driver.receipts import Evidence
from tools.lab.surface_driver.recipes import shell_window as shell
from tools.lab.surface_driver.target import Target


class DropImage(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        target = Target.__new__(Target)
        target.root, target.run = str(root), root
        target._created_root = True
        target.placement, target._verify_endpoints = 'native', Mock()
        target.physical = SimpleNamespace(config=dict(name='container', host='127.0.0.1', transport='local', vnc_port=5900))
        target.info = dict(profile='kubuntu-kde-wayland')
        self.container = self.enterContext(patch.object(desktop_lock, 'in_container', return_value=True))
        self.pod = self.enterContext(patch.object(shell.dolphin_window, 'pod'))
        ctx = self.ctx = DriverContext.__new__(DriverContext)
        ctx.target, ctx.host, ctx.placement, ctx.destination = target, 'container', 'native', 'local'
        ctx.desktop = target.info['profile']
        ctx.environment = dict(target=dict(session_type='wayland', desktop='KDE'))
        ctx.profile = load_profile(ctx.desktop)
        self.windows = ctx.profile['windows']
        ctx.recipe, = [r for r in REGISTRY if r.function is shell.drop_image]
        ctx.red, ctx.broken, ctx.frames, ctx.proved, ctx.notes = False, False, [], [], []
        ctx.out = root / 'run'
        ctx.evidence = Evidence(ctx.out)
        ctx._deadline = ctx._recipe_ends = time.monotonic() + 60
        ctx.wait = lambda predicate, what, **kw: DriverContext.wait(ctx, predicate, what, timeout=0)
        self.scope = scope = Scope(ctx)
        self.enterContext(patch.object(shell, 'Scope', return_value=scope))
        scope.initialize, scope.patch, scope.save, scope.write = Mock(), Mock(), Mock(), Mock()
        self.identity = dict(pid=42, start='123')
        scope.json, scope.stop = Mock(return_value=self.identity), Mock()
        scope.launch = Mock(wraps=scope.launch)
        ctx.view, ctx.focus, ctx.keys, ctx._guard, ctx.frame = Mock(), Mock(), Mock(), Mock(), Mock()
        self.source = dict(pid=42, window_id='one', x=900, y=100, width=800, height=500)
        self.history = dict(pid=12, window_id='two', x=100, y=50, width=1200, height=800)
        self.window = dict(pid=42, id='one', normal=True, wm_class='org.kde.dolphin', focus=True,
                           desktop=False, frame=[900, 70, 800, 530], content=[900, 100, 800, 500],
                           minimized=False, surface_class='KWin::XdgToplevelWindow', output=[0, 0, 1920, 1080])
        self.file = dict(window_id='one', rect=[1000, 200, 80, 80], states=dict(selected=True), coordinate_space='desktop')
        self.edit = dict(window_id='two', rect=[300, 150, 80, 40])
        self.stack = [self.window]
        ctx._probe = Mock(side_effect=lambda *_: dict(windows=self.stack if scope.launch.called else []))
        ctx.geometry = lambda role: dict(self.history if role == 'history' else self.source)
        ctx.accessible = Mock(side_effect=lambda q: [self.edit if q['pid'] == 12 else self.file])
        self.edits = [dict(id='previous', action='edit')]
        self.image = shell._picture()[0]
        self.enterContext(patch.object(shell.seen, 'picture', return_value=self.image))
        target.capture_image = Mock(return_value=self.image)
        ctx.cli = Mock(return_value=dict(stdout='{"ok":true,"result":{"phase":"editing"}}'))
        self.settings = dict(document=dict(profiles=[]), metadata=dict(path=target.root + '/config/putgd/config.json'))

        def command(method, params=None):
            if method == 'settings.get':
                return self.settings
            if method == 'operation.recent':
                return dict(operations=self.edits)
            self.assertEqual(method, 'editor.saveCopy')
            self.assertEqual(params, dict(id='new', path=scope.root + '/as-opened.png'))
        ctx.call = Mock(side_effect=command)

        def drag(start, end, **options):
            options['held']()
            self.edits.append(dict(id='new', action='edit'))
        ctx.drag = Mock(side_effect=drag)

    def test_only_the_verified_local_container_can_start(self):
        ctx = self.ctx
        for obj, key, bad in ((ctx, 'host', 'k72'), (ctx, 'placement', 'guest'), (ctx, 'destination', 's3'),
                              (ctx, 'desktop', 'kubuntu-kde-x11'), (ctx.target, '_verify_endpoints', None),
                              (ctx.target, 'placement', 'boat'), (ctx.target, '_created_root', False)):
            with self.subTest(key=key), patch.object(obj, key, bad), self.assertRaises(RecipeBlocked):
                shell.drop_image(ctx)
        for obj, change in ((ctx.profile, dict(guest='guest')), (ctx.environment['target'], dict(session_type='x11')),
                            (ctx.profile['file_manager'], dict(quit=['unexpected'])),
                            (ctx.target.physical.config, dict(transport='ssh')),
                            (ctx.target.info, dict(profile='debian-kde-wayland'))):
            with patch.dict(obj, change), self.assertRaises(RecipeBlocked):
                shell.drop_image(ctx)
        self.container.return_value = False
        with self.assertRaises(RecipeBlocked):
            shell.drop_image(ctx)
        self.container.return_value = True
        self.pod.side_effect = ValueError()
        with self.assertRaisesRegex(RecipeBlocked, 'tokenless'):
            shell.drop_image(ctx)
        self.pod.side_effect = None
        (ctx.target.run / 'qmp.sock').touch()
        with self.assertRaises(RecipeBlocked):
            shell.drop_image(ctx)
        (ctx.target.run / 'qmp.sock').unlink()
        ctx._probe.assert_not_called()
        ctx._probe.side_effect = None
        ctx._probe.return_value = dict(windows=[self.window])
        with self.assertRaisesRegex(RecipeBlocked, 'already open'):
            shell.drop_image(ctx)
        self.scope.initialize.assert_not_called()
        ctx.call.assert_not_called()
        ctx.drag.assert_not_called()

    def test_reject_a_different_profile_before_any_setting_change_or_launch(self):
        self.settings['metadata']['path'] = '/other/config.json'
        with self.assertRaisesRegex(RecipeBlocked, 'private profile'):
            shell.drop_image(self.ctx)
        self.scope.patch.assert_not_called()
        self.scope.launch.assert_not_called()

    def test_guest_only_checks_stay_guarded_and_drop_still_accepts_owned_guests(self):
        ctx = self.ctx
        with self.assertRaises(RecipeBlocked):
            shell._guest(ctx)
        ctx.host, ctx.placement, ctx.profile['guest'] = 'boat', 'guest', 'owned'
        with self.assertRaises(RecipeBlocked):
            shell._drop_scope(ctx)
        ctx.target.physical = None
        with shell._drop_scope(ctx) as scope:
            self.assertIs(scope, self.scope)
        ctx._probe.assert_not_called()

    def test_reacquire_the_selected_file_and_button_after_the_frame_and_keep_proof(self):
        def moved(label):
            if label == 'two-windows':
                self.file['rect'][0] += 20
                self.edit['rect'][1] += 10
        ctx = self.ctx
        ctx.frame.side_effect = moved
        shell.drop_image(ctx)
        path, data = self.scope.write.call_args.args
        self.assertTrue(path.startswith(self.scope.root + '/pictures-') and path.endswith('/dropped.png'))
        self.assertEqual(data, shell._picture()[1])
        self.scope.launch.assert_called_once_with(['dolphin', '--new-window', '--select', path], name='file-manager')
        ctx.accessible.assert_any_call(dict(owned=True, pid=42, visible=True, showing=True, name='dropped.png'))
        ctx._guard.assert_called_with(window='history', geometry=self.history, point=(340, 180), looks_only=True)
        ctx.drag.assert_called_once()
        self.assertEqual(ctx.drag.call_args.args, ((1060, 240), (340, 180)))
        self.assertTrue(ctx.drag.call_args.kwargs['leaves'])
        self.assertEqual([frame.label for frame in ctx.frames], ['just-before-the-drop', 'as-opened'])
        self.assertEqual(ctx.frame.call_args_list, [call('two-windows'), call('after')])
        self.assertEqual([p['name'] for p in proof.read(ctx.out)['shown']], ['shell.drop-image'])
        self.assertEqual(ctx.cli.call_args_list, [call('editor.inspect', '{"id": "new"}'), call('editor.cancel', '{"id": "new"}')])
        self.assert_clean()

    def assert_clean(self):
        self.scope.stop.assert_called_once_with(self.identity)
        self.scope.save.assert_called_once_with(self.settings['document'])
        self.assertIs(self.ctx.profile['windows'], self.windows)
        self.ctx.keys.assert_not_called()

    def test_red_run_misses_the_same_action_before_the_drag(self):
        self.ctx.red = True
        with self.assertRaisesRegex(RecipeFailed, '1 broken in turn'):
            shell.drop_image(self.ctx)
        self.ctx.drag.assert_called_once()
        self.assertEqual([p['name'] for p in proof.read(self.ctx.out)['missed']], ['shell.drop-image'])
        self.assert_clean()

    def test_one_bad_channel_on_one_pixel_fails_and_cleans_up(self):
        self.image.putpixel((0, 0), (0, 0, 5))
        with self.assertRaisesRegex(RecipeFailed, 'pixel for pixel'):
            shell.drop_image(self.ctx)
        self.assertFalse(proof.read(self.ctx.out)['shown'])
        self.assert_clean()

    def test_a_previous_editor_cannot_satisfy_the_drop(self):
        self.ctx.drag.side_effect = lambda *args, **kwargs: kwargs['held']()
        with self.assertRaisesRegex(RecipeFailed, 'the editor opens with the dropped picture'):
            shell.drop_image(self.ctx)
        self.ctx.cli.assert_not_called()
        self.assertFalse(proof.read(self.ctx.out)['shown'])
        self.assert_clean()

    def test_a_duplicate_png_after_the_frame_prevents_the_press(self):
        def duplicate(label):
            self.ctx.accessible.side_effect = lambda q: [self.edit] if q['pid'] == 12 else [self.file, self.file]
        self.ctx.frame.side_effect = duplicate
        with self.assertRaisesRegex(RecipeFailed, 'one selected PNG'):
            shell.drop_image(self.ctx)
        self.ctx.drag.assert_not_called()
        self.assert_clean()

    def test_no_drag_if_the_window_or_selection_changes(self):
        for row, change in ((self.source, dict(pid=41)), (self.window, dict(id='other')),
                            (self.window, dict(surface_class='KWin::X11Window')), (self.window, dict(focus=False)),
                            (self.file, dict(window_id='other')), (self.file, dict(states=dict(selected=False))),
                            (self.edit, dict(window_id='other'))):
            with self.subTest(change=change), patch.dict(row, change), self.assertRaises((RecipeBlocked, RecipeFailed)):
                shell.drop_image(self.ctx)
            self.scope.launch.reset_mock()
            self.ctx.drag.assert_not_called()
            self.assertIs(self.ctx.profile['windows'], self.windows)

    def test_dolphin_title_bar_over_edit_tiles_before_guarding_history(self):
        # (940, 80) is inside the frame but 20 pixels above the client.
        self.edit['rect'] = [900, 60, 80, 40]

        def tile(key):
            self.assertEqual(key, 'Super+Right')
            self.ctx._guard.assert_not_called()
            self.window.update(frame=[960, 0, 960, 1040], content=[960, 30, 960, 1010])
            self.source.update(x=960, y=30, width=960, height=1010)
            self.file['rect'] = [1060, 130, 80, 80]

        self.ctx.keys.side_effect = tile
        with patch.object(shell.time, 'sleep'):
            shell.drop_image(self.ctx)
        self.ctx.keys.assert_called_once_with('Super+Right')
        guard = call(window='history', geometry=self.history, point=(940, 80), looks_only=True)
        self.assertEqual(self.ctx._guard.call_args_list, [guard, guard])
        self.assertEqual(self.ctx.drag.call_args.args, ((1100, 170), (940, 80)))

    def test_point_just_outside_the_frame_does_not_tile(self):
        self.edit['rect'][0] = 859  # centre x=899, one pixel left of Dolphin
        shell.drop_image(self.ctx)
        self.ctx.drag.assert_called_once()
        self.assert_clean()

    def test_popup_above_dolphin_does_not_trigger_tiling(self):
        self.edit['rect'][0] = 1000
        self.stack.append(dict(self.window, id='popup', normal=False, focus=False, frame=[1000, 150, 80, 40]))
        self.ctx._guard.side_effect = DriverFailed('obscured by popup')
        with self.assertRaisesRegex(DriverFailed, 'obscured by popup'):
            shell.drop_image(self.ctx)
        self.ctx.drag.assert_not_called()
        self.assert_clean()

    def test_title_bar_overlap_after_the_frame_prevents_tiling_and_dragging(self):
        self.ctx.frame.side_effect = lambda label: self.edit.update(rect=[900, 60, 80, 40])
        with self.assertRaisesRegex(RecipeBlocked, 'Dolphin now covers the edit button'):
            shell.drop_image(self.ctx)
        self.ctx.drag.assert_not_called()
        self.assert_clean()

    def test_obscured_destination_after_the_frame_blocks_the_press(self):
        self.ctx._guard.side_effect = [True, DriverFailed('covered')]
        with self.assertRaisesRegex(DriverFailed, 'covered'):
            shell.drop_image(self.ctx)
        self.ctx.drag.assert_not_called()
        self.assert_clean()

    def test_red_run_blocks_on_an_unrelated_guard_failure(self):
        self.ctx.red = True
        self.ctx._guard.side_effect = DriverFailed('covered')
        with self.assertRaisesRegex(RecipeBlocked, 'the red run stopped before its end: covered'):
            shell.drop_image(self.ctx)
        self.ctx.drag.assert_not_called()
        self.assert_clean()

    def test_unconfirmed_tile_chord_stops_without_another_input(self):
        self.edit['rect'][0] = 1000
        self.ctx.keys.side_effect = RecipeBlocked('modifier release')
        with self.assertRaisesRegex(RecipeBlocked, 'modifier release'):
            shell.drop_image(self.ctx)
        self.ctx.keys.assert_called_once_with('Super+Right')
        self.ctx.drag.assert_not_called()
        self.scope.stop.assert_called_once_with(self.identity)
