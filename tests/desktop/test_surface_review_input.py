"""Offline Review X11 admission, ownership and release checks. No real X server or input."""
from contextlib import nullcontext
from dataclasses import replace
import hashlib
import io
from pathlib import Path
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, call, patch

from tests.desktop.offline import setUpModule, tearDownModule  # noqa: F401
from tools.lab.surface_driver import editor_input, review_input as viewer, run
from tools.lab.surface_driver.api import DriverFailed, RecipeBlocked, Stopped


class Ownership(unittest.TestCase):
    def test_recorder_parent_and_installed_digest_must_both_match(self):
        target = NS(root='/private', run=Path('/unused'))
        expected = hashlib.sha256(b'recorder').hexdigest()
        with patch.object(viewer, '_process', return_value=(22, 33)) as process, \
                patch.object(viewer, '_resident', return_value=(22, 11)) as resident, \
                patch.object(viewer, 'installed_helper_digests', return_value={'putgd-record': expected}) as digests, \
                patch.object(Path, 'open', side_effect=lambda *_: io.BytesIO(b'recorder')):
            self.assertEqual(viewer._recorder(target, 44), (44, 33, (22, 11)))
            process.assert_called_once_with(44, 'putgd-record', target.root)
            resident.return_value = (23, 11)
            self.assertRaises(RecipeBlocked, viewer._recorder, target, 44)
            resident.return_value = (22, 11)
            for wrong in ({}, {'putgd-record': '0' * 64}):
                digests.return_value = wrong
                self.assertRaises(RecipeBlocked, viewer._recorder, target, 44)

    def test_only_the_active_synthetic_recording_in_this_scope(self):
        recipe, = run.discover(viewer.RECIPE)
        clip = NS(synthetic=True, id='r', operation_id='r', output_dir='/private/out', source='/private/source-r.mkv')
        destination = NS(id='local')
        ctx = NS(recipe=recipe, target=NS(_modifiers_pending=False), _ids={'review': 'r'},
                 environment={'target': {'qt_platform': 'xcb'}},
                 _fixture_manager=NS(scope=NS(root='/private')), call=Mock(return_value={'active': 'r'}),
                 fixture={'recording': clip, 'destination': destination}.get)
        with patch.object(viewer, 'guard'), patch.object(editor_input, '_private_session'):
            viewer._session(ctx, 'r')
            for where, key, value in (
                    (vars(ctx), 'recipe', replace(recipe, needs=())), (vars(ctx.target), '_modifiers_pending', True),
                    (ctx.environment['target'], 'qt_platform', 'wayland'),
                    (ctx._ids, 'review', 'other'), (vars(clip), 'operation_id', 'other'), (vars(clip), 'synthetic', False),
                    (vars(clip), 'output_dir', '/other'), (vars(clip), 'source', '/other'), (vars(destination), 'id', 's3'),
                    (ctx.call.return_value, 'active', 'other')):
                with self.subTest(key=key), patch.dict(where, {key: value}), self.assertRaises(RecipeBlocked):
                    viewer._session(ctx, 'r')


