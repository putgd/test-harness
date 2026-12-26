"""Decision and isolation contracts only. No desktop result comes from these tests."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

from tools.lab.surface_driver.api import Context, RecipeBlocked, RecipeFailed
from tools.lab.surface_driver.fixtures import background
from tools.lab.surface_driver.fixtures.base import Scope
from tools.lab.surface_driver.recipes import history


class BackgroundTests(unittest.TestCase):
    def setUp(self):
        self.ctx = ctx = Context()
        ctx.note = Mock()
        ctx.host, ctx.placement, ctx.destination = 'container', 'native', 'local'
        ctx.desktop, ctx.profile, ctx.package = 'mint-cinnamon-x11', {'session': 'x11'}, 'deb'
        ctx.target = SimpleNamespace(root='/tmp/sd-example', _created_root=True)
        ctx.environment = {'target': {'desktop': 'X-Cinnamon'}}
        ctx.fixture = Mock()

    def test_refuses_other_sessions_before_fixture_setup(self):
        for key, wrong in [('host', 'boat'), ('placement', 'guest'), ('destination', 's3'),
                           ('desktop', 'ubuntu-gnome-x11'), ('profile', {'session': 'wayland'}),
                           ('environment', {'target': {'desktop': 'GNOME'}})]:
            with self.subTest(key=key), patch.object(self.ctx, key, wrong), patch(
                    'tools.lab.desktop_lock.in_container', return_value=True), self.assertRaises(RecipeBlocked):
                history.launcher_background(self.ctx)
        with patch('tools.lab.desktop_lock.in_container', return_value=False), self.assertRaises(RecipeBlocked):
            history.launcher_background(self.ctx)
        for path, profiles in [('/other/config.json', []), (self.ctx.target.root + '/config/putgd/config.json', [{}])]:
            self.ctx.call = Mock(return_value={'metadata': {'path': path}, 'document': {'profiles': profiles}})
            with patch('tools.lab.desktop_lock.in_container', return_value=True), self.assertRaises(RecipeBlocked):
                history.launcher_background(self.ctx)
        self.ctx.fixture.assert_not_called()

    def test_quiet_excludes_a_transient_helper_and_any_owned_window(self):
        ui = dict(state='stopped', pid=0, lastExit={})
        self.ctx.call = Mock(return_value={'diagnostics': {'ui': ui}})
        self.ctx.windows = Mock(return_value=[])
        history._quiet_background(self.ctx)
        for change in [dict(pid=42), dict(state='starting'), dict(lastExit={'code': 0})]:
            with patch.dict(ui, change), self.assertRaises(RecipeFailed):
                history._quiet_background(self.ctx)
        self.ctx.windows.return_value = [{'pid': 42}]
        with self.assertRaises(RecipeFailed):
            history._quiet_background(self.ctx)

    def test_only_a_visible_settings_page_of_the_reported_helper_counts(self):
        ui = dict(state='ready', pid=42, lastExit={})
        diagnostics = dict(ui=ui, trayAvailable=False, trayAvailabilityKnown=True)
        page = dict(current=True, columns=1)
        window = dict(pid=42, states={'minimized': False})
        self.ctx.windows = Mock(return_value=[window])
        self.ctx.call = Mock(side_effect=lambda method, *args: {
            'ui.snapshot': {'diagnostics': diagnostics}, 'ui.settingsPage': page}[method])
        self.assertEqual(history._background_settings(self.ctx), 42)
        self.assertEqual(self.ctx.call.call_args_list, [call('ui.snapshot'), call('ui.settingsPage', {'action': 'inspect'})])
        for data, change in [(window, dict(pid=43)), (window['states'], dict(minimized=True)),
                             (diagnostics, dict(trayAvailabilityKnown=False)), (page, dict(current=False))]:
            with patch.dict(data, change):
                self.assertIsNone(history._background_settings(self.ctx))
        del page['columns']  # The inspected page exists behind another tab.
        self.assertIsNone(history._background_settings(self.ctx))
        for data, change in [(ui, dict(lastExit={'code': 1})), (diagnostics, dict(trayAvailable=True))]:
            with patch.dict(data, change), self.assertRaises(RecipeFailed):
                history._background_settings(self.ctx)

    def test_process_start_and_visible_window_have_separate_deadlines(self):
        first = dict(offset=500, ready=[100])
        last = dict(offset=500, now=123, ui_start=110)
        for start in (108, 110, 120):
            history._check_fallback(self.ctx, first, dict(last, ui_start=start))
        for change in [dict(ui_start=107.99), dict(ui_start=120.01), dict(now=125.01)]:
            with self.assertRaises(RecipeFailed):
                history._check_fallback(self.ctx, first, dict(last, **change))
        with self.assertRaises(RecipeBlocked):
            history._check_fallback(self.ctx, first, dict(last, offset=501))

    def test_observation_requires_an_owned_resident_and_both_bus_witnesses(self):
        scope, owner = Mock(), dict(pid=7, start='9000')
        seen = dict(host=True, isolated=True, background=True, started=90, ready=[92], now=93)
        with patch.object(background, 'identity', return_value=owner) as identity:
            scope.json.return_value = seen
            self.assertEqual(background.observe(scope, owner, 'private'), seen)
            for change in [dict(host=False), dict(isolated=False), dict(background=False),
                           dict(ready=[]), dict(ready=[89]), dict(ready=[92, 93]), dict(ready=[101])]:
                scope.json.return_value = dict(seen, **change)
                with self.assertRaises(RecipeBlocked):
                    background.observe(scope, owner, 'private')
            identity.return_value = dict(owner, start='9100')
            scope.json.return_value = seen
            with self.assertRaises(RecipeBlocked):
                background.observe(scope, owner, 'private')

    def test_fresh_scope_owns_the_directory_even_if_writing_the_bus_config_fails(self):
        self.ctx.review, self.ctx._deadline = Mock(), 0
        scope = Scope(self.ctx)
        scope.python = Mock()
        scope.write = Mock(side_effect=RecipeBlocked('config write failed'))
        with self.assertRaisesRegex(RecipeBlocked, 'config write failed'):
            background.private_bus(scope)
        self.assertTrue(scope.initialized)
        scope.python.assert_called_once()
        scope.python.reset_mock()
        self.assertEqual(scope.close(), [])
        scope.python.assert_called_once()

    def test_private_bus_stops_after_restore_even_on_failure(self):
        ctx = self.ctx
        ctx.review, ctx._deadline = Mock(), 0
        scope = Scope(ctx)
        scope.initialize, scope.write = Mock(), Mock()
        process = dict(pid=77, start='12345')
        scope.json = Mock(side_effect=[process, True])
        order = []
        scope.stop = lambda owned: order.append(owned)
        scope.defer('directory', lambda: order.append('directory'), priority=-1000)

        def failed_restore():
            order.append('resident')
            raise RecipeBlocked('restore failed')

        scope.defer('restore', failed_restore, priority=-500)
        address = background.private_bus(scope)
        config = scope.write.call_args.args[1].decode()
        self.assertEqual(address, 'unix:path=' + scope.root + '/bus')
        self.assertIn('<deny own="org.kde.StatusNotifierWatcher"/>', config)
        self.assertNotIn('servicedir', config)
        self.assertNotIn('<include', config)
        self.assertIn('--nofork', scope.json.call_args_list[0].args[0])
        self.assertEqual(scope.close(), ['restore: RecipeBlocked'])
        self.assertEqual(order, ['resident', process, 'directory'])
