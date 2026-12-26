"""The resident can answer before the UI is ready. Run the recipes with a simulated clock."""
import tempfile
import unittest
from itertools import chain, repeat
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from tests.desktop.offline import setUpModule, tearDownModule  # noqa: F401
from tools.lab.surface_driver import context
from tools.lab.surface_driver.api import REGISTRY, DriverFailed, RecipeBlocked, RecipeFailed, Stopped
from tools.lab.surface_driver.recipes import agents, history, tray


class Startup(unittest.TestCase):
    def setUp(self):
        self.now = 0
        clock = SimpleNamespace(time=lambda: self.now, monotonic=lambda: self.now,
                                sleep=lambda seconds: setattr(self, 'now', self.now + seconds))
        self.enterContext(patch.object(context, 'time', clock))
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        env = dict(desktop='aurora-kde-wayland', host='container', placement='native', package='appimage', destination='local')
        self.ctx = context.DriverContext(None, env, {}, root, root / 'run')
        for name in ('call', 'mcp', 'frame', 'fixture', 'geometry', 'accessible', 'view'):
            setattr(self.ctx, name, Mock())

    def begin(self, function):
        self.ctx.begin(next(r for r in REGISTRY if r.function is function))


class Destination(Startup):
    starting = {'ok': False, 'error': {'code': 'editor_starting'}}

    def setUp(self):
        super().setUp()
        self.begin(agents.mcp_editor_destination)
        ctx = self.ctx
        ctx.fixture.return_value = SimpleNamespace(profile_id='one', path='picture.png')
        settings = dict(document={'profiles': [{'id': 'one', 'settings': {'objectPrefix': 'out/'}}]},
                        metadata={'acceptedRevision': 'a', 'observedRevision': 'a'})
        ctx.call.side_effect = lambda method, *args: {
            'settings.get': settings, 'settings.patch': {}, 'setup.unlockCredentials': {'setupId': 'job'},
            'setup.inspect': {'state': 'completed'}}[method]
        ctx.accessible.return_value = [{'name': 'The second place'}]
        self.opened = {'ok': True, 'result': {'operationId': 'edit'}}

    def test_only_get_is_repeated_and_the_second_copy_is_still_checked(self):
        ctx = self.ctx
        ctx.mcp.side_effect = [self.opened, self.starting, {'structuredContent': self.starting},
                               {'ok': True, 'result': {'phase': 'editing'}},
                               {'ok': False, 'error': {'code': 'destination_unavailable'}}, {'ok': True}, {'ok': True}]
        ctx.cli = Mock(side_effect=[{'state': 'completed'}, {'records': [{'operationId': 'edit', 'id': 'row'}]},
                                    {'link': '/out/second/picture.png', 'sha256': 'expected'}])
        with patch.object(agents, '_fetch', return_value={'status': 200, 'sha256': 'different'}):
            with self.assertRaisesRegex(RecipeFailed, 'serves the edited picture'):
                agents.mcp_editor_destination(ctx)
        self.assertEqual(ctx.mcp.call_args_list, [
            call('open_editor', {'source': 'file', 'path': 'picture.png'}),
            *[call('get_editor', {'id': 'edit'})] * 3,
            call('choose_editor_destination', {'id': 'edit', 'profile_id': 'no-such-place'}),
            call('choose_editor_destination', {'id': 'edit', 'profile_id': 'one-second'}),
            call('submit_editor', {'id': 'edit'})])

    def test_another_error_or_wrong_phase_stops_immediately(self):
        for reply, reason in (({'ok': False, 'error': {'code': 'editor_unavailable'}}, 'editor_unavailable'),
                              ({'ok': True, 'result': {'phase': 'closed'}}, 'editing phase')):
            with self.subTest(reply=reply):
                self.ctx.mcp.side_effect = [self.opened, reply]
                with self.assertRaisesRegex(RecipeFailed, reason):
                    agents.mcp_editor_destination(self.ctx)
                self.assertEqual(self.now, 0)

    def test_starting_forever_never_chooses_or_submits(self):
        self.ctx.mcp.side_effect = lambda tool, args: self.opened if tool == 'open_editor' else self.starting
        with self.assertRaisesRegex(RecipeFailed, 'timeout: the editor opens'):
            agents.mcp_editor_destination(self.ctx)
        self.assertEqual(self.now, 10)
        self.assertEqual(len(self.ctx.notes), 1)
        self.assertIn('editor_starting', self.ctx.notes[0])
        self.assertTrue(all(c == call('get_editor', {'id': 'edit'}) for c in self.ctx.mcp.call_args_list[1:]))