class Overlap(unittest.TestCase):
    def setUp(self):
        self.masks = [dict(id='a', kind='solid', rect=[86, 151, 60, 40]),
                      dict(id='b', kind='solid', rect=[160, 135, 50, 40])]
        self.info = dict(state='reviewing', canvas=[640, 320], edit={'masks': self.masks})
        self.state = dict(armed='solid', visible=True, playing=False, size=[1000, 700],
                          viewer={'placeWaiting': False}, video={'rect': [180, 50, 640, 320]})
        window = self.window = dict(name='Review recording', pid=55, window_id='100', x=20, y=10,
                                    width=1000, height=700, states={'active': True}, override_redirect=False,
                                    head=0, coordinate_space='framebuffer', scale=1)
        self.frame = dict(owned=True, pid=55, window=window['name'], coordinate_space='desktop', rect=[20, 50, 1000, 340])
        hit = dict(ok=True, active='100', target='100', backend='ewmh')
        self.ctx = NS(_current_window='review', _input_head=0, target=object(), _input_poisoned=False,
                      _dimensions=Mock(return_value=(1920, 1080)), _guard=Mock(return_value=hit),
                      geometry=Mock(return_value=window), _live_control=Mock(return_value=self.frame),
                      call=lambda method, params: {'recording.inspect': self.info, 'recording.review': self.state}[method],
                      note=Mock(), frame=Mock(), review=Mock(), red=False, _missed=None)
        self.owner = ('100', (55, 1, (22, 3)))
        self.device = Mock()
        self.enterContext(patch.object(viewer, '_session'))
        self.hit = self.enterContext(patch.object(viewer.probe, 'x11_hit', return_value=dict(path=['10', '100'], pid=55)))
        self.process = self.enterContext(patch.object(viewer, '_recorder', return_value=self.owner[1]))
        self.enterContext(patch.object(editor_input, '_display', return_value=nullcontext(self.device)))
        self.enterContext(patch.object(editor_input.time, 'sleep'))

    def deliver(self, modified=True, control=None):
        return viewer.deliver(self.ctx, 'r', self.owner, self.masks, modified=modified, control=control)

    def test_ctrl_is_down_at_every_motion_and_up_only_after_button_release(self):
        self.deliver()
        start, end = (372, 205), (398, 225)
        device = self.device
        device.bind_window.assert_called_once_with('100')
        self.assertEqual(device.move.call_count, 13)
        self.assertEqual(device.move.call_args_list[0], call(start))
        device.move.assert_called_with(end)
        self.assertEqual(device.send.call_args_list, [call('Ctrl', True), call(1, True), call(1, False), call('Ctrl', False)])
        device.assert_has_calls([call.send('Ctrl', True), call.check(start, 'Ctrl'), call.send(1, True),
                                 call.check(start, 'Ctrl', 1)])
        moves = [move.args[0] for move in device.move.call_args_list]
        for previous, point in zip(moves, moves[1:]):
            device.assert_has_calls([call.check(previous, 'Ctrl', 1), call.move(point), call.check(point, 'Ctrl', 1)])
        device.assert_has_calls([call.move(end), call.check(end, 'Ctrl', 1), call.send(1, False), call.check(end, 'Ctrl'),
                                 call.send('Ctrl', False), call.check(end), call.flush(), call.check(require_focus=False),
                                 call.check(end)])
        self.assertFalse(self.ctx._input_poisoned)
        self.assertEqual(self.ctx._guard.call_count, 6)

    def test_red_control_omits_only_ctrl(self):
        self.assertRaises(RecipeBlocked, self.deliver, False)
        self.device.move.assert_not_called()
        self.ctx.red, self.ctx._missed = True, []
        control = self.deliver(False)
        moves = self.device.move.call_args_list
        self.assertEqual(self.device.send.call_args_list, [call(1, True), call(1, False)])
        self.device.reset_mock()
        with patch.dict(self.window, x=21), self.assertRaisesRegex(RecipeBlocked, 'same frame and path'):
            self.deliver(control=control)
        self.device.move.assert_not_called()
        self.deliver(control=control)
        self.assertEqual(self.device.move.call_args_list, moves)

    def test_bad_window_frame_tool_or_hit_prevents_positioning(self):
        for where, key, value in (
                (self.window, 'states', {'active': False}), (self.window, 'override_redirect', True),
                (self.window, 'head', 1), (self.window, 'scale', 2), (self.window, 'window_id', '101'),
                (self.frame, 'pid', 56), (self.frame, 'owned', False), (self.frame, 'rect', [0, 0, 380, 220]),
                (self.frame, 'popup', True), (self.state, 'armed', 'blur'), (self.state, 'playing', True),
                (self.state['viewer'], 'placeWaiting', True), (self.info['edit'], 'masks', self.masks[:1]),
                (self.hit.return_value, 'path', ['10']), (self.hit.return_value, 'pid', 56),
                (self.ctx._guard.return_value, 'active', '101'), (self.ctx._guard.return_value, 'backend', 'other')):
            with self.subTest(key=key), patch.dict(where, {key: value}), self.assertRaises(RecipeBlocked):
                self.deliver()
        self.ctx._guard.side_effect = DriverFailed('obscured')
        self.assertRaises(RecipeBlocked, self.deliver)
        self.device.move.assert_not_called()
        self.device.send.assert_not_called()

    def test_recorder_replaced_after_hover_with_same_pid(self):
        self.process.side_effect = [self.owner[1], (55, 2, (22, 3))]
        self.assertRaises(RecipeBlocked, self.deliver)
        self.device.move.assert_called_once()
        self.device.send.assert_not_called()
        self.assertTrue(self.ctx._input_poisoned)

    def test_stop_during_motion_releases_both_and_prevents_continuation(self):
        self.device.move.side_effect = [None, Stopped('deadline')]
        self.assertRaises(Stopped, self.deliver)
        self.assertEqual(self.device.send.call_args_list,
                         [call('Ctrl', True), call(1, True), call(1, False), call('Ctrl', False)])
        self.device.check.assert_called_with(require_focus=False)
        self.assertTrue(self.ctx._input_poisoned)

    def test_unconfirmed_release_is_never_success(self):
        def check(*args, require_focus=True):
            if not require_focus:
                raise RecipeBlocked('not neutral')
        self.device.check.side_effect = check
        self.assertRaisesRegex(RecipeBlocked, 'not neutral', self.deliver)
        self.assertTrue(self.ctx._input_poisoned)
