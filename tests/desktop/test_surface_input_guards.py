"""Input and observation regressions; fake desktops are never live evidence."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tools.lab.surface_driver import probe
from tools.lab.surface_driver.api import RecipeBlocked, RecipeFailed
from tools.lab.surface_driver.context import DriverContext
from tools.lab.surface_driver.profiles import load_profile
from tools.lab.surface_driver.target import Target


def context(profile=None):
    directory = tempfile.TemporaryDirectory()
    target = SimpleNamespace(physical=None, pointer=Mock(), release_pointer=Mock())
    ctx = DriverContext(target, dict(desktop='test', host='boat', placement='boat',
        package='deb', destination='local'), profile or {}, directory.name, directory.name)
    ctx._current_window = 'main'
    ctx.geometry = lambda _: dict(x=10, y=20, width=100, height=80, window_id=11, pid=50)
    ctx._dimensions = lambda _: (1920,1080)
    return ctx, directory


class FocusAndRoles(unittest.TestCase):
    def test_editor_press_is_released_if_x11_delivery_hold_is_interrupted(self):
        ctx, directory = context({'session':'x11'})
        self.addCleanup(directory.cleanup)
        ctx._current_window = 'editor'
        ctx._guard = Mock(return_value={'backend':'x11'})
        with patch('tools.lab.surface_driver.context.time.sleep', side_effect=RecipeFailed('interrupted hold')):
            with self.assertRaisesRegex(RecipeFailed, 'interrupted hold'):
                ctx.drag((20,30), (240,90))
        ctx.target.pointer.assert_called_once_with(20,30,1920,1080,True,'left',0)
        ctx.target.release_pointer.assert_called_once_with(20,30,1920,1080,'left',0)
        self.assertFalse(ctx._press_open)

    def test_a_click_on_hyprland_moves_onto_its_point_before_the_press(self):
        # NixOS, 2026-12-23: the pointer still stood on "Advanced" from the check before, and the press without a move did nothing.
        for desktop, x, moves in (('nixos-hyprland-wayland', 129, [126, 129]), ('omarchy-hyprland-wayland', 1, [4, 1]),
                                  ('kubuntu-kde-wayland', 129, [])):
            with self.subTest(desktop):
                ctx, directory = context()
                self.addCleanup(directory.cleanup)
                ctx.environment['desktop'], ctx._guard = desktop, Mock()
                with patch('tools.lab.surface_driver.context.time.sleep'):
                    ctx.click_at(x, 377)
                self.assertEqual(ctx.target.pointer.call_args_list,
                                 [call(at, 377, 1920, 1080, head=0) for at in moves] + [call(x, 377, 1920, 1080, True, 'left', 0)])
                ctx.target.release_pointer.assert_called_once_with(x, 377, 1920, 1080, 'left', 0)

    def test_a_look_raises_no_window_whatever_the_profile_asks_for_before_input(self):
        # Fedora, 2026-12-23: the check brought the review window to the front itself, and then said that it was there.
        ctx, directory = context({'session': 'wayland', 'compositor': {'kind': 'gnome-lab-witness'}, 'focus': {'raise_before_input': True}})
        self.addCleanup(directory.cleanup)
        front = ['the other window']

        def desktop(name, query):
            self.assertEqual(name, 'foreground')
            if query['raise']:
                front[0] = 'review'
            return {'ok': front[0] == 'review', 'obscuring_window': front[0], 'active': 42}
        ctx._probe, ctx._try_clear_screen = desktop, lambda **_: False
        with self.assertRaisesRegex(RecipeFailed, "'review' is obscured by 'the other window'"):
            ctx.focus('review', looks_only=True)
        self.assertEqual(front, ['the other window'])
        self.assertTrue(ctx.focus('review')['ok'])       # before input the profile's word still counts
        self.assertTrue(ctx.focus('review', looks_only=True)['ok'])

    def test_a_look_changes_nothing_on_the_desktop_and_not_the_target_of_the_next_input(self):
        # On X11 the probe activates a window that came just now, and the driver closes the banners and windows over one it is to click in.
        ctx, directory = context({'session': 'x11'})
        self.addCleanup(directory.cleanup)
        ctx._popup, asked = {'menu': 1}, []
        ctx._probe = lambda name, query: asked.append((name, query)) or {'ok': False, 'obscuring_window': 'a banner', 'obscuring_window_id': 42}
        for role in ('review', 'region'):
            with self.subTest(role), self.assertRaisesRegex(RecipeFailed, 'is obscured by'):
                ctx.focus(role, looks_only=True)
        self.assertEqual([(name, query['settle'], query['raise'], query['popup']) for name, query in asked], [('foreground', False, False, None)] * 2)
        self.assertEqual((ctx._current_window, ctx._popup), ('main', {'menu': 1}))
        with self.assertRaises(ValueError):
            ctx.focus('review', raise_window=True, looks_only=True)
        asked.clear()
        with self.assertRaises(RecipeFailed):       # before input all of that stays as it was
            ctx.focus('review')
        self.assertTrue(asked[0][1]['settle'])
        self.assertIn('clear_screen', [name for name, _ in asked])
        self.assertEqual((ctx._current_window, ctx._popup), ('review', None))

    def test_live_control_refuses_any_part_clipped_by_a_viewport(self):
        sys.path.insert(0, str(Path(__file__).parent))
        from test_surface_driver_desktop import row
        control = row('Upload clipboard', objectName='recordClipboardShortcut', rect=[1140, 903, 150, 36])
        control['ancestors'] = [
            {'role': 'desktop frame', 'rect': [0, 0, 1024, 768]},
            {'role': 'application', 'rect': [0, 0, 1024, 768]},
            {'role': 'frame', 'rect': [300, 73, 1320, 880]},
            {'role': 'filler', 'rect': [516, 181, 1092, 732]}]
        query = {'selector': 'recordClipboardShortcut', 'pid': 7, 'title': '^put\\.gd$'}
        with patch.object(probe, 'accessible', return_value=[control]):
            with self.assertRaisesRegex(RuntimeError, 'clipped by ancestor'):
                probe.control_geometry(query)
            control['rect'][1] = 850
            self.assertEqual(probe.control_geometry(query), control)
            control['rect'] = [1590, 850, 150, 36]  # horizontal clipping also refuses
            with self.assertRaisesRegex(RuntimeError, 'clipped by ancestor'):
                probe.control_geometry(query)

    def test_words_from_another_picture_find_a_control_only_where_qt_passes_on_no_names(self):
        sys.path.insert(0, str(Path(__file__).parent))
        from test_surface_driver_desktop import row
        reload = row('Reload from file…', rect=[500, 160, 100, 30])
        query = {'selector': 'reloadConflict', 'candidates': [
            {'name': 'reloadConflict', 'class': 'QPushButton', 'accessibleName': 'Reload from file…', 'elsewhere': True}]}
        with patch.object(probe, 'accessible', return_value=[reload]):
            self.assertEqual(probe.control_geometry(query), reload)
        with patch.object(probe, 'accessible', return_value=[dict(reload, objectName='reloadSettings')]):
            with self.assertRaisesRegex(RuntimeError, '0 matches'):
                probe.control_geometry(query)
        with patch.object(probe, 'accessible', return_value=[reload, row('Other', objectName='other', rect=[1, 1, 9, 9])]):
            with self.assertRaisesRegex(RuntimeError, '0 matches'):
                probe.control_geometry(query)

    def test_popup_is_clipped_by_its_surface_not_its_logical_owner(self):
        sys.path.insert(0, str(Path(__file__).parent))
        from test_surface_driver_desktop import row
        control = row('Submenu item', objectName='item', rect=[500, 160, 100, 30],
                      popup={'role': 'menu', 'rect': [500, 150, 180, 180]})
        control['ancestors'] = [{'role': 'menu item', 'rect': [300, 150, 180, 30]},
                                {'role': 'menu', 'rect': [500, 150, 180, 180]}]
        with patch.object(probe, 'accessible', return_value=[control]):
            self.assertEqual(probe.control_geometry({'selector': 'item'}), control)
            control['rect'][0] = 490
            with self.assertRaisesRegex(RuntimeError, 'clipped by ancestor'):
                probe.control_geometry({'selector': 'item'})


class SettingsWithoutIds(unittest.TestCase):
    def setUp(self):
        self.ctx, directory = context(load_profile('ubuntu-gnome-x11'))
        self.addCleanup(directory.cleanup)
        self.ctx.environment['target'] = {'session_type': 'x11', 'os': {'ID': 'ubuntu', 'VERSION_ID': '24.04'}}
        self.ctx.recipe = SimpleNamespace(name='everyday.retry_local_copy')
        self.frame = dict(role='frame', pid=50, name='put.gd', rect=[10, 20, 100, 80],
                          a11y_bus=':1.50', a11y_path='/frame')
        self.page = self.node('Error log', 'list item', rect=[11, 21, 20, 10], states={'selected': True})
        self.retry = self.node('Retry local copy')
        self.ctx._guard = Mock()
        self.ctx._pointer_click = Mock()

    def node(self, name, role='push button', **changes):
        return dict(name=name, role=role, owned=True, pid=50, window='put.gd', ancestors=[self.frame],
                    visible=True, showing=True, enabled=True, popup=None, rect=[60, 40, 30, 10], objectName='') | changes

    def click(self, control, *rows):
        def observe(kind, query):
            self.assertEqual(kind, 'control')
            with patch.object(probe, 'accessible', return_value=[self.page, *rows]) as read:
                try:
                    return probe.control_geometry(query)
                except RuntimeError as error:
                    raise RecipeBlocked(str(error)) from error
                finally:
                    options = {'parent_ids': True} if query['settings_alias'].get('label') else {}
                    read.assert_called_once_with(dict(owned=True, pid=50, visible=True, showing=True),
                                                 detail=False, **options)
        self.ctx._probe = observe
        self.ctx.click(control, window='settings')

    def refused(self, control, *rows):
        self.ctx._pointer_click.reset_mock()
        with self.assertRaises(RecipeBlocked):
            self.click(control, *rows)
        self.ctx._pointer_click.assert_not_called()

    def test_retry_name_depends_on_the_entry_and_is_checked_again_on_every_click(self):
        control = 'errorLogStep_retry'
        upload = self.node('Retry upload', 'button')
        self.click(control, self.retry)
        self.ctx._guard.assert_called_once_with(window='settings', point=(75, 45), geometry=self.ctx.geometry('settings'), popup=None)
        self.ctx._pointer_click.assert_called_once_with(75, 45, 'left', 0, guarded=True)
        self.refused(control, upload)
        self.ctx.recipe = SimpleNamespace(name='error_log.unlock')
        self.refused(control, self.retry)
        self.click(control, upload)
        self.ctx._guard.side_effect = RecipeBlocked('covered')
        self.refused(control, upload)

    def test_refuses_ambiguity_conflicting_ids_wrong_state_and_unverified_geometry(self):
        control = 'errorLogStep_retry'
        named = dict(self.retry, objectName=control)
        self.click(control, named)
        for bad in (dict(owned=False), dict(pid=51), dict(window='History'), dict(popup={'pid': 50}),
                    dict(visible=False), dict(showing=False), dict(enabled=False), dict(enabled=None),
                    dict(role='label'), dict(role='check box', objectName=control), dict(objectName='other'),
                    dict(name='Retry upload', objectName=control), dict(rect=None), dict(rect=[60, 40, 0, 10]),
                    dict(ancestors=[]), dict(ancestors=[dict(self.frame, pid=51)]),
                    dict(ancestors=[dict(self.frame, rect=[9, 20, 100, 80])]),
                    dict(ancestors=[self.frame, dict(role='filler', pid=50, rect=[60, 40, 29, 10])])):
            with self.subTest(bad=bad):
                self.refused(control, self.retry | bad)
        self.refused(control, self.retry, self.retry)
        self.refused(control, named, dict(self.retry, enabled=False))
        self.refused(control, self.retry, self.node('Other', objectName='other'))
        self.page['states']['selected'] = False
        self.refused(control, self.retry)

    def form(self, caption, *, title='Sensitive text', value='Warn', left=32, width=72, top=30, y=40, h=10):
        # PreferenceRows::card has a heading and a surface. boxPreferenceRows
        # gives every row separate caption and value containers.
        def parent(path, rect):
            return dict(role='filler', pid=50, name='', rect=rect, a11y_bus=':1.50', a11y_path=path)

        path = '/section' + str(left)
        parents = [self.frame, parent('/viewport', [32, 30, 76, 70])]
        section = parent(path, [left, top, width, 100])
        live = self.node('', 'filler', ancestors=parents) | section
        heading = self.node(title, 'label', rect=[left, top, width, 8], ancestors=[*parents, section])
        card = parent(path + '/card', [left, top+8, width, 92])
        row = parent(path + '/' + str(y), [left, y, width, h])
        branch = [*parents, section, card, row]
        label = [left, y, 20 if width > 40 else 10, h]
        combo = [left+28, y, 30, h] if width > 40 else [left+12, y, 20, h]
        return (live, heading,
                self.node(caption, 'label', rect=label,
                          ancestors=[*branch, parent('/caption', label), parent('/label', label)]),
                self.node(value, 'combo box', rect=combo, ancestors=[*branch, parent('/value', combo)]))

    def test_format_requires_the_caption_and_only_one_combo_beside_it(self):
        self.ctx.recipe = SimpleNamespace(name='settings_effects.capture_link_format')
        self.page['name'] = 'Save & share'
        _, _, label, combo = self.form('Link format', title='Capture output', value='Markdown')
        for name in ('Link format', 'Plain link', 'Markdown', 'HTML'):
            self.click('linkFormat', label, dict(combo, name=name))
        self.refused('linkFormat', combo)
        self.refused('linkFormat', label, combo, label)
        self.refused('linkFormat', label, combo, self.node('Other', 'combo box'))
        self.refused('linkFormat', label, dict(combo, rect=[60, 51, 30, 10]))
        self.refused('linkFormat', label, dict(combo, role='push button'))
        self.refused('linkFormat', label, dict(combo, name='Other'))
        _, _, left, real = self.form('Link format', value='Markdown', width=34)
        other = self.form('Other', value='Markdown', left=72, width=34)[-1]
        self.refused('linkFormat', left, other)
        self.refused('linkFormat', left, real, other)
        self.click('linkFormat', left, real, dict(other, name='Other'))

    def sensitive(self):
        self.ctx.recipe.name = 'settings_pages.sensitive_kinds'
        self.page['name'] = 'Text & redaction'

    def test_seven_repeated_choices_are_identified_by_the_row_in_sensitive_text(self):
        from tools.lab.surface_driver.recipes.albums import LABELS
        self.sensitive()
        section = self.form('Card numbers')[1]
        title = self.node('My redaction list', 'label', rect=[32, 20, 40, 8])
        rows = [title, section]
        for i, label in enumerate(LABELS.values()):
            rows.extend(self.form(label, y=40 + 8*i, h=6)[2:])
        for i, (kind, label) in enumerate(LABELS.items()):
            for name in ('Off', 'Warn', 'Redact automatically', label):
                rows[3 + i*2]['name'] = name
                self.click('sensitiveTextKind_' + kind, *reversed(rows))
                self.ctx._pointer_click.assert_called_with(75, 43 + i*8, 'left', 0, guarded=True)
            rows[3 + i*2]['name'] = 'Warn'

    def test_the_default_destination_is_not_the_one_of_an_exception(self):
        self.ctx.recipe.name, self.page['name'] = 'capture_routes.default_destination', 'Save & share'
        control, own = 'defaultCaptureDestination', self.form('Destination', title='Capture output', value='No destination')
        section, deeper = own[1]['ancestors'], dict(role='filler', pid=50, name='', rect=[32, 50, 72, 50], a11y_bus=':1.50', a11y_path='/exceptions')
        inner = [dict(node, ancestors=[*section, deeper, *node['ancestors'][len(section):]], rect=[node['rect'][0], 60, *node['rect'][2:]]) for node in own[2:]]
        for node in inner:
            node['ancestors'][-3:] = [dict(parent, rect=[parent['rect'][0], 60, *parent['rect'][2:]], a11y_path=parent['a11y_path'] + '/inner') for parent in node['ancestors'][-3:]]
        self.click(control, own[1], *inner, *own[2:])
        self.ctx._pointer_click.assert_called_once_with(75, 45, 'left', 0, guarded=True)
        self.refused(control, own[1], *inner)
        self.refused(control, own[1], *own[2:], own[2])

    def test_sensitive_choice_requires_one_verified_row_even_if_values_differ(self):
        self.sensitive()
        control = 'sensitiveTextKind_card'
        _, section, label, choice = self.form('Card numbers')
        for bad in (dict(owned=False), dict(pid=51), dict(enabled=False), dict(popup={'pid': 50}),
                    dict(showing=False), dict(visible=False), dict(objectName='sensitiveTextKind_key'),
                    dict(ancestors=[self.frame, dict(role='filler', pid=50, rect=[60, 40, 29, 10])])):
            for index in range(3):
                rows = [section, label, choice]
                rows[index] = rows[index] | bad
                self.refused(control, *rows)
        for extra in (label, section, dict(choice, name='Other'), dict(choice, rect=None)):
            self.refused(control, section, label, choice, extra)
        self.refused(control, label, choice)
        self.refused(control, section, label, dict(choice, name='Other'))
        self.refused(control, section, label, dict(choice, rect=[60, 55, 30, 10]))
        self.page['states']['selected'] = False
        self.refused(control, section, label, choice)

    def test_two_columns_cannot_supply_each_others_caption_or_choice(self):
        self.sensitive()
        control = 'sensitiveTextKind_list'
        _, title, left, wrong = self.form('My redaction list', title='My redaction list', width=34, top=40, y=50)
        _, heading, label, choice = self.form('My redaction list', left=72, width=34)
        # Left section title and right row have the same y and text.
        self.click(control, title, heading, label, choice)
        self.ctx._pointer_click.assert_called_once_with(94, 45, 'left', 0, guarded=True)
        self.refused(control, title, heading, choice)
        self.refused(control, heading, left, wrong)
        self.refused(control, title, heading, label, wrong)
        with patch.dict(self.page, ancestors=[dict(self.frame, a11y_path='/anotherFrame')]):
            self.refused(control, heading, label, choice)
        # Same bounds, but different AT-SPI section, card, or row.
        for index in (2, 3, 4):
            for path in ('/replacement', None):
                branch = list(choice['ancestors'])
                branch[index] = dict(branch[index], a11y_path=path)
                self.refused(control, heading, label, dict(choice, ancestors=branch))
        self.refused(control, heading, label, choice, dict(choice, name='Other', ancestors=[self.frame]))

    def test_walk_keeps_distinct_row_identities_even_for_identical_bounds(self):
        sys.path.insert(0, str(Path(__file__).parent))
        from test_surface_driver_desktop import FakeNode
        self.sensitive()
        self.ctx._probe = lambda kind, query: probe.control_geometry(query)
        api = SimpleNamespace(DESKTOP_COORDS=0, STATE_VISIBLE='visible', STATE_SHOWING='showing',
                              STATE_ENABLED='enabled', STATE_SELECTED='selected')

        class Node(FakeNode):
            bus = ':1.50'

        rail = Node(self.page['name'], 'list item', self.page['rect'])
        rail.getState = lambda: SimpleNamespace(contains=lambda state: True)
        caption = Node('Card numbers', 'label', [32, 40, 20, 10])
        choice = Node('Warn', 'combo box', [60, 40, 30, 10])
        holder = Node('', 'filler', caption.rect, children=[Node('', 'filler', caption.rect, children=[caption])])
        value = Node('', 'filler', choice.rect, children=[choice])
        row = Node('', 'filler', [32, 40, 72, 10], children=[holder, value])
        card = Node('', 'filler', [32, 38, 72, 60], children=[row])
        title = Node('Sensitive text', 'label', [32, 30, 72, 8])
        section = Node('', 'filler', [32, 30, 72, 68], children=[title, card])
        frame = Node('put.gd', 'frame', self.frame['rect'], children=[rail, section])
        app = Node('putgd-ui', 'application', None, children=[frame])
        root = Node('Desktop', 'desktop frame', None, children=[app])
        with patch.dict(sys.modules, pyatspi=api), patch.dict(probe.os.environ, XDG_SESSION_TYPE='x11'), \
                patch.object(probe, 'owned', return_value=True), patch.object(probe, 'popup_roots', return_value=[]), \
                patch.object(probe, 'desktop_root', return_value=root):
            self.ctx.click('sensitiveTextKind_card', window='settings')
            self.ctx._pointer_click.assert_called_once_with(75, 45, 'left', 0, guarded=True)
            card.append(Node('', 'filler', row.rect, children=[row.pop()]))
            with self.assertRaisesRegex(RuntimeError, 'different row'):
                self.ctx.click('sensitiveTextKind_card', window='settings')
            self.ctx._pointer_click.assert_called_once()

    def test_only_the_section_title_can_be_above_the_viewport(self):
        self.sensitive()
        control = 'sensitiveTextKind_name'
        for top in (26, 10):
            _, heading, label, choice = self.form('My username and name', top=top, y=70)
            self.click(control, heading, label, choice)
            self.ctx._pointer_click.assert_called_with(75, 75, 'left', 0, guarded=True)
            self.refused(control, dict(heading, rect=[31, top, 72, 8]), label, choice)
            self.refused(control, dict(heading, showing=False), label, choice)
            self.refused(control, heading, dict(label, rect=[32, 29, 20, 10]), choice)
            self.refused(control, heading, label, dict(choice, rect=[60, 70, 30, 31]))
        self.refused(control, *self.form('My username and name', top=10, y=26)[1:])
        self.refused(control, *self.form('My username and name', top=30, y=95)[1:])

    def search(self, *walks):
        from tools.lab.surface_driver.recipes import settings_input

        def reply(kind, query, source, timeout):
            self.assertEqual(kind, 'control')
            try:
                return dict(ok=True, result=probe.control_geometry(query))
            except RuntimeError as error:
                return dict(ok=False, error=str(error), **getattr(error, 'probe_reply', dict)())

        self.ctx.target.probe = reply
        with patch.object(probe, 'accessible', side_effect=[[self.page, *walk] for walk in walks]), \
                patch.object(settings_input, 'native_wheel') as wheel:
            settings_input.click(self.ctx, 'sensitiveTextKind_name')
        return [turn.args[2] for turn in wheel.call_args_list]

    def test_wheel_search_rechecks_the_same_section_and_fresh_lower_row(self):
        self.sensitive()
        title_only = self.form('My username and name', top=65)[:2]
        first = self.form('My username and name', top=40, y=105)
        section, _, label, choice = self.form('My username and name', top=15, y=80)
        # Qt omitted the heading after the wheel. Nothing from the first
        # target's refused rectangle may be used for the eventual press.
        self.assertEqual(self.search([], title_only, first, [section, label, choice]), [60, -3, -3])
        self.ctx._guard.assert_called_once_with(window='settings', point=(75, 85),
                                                geometry=self.ctx.geometry('settings'), popup=None)
        self.ctx._pointer_click.assert_called_once_with(75, 85, 'left', 0, guarded=True)
        self.assertFalse(hasattr(self.ctx, '_settings_section'))
        self.refused('sensitiveTextKind_name', section, label, choice)

    def test_wheel_search_refuses_a_replaced_or_unexplained_missing_heading(self):
        self.sensitive()
        first = self.form('My username and name', top=40, y=105)
        section, heading, label, choice = self.form('My username and name', top=15, y=80)
        inside, _, next_label, next_choice = self.form('My username and name', top=30, y=95)
        for last in ([inside, next_label, next_choice], [dict(section, a11y_path='/other'), label, choice],
                     [dict(section, a11y_bus=':1.99'), label, choice], [section, section, label, choice],
                     [section, dict(heading, name='Another heading'), label, choice],
                     [dict(section, role='list'), label, choice],
                     [dict(section, rect=[32, 15, 71, 100]), label, choice],
                     [dict(section, enabled=False), label, choice], [dict(section, pid=51), label, choice]):
            with self.assertRaises(RecipeBlocked):
                self.search([], first, last)
            self.assertFalse(hasattr(self.ctx, '_settings_section'))
        self.ctx._pointer_click.assert_not_called()

    def test_wheel_search_without_section_proof_stops_without_pressing(self):
        self.sensitive()
        section, _, label, choice = self.form('My username and name', top=15, y=80)
        with self.assertRaisesRegex(RecipeBlocked, 'bounded wheel search'):
            self.search(*([[section, label, choice]] * 20))
        self.ctx._pointer_click.assert_not_called()
        self.ctx._guard.assert_not_called()

    def test_navigation_still_needs_exported_ids_before_pressing_the_rail(self):
        from tools.lab.surface_driver.recipes import settings
        self.ctx.recipe.name = 'settings.navigation'
        self.ctx.accessible = Mock(return_value=[
            self.node('General', 'label'), self.node('Show desktop notifications', 'check box'),
            *[self.node(text, 'list item', states={'selected': key == 'General'})
              for key, text in settings.HEADINGS.items()]])
        with patch.object(settings, 'opened'), patch.object(self.ctx, 'click_at') as click, \
                self.assertRaisesRegex(RecipeBlocked, 'cannot tell the pages apart'):
            settings.navigation(self.ctx)
        click.assert_not_called()
        self.ctx._pointer_click.assert_not_called()

    def test_navigation_observes_only_page_controls_with_their_own_ids(self):
        from tools.lab.surface_driver.recipes import settings
        # A combo with an unexpected name, next to a matching caption, proves neither page.
        rows = [self.node('Default action', 'label'), self.node('Recognition engine', 'label'),
                self.node('Unexpected', 'combo box')]
        self.ctx.accessible = Mock(return_value=rows)
        self.assertEqual(settings._shown_page(self.ctx)[2], [])
        rows.append(self.node('Items in recent list', 'text', objectName='recentActivityLimit',
                              rect=[60, 105, 30, 10]))
        self.assertEqual(settings._shown_page(self.ctx)[2], ['Advanced'])
        self.ctx._pointer_click.assert_not_called()

    def test_navigation_polls_an_empty_frame_and_keeps_the_failed_page_verdict(self):
        from tools.lab.surface_driver.recipes import history, settings
        rail = [self.node('Settings', 'list', objectName='settingsNavigation', rect=[10, 20, 22, 80]),
                *[self.node(text, 'list item', rect=[11, 21 + 8*i, 20, 7], states={'selected': i == 1})
                  for i, text in enumerate(settings.HEADINGS.values())]]
        heading = self.node('Capture', 'label', objectName='settingsPageHeadingCapture')
        control = self.node('Capture region', 'combo box', objectName='mainCaptureAction')
        self.ctx.accessible = Mock(side_effect=[rail, [], rail, [], [*rail, heading, control], [], []])

        def poll(predicate, what, **kwargs):
            self.assertFalse(predicate())
            self.assertTrue(predicate())

        self.ctx.wait = poll
        with patch.object(settings, 'opened'), patch.object(history, '_click_window_node') as press, \
                patch.object(settings.in_turn, 'found') as found, patch.object(settings.in_turn.time, 'sleep'), \
                patch.object(settings.in_turn, 'look', lambda ctx, undo, see, repair, **kw: see()), \
                self.assertRaisesRegex(RecipeFailed, 'Capture opens the page Capture'):
            settings.navigation(self.ctx)
        press.assert_called_once()
        self.assertEqual(found.call_args.kwargs['heading'], [])

    def test_alias_scope(self):
        ctx = self.ctx
        ctx._probe = Mock()

        def uses_alias(window='settings'):
            ctx._live_control('errorLogStep_retry', window, ctx.geometry(window), [])
            return 'settings_alias' in ctx._probe.call_args.args[1]

        self.assertTrue(uses_alias())
        self.assertFalse(uses_alias('history'))
        with patch.object(ctx.recipe, 'name', 'settings_effects.shortcut_escape'):
            self.assertFalse(uses_alias())
        with patch.object(ctx.recipe, 'name', 'everyday.retry_deletion'):
            self.assertFalse(uses_alias())
        with patch.object(ctx, 'package', 'appimage'):
            self.assertFalse(uses_alias())
        with patch.dict(ctx.profile['at_spi'], object_names=True):
            self.assertFalse(uses_alias())
        with patch.dict(ctx.profile, desktop='kubuntu-kde-x11'):
            self.assertFalse(uses_alias())
        with patch.dict(ctx.environment['target'], session_type='wayland'):
            self.assertFalse(uses_alias())
        with patch.dict(ctx.environment['target']['os'], VERSION_ID='26.04'):
            self.assertFalse(uses_alias())

    def test_the_buttons_of_the_hotkeys_page_are_found_as_on_mint(self):
        from tools.lab.surface_driver.profiles import _mint_settings, settings_input
        ctx, mint = self.ctx, _mint_settings()
        for action in ('Region', 'Window', 'Desktop', 'Edit', 'Record', 'Clipboard'):
            for control in ('record%sShortcut' % action, 'clear%sShortcut' % action):
                options = settings_input(ctx, control)
                self.assertEqual(options['live_controls'], {control: mint['live_controls'][control]})
                self.assertEqual(options['foreground_script'], mint['input_state_script'])      # only looks which window is in front
                for change in (patch.object(ctx, 'package', 'appimage'), patch.dict(ctx.profile, desktop='kubuntu-kde-x11'),
                               patch.dict(ctx.environment['target']['os'], VERSION_ID='26.04')):
                    with change:
                        self.assertNotIn('foreground_script', settings_input(ctx, control))
        self.assertNotIn('foreground_script', settings_input(ctx, 'settingsSection2'))

    def test_a_drop_down_without_an_entry_of_its_own_is_found_by_the_words_beside_it(self):
        from tools.lab.surface_driver.profiles import settings_input
        ctx = self.ctx
        sharing = {'name': '*', 'role': 'combo box', 'label': 'Sharing', 'under': 'Capture output'}

        def words(control='defaultCaptureSharing'):
            options = settings_input(ctx, control)
            return options['live_controls'][control] if options.get('foreground_script') else None      # without it click() doesn't ask for them

        self.assertEqual(words(), sharing)
        # "Test upload and link" also stands on a button under Encrypted links, and a server without links has "Test upload".
        self.assertEqual(words('testDestination'), {'name': 'Test *', 'role': 'push button', 'label': 'Connection test', 'reach': 60})
        self.assertIsNone(words('archiveRoot'))             # a field has a name of its own
        self.assertIsNone(words('annotationTool'))
        with patch.dict(ctx.profile, settings={'live_controls': {'annotationTool': {'name': '*', 'role': 'combo box', 'label': 'Tool'}}}):
            self.assertEqual(words('annotationTool')['label'], 'Tool')      # a recipe's own words count too
        self.assertEqual(words('linkFormat')['label'], 'Link format')
        with patch.object(ctx.recipe, 'name', 'settings_effects.capture_link_format'):
            self.assertIsNone(words('linkFormat'))          # this recipe has its own entry
        for change in (patch.object(ctx, 'package', 'appimage'), patch.dict(ctx.profile, desktop='kubuntu-kde-x11'),
                       patch.dict(ctx.environment['target']['os'], VERSION_ID='26.04')):
            with change:
                self.assertIsNone(words())

    def test_both_ways_into_settings_find_such_a_drop_down(self):
        from tools.lab.surface_driver.recipes import destinations, settings_input
        ctx = self.ctx
        ctx.click_at, ctx.scroll, ctx.frame, steps = Mock(), Mock(), Mock(), []
        ctx.focus = lambda window, **_: steps.append('focus ' + window)
        row = {'pid': 7, 'name': 'Automatic', 'role': 'combo box', 'enabled': True, 'rect': [300, 200, 90, 30]}
        geometry = {'x': 0, 'y': 0, 'width': 800, 'height': 600, 'pid': 7, 'window_id': 9}
        witness = {'pid': 7, 'active': 9, 'x': 330, 'y': 215}
        ctx.shell = lambda script, **_: steps.append(script) or {'returncode': 0, 'stdout': json.dumps(witness)}
        for click in (settings_input.click, destinations._click):
            steps.clear()
            with patch.object(settings_input, 'live_geometry', return_value=geometry), patch.object(settings_input.time, 'sleep'), \
                    patch.object(settings_input, 'controls', return_value=[row]) as controls:
                click(ctx, 'r2Jurisdiction')
            self.assertEqual(controls.call_args.args[1]['label'], 'Jurisdiction')
            # The driver's own way to the front comes first; the script after it only looks, and pushes no other program's window away.
            self.assertEqual(steps[0], 'focus settings')
            self.assertIn('getactivewindow', steps[1])
            self.assertFalse([step for step in steps if 'windowactivate' in step or 'windowraise' in step])
        self.assertEqual([call.args for call in ctx.click_at.call_args_list], [(330, 215)] * 2)

    def test_a_button_whose_words_end_in_a_fingerprint_is_known_by_their_start(self):
        for desktop in ('ubuntu-gnome-x11', 'ubuntu-budgie-x11'):
            ctx = self.ctx
            ctx._probe = Mock()
            with patch.object(ctx, 'profile', load_profile(desktop)):
                ctx._live_control('sftpTrustKey', 'destinations', ctx.geometry('settings'), [])
            query = ctx._probe.call_args.args[1]
            row = {'objectName': '', 'name': 'Trust the host key SHA256:made-up', 'role': 'push button'}
            self.assertEqual(probe.selector_matches(row, query['selector'], []), 1)
            self.assertIsNone(probe.selector_matches({**row, 'name': 'Trust key'}, query['selector'], []))

    def test_missing_owner_stops_before_the_walk(self):
        self.ctx._probe = Mock()
        for change in (dict(pid=None), dict(pid=0), dict(window_id=None)):
            with patch.object(self.ctx, 'geometry', return_value=self.ctx.geometry('settings') | change):
                with self.assertRaisesRegex(RecipeBlocked, 'window owner'):
                    self.ctx.click('errorLogStep_retry', window='settings')
        self.ctx._probe.assert_not_called()
        self.ctx._pointer_click.assert_not_called()

    def test_bounded_search_keeps_only_the_first_counts(self):
        from tools.lab.surface_driver.recipes import settings_input
        counts = 'Settings control (0 matches) among 12 of the expected role, 0 with IDs'
        self.ctx.click = Mock(side_effect=RecipeBlocked('control: RuntimeError: ' + counts + ' private text'))
        with patch.object(settings_input, 'native_wheel') as wheel, self.assertRaisesRegex(RecipeBlocked, 'bounded wheel search'):
            settings_input.click(self.ctx, 'errorLogStep_retry')
        self.assertEqual(wheel.call_count, 20)
        self.assertEqual(self.ctx.notes.count(counts), 1)
        self.assertNotIn('private text', str(self.ctx.notes))


class EndpointChecks(unittest.TestCase):
    def target(self):
        target=Target.__new__(Target)
        target.physical=None
        target.run=Path('/owned/run')
        target.heartbeat=Mock()
        target._verify_endpoints=Mock()
        target.info={'heads':[{},{}]}
        target._outputs=[{'x':0,'y':0,'width':100,'height':80},
                         {'x':100,'y':0,'width':100,'height':80}]
        return target

    def test_direct_events_still_verify(self):
        target=self.target()
        with patch('tools.lab.surface_driver.target.lab.input_events'):
            target.events([])
        target._verify_endpoints.assert_called_once()


class StartupRace(unittest.TestCase):
    def test_foreign_window_arriving_before_activation_is_not_displaced(self):
        reads=iter(['0','30','30'])
        with patch.object(probe,'x11_active',side_effect=lambda:next(reads)),\
             patch.object(probe,'run',return_value='99'),\
             patch.object(probe.subprocess,'run') as activate:
            self.assertFalse(probe.x11_settle({'window_id':'10','pid':7}))
        activate.assert_not_called()


class ResizeProof(unittest.TestCase):
    def test_resize_request_without_witness_blocks_before_press(self):
        ctx,directory=context({'session':'wayland'})
        self.addCleanup(directory.cleanup)
        ctx._guard=Mock(return_value={'ok':True})
        with self.assertRaisesRegex(RecipeBlocked,'resize.*witness'):
            ctx.drag((109,99),(80,70),require_resize=True)
        ctx.target.pointer.assert_not_called()


class ShellNotificationCover(unittest.TestCase):
    def setUp(self):
        patcher = patch.object(probe, 'executable', return_value=['cinnamon'])
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_nonreactive_notification_missed_by_stage_pick_still_refuses(self):
        sys.path.insert(0,str(Path(__file__).parent))
        from test_surface_driver_desktop import FakeNode, PickNode
        banner=FakeNode('Upload failed','notification',[1420,10,480,140])
        stage=PickNode('','window',[0,0,1920,1080],PickNode('','panel',[0,0,1920,1080]))
        stage.append(banner)
        app=FakeNode('cinnamon','application',None,children=[stage])
        api=SimpleNamespace(DESKTOP_COORDS=0,STATE_SHOWING='showing')
        with patch.dict(sys.modules,pyatspi=api),patch.object(probe,'desktop_root',return_value=[app]):
            self.assertIn("notification 'Upload failed'",probe.shell_cover((1580,70),'cinnamon*'))
            self.assertIsNone(probe.shell_cover((100,500),'cinnamon*'))

    def test_covered_click_names_cover_and_dispatches_nothing(self):
        ctx,directory=context({'session':'x11','focus':{'desktop_hit_test':'shell-at-spi'},
                               'notifications':{'accessible':{'application':'cinnamon*'}}})
        self.addCleanup(directory.cleanup)
        ctx._probe=lambda name,query: probe.x11_foreground(query) if name=='foreground' else {'stopped':[]}
        with patch.object(probe,'shell_cover',return_value="cinnamon notification 'Upload failed' at [1420, 10, 480, 140]"):
            with self.assertRaisesRegex(RecipeFailed,"Upload failed"):
                ctx.click_at(1580,70)
        ctx.target.pointer.assert_not_called()


class GnomeWitness(unittest.TestCase):
    def test_signal_lifecycle_and_selector_and_tray_ownership(self):
        script = Path(__file__).with_name('surface_gnome_witness.mjs')
        output = subprocess.check_output(['node', str(script)], text=True, timeout=10)
        self.assertIn('GNOME tray ownership and occlusion refusals passed', output.splitlines())


class GnomeLayerOnX11(unittest.TestCase):
    """GNOME Shell's own layer lies over every X11 window and has no name and no process, so the shell is asked what it shows."""
    NODE = {'application': 'gnome-shell', 'pid': 2299, 'name': 'put.gd', 'role': 'menu', 'rect': [1800, 4, 40, 24]}
    LAYER = {'path': ['7'], 'pid': None, 'name': 'unnamed X11 window', 'client': None}

    def at_the_icon(self, hit, pick, node=NODE):
        def witness(method, *args):
            self.assertEqual((method, args), ('Pick', (1820, 16)))
            return json.dumps(pick)
        with patch.object(probe, 'x11_hit', return_value=hit), patch.object(probe, 'gnome_witness', side_effect=witness) as asked,\
             patch.object(probe, 'native_shell_role', return_value='menu'):
            return probe.x11_foreground({'desktop_node': node, 'point': [1820, 16]}), asked.called

    def test_only_what_the_shell_itself_shows_there_may_be_clicked(self):
        icon = {'accessible': 'put.gd', 'role': 1, 'rect': [1800, 4, 40, 24]}
        shown = {'pid': 2299, 'window': None, 'shell_nodes': [icon]}
        self.assertTrue(self.at_the_icon(self.LAYER, shown)[0]['ok'])
        for other in ({'window': {'title': 'Files'}}, {'pid': 1}, {'shell_nodes': []}, {'shell_nodes': [dict(icon, accessible='Clock')]},
                      {'shell_nodes': [dict(icon, rect=[0, 0, 40, 24])]}):
            with self.subTest(other=other):
                self.assertFalse(self.at_the_icon(self.LAYER, dict(shown, **other))[0]['ok'])

    def test_a_window_with_an_owner_still_covers_the_icon(self):
        for hit in (dict(self.LAYER, name='Files', pid=77), dict(self.LAYER, client='7')):
            with self.subTest(hit=hit):
                result, asked = self.at_the_icon(hit, None)
                self.assertFalse(result['ok'] or asked)

    def test_an_open_menu_of_the_shells_lies_over_the_window_the_x_server_names(self):
        behind = dict(self.LAYER, name='put.gd', pid=77, client='7')
        menu = dict(self.NODE, ancestors=[{'role': 'panel'}, {'role': 'menu item'}])
        shown = {'pid': 2299, 'window': None, 'shell_nodes': [{'accessible': 'put.gd', 'role': 1, 'rect': [1800, 4, 40, 24]}]}
        self.assertTrue(self.at_the_icon(behind, shown, menu)[0]['ok'])
        for other in ({'window': {'title': 'put.gd'}}, {'shell_nodes': []}):
            with self.subTest(other=other):
                self.assertFalse(self.at_the_icon(behind, dict(shown, **other), menu)[0]['ok'])
        result, asked = self.at_the_icon(behind, None, dict(menu, application='putgd'))
        self.assertFalse(result['ok'] or asked)

    def test_the_layer_covers_what_is_not_the_shells(self):
        result, asked = self.at_the_icon(self.LAYER, None, dict(self.NODE, application='putgd'))
        self.assertFalse(result['ok'] or asked)


