"""Offline contracts only. No compositor, credentials, display changes or input."""
from contextlib import nullcontext
from dataclasses import replace
import json
import os
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

from tests.desktop.offline import setUpModule, tearDownModule  # noqa: F401
import suite_plan
from tools.lab.surface_driver.api import REGISTRY, RecipeBlocked, RecipeFailed
from tools.lab.surface_driver.fixtures import shell_checks, virtual_outputs as virtual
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
        env = dict(XDG_CURRENT_DESKTOP='KDE', XDG_SESSION_TYPE='wayland', WAYLAND_DISPLAY='wayland-1')
        with patch.dict(os.environ, env, clear=True), patch.object(shell_checks, 'checks_job', return_value=settings), \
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
        self.ctx.call.return_value = dict(source=source(1, 4))
        before = json.dumps(kscreen(False))
        with patch.object(virtual, 'command', side_effect=[before, RecipeBlocked('interrupted'), b'', before, before]) as cmd:
            with self.assertRaisesRegex(RecipeBlocked, 'interrupted'):
                self.outputs.enable(scope)
            self.assertEqual(scope.close(), [])
            self.assertEqual(cmd.call_args_list[2], call('/usr/bin/kscreen-doctor', 'output.Virtual-1.disable'))
        self.assertTrue(self.outputs.report['restored'])

    def test_move_and_return_need_fresh_layout_and_resident_receipts(self):
        scope = Scope(self.ctx)
        self.ctx.call.side_effect = [dict(source=source(n, epoch)) for n, epoch in [(1, 4), (2, 6), (2, 6), (2, 8), (1, 10)]]
        commands = [json.dumps(kscreen(False)), b'', json.dumps(kscreen()), json.dumps(kscreen()), b'',
                    json.dumps(kscreen(position=virtual.BELOW)), b'', b'', json.dumps(kscreen(False))]
        self.outputs.mouse = Mock(down={})
        with patch.object(virtual, 'command', side_effect=commands) as cmd, patch.object(virtual, '_mouse'):
            self.assertEqual(self.outputs.enable(scope)[1]['x'], 1920)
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
