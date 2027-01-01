"""Synthetic GNOME Shell, X11 and StatusNotifier observations. No desktop input."""
import base64
import json
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from PIL import Image

from tests.desktop.offline import setUpModule, tearDownModule  # noqa: F401
from tools.lab.surface_driver import probe, profiles
from tools.lab.surface_driver.api import RecipeBlocked, RecipeFailed
from tools.lab.surface_driver.context import DriverContext
from tools.lab.surface_driver.recipes import outcomes, recording, tray


def node(name, role, rect, **more):
    return dict(name=name, role=role, rect=rect, application='gnome-shell', pid=70,
                visible=True, showing=True, enabled=True, **more)


class PanelInput(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.image = Image.new('RGB', (320, 200))
        self.shape = Image.new('RGBA', (12, 12))
        self.shape.paste('white', (0, 4, 12, 8))
        self.shape.paste('white', (4, 0, 8, 12))
        self.image.paste(self.shape, (214, 10), self.shape)
        data = b''.join(bytes((a, r, g, b)) for r, g, b, a in self.shape.getdata())
        self.item = dict(pid=8, owner=':1.8', path='/StatusNotifierItem', start='27', title='put.gd - Holiday',
                         icon_pixmaps=[dict(width=12, height=12, sha256='one', argb=base64.b64encode(data).decode())])
        self.icon = node(self.item['title'], 'menu', [200, 0, 39, 32])
        self.parent = node('', 'menu item', [80, 70, 210, 32])
        self.row = node('Edit image', 'label', [100, 76, 109, 20], ancestors=[self.parent])
        self.nodes = [node('put.gd', 'label', [0, 55, 40, 40]), self.icon, self.parent, self.row,
                      node('Open put.gd', 'label', [100, 116, 90, 20],
                           ancestors=[node('', 'menu item', [80, 110, 210, 32])]),
                      node('', 'menu item', [80, 110, 210, 32])]
        self.pick = dict(pid=70, window=None, source='a', actor='button', part='icon', open=False,
                         owner=self.item['owner'], path=self.item['path'],
                         icon=dict(accessible=self.icon['name'], role=1, rect=list(self.icon['rect'])))
        self.popup = dict(self.pick, part='row', actor='row', open=True, rowRect=self.parent['rect'],
                          shell_nodes=[dict(text='Edit image', role=2, rect=self.row['rect'])])
        self.hit = dict(pid=None, path=['4'], name='unnamed X11 window')
        self.target = SimpleNamespace(physical=None, pointer=Mock(), release_pointer=Mock(), capture_image=lambda head: self.image)
        desktop = 'ubuntu-gnome-x11'
        env = dict(desktop=desktop, host='container', placement='native', package='deb', destination='local')
        self.ctx = DriverContext(self.target, env, profiles.load_profile(desktop), directory.name, directory.name)
        self.ctx.begin(SimpleNamespace(name='tray.tray_menu_capture_region_edit', timeout=30))
        self.ctx.accessible = lambda query: [n for n in self.nodes if probe.matches(n, query)]
        self.ctx.tray = Mock(return_value=[self.item])
        self.ctx._probe = self.foreground
        self.witness = Mock(side_effect=lambda method, x, y: json.dumps(self.pick if y == 16 else self.popup))
        self.items = Mock(return_value=[self.item])
        self.pointer = Mock(side_effect=lambda: (*self.target.pointer.call_args.args[:2], 0)
                            if self.target.pointer.called else (0, 0, 0))
        for p in (patch.dict(os.environ, XDG_SESSION_TYPE='x11'), patch.object(probe, 'tray', self.items),
                  patch.object(probe, 'sender_pid', return_value=70), patch.object(probe, 'gnome_witness', self.witness),
                  patch.object(probe, 'x11_hit', return_value=self.hit),
                  patch.object(probe, 'x11_active', return_value='0'), patch.object(probe, 'x11_pointer', self.pointer),
                  patch.object(probe, 'native_shell_role', side_effect={1: 'menu', 2: 'label'}.get),
                  patch('tools.lab.surface_driver.context.time.sleep')):
            p.start()
            self.addCleanup(p.stop)

    def foreground(self, name, query):
        self.assertEqual(name, 'foreground')
        return probe.foreground(query)

    def test_owned_button_then_its_label_are_picked_before_move_and_press(self):
        tray._menu(self.ctx)
        tray._press(self.ctx, 'edit-sources', 'menu item')
        self.assertEqual(self.witness.call_args_list, [call('TrayPick', 220, 16)] * 2 + [call('TrayPick', 154, 86)] * 2)
        self.assertEqual(self.target.pointer.call_args_list, [
            call(220, 16, 320, 200, head=0), call(220, 16, 320, 200, True, 'right', 0),
            call(154, 86, 320, 200, head=0), call(154, 86, 320, 200, True, 'left', 0)])
        self.assertEqual(self.target.release_pointer.call_count, 2)

    def test_a_lookalike_elsewhere_or_a_second_copy_blocks_before_hover(self):
        self.nodes.append(dict(self.icon))
        with self.assertRaises(RecipeBlocked):
            tray._menu(self.ctx)
        self.nodes.pop()
        self.image.paste(self.shape, (50, 10), self.shape)
        with self.assertRaises(RecipeBlocked):
            tray._menu(self.ctx)
        self.image.paste('black', (200, 0, 239, 32))
        with self.assertRaises(RecipeBlocked):
            tray._menu(self.ctx)
        self.target.pointer.assert_not_called()

    def test_a_dock_label_alone_does_not_replace_a_missing_panel_menu(self):
        self.nodes.remove(self.icon)
        def once(look, what, **options):
            self.assertIsNone(look())
            raise RecipeFailed(what)
        self.ctx.wait = once
        with self.assertRaisesRegex(RecipeBlocked, 'No visible GNOME panel'):
            tray._menu(self.ctx)
        self.target.pointer.assert_not_called()

    def test_stale_or_ambiguous_private_item_does_not_authorize_a_match(self):
        for items in ([], [self.item, self.item], [dict(self.item, icon_pixmaps=[dict(sha256='two')])]):
            self.items.return_value = items
            with self.assertRaises(RecipeBlocked):
                tray._menu(self.ctx)
        self.target.pointer.assert_not_called()

    def test_no_x11_hit_alone_can_authorize_an_unnamed_stage_or_foreign_window(self):
        with patch.object(probe, 'sender_pid', return_value=91), self.assertRaises(RecipeBlocked):
            tray._menu(self.ctx)
        for bad in ({}, dict(self.pick, pid=9), dict(self.pick, window={'pid': 70}), dict(self.pick, source=''),
                    dict(self.pick, part='row'), dict(self.pick, icon=dict(self.pick['icon'], role=2)),
                    dict(self.pick, icon=dict(self.pick['icon'], rect=[0, 0, 39, 32])),
                    dict(self.pick, icon=dict(self.pick['icon'], accessible='Other'))):
            with self.subTest(pick=bad), patch.object(probe, 'gnome_witness', return_value=json.dumps(bad)):
                with self.assertRaises(RecipeBlocked):
                    tray._menu(self.ctx)
        self.hit['pid'] = 90
        with self.assertRaises(RecipeBlocked):
            tray._menu(self.ctx)
        self.target.pointer.assert_not_called()

    def test_replaced_registration_or_shell_after_hover_never_gets_the_press(self):
        self.items.side_effect = [[self.item], [dict(self.item, owner=':1.9')]]
        with self.assertRaises(RecipeBlocked):
            tray._menu(self.ctx)
        self.items.side_effect = None
        self.witness.side_effect = [json.dumps(self.pick), json.dumps(dict(self.pick, source='b'))]
        with self.assertRaises(RecipeBlocked):
            tray._menu(self.ctx)
        self.assertEqual(self.target.pointer.call_args_list, [call(220, 16, 320, 200, head=0)] * 2)
        self.target.release_pointer.assert_not_called()

    def test_wrong_popup_duplicate_or_disabled_row_cannot_receive_input(self):
        tray._menu(self.ctx)
        self.target.pointer.reset_mock()
        for bad in (dict(self.popup, source='b'), dict(self.popup, shell_nodes=[]), dict(self.popup, rowRect=None),
                    dict(self.popup, rowRect=[80, 75, 210, 32]),
                    dict(self.popup, shell_nodes=self.popup['shell_nodes'] * 2)):
            with patch.object(probe, 'gnome_witness', return_value=json.dumps(bad)), self.assertRaises(RecipeBlocked):
                tray._press(self.ctx, 'edit-sources', 'menu item')
        self.nodes.append(dict(self.row))
        with self.assertRaises(RecipeBlocked):
            tray._press(self.ctx, 'edit-sources', 'menu item')
        self.nodes.pop()
        self.parent['enabled'] = False
        self.assertFalse(tray._row_read(self.ctx, 'Edit image')['enabled'])
        with self.assertRaises(RecipeFailed):
            tray._press(self.ctx, 'edit-sources', 'menu item')
        self.target.pointer.assert_not_called()

    def test_dismissal_cannot_reopen_a_menu_or_click_another_panel_button(self):
        tray._menu(self.ctx)
        self.target.pointer.reset_mock()
        for bad in (self.pick, dict(self.pick, open=True, source='b')):
            with patch.object(probe, 'gnome_witness', return_value=json.dumps(bad)), self.assertRaises(RecipeBlocked):
                tray._dismiss_menu(self.ctx)
        self.target.pointer.assert_not_called()
        self.pick['open'] = True
        tray._dismiss_menu(self.ctx)
        self.target.pointer.assert_called_with(220, 16, 320, 200, True, 'right', 0)

    def test_ordinary_x11_and_unrelated_recipes_keep_their_guards(self):
        tray._menu(self.ctx)
        for name in ('outcomes.auto_copy', 'tray.shortcut_edit', 'tray.recording_icon', 'tray_rows.repeat_region',
                     'tray.tray_menu_capture_window', 'tray_rows.edit_sources'):
            self.ctx.begin(SimpleNamespace(name=name, timeout=30))
            self.assertFalse(hasattr(self.ctx, '_gnome_tray'))
            self.assertNotIn('panel_witness', tray._profile(self.ctx))
            self.assertEqual(tray._profile(self.ctx)['menu']['role'], 'label')      # they read the same menu, though
        self.witness.reset_mock()
        self.assertEqual(self.ctx.profile['focus']['backend'], 'ewmh')
        self.assertFalse(probe.foreground(dict(desktop_node=self.icon, point=[220, 16]))['ok'])
        self.assertEqual(self.witness.call_args_list, [call('Pick', 220, 16)])      # asked what it shows there, and that isn't this icon

    def test_a_row_whose_label_ends_with_its_shortcut_is_that_row_and_no_other(self):
        self.ctx.begin(SimpleNamespace(name='tray.tray_menu_upload_clipboard', timeout=30))
        for label, found in (('Upload clipboard', 1), ('Upload clipboard\tCtrl+Shift+6', 1), ('Upload clipboard\tCtrl+Shift+5', 0), ('Upload clipboard later', 0)):
            self.row['name'] = label
            self.assertEqual(len(tray._nodes(self.ctx, 'Upload clipboard', 'menu item')), found, label)

    def local(self, name):
        ctx = self.ctx
        ctx.begin(SimpleNamespace(name=name, timeout=30))
        ctx.clear_screen, ctx.view, ctx.frame = Mock(), Mock(), Mock()
        ctx.keys, ctx.drag, ctx.focus = Mock(), Mock(), Mock()
        ctx.fixture = Mock(return_value=SimpleNamespace(root='/private', output_dir='/private/out'))
        replies = {'ui.snapshot': dict(operationsReady=True, diagnostics=dict(trayAvailable=True)),
                   'capabilities': {'source': {'capture': {'pickcolor': {}, 'ruler': {}, 'pin': {}}}},
                   'settings.get': dict(metadata=dict(acceptedRevision=3)), 'settings.patch': {},
                   'operation.inspect': dict(state='editing'), 'editor.saveCopy': {}, 'editor.cancel': {},
                   'operation.recent': dict(operations=[])}
        ctx.call = Mock(side_effect=lambda method, *args: replies[method])
        return ctx

    def test_the_row_of_a_copied_picture_is_found_with_the_hotkey_its_check_sets(self):
        self.ctx.begin(SimpleNamespace(name='text.copy_image', timeout=30))
        label = 'Copy image from region'
        for text, found in ((label, 1), (label + '\tCtrl+Shift+7', 1), (label + '\tCtrl+Shift+1', 0), (label + ' and edit', 0)):
            self.row['name'] = text
            with self.subTest(text):
                self.assertEqual(len(tray._nodes(self.ctx, label, 'menu item')), found)

    def test_the_page_is_known_by_what_it_shows_where_qt_does_not_say_which_tab_is_chosen(self):
        self.ctx.environment['target'] = dict(session_type='x11', os=dict(ID='ubuntu', VERSION_ID='24.04'))
        self.ctx.begin(SimpleNamespace(name='tray.tray_menu_settings', timeout=30))
        def once(test, words, **_):
            found = test()
            self.assertTrue(found, words)
            return found
        self.ctx.wait = once
        tab = node('Settings', 'page tab', [400, 20, 60, 30], states={'selected': False, 'checked': False})
        on_page = {'Settings': node('Settings categories', 'list', [300, 60, 90, 90]), 'History': node('Show history items', 'list', [300, 60, 90, 90])}
        for shown in ('Settings', 'History'):
            self.nodes[:] = [tab, on_page[shown]]
            with self.subTest(shown), patch('tools.lab.surface_driver.recipes.history._nodes',
                                            side_effect=lambda ctx, **query: [n for n in self.nodes if probe.matches(n, query)]):
                if shown == 'Settings':
                    tray._page(self.ctx, 'Settings')
                else:
                    with self.assertRaises(AssertionError):
                        tray._page(self.ctx, 'Settings')

    def test_the_icon_gets_a_double_click_to_open_the_window(self):
        self.assertEqual(tray._profile(self.ctx)['activation_clicks'], 2)

    def test_the_recording_controls_are_known_by_their_words_where_qt_gives_no_names(self):
        asked = []
        self.ctx.accessible = lambda query: asked.append(query) or []
        for release, key in (('24.04', 'name'), ('26.04', 'objectName')):
            self.ctx.environment['target'] = dict(session_type='x11', os=dict(ID='ubuntu', VERSION_ID=release))
            recording.on_the_bar(self.ctx)
            with self.subTest(release):
                self.assertIn(key, asked[-1])
                self.assertEqual(asked[-1].get('name', 'Start recording'), 'Start recording')

    def test_exact_edit_label_still_requires_the_selector_and_foreground_editor(self):
        ctx = self.local('tray.tray_menu_capture_region_edit')
        self.row['name'] = self.popup['shell_nodes'][0]['text'] = 'Capture region & edit'
        self.image.paste('orange', (90, 80, 130, 110))
        saved = self.image.crop((80, 50, 240, 150))
        self.target.root = '/private'
        ctx.geometry = Mock(return_value={'width': 180})
        with (patch.object(tray, '_new_operation', return_value=dict(id='one', state='selecting')),
              patch.object(tray, '_selector', return_value=True) as selector,
              patch.object(tray.seen, 'picture', return_value=saved), patch.object(tray.seen, 'keep')):
            tray.tray_menu_capture_region_edit(ctx)
        ctx.view.assert_not_called()
        ctx.clear_screen.assert_not_called()
        self.assertEqual(self.target.release_pointer.call_count, 2)
        selector.assert_called_once_with(ctx, 'Capture region')
        self.assertEqual(ctx.focus.call_args_list, [call('region', raise_window=True), call('editor', looks_only=True)])
        ctx.drag.assert_called_once_with((80, 50), (240, 150))
        self.assertIn('the picture is that part of the screen', ctx.proved)

    def test_missing_edit_label_cannot_fall_back_to_plain_capture_or_a_shortcut(self):
        ctx = self.local('tray.tray_menu_capture_region_edit')
        self.row['name'] = 'Capture region'
        self.popup['shell_nodes'][0]['text'] = self.row['name']
        wait = ctx.wait
        ctx.wait = lambda find, what, **kw: wait(find, what, timeout=0)
        with self.assertRaisesRegex(RecipeFailed, 'visible desktop node: Capture region & edit'):
            tray.tray_menu_capture_region_edit(ctx)
        ctx.view.assert_not_called()
        ctx.keys.assert_not_called()
        ctx.drag.assert_not_called()
        self.assertEqual(self.target.release_pointer.call_count, 1)

    def test_matching_glyph_and_name_do_not_authorize_a_foreign_indicator(self):
        for changes in (dict(owner=':1.12'), dict(path='/OtherItem'), dict(owner=None), dict(actor='')):
            with self.subTest(changes=changes), patch.object(
                    probe, 'gnome_witness', return_value=json.dumps(dict(self.pick, **changes))):
                with self.assertRaises(RecipeBlocked):
                    tray._menu(self.ctx)
        self.target.pointer.assert_not_called()

    def test_held_button_foreign_active_client_and_unidentified_client_veto_hover(self):
        with patch.object(probe, 'x11_active', return_value=None), self.assertRaisesRegex(RecipeBlocked, 'unknown active'):
            tray._menu(self.ctx)
        with patch.object(probe, 'x11_pointer', return_value=(220, 16, 256)), self.assertRaises(RecipeBlocked):
            tray._menu(self.ctx)
        with (patch.object(probe, 'x11_active', return_value='9'), patch.object(probe, 'run', return_value='86'),
              patch.object(probe, 'owned', return_value=False), self.assertRaisesRegex(RecipeBlocked, 'foreign active')):
            tray._menu(self.ctx)
        for hit in (dict(self.hit, client='9'), dict(self.hit, name='unrelated'), dict(self.hit, pid=8)):
            with patch.object(probe, 'x11_hit', return_value=hit), self.assertRaises(RecipeBlocked):
                tray._menu(self.ctx)
        self.target.pointer.assert_not_called()

    def test_delayed_motion_never_resends_and_still_checks_for_interference(self):
        self.pointer.side_effect = [(0, 0, 0), (0, 0, 0), (220, 16, 0), (220, 16, 0)]
        tray._menu(self.ctx)
        self.assertEqual(self.witness.call_count, 2)
        self.assertEqual(self.target.pointer.call_count, 2)
        self.assertEqual(self.target.release_pointer.call_count, 1)

    def test_held_button_during_motion_stops_at_once(self):
        self.pointer.side_effect = [(0, 0, 0), (100, 20, 256)]
        with self.assertRaisesRegex(RecipeBlocked, 'mask 256'):
            tray._menu(self.ctx)
        self.assertEqual(self.target.pointer.call_count, 1)
        self.target.release_pointer.assert_not_called()

    def test_wrong_pointer_or_replaced_row_after_hover_withholds_press(self):
        tray._menu(self.ctx)
        self.target.pointer.reset_mock()
        with patch.object(probe, 'x11_pointer', return_value=(155, 86, 0)), self.assertRaises(RecipeBlocked):
            tray._press(self.ctx, 'edit-sources', 'menu item')
        for changes in (dict(actor='other'), dict(owner=':1.9'), dict(open=False)):
            self.witness.side_effect = [json.dumps(self.popup), json.dumps(dict(self.popup, **changes))]
            with self.subTest(changes=changes), self.assertRaises(RecipeBlocked):
                tray._press(self.ctx, 'edit-sources', 'menu item')
        with patch.object(probe, 'x11_hit', side_effect=[self.hit, dict(self.hit, pid=8)]), self.assertRaises(RecipeBlocked):
            self.witness.side_effect = [json.dumps(self.popup)]
            tray._press(self.ctx, 'edit-sources', 'menu item')
        self.assertEqual(self.target.pointer.call_args_list, [call(154, 86, 320, 200, head=0)] * 5)
        self.assertEqual(self.target.release_pointer.call_count, 1)

    def test_only_the_exact_edit_chord_is_eligible_and_the_actor_must_still_say_it(self):
        tray._menu(self.ctx)
        self.target.pointer.reset_mock()
        name = 'Capture region & edit'
        expected = name + '\tCtrl+Shift+4'
        for wrong in (name + ' copy', name + '\tCtrl+Shift+1', expected + ' extra', 'Capture region\tCtrl+Shift+1'):
            self.row['name'] = wrong
            self.assertEqual(tray._nodes(self.ctx, name, 'menu item'), [])
        self.row['name'] = expected
        self.nodes.append(dict(self.row, name=name))
        with self.assertRaises(RecipeBlocked):
            tray._press(self.ctx, 'edit', 'menu item')
        self.nodes.pop()
        label = self.popup['shell_nodes'][0]
        label.update(accessible=expected, text='Capture region')
        with self.assertRaises(RecipeBlocked):
            tray._press(self.ctx, 'edit', 'menu item')
        self.target.pointer.assert_not_called()
        label.update(text=expected)
        self.assertEqual(tray._press(self.ctx, 'edit', 'menu item')['name'], expected)
        self.assertEqual(self.target.release_pointer.call_count, 2)

    def test_output_still_uses_the_guard_and_dismisses_only_its_own_menu(self):
        ctx = self.local('tray.output_submenu')
        self.row['name'] = self.popup['shell_nodes'][0]['text'] = 'Output: Local only'
        with tray._local(ctx, desktop_menu=True):
            tray._menu(ctx)
            tray._press(ctx, tray._output_title(ctx), 'menu item')
            self.pick['open'] = True
            tray._dismiss_menu(ctx)
        ctx.view.assert_not_called()
        self.assertEqual(self.target.release_pointer.call_count, 3)

    def test_unexpected_submenu_closure_keeps_the_missing_row_failure(self):
        ctx = self.local('tray.output_submenu')
        ctx.fixture.return_value.profile_id = 'test'
        ctx.note = Mock()
        self.row['name'] = self.popup['shell_nodes'][0]['text'] = 'Output: Local only'
        with patch.object(tray, '_menu_frame'), patch.object(tray, '_row_read', side_effect=RecipeFailed('missing row')), \
                self.assertRaisesRegex(RecipeFailed, 'missing row'):
            tray.output_submenu(ctx)
        ctx.note.assert_any_call('output menu dismissal failed: RecipeBlocked')
        self.assertEqual(self.target.release_pointer.call_count, 2)

    def test_output_fault_closes_at_the_owned_icon_only_once(self):
        ctx = self.local('tray.output_submenu')
        tray._menu(ctx)
        self.pick['open'] = True
        self.target.release_pointer.side_effect = lambda *args, **kwargs: self.nodes.clear()
        with patch.object(tray, '_click_beside') as outside:
            tray._menu_gone(ctx)
            tray._dismiss_menu(ctx)
        outside.assert_not_called()
        ctx.keys.assert_not_called()
        self.target.pointer.assert_called_with(220, 16, 320, 200, True, 'right', 0)
        self.assertEqual(self.target.release_pointer.call_count, 2)

    def test_outcome_layout_requires_telemetry_and_checks_every_row_before_pressing(self):
        ctx = self.local('outcomes.tray_menu')
        self.nodes = [self.icon]
        menu = node('', 'menu', [80, 35, 210, 160])
        for i, name in enumerate(outcomes.TRAY_LAYOUT):
            top = 36 + i * 12
            parent = node('', 'menu item', [80, top, 210, 12])
            name = name.replace('*', 'local')
            label = node(name, 'label', [100, top + 1, 160, 10], ancestors=[menu, parent])
            self.nodes.extend([parent, label])
        first = self.nodes[2]
        self.popup['rowRect'] = self.nodes[1]['rect']
        self.popup['shell_nodes'] = [dict(role=2, text=first['name'], rect=first['rect'])]
        served = [dict(label=name, visible=True, submenu=True,
                       children=[dict(label=child, visible=True) for child in children])
                  for name, children in outcomes._lane_tray_submenus().items()]
        with patch.object(outcomes, '_lane_tray_layout', return_value=outcomes.TRAY_LAYOUT):
            with self.assertRaisesRegex(RecipeBlocked, 'no tray menu activity'):
                outcomes._tray_menu_by_accessibility(ctx)
            self.assertEqual(self.target.release_pointer.call_count, 1)
            with patch.object(tray, '_menu_activity', return_value=dict(rows=served)):
                self.nodes.append(dict(first, name='Unexpected action'))
                with self.assertRaisesRegex(RecipeFailed, 'only the agreed rows'):
                    outcomes._tray_menu_by_accessibility(ctx)
                self.assertEqual(self.target.release_pointer.call_count, 2)
                self.nodes.pop()
                outcomes._tray_menu_by_accessibility(ctx)
        self.target.pointer.assert_called_with(180, 42, 320, 200, True, 'left', 0)
        self.assertEqual(self.target.release_pointer.call_count, 4)