class StageOverlay(unittest.TestCase):
    def test_real_desktop_and_golden_refused_before_any_install(self):
        from tools.lab.surface_driver.compositor import stage_gnome_witness as staging
        with patch.object(staging.lab,'verify_owned_guest',side_effect=staging.lab.LabError('not an owned overlay')),\
             patch.object(staging.lab,'guest_session') as install:
            with self.assertRaisesRegex(staging.lab.LabError,'owned overlay'):
                staging.stage('/real-desktop','/missing')
        install.assert_not_called()

    def test_overlay_revalidated_at_install_boundary(self):
        from tools.lab.surface_driver.compositor import stage_gnome_witness as staging
        source=Path(staging.__file__).with_name('gnome-witness')
        with patch.object(staging.lab,'verify_owned_guest',side_effect=[{},staging.lab.LabError('endpoint changed')]) as verify,\
             patch.object(staging.lab,'state',return_value={'profile':'gnome-wayland'}),\
             patch.object(staging.lab,'load_profile',return_value={'session_process':'gnome-shell'}),\
             patch.object(staging.lab,'guest_session') as install:
            with self.assertRaisesRegex(staging.lab.LabError,'endpoint changed'):
                staging.stage('/owned/run',source)
        self.assertEqual(verify.call_count,2)
        install.assert_not_called()