class FirstLaunch(Startup):
    absent = "geometry: RuntimeError: live window match is missing or ambiguous (0 matches); the app shows: application ''"

    def setUp(self):
        super().setUp()
        self.begin(history.first_launch)
        self.ctx.fixture.return_value = SimpleNamespace(first_launch=True)
        self.ctx.geometry.return_value = {'pid': 7}
        self.ctx.call.return_value = {'settings': {'section': 'Output'}}
        self.click = self.enterContext(patch.object(history, '_click_history_node'))

    def test_late_window_must_still_select_settings_without_help(self):
        ctx = self.ctx
        ctx.geometry.side_effect = chain([RecipeBlocked(self.absent)], repeat({'pid': 7}))
        ctx.accessible.side_effect = lambda q: ([{'states': {'selected': True}}] if q['name'] == 'Settings'
                                                or q['name'].startswith('New captures') else [])
        history.first_launch(ctx)
        ctx.fixture.assert_called_once_with('app-profile', first_launch=True)
        ctx.view.assert_not_called()
        self.assertEqual(ctx.call.call_args_list, [call('ui.viewState'), call('ui.viewState')])
        self.assertEqual(ctx.found, [{'pages shown as selected': ['Settings']}])
        self.click.assert_called_once()
        self.assertGreater(self.now, 0)

    def test_no_window_times_out_without_diagnostics_replacing_the_failure(self):
        self.ctx.geometry.side_effect = RecipeBlocked(self.absent)
        with self.assertRaisesRegex(RecipeFailed, 'timeout: first launch opens'):
            history.first_launch(self.ctx)
        self.assertEqual(self.now, 10)
        self.ctx.accessible.assert_not_called()
        self.ctx.view.assert_not_called()
        self.click.assert_not_called()

    def test_ambiguity_and_other_probe_failures_block_immediately(self):
        for reason in (self.absent.replace('0 matches', '2 matches'), 'geometry: AT-SPI unavailable'):
            self.ctx.geometry.side_effect = RecipeBlocked(reason)
            with self.assertRaises(RecipeBlocked) as caught:
                history.first_launch(self.ctx)
            self.assertEqual(caught.exception.reason, reason)
            self.assertEqual(self.now, 0)

    def test_missing_window_cannot_count_as_the_deliberate_wrong_page(self):
        self.ctx.red = True
        self.ctx.geometry.side_effect = RecipeBlocked(self.absent)
        with self.assertRaisesRegex(RecipeBlocked, 'red run stopped before its end'):
            history.first_launch(self.ctx)
        self.ctx.view.assert_not_called()

    def test_lost_window_during_diagnostics_preserves_the_page_timeout(self):
        def page(ctx, name):
            if name != 'Settings':
                raise RecipeBlocked(self.absent)
            return False
        with patch.object(history, '_selected_page', page):
            with self.assertRaisesRegex(RecipeFailed, 'timeout: first launch selects Settings'):
                history.first_launch(self.ctx)
        self.assertIn('selected pages on first launch', self.ctx.notes[0])

    def test_wrong_page_does_not_count_as_settings(self):
        self.ctx.accessible.side_effect = lambda q: [{'states': {'selected': True}}] if q['name'] == 'History' else []
        with self.assertRaisesRegex(RecipeFailed, 'timeout: first launch selects Settings'):
            history.first_launch(self.ctx)
        self.assertEqual(self.ctx.found, [{'pages shown as selected': ['History']}])
        self.click.assert_not_called()


class Activation(Startup):
    closed = 'resident ui.history: ui_view_closed'

    def setUp(self):
        super().setUp()
        self.begin(tray.activate)
        self.enterContext(patch.object(tray, '_begin'))
        self.click = self.enterContext(patch.object(tray, '_icon_input'))
        self.ctx.break_here = Mock()
        self.ctx.accessible.side_effect = lambda query: ([{'name': 'History', 'rect': [2, 2, 60, 25],
                                                          'states': {'selected': self.selected}}] if self.click.called else [])
        self.selected = True

    def test_one_click_then_only_inspect(self):
        self.ctx.call.side_effect = [DriverFailed(self.closed), {'busy': False}]
        tray.activate(self.ctx)
        self.click.assert_called_once_with(self.ctx)
        self.assertEqual(self.ctx.call.call_args_list, [call('ui.history', {'action': 'inspect'})] * 2)
        self.ctx.break_here.assert_called_once_with()
        self.ctx.view.assert_not_called()

    def test_persistent_closure_fails_before_the_deliberate_break(self):
        self.ctx.call.side_effect = DriverFailed(self.closed)
        with self.assertRaisesRegex(RecipeFailed, 'timeout: History inspector'):
            tray.activate(self.ctx)
        self.assertEqual(self.now, 10)
        self.assertEqual(len(self.ctx.notes), 1)
        self.assertIn('ui_view_closed', self.ctx.notes[0])
        self.ctx.break_here.assert_not_called()
        self.click.assert_called_once()

    def test_invalid_answer_and_unrelated_errors_are_terminal(self):
        for error in (DriverFailed('resident ui.history: history_io'), DriverFailed('resident ui.other: ui_view_closed'),
                      Stopped(self.closed), {}):
            self.click.reset_mock()
            self.ctx.call.side_effect = [error]
            with self.assertRaises(type(error) if isinstance(error, Exception) else RecipeFailed):
                tray.activate(self.ctx)
            self.assertEqual(self.now, 0)
            self.ctx.break_here.assert_not_called()

    def test_inspection_alone_does_not_prove_the_page(self):
        self.selected = False
        self.ctx.call.return_value = {'busy': False}
        with self.assertRaisesRegex(RecipeFailed, 'timeout: selected main page: History'):
            tray.activate(self.ctx)
        self.click.assert_called_once()
