"""Synthetic Settings observations. These do not establish desktop coverage."""
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests.desktop.offline import setUpModule, tearDownModule  # noqa: E402,F401
from tools.lab.surface_driver.api import Context, RecipeBlocked
from tools.lab.surface_driver.context import DriverContext
from tools.lab.surface_driver.profiles import load_profile
from tools.lab.surface_driver.recipes import capture_routes as routes


def choice(control='profileDesktop', offset=50, top=180):
    return dict(owned=True, pid=17, window_id=72, window='put.gd', role='combo box', visible=True,
                showing=True, enabled=True, coordinate_space='desktop', a11y_bus=':1.7', a11y_path='/'+control,
                objectName=control, rect=[300, top, 140, 30],
                accessibleId='main.captureExceptions.captureExceptionDesktop.captureEditorDesktop.value.'+control,
                ancestors=[dict(pid=17, role='frame', rect=[10, 10, 900, 600]),
                           dict(pid=17, role='filler', rect=[190, 50, 710, 550]),
                           dict(pid=17, role='filler', rect=[190, offset, 710, 1700])])


class DesktopException(unittest.TestCase):
    def setUp(self):
        self.ctx = ctx = Mock(spec=Context)
        ctx.blocked.side_effect = lambda reason, issue: Context.blocked(ctx, reason, issue)
        ctx.geometry.return_value = dict(x=10, y=10, width=900, height=600, pid=17, window_id=72, head=0)
        self.header = {'in': 'captureExceptionDesktop', 'label': 'Capture desktop',
                       'buttons': [dict(name='removeDesktopException', enabled=True)]}
        self.field = {'in': 'captureEditorDesktop', 'kind': 'choice', 'enabled': True, 'control': 'profileDesktop'}
        self.rows = [self.header, self.field, dict(self.field, control='publicationDesktop')]
        self.page = dict(page='Output', current=True, columns=1, cards=[dict(rows=self.rows)])
        self.desktop = dict(inherited=False, profileId='surface-first')
        routing = dict(default=dict(profileId='surface-first'), desktop=self.desktop)
        self.state = dict(settings=dict(section='Output', captureRouting=routing))

        def read(method, params):
            if method == 'ui.settingsPage':
                self.assertEqual(params, {'action': 'inspect'})
                return self.page
            self.assertEqual(method, 'ui.viewState')
            return self.state

        ctx.call.side_effect = read
        self.owner = (17, 72)
        self.anchor = choice('profileRegion')
        self.anchor['accessibleId'] = 'main.captureExceptions.captureExceptionRegion.captureEditorRegion.profileRegion'
        ctx.accessible.return_value = [choice()]
        sleep = patch.object(routes.time, 'sleep')
        sleep.start()
        self.addCleanup(sleep.stop)

    def click(self):
        routes._exception_click(self.ctx, self.owner, 'profileDesktop', 2)

    def test_only_fedora_gnome_opts_in_and_keeps_the_shared_settings_menu(self):
        profile = load_profile('fedora-gnome-wayland')
        self.assertTrue(profile['settings']['inspect_desktop_exception'])
        self.assertEqual(profile['windows']['settingsMenu']['owner'], 'settings')
        self.assertFalse(load_profile('ubuntu-gnome-wayland')['settings'].get('inspect_desktop_exception'))

    def test_observe_inheritance_card_and_exact_editor_before_wheeling(self):
        self.desktop.update(inherited=True)
        self.rows.clear()
        routes._confirm_exception(self.ctx, True)
        with self.assertRaisesRegex(RecipeBlocked, 'routing.*card absent'):
            self.click()
        self.desktop.update(inherited=False)
        with self.assertRaisesRegex(RecipeBlocked, 'card is absent'):
            self.click()
        self.rows.append(self.header)
        with self.assertRaisesRegex(RecipeBlocked, 'missing profileDesktop'):
            self.click()
        self.rows.extend([self.field, self.field])
        with self.assertRaisesRegex(RecipeBlocked, 'Duplicate'):
            self.click()
        self.rows.pop()
        self.field['in'] = 'captureEditorWindow'
        with self.assertRaisesRegex(RecipeBlocked, 'Wrong exception'):
            self.click()
        self.page['current'] = False
        with self.assertRaisesRegex(RecipeBlocked, 'not the visible'):
            self.click()
        self.ctx.scroll.assert_not_called()
        self.ctx.click.assert_not_called()

    def test_unplaced_rect_guides_wheel_only_then_fresh_target_and_focus(self):
        hidden = dict(choice(), rect=None, unclipped_rect=[300, 670, 140, 30], window_id=None,
                      coordinate_space='window-relative')
        placed = choice(offset=-130, top=490)
        self.ctx.accessible.side_effect = [[self.anchor, hidden], [placed], [placed]]
        self.click()
        self.ctx.scroll.assert_called_once_with(876, 325, -3, head=0)
        self.ctx.click.assert_called_once_with('profileDesktop', window='settings', expected=placed)
        self.assertEqual(self.ctx.keys.call_args_list, [call('Esc'), call('Alt+Down', 'Home', 'Down', 'Down', 'Return', 'Tab')])
        for args in self.ctx.accessible.call_args_list:
            self.assertTrue(args.args[0]['owned'])
            self.assertEqual(args.args[0]['pid'], 17)

    def test_stalled_pane_stops_for_missing_and_clipped_targets(self):
        for rows, reason in (([self.anchor], 'absent from AT-SPI'), ([choice(top=40)], 'clipped')):
            with self.subTest(reason):
                self.ctx.accessible.return_value = rows
                self.ctx.scroll.reset_mock()
                with self.assertRaisesRegex(RecipeBlocked, reason):
                    self.click()
                self.ctx.scroll.assert_called_once()
        self.ctx.click.assert_not_called()

    def test_ambiguous_disabled_foreign_wrong_branch_and_replaced_window(self):
        for change in (dict(enabled=False), dict(pid=18), dict(owned=False), dict(popup=True), dict(window_id=44),
                       dict(accessibleId='main.captureExceptions.captureExceptionRegion.captureEditorRegion.profileDesktop')):
            self.ctx.accessible.return_value = [self.anchor, dict(choice(), **change)]
            with self.subTest(change), self.assertRaises(RecipeBlocked):
                self.click()
        self.ctx.accessible.return_value = [choice(), choice()]
        with self.assertRaisesRegex(RecipeBlocked, 'Duplicate accessible'):
            self.click()
        self.ctx.geometry.return_value['window_id'] = 44
        with self.assertRaisesRegex(RecipeBlocked, 'owner changed'):
            self.click()
        self.ctx.click.assert_not_called()
        self.ctx.scroll.assert_not_called()
        self.ctx.keys.assert_not_called()

    def test_wrong_focus_withholds_selection(self):
        self.ctx.accessible.side_effect = [[choice()], [self.anchor]]
        with self.assertRaisesRegex(RecipeBlocked, 'focus'):
            self.click()
        self.ctx.keys.assert_called_once_with('Esc')

    def test_sharing_and_removal_are_bound_to_the_same_card(self):
        self.desktop.update(profileId='surface-second')
        sharing = choice('publicationDesktop')
        remove = dict(choice('removeDesktopException'), role='button',
                      accessibleId='main.captureExceptions.captureExceptionDesktop.header.removeDesktopException')
        self.ctx.accessible.side_effect = [[sharing], [sharing], [sharing], [remove]]
        routes._exception_click(self.ctx, self.owner, 'publicationDesktop', 1)
        routes._exception_click(self.ctx, self.owner, 'removeDesktopException')
        self.assertEqual(self.ctx.click.call_args_list, [call('publicationDesktop', window='settings', expected=sharing),
                                                        call('removeDesktopException', window='settings', expected=remove)])

    def test_dispatch_rechecks_live_identity_then_still_requires_the_hit_test(self):
        ctx = Mock(profile={})
        ctx._kwin_pointer.return_value = False
        geometry = self.ctx.geometry.return_value
        for change in (dict(a11y_path='/replacement'), dict(window_id=44), dict(rect=[305, 180, 140, 30]),
                       dict(ancestors=[]), dict(owned=False), dict(popup=True)):
            ctx._place_of.return_value = ('settings', geometry, (370, 195), (370, 195, 0), dict(choice(), **change))
            with self.subTest(change), self.assertRaisesRegex(RecipeBlocked, 'changed before'):
                DriverContext.click(ctx, 'profileDesktop', 'settings', expected=choice())
        ctx._guard.assert_not_called()
        ctx._place_of.return_value = ('settings', geometry, (370, 195), (370, 195, 0), choice())
        ctx._global_point.return_value = (370, 195)
        ctx._guard.side_effect = RecipeBlocked('obscured')
        with self.assertRaisesRegex(RecipeBlocked, 'obscured'):
            DriverContext.click(ctx, 'profileDesktop', 'settings', expected=choice())
        ctx._guard.assert_called_once_with(window='settings', point=(370, 195), geometry=geometry, looks_only=True)
        ctx._pointer_click.assert_not_called()