class PersistentBudgets(unittest.TestCase):
    def test_shell_cover_reads_are_fresh_without_restarting_channel(self):
        sys.path.insert(0,str(Path(__file__).parent))
        from test_surface_driver_geometry import Hygiene
        target=Hygiene().probe_target()
        source="""import json,os,sys
counter=0
def foreground(query):
 global counter
 counter+=1
 return {'counter':counter,'pid':os.getpid()}
if __name__=='__main__':
 print(json.dumps({'ok':True,'result':foreground(json.loads(sys.argv[1])['query'])}))
"""
        try:
            with patch('tools.lab.surface_driver.target.lab.ssh_args',return_value=['sh','-c']):
                query={'shell_cover':'cinnamon*','point':[1580,70]}
                first=target.probe('foreground',query,source)['result']
                channel=target._probe_process.pid
                second=target.probe('foreground',query,source)['result']
                self.assertEqual((first['counter'],second['counter']),(1,1))
                self.assertNotEqual(first['pid'],second['pid'])
                self.assertEqual(target._probe_process.pid,channel)
        finally:
            target._close_probe()


class GrabEvidence(unittest.TestCase):
    target={'window_id':11,'pid':50}
    before={'epoch':'a','serial':4,'events':[]}
    event={'serial':5,'window_id':11,'pid':50,'phase':'begin','kind':'resize','operation':'RESIZING_SE'}

    def test_requires_new_resize_begin_for_exact_client(self):
        for wrong in ({'serial':4},{'window_id':12},{'pid':51},{'phase':'end'},
                      {'kind':'move','operation':'MOVING'},{'operation':'KEYBOARD_RESIZING_SE'}):
            after={'epoch':'a','serial':5,'events':[dict(self.event,**wrong)]}
            self.assertIsNone(probe.resize_started(self.before,after,self.target))
        after={'epoch':'a','serial':5,'events':[self.event]}
        self.assertEqual(probe.resize_started(self.before,after,self.target),self.event)

    def test_restarted_or_overflowed_witness_cannot_prove_gesture(self):
        for after in ({'epoch':'b','serial':5,'events':[self.event]},
                      {'epoch':'a','serial':300,'events':[dict(self.event,serial=20)]}):
            with self.assertRaisesRegex(RuntimeError,'restarted|lost events'):
                probe.resize_started(self.before,after,self.target)

    def test_resize_drag_retains_mutter_proof_after_first_motion(self):
        ctx,directory=context({'session':'wayland','compositor':{'kind':'gnome-lab-witness'}})
        self.addCleanup(directory.cleanup)
        ctx._guard=Mock(return_value={'ok':True})
        ctx._probe=Mock(side_effect=[self.before,{'epoch':'a','serial':5,'events':[self.event]}])
        ctx.drag((109,99),(80,70),steps=2,require_resize=True)
        self.assertIn('resize-start',ctx.notes[0])
        self.assertEqual(ctx.target.pointer.call_count,3)
        ctx.target.release_pointer.assert_called_once()


class DragGuards(unittest.TestCase):
    def drag_with_real_guard(self, require_resize):
        ctx,directory=context({'session':'wayland','compositor':{'kind':'gnome-lab-witness'}})
        self.addCleanup(directory.cleanup)
        observations,dispatched=[],[]
        def observe(name,query):
            observations.append((name,ctx._press_open,len(dispatched)))
            if name=='foreground':
                return {'ok':True}
            self.assertEqual(name,'resize')
            return ({'epoch':'a','serial':5,'events':[GrabEvidence.event]} if ctx._press_open
                    else GrabEvidence.before)
        def pointer(*args,**kwargs):
            self.assertTrue(ctx._press_open)
            dispatched.append((args[:2],args[4] if len(args)>4 else None))
        def release(*args):
            self.assertTrue(ctx._press_open)
        ctx._probe=Mock(side_effect=observe)
        ctx.target.pointer.side_effect=pointer
        ctx.target.release_pointer.side_effect=release
        ctx.drag((20,30),(50,60),steps=3,require_resize=require_resize)
        self.assertEqual(dispatched,[((20,30),True),((30,40),None),((40,50),None),((50,60),None)])
        self.assertEqual([holding for name,holding,_ in observations if name=='foreground'],
                         [False,True,True,True])
        self.assertEqual([(holding,sent) for name,holding,sent in observations if name=='resize'],
                         [(False,0),(True,2)] if require_resize else [])
        if require_resize:
            self.assertEqual(sum(note.startswith('resize-start ') for note in ctx.notes),1)
        ctx.target.release_pointer.assert_called_once_with(50,60,1920,1080,'left',0)
        self.assertFalse(ctx._press_open)
        self.assertFalse(ctx._input_poisoned)
        ctx._guard()  # A confirmed release also permits the next guarded input.

    def test_drag_steps_pass_real_guard_while_press_is_open(self):
        self.drag_with_real_guard(False)

    def test_resize_drag_steps_pass_real_guard_while_press_is_open(self):
        self.drag_with_real_guard(True)



class DrawnTargets(unittest.TestCase):
    """Input to a tray icon or menu row known only by its pixels (tray_pixels.py)."""
    def test_nothing_is_sent_unless_the_target_is_still_drawn_and_the_shell_is_healthy(self):
        ctx, directory = context({'session': 'wayland'})
        self.addCleanup(directory.cleanup)
        ctx.target.capture_image = Mock(return_value='capture')
        ctx.target.events = Mock()
        ctx.target.key = Mock()
        ctx.shell_failure = Mock(return_value=None)
        for call in (lambda: ctx.click_drawn(50, 60, 0, lambda image: False),
                     lambda: ctx.click_drawn(50, 60, 0, lambda image: False, wheel=-3),
                     lambda: ctx.key_drawn('Esc', 0, lambda image: False)):
            with self.assertRaisesRegex(RecipeBlocked, 'moved or was covered|closed or changed'):
                call()
        ctx.shell_failure.return_value = 'Cinnamon just crashed'
        with self.assertRaisesRegex(RecipeBlocked, 'just crashed'):
            ctx.click_drawn(50, 60, 0, lambda image: True)
        ctx.shell_failure.return_value = None
        with self.assertRaisesRegex(RecipeBlocked, 'outside'):
            ctx.click_drawn(5000, 60, 0, lambda image: True)
        ctx.target.pointer.assert_not_called()
        ctx.target.events.assert_not_called()
        ctx.target.key.assert_not_called()
        # Drawn and healthy: the check sees the capture taken just before, then the input goes.
        seen = []
        ctx.click_drawn(50.4, 60.6, 0, lambda image: seen.append(image) or True, button=None)
        self.assertEqual(seen, ['capture'])
        ctx.target.pointer.assert_called_once_with(50, 61, 1920, 1080, head=0)

    def test_the_wheel_turns_over_a_drawn_target_in_a_container_but_not_on_a_lab_machine(self):
        ctx, directory = context({'session': 'wayland'})
        self.addCleanup(directory.cleanup)
        ctx.target.capture_image = Mock(return_value='capture')
        ctx.target.physical, ctx.target.scroll_vnc = Mock(), Mock()
        ctx.shell_failure = Mock(return_value=None)
        with self.assertRaisesRegex(RecipeBlocked, 'guests and containers only'):
            ctx.click_drawn(50, 60, 0, lambda image: True, wheel=-3)
        ctx.target.scroll_vnc.assert_not_called()
        ctx.host = 'container'
        ctx._dimensions = Mock(return_value=(1920, 1080))
        with self.assertRaisesRegex(RecipeBlocked, 'configured head'):
            ctx.click_drawn(50, 60, 1, lambda image: True, wheel=-3)
        ctx.target.scroll_vnc.assert_not_called()
        ctx.click_drawn(50, 60, 0, lambda image: True, wheel=-3)
        ctx.target.scroll_vnc.assert_called_once_with(50, 60, -3)


if __name__=='__main__':
    unittest.main()
