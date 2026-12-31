"""Checks that looked at the wrong thing on one desktop: where they look now (the tray, 2026-12-23)."""
import contextlib
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from tests.desktop.offline import setUpModule, tearDownModule  # noqa: E402,F401
from tools.lab.surface_driver.api import RecipeBlocked, RecipeFailed, Stopped  # noqa: E402
from tools.lab.surface_driver.profiles import load_profile  # noqa: E402
from tools.lab.surface_driver.recipes import events, monitors, text, tray  # noqa: E402


class UploadRowThatIsNotRead(unittest.TestCase):
    """NixOS, eight times until 2026-12-23: the row was not read, and no picture showed what the menu had instead."""
    def test_the_open_menu_is_kept_and_the_failure_stays(self):
        for error, kept in ((RecipeFailed('timeout: visible desktop node: Uploading 1 file*'), 1), (Stopped('the time is over'), 0)):
            for frame in (None, RecipeBlocked('no answer')):
                did = []
                ctx = mock.Mock(_tray_drawn=SimpleNamespace(_lines=lambda: (None, [{'text': 'Cancel upload'}, {'text': 'Settings'}])))
                ctx.fixture.return_value.operation_id = 'one'
                ctx.call.return_value = {'items': [{'uploadStatus': 'uploading'}]}
                ctx.tray.return_value = [{'icon_pixmaps': [1]}]
                ctx.frame.side_effect = lambda label: did.append(label) or (_ for _ in ()).throw(frame) if frame else did.append(label)
                with mock.patch.multiple(tray, _menu=mock.DEFAULT, _node=mock.DEFAULT, _row_read=mock.Mock(side_effect=error), _profile=lambda ctx: {'menu': {}},
                                         _dismiss_menu=lambda ctx: did.append('closed')), self.assertRaises(type(error)) as raised:
                    tray.uploading.__wrapped__(ctx) if hasattr(tray.uploading, '__wrapped__') else tray.uploading(ctx)
                self.assertIs(raised.exception, error)
                self.assertEqual(did, ['menu-without-row'] * kept + ['closed'])     # while the menu is still open
                if kept and not frame:
                    self.assertEqual(ctx.note.call_args.args[0], 'the open menu reads: Cancel upload | Settings')

    def test_nixos_notes_the_words_that_were_compared(self):
        # Waybar's rows come from AT-SPI there, so nothing sets _tray_drawn.
        profile = {'tray': load_profile('nixos-hyprland-wayland')['map_checks']['tray']}      # as a map check gets it
        error = RecipeFailed('timeout: visible desktop node: Uploading 1 file*')
        for rows, noted in (([({}, 'Uploading l file'), ({}, 'Cancel upload')], 'Uploading l file | Cancel upload'), ([], 'no rows')):
            ctx = mock.Mock(spec=['fixture', 'view', 'call', 'expect', 'tray', 'break_here', 'note', 'frame', 'profile'], profile=profile)
            ctx.fixture.return_value.operation_id = 'one'
            ctx.call.return_value = {'items': [{'uploadStatus': 'uploading'}]}
            ctx.tray.return_value = [{'icon_pixmaps': [1]}]
            with mock.patch.multiple(tray, _menu=mock.DEFAULT, _node=mock.DEFAULT, _row_read=mock.Mock(side_effect=error), _rows_said=lambda ctx: iter(rows),
                                     _dismiss_menu=mock.DEFAULT), self.assertRaises(RecipeFailed) as raised:
                tray.uploading.__wrapped__(ctx) if hasattr(tray.uploading, '__wrapped__') else tray.uploading(ctx)
            self.assertIs(raised.exception, error)
            self.assertEqual(ctx.note.call_args.args[0], 'the open menu reads: ' + noted)


class Submenu(unittest.TestCase):
    def test_a_row_right_behind_the_end_of_the_menus_own_row_is_found(self):
        # Debian's Plasma: "Capture r|Capture window" was read as one row.
        far = [{'text': 'Capture r Capture window', 'rect': [1604, 730, 168, 16]}]
        near = [{'text': 'Capture r', 'rect': [1604, 730, 55, 12]}, {'text': 'Capture window', 'rect': [1672, 734, 99, 14]}]
        menu = SimpleNamespace(box=lambda: (1590, 668, 1920, 1036), _lines=lambda gap=24: (None, near if gap < 13 else far))
        ctx = SimpleNamespace(profile={'tray': {}}, _tray_drawn=menu, note=mock.Mock())
        with mock.patch.object(tray, '_menu_activity', return_value={'rows': [{'label': 'Other captures', 'children': [{'label': 'Capture window', 'enabled': True}]}]}):
            self.assertEqual([(row['rect'], row['enabled']) for row in tray._rows_by_pixels(ctx, 'Capture window')], [([1672, 734, 99, 14], True)])
            self.assertEqual(tray._rows_by_pixels(ctx, 'Capture monitor'), [])

    def test_a_row_read_without_its_space_keeps_what_putgd_said_about_it(self):
        # Kubuntu: "Copy from region" was read as "Copy fromregion".
        menu = SimpleNamespace(box=lambda: (1590, 668, 1920, 1036), _lines=lambda gap=24: (None, [{'text': 'Copy fromregion', 'rect': [1604, 730, 99, 14]}]))
        ctx = SimpleNamespace(profile={'tray': {}}, _tray_drawn=menu, note=mock.Mock())
        told = [{'label': 'Copy from region', 'enabled': False, 'children': [{'label': 'Copy text'}]}]
        with mock.patch.object(tray, '_menu_activity', return_value={'rows': told}):
            row, = tray._rows_by_pixels(ctx, 'Copy from region')
        self.assertEqual((row['enabled'], row['submenu']), (False, True))

    def test_resting_on_a_row_opens_its_submenu_on_plasma_and_cinnamon(self):
        for desktop, server, opens in (('kubuntu-kde-wayland', 'plasmashell', True), ('mint-cinnamon-x11', 'cinnamon', True), ('omarchy-hyprland-wayland', 'mako', False)):
            drawn = mock.Mock()
            ctx = SimpleNamespace(profile={'notification_server': server}, environment={'desktop': desktop}, _tray_drawn=drawn, expect=lambda right, words: None)
            with mock.patch.object(tray, '_node', return_value={'by_pixels': True, 'submenu': True}):
                tray._press(ctx, 'other-captures')
            drawn.press.assert_called_once_with('Other captures', opens=opens)

    def test_a_submenu_that_opens_over_its_own_row_isnt_clicked(self):
        # Debian, 2026-12-23: "Other captures" is as wide as the menu, and the click took a row of it, which closed both.
        from PIL import Image, ImageDraw
        menu_only = Image.new('RGB', (400, 400), 'navy')
        ImageDraw.Draw(menu_only).rectangle((120, 60, 370, 380), fill='white')
        over = menu_only.copy()
        ImageDraw.Draw(over).rectangle((130, 90, 390, 240), fill='lightgrey')
        for server, told, clicks in (('plasmashell', False, 0), ('mako', True, 0), ('mako', False, 1)):     # told: Waybar's
            shown, target = [menu_only], mock.Mock()
            target.capture_image.side_effect = lambda head: shown[0]
            target.pointer.side_effect = lambda *_, **__: shown.__setitem__(0, over)
            ctx = SimpleNamespace(target=target, environment={'desktop': 'debian-kde-wayland'}, profile={'notification_server': server}, note=mock.Mock(), click_drawn=mock.Mock())
            menu = monitors.Menu(ctx)
            menu.told = told
            with mock.patch.object(menu, 'find', return_value=(menu_only, {'text': 'Other captures', 'rect': [133, 100, 92, 14]})), \
                    mock.patch.object(monitors.time, 'sleep'):
                monitors._submenu(ctx, menu, 'Other captures')
            self.assertEqual(ctx.click_drawn.call_count, clicks, (server, told))


class PointerBeforeTheMenu(unittest.TestCase):
    """Off the bar, the pointer rests in the middle of the screen, or on the window that has to keep the focus (Hyprland)."""

    WINDOW = {'x': 482, 'y': 18, 'width': 472, 'height': 516, 'scale': 2, 'head': 0}

    def rests(self, front=None, **place):
        from PIL import Image
        ctx = SimpleNamespace(profile={'tray': {'pixels': {}}}, _tray_by_pixels=True, click_drawn=mock.Mock(),
                              target=SimpleNamespace(capture_image=lambda head: Image.new('RGB', (1920, 1080))),
                              geometry={'trayFixture': dict(self.WINDOW, **place)}.__getitem__)
        with mock.patch.object(tray, '_icon', return_value={}):
            tray._watch_for_menu(ctx, front)
        (point, how), = [(call.args[:3], call.kwargs) for call in ctx.click_drawn.call_args_list]
        self.assertEqual(how, {'button': None})
        return point

    def test_it_rests_on_the_window_that_keeps_the_focus(self):
        self.assertEqual(self.rests('trayFixture'), (1436, 552, 0))
        self.assertEqual(self.rests(), (960, 540, 0))

    def test_a_window_on_the_second_monitor_is_found_there(self):
        self.assertEqual(self.rests('trayFixture', x=1920 + 482, screen_x=1920, screen_y=0, head=1), (1436, 552, 1))


class OmarchyReplacementMenu(unittest.TestCase):
    """A dark card on dark Settings leaves only its outline and words in the bare-screen difference."""

    def setUp(self):
        from PIL import Image, ImageDraw
        self.bare = Image.new('RGB', (640, 480), (23, 23, 25))
        self.parent = self.bare.copy()
        self.parent.paste((80, 80, 90), (350, 31, 627, 445))
        self.card = self.bare.copy()
        ImageDraw.Draw(self.card).rectangle((395, 31, 626, 211), fill=(25, 27, 37), outline='white')
        self.card.paste('white', (433, 122, 439, 130))
        self.card.paste('white', (360, 356, 374, 378))  # pointer on the page exposed below the card
        self.card.paste('white', (510, 20, 524, 22))    # lit icon
        self.enterContext(mock.patch.object(monitors.time, 'sleep'))
        self.enterContext(mock.patch.object(monitors, '_save'))
        self.ocr = self.enterContext(mock.patch.object(tray, '_ocr', side_effect=self.read))

    def read(self, ctx, page, *args):
        self.assertEqual(page.size, (232, 181))
        return [{'text': '3 seconds', 'rect': [38, y, 58, 8]} for y in (91, 121) if page.getpixel((40, y + 3)) < 128]

    def opened(self, reveal='omarchy-pin'):
        def wait(look, words, timeout):
            if result := look():
                return result
            raise RecipeFailed(words)
        capture = mock.Mock(return_value=self.bare)
        ctx = SimpleNamespace(profile={'tray': {'pixels': {'reveal': reveal}}}, _tray_by_pixels=True, click_drawn=mock.Mock(), note=mock.Mock(),
                              environment={'desktop': 'omarchy-hyprland-wayland'}, target=SimpleNamespace(capture_image=capture),
                              wait=wait, blocked=mock.Mock(side_effect=RecipeBlocked('ambiguous')),
                              call=lambda method: {'diagnostics': {'trayMenu': {'rows': [{'label': '3 seconds', 'enabled': True}]}}})
        icon = {'by_pixels': ((0, 0, 640, 26), None), 'rect': [507, 8, 8, 11]}
        with mock.patch.object(tray, '_icon', return_value=icon):
            tray._watch_for_menu(ctx)
        menu = ctx._tray_drawn
        capture.return_value = self.parent
        menu.place = menu.box()
        menu.pressed({'rect': [390, 350, 100, 10]}, self.parent)
        capture.return_value = self.card
        return ctx

    def test_only_the_card_reaches_ocr_and_both_lookups_keep_screen_coordinates(self):
        ctx = self.opened()
        row = tray._node(ctx, '3 seconds', 'menu item')
        self.assertEqual(row['rect'], [433, 122, 58, 8])
        self.assertEqual(ctx._tray_drawn.find('3 seconds')[1]['rect'], row['rect'])
        self.ocr.side_effect = lambda *args: [{'text': '13 seconds', 'rect': [38, 91, 64, 8]}]
        self.assertEqual(tray._rows_by_pixels(ctx, '3 seconds'), [])

    def test_one_detector_cell_of_horizontal_drift_only(self):
        for shift in (4, 8):
            for edge in ('left', 'right', 'top', 'bottom'):
                with self.subTest(shift=shift, edge=edge):
                    ctx = self.opened()
                    menu = ctx._tray_drawn
                    left, top, right, bottom = menu.replacement_box(self.card)
                    menu.place = (left + shift if edge == 'left' else left,
                                  top + shift if edge == 'top' else top,
                                  right - shift if edge == 'right' else right,
                                  bottom if edge == 'bottom' else 448)
                    self.ocr.reset_mock()
                    if shift == 4 and edge in ('left', 'right'):
                        self.assertEqual(menu.find('3 seconds')[1]['rect'], [433, 122, 58, 8])
                    else:
                        with self.assertRaisesRegex(RecipeFailed, 'the menu is drawn'):
                            menu._lines()
                        self.ocr.assert_not_called()

    def test_the_usual_solid_mask_still_takes_precedence(self):
        ctx = self.opened()
        self.card.paste((80, 80, 90), (395, 31, 627, 212))
        self.card.paste('white', (433, 122, 439, 130))
        ctx._tray_drawn.replacement_box = mock.Mock(side_effect=AssertionError('unexpected recovery'))
        self.assertEqual(tray._node(ctx, '3 seconds', 'menu item')['rect'], [433, 122, 58, 8])

    def test_partial_solid_island_on_dark_history_still_recovers_full_card(self):
        # Behind a dark submenu over dark History, a small bright control (Search/Filter) can leave
        # a single ~40x40 island through MinFilter(5) while erasing the rest of the card.
        ctx = self.opened()
        self.card.paste((80, 80, 90), (470, 110, 526, 166))
        self.card.paste('white', (433, 122, 439, 130))
        row = tray._node(ctx, '3 seconds', 'menu item')
        self.assertEqual(row['rect'], [433, 122, 58, 8])

    def test_a_solid_part_that_ends_above_the_last_rows_still_recovers_the_full_card(self):
        # Bright controls of put.gd's header lie behind the upper rows only (2026-12-31).
        ctx = self.opened()
        self.card.paste((80, 80, 90), (396, 32, 626, 104))
        self.card.paste('white', (433, 122, 439, 130))
        self.assertEqual(tray._node(ctx, '3 seconds', 'menu item')['rect'], [433, 122, 58, 8])
        self.assertEqual(ctx._tray_drawn.find('3 seconds')[1]['rect'], [433, 122, 58, 8])

    def test_a_window_that_draws_its_outline_anew_beside_the_card_does_not_count(self):
        # The window behind lost the focus to the menu, and its outline ran into the card's (2026-12-31).
        ctx = self.opened()
        self.card.paste((80, 80, 90), (396, 32, 626, 104))
        self.card.paste('white', (433, 122, 439, 130))
        self.card.paste('white', (200, 26, 640, 28))
        menu = ctx._tray_drawn
        self.assertNotEqual(menu.replacement_box(self.card)[:2], menu.place[:2])
        self.assertEqual(tray._node(ctx, '3 seconds', 'menu item')['rect'], [433, 122, 58, 8])

    def test_the_same_with_nothing_solid_behind_the_card(self):
        # "Other captures" over dark Settings, 2026-12-31: only its outline and words differ from the page.
        ctx = self.opened()
        self.card.paste('white', (200, 26, 640, 28))
        menu = ctx._tray_drawn
        self.assertNotEqual(menu.replacement_box(self.card)[:2], menu.place[:2])
        self.assertEqual(menu.find('3 seconds')[1]['rect'], [433, 122, 58, 8])
        left, top, right, bottom = menu.place
        for place in (404, top, right, bottom), (left, 36, right, bottom), (left, top, 616, bottom), (left, top, right, 212):
            menu.place = place
            with self.subTest(place=place), self.assertRaisesRegex(RecipeFailed, 'the menu is drawn'):
                menu._lines()

    def test_watch_for_menu_clears_omarchy_banners_before_capturing_bare(self):
        events = []
        def capture(head=0):
            events.append('capture')
            return self.bare
        for reveal, clears in (('omarchy-pin', True), ('other', False)):
            events.clear()
            ctx = SimpleNamespace(profile={'tray': {'pixels': {'reveal': reveal}}}, _tray_by_pixels=True,
                                  click_drawn=mock.Mock(), note=mock.Mock(),
                                  _try_clear_screen=lambda: events.append('clear'),
                                  target=SimpleNamespace(capture_image=capture))
            icon = {'by_pixels': ((0, 0, 640, 26), None), 'rect': [507, 8, 8, 11]}
            with self.subTest(reveal=reveal), mock.patch.object(tray, '_icon', return_value=icon), \
                 mock.patch.object(tray.time, 'sleep'):
                tray._watch_for_menu(ctx)
            if clears:
                self.assertEqual(events, ['capture', 'clear', 'capture'])
            else:
                self.assertEqual(events, ['capture', 'capture'])

    def test_menu_activity_distinguishes_qt_fallback_from_older_builds(self):
        def blocked(reason, issue=None):
            raise RecipeBlocked(reason)
        qt_ctx = SimpleNamespace(call=lambda method: {'diagnostics': {'trayMenu': {'native': False}}}, blocked=blocked)
        self.assertIsNone(tray._menu_activity(qt_ctx, unkept=True))
        with self.assertRaisesRegex(RecipeBlocked, "Qt's own tray icon"):
            tray._menu_activity(qt_ctx)
        old_ctx = SimpleNamespace(call=lambda method: {'diagnostics': {}}, blocked=blocked)
        with self.assertRaisesRegex(RecipeBlocked, 'this build predates it'):
            tray._menu_activity(old_ctx)

    def test_dismiss_drawn_menu_closes_omarchy_card_even_with_tooltip_overlap(self):
        from PIL import Image
        box = (1672, 28, 1908, 452)
        base = Image.new('RGB', (1920, 1080), (26, 27, 38))
        with_tooltip = base.copy()
        with_tooltip.paste((220, 220, 220), (1680, 32, 1890, 54))  # holiday tooltip inside top of menu
        state = {'open': True, 'clicks': []}

        def click_drawn(x, y, head, guard, button='left'):
            if not guard(with_tooltip):
                raise RecipeBlocked('guard rejected')
            state['clicks'].append((x, y, button))
            if button == 'left':
                state['open'] = False

        ctx = SimpleNamespace(
            profile={'tray': {'pixels': {'reveal': 'omarchy-pin'}}},
            target=SimpleNamespace(capture_image=lambda head: with_tooltip if state['open'] else base),
            key_drawn=lambda key, head, guard: self.assertTrue(guard(with_tooltip)),
            click_drawn=click_drawn,
        )
        opened = {
            'box': box,
            'image': base,
            'icon': [1787, 8, 8, 11],
            'panel': (0, 0, 1920, 26),
            'glyphs': [],
            'lines': {},
            'showing': lambda img: box if state['open'] else None,
        }
        with mock.patch.object(tray, '_same_icon', return_value=False), mock.patch('time.sleep'):
            tray._dismiss_drawn_menu(ctx, opened)
        self.assertFalse(state['open'])
        self.assertEqual(state['clicks'], [(960, 1040, 'left')])

    def test_a_served_row_cannot_replace_missing_pixels_or_choose_between_two_rows(self):
        ctx = self.opened()
        for copies in (0, 2):
            self.card.paste('white' if copies else (25, 27, 37), (433, 122, 439, 130))
            self.card.paste('white' if copies else (25, 27, 37), (433, 152, 439, 160))
            with self.subTest(copies=copies):
                self.assertEqual(len(tray._rows_by_pixels(ctx, '3 seconds')), copies)
                with self.assertRaises(RecipeBlocked if copies else RecipeFailed):
                    tray._node(ctx, '3 seconds', 'menu item')
                with self.assertRaises(RecipeFailed):
                    ctx._tray_drawn.find('3 seconds')

    def test_recovery_needs_one_still_card_in_the_original_place_on_omarchy(self):
        from PIL import ImageDraw
        other = self.bare.copy()
        ImageDraw.Draw(other).rectangle((30, 31, 260, 211), outline='white')
        both = self.card.copy()
        both.paste(other.crop((0, 0, 300, 240)), (0, 0))
        # A small change far away passes _still, but only the second frame has a unique popup.
        split = both.copy()
        split.paste((23, 23, 25), (0, 96, 300, 120))
        moving = self.card.copy()
        moving.putpixel((460, 125), (255, 255, 255))
        for reason, one, two in (('closed', self.bare, self.bare), ('elsewhere', other, other), ('ambiguous', both, both),
                                 ('opening', both, split), ('moving', moving, self.card), ('other desktop', self.card, self.card)):
            with self.subTest(reason=reason):
                ctx = self.opened(None if reason == 'other desktop' else 'omarchy-pin')
                ctx.target.capture_image.side_effect = [one, two, two]
                with self.assertRaisesRegex(RecipeFailed, 'the menu is drawn'):
                    ctx._tray_drawn._lines()
                self.ocr.assert_not_called()


class MenuBesideAMovingPicture(unittest.TestCase):
    def test_only_the_menu_has_to_stand_still_and_only_it_is_read(self):
        # Kubuntu, while a picture that moves is recorded: the menu was on the screen, and the check waited for the picture to stop.
        from PIL import Image, ImageDraw
        turn, read = [0], []

        def screen(_head):
            image = Image.new('RGB', (400, 300), (145, 0, 145))
            draw = ImageDraw.Draw(image)
            turn[0] += 1
            draw.rectangle((20 + turn[0] % 5 * 8, 40, 120, 140), fill=(0, 200, 0))
            if turn[0] > 1:
                draw.rectangle((280, 100, 380, 280), fill=(140, 140, 140))
                draw.text((290, 120), 'Open put.gd', fill=(10, 10, 10))
            return image

        def wait(look, words, timeout=0):
            for _ in range(3):
                if value := look():
                    return value
            raise RecipeFailed(words)
        ctx = SimpleNamespace(target=SimpleNamespace(capture_image=screen), wait=wait)
        with mock.patch.object(tray, '_ocr', lambda ctx, page, *_: read.append(page.size) or [{'text': 'Open put.gd', 'rect': [10, 20, 60, 10]}]), \
                mock.patch.object(monitors.time, 'sleep'):
            menu = tray._drawn_beside_the_tree(ctx)
            lines = menu._lines()[1]
            self.assertEqual((read[0][0] <= 108, lines[0]['rect'][0] >= 280), (True, True), (read, lines))
            menu.alone = False
            with self.assertRaisesRegex(RecipeFailed, 'the menu is drawn'):
                menu._lines()


class MessageOfTheCrash(unittest.TestCase):
    """Aurora, 2026-12-23: put.gd's message about its crashed window was still there two checks later."""

    def test_the_check_closes_it_and_says_so_if_it_stays(self):
        for stays in (False, True):
            asked = []

            def wait(ready, words, timeout=10):
                if not ready():
                    raise RecipeFailed(words)
            ctx = SimpleNamespace(profile={'notification_server': 'plasmashell', 'compositor': {'kind': 'kwin-script'}}, wait=wait, clear_screen=lambda: asked.append(True),
                                  _probe=lambda name, query, stays=stays: {'windows': [{'notification': stays}]})
            with self.assertRaisesRegex(RecipeBlocked, 'stays on the screen') if stays else contextlib.nullcontext():
                events._message_closed(ctx)
            self.assertEqual(asked, [True])

    def test_the_full_screen_pattern_goes_where_it_lies_over_the_panel(self):
        """Mint, 2026-12-23: the menu was asked for while the pattern covered the panel with the icon."""
        for desktop, covered in (('mint-cinnamon-x11', 1), ('debian-kde-wayland', 1), ('omarchy-hyprland-wayland', 1), ('kubuntu-kde-wayland', 0)):
            uncover = mock.Mock()
            with self.subTest(desktop=desktop), mock.patch.object(tray.time, 'sleep'):
                tray._panel_in_sight(SimpleNamespace(profile=load_profile(desktop)), uncover)
                self.assertEqual(uncover.call_count, covered)

    def test_a_plasma_whose_windows_nothing_lists_is_only_cleared(self):
        for desktop in ('kubuntu-kde-x11', 'neon-kde-wayland'):
            ctx = SimpleNamespace(profile=load_profile(desktop), clear_screen=mock.Mock())
            tray._earlier_banners_away(ctx)
            ctx.clear_screen.assert_called_once_with()


class MenuWithoutAWindow(unittest.TestCase):
    def test_plasma_closes_the_menu_with_a_click_when_putgd_has_no_window(self):
        # Debian and Aurora, 2026-12-23: Esc was meant for a window that the restart of put.gd had closed.
        for desktop, windows, click in (('debian-kde-wayland', [], True), ('aurora-kde-wayland', [], True), ('debian-kde-wayland', [{'name': 'put.gd'}], False),
                                        ('another desktop', [], False)):
            ctx = mock.Mock(profile=load_profile(desktop) if '-' in desktop else {}, _tray_by_pixels=False)
            ctx.windows.return_value = windows
            with mock.patch.object(tray, '_click_beside') as beside:
                tray._dismiss_menu(ctx, depth=2)
            self.assertEqual((beside.called, ctx.keys.called), (click, not click), desktop)


class UrgentBanner(unittest.TestCase):
    def test_an_urgent_notification_of_another_program_is_closed_before_the_screen_is_recorded(self):
        from PIL import Image
        for waiting,obeys in ((1,True),(5,True),(1,False)):     # five: what monitors.gnome_outdated leaves, one behind the other
            shown,clicks=[[702,4,516,102]]*waiting,[]
            def look(query):
                return [{'rect':r} for r in shown[:1]] if query['role']=='notification' else [{'rect':[1180,16,24,24]}]
            def click(x,y,*_,button='left'):
                if not button:return        # the pointer goes there first
                clicks.append((x,y))
                if obeys:shown.pop()
            def blocked(reason):raise RecipeBlocked(reason)
            ctx=SimpleNamespace(profile=load_profile('fedora-gnome-wayland'),accessible=look,click_drawn=click,blocked=blocked,
                                target=SimpleNamespace(capture_image=lambda head:Image.new('RGB',(1920,1080))))
            with mock.patch.object(tray,'time',SimpleNamespace(sleep=lambda s:None)):
                if obeys:tray.no_banner(ctx)
                else:self.assertRaisesRegex(RecipeBlocked,'stays on the screen',tray.no_banner,ctx)
            self.assertEqual(clicks,[(1192,28)]*(waiting if obeys else 10))

    def test_thirteen_warnings_of_one_check_are_all_closed(self):
        for waiting, left in ((13, 0), (17, 1)):
            shown = [[702, 4, 516, 102]] * waiting
            ctx = SimpleNamespace(profile=load_profile('ubuntu-gnome-wayland'), accessible=lambda query: [{'rect': r} for r in shown[:1]], blocked=mock.Mock(side_effect=RecipeBlocked('stays')),
                                  clear_screen=mock.Mock())
            with mock.patch.object(tray, 'time', SimpleNamespace(sleep=lambda s: None)), mock.patch.object(tray, '_press_x', lambda *_: shown.pop()):
                if left:
                    self.assertRaises(RecipeBlocked, tray._all_banners_away, ctx)
                else:
                    tray._all_banners_away(ctx)
            self.assertEqual(len(shown), left)

    def test_a_banner_that_goes_by_itself_before_its_x_is_found_does_not_stay(self):
        for looks,stays in ((1,False),(3,False),(99,True)):      # LOOKS: how often it is still listed, always without an x
            asked=[]
            def look(query):
                if query['role']!='notification':return []
                asked.append(1)
                return [{'rect':[702,4,516,102]}] if len(asked)<=looks else []
            def blocked(reason):raise RecipeBlocked(reason)
            ctx=SimpleNamespace(profile=load_profile('ubuntu-gnome-wayland'),accessible=look,blocked=blocked)
            with mock.patch.object(tray,'time',SimpleNamespace(sleep=lambda s:None)):
                if stays:self.assertRaisesRegex(RecipeBlocked,'stays on the screen',tray.no_banner,ctx)
                else:tray.no_banner(ctx)
            self.assertEqual(len(asked),11 if stays else looks+1)


class NamedOtherwiseOnMint(unittest.TestCase):
    """Mint, 2026-12-23: the window that asks is an alert there, and the list in the package's window has no id."""

    def test_the_window_that_asks_before_all_uploads_are_cancelled(self):
        for names, window in ((False, 'historyCancelAllConfirmation'), (True, 'confirm'), (None, 'confirm')):
            self.assertEqual(tray._cancel_window(SimpleNamespace(profile={'at_spi': {'object_names': names}})), window)


class PushedIcon(unittest.TestCase):
    def test_an_icon_one_place_on_is_still_seen_on_plasma(self):
        from PIL import Image
        for server, wanted in (('plasmashell', True), ('gnome', False)):
            now, done = [1000.], []

            def passes(seconds):
                now[0] += seconds

            def picture(_head):
                passes(.02)
                image = Image.new('RGB', (200, 100))
                if done and .3 < now[0] - done[0] < .9:
                    image.paste((60, 200, 120), (130, 0, 146, 20))    # 30 pixels to the left of where it was found
                return image

            def shell(_ctx, script):
                if script.startswith('date'):
                    return '%.6f' % now[0]
                if script.startswith('cat'):
                    at = lambda n: done[0] - .5 + n / 50
                    return '\n'.join('%.3f %.3f %d' % (at(n), at(n) + .01, .3 < at(n) - done[0] < .9) for n in range(150))
                return ''
            ctx = SimpleNamespace(profile={'session': 'x11', 'notification_server': server}, target=SimpleNamespace(capture_image=picture),
                                  shell=lambda _script: None, note=lambda _text: None)
            with mock.patch.object(tray, '_shell', shell), mock.patch.object(tray, 'WATCH_SECONDS', 2), mock.patch.object(monitors, '_save'), \
                    mock.patch.object(tray, 'time', SimpleNamespace(time=lambda: now[0], sleep=passes)):
                looks = tray._watched_from_outside(ctx, (160, 0, 16, 20), {'owner': ':1.1', 'path': '/Item'}, '/nowhere', lambda: done.append(now[0]))
            self.assertEqual(any(green for _, green, said in looks if said), wanted, server)
            self.assertEqual(looks[-1][1:], (False, False))


class RowThatDoesNotSay(unittest.TestCase):
    def test_put_gd_told_the_desktop_whether_it_can_be_chosen(self):
        rows = [{'label': 'Output', 'children': [{'label': 'Default: Local only', 'enabled': False}, {'label': 'Change output…', 'enabled': True}]}]
        with mock.patch.object(tray, '_menu_activity', return_value={'rows': rows}):
            self.assertEqual(tray._told_enabled(None, lambda text: text.startswith('Default')), {'enabled': False})
            self.assertEqual(tray._told_enabled(None, lambda text: 'o' in text), {})
            self.assertEqual(tray._told_enabled(None, lambda text: False), {})


class TheDesktopAnswersForTheHotkey(unittest.TestCase):
    def answer(self, *bindings):
        """What the check goes by when put.gd says these BINDINGS one after the other, and how often it asked."""
        asked = []

        def call(method):
            asked.append(method)
            return {'diagnostics': {'shortcuts': {'bindings': {'record': bindings[min(len(asked), len(bindings)) - 1]}}}}

        def wait(ready, what, timeout):
            for _ in range(5):
                if value := ready():
                    return value
            raise RecipeFailed(what)
        found = tray._bound(SimpleNamespace(call=call, wait=wait), 'record')
        return found['shortcuts']['bindings']['record'], len(asked)

    def test_it_waits_for_a_busy_gnome_and_takes_a_refusal_at_once(self):
        """tray.shortcut_record on Ubuntu, 2026-12-23: put.gd had asked for the hotkey, and GNOME hadn't answered yet."""
        asked = {'bound': False, 'requested': 'Ctrl+Shift+5'}
        bound = {**asked, 'bound': True, 'actual': 'Ctrl+Shift+5'}
        self.assertEqual(self.answer(asked, asked, bound), (bound, 3))
        self.assertEqual(self.answer({**asked, 'state': 'pending'}, bound), (bound, 2))
        for refused in {**asked, 'error': 'shortcut_conflict'}, {**asked, 'state': 'unbound'}, {'bound': False, 'requested': '', 'error': 'disabled'}, {}:
            self.assertEqual(self.answer(refused, bound), (refused, 1))
        self.assertEqual(self.answer(asked)[0], asked, 'an answer that never comes is no hotkey')


class TheNextBannerComes(unittest.TestCase):
    def test_the_pointer_moves_even_when_it_is_in_the_middle_already(self):
        """Fedora, 2026-12-22 and 23: the pointer was sent where it stood. GNOME saw nobody, kept that banner, and the album's behind it never came."""
        at, moves = [(640, 400)], []

        def click(x, y, head, drawn, button):
            self.assertIsNone(button)
            if (x, y) != at[0]:     # the kernel reports a pointer only when its place changes
                moves.append((x, y))
            at[0] = x, y
        ctx = SimpleNamespace(target=SimpleNamespace(capture_image=lambda head: SimpleNamespace(size=(1280, 800))), click_drawn=click)
        tray._pointer_away(ctx)
        self.assertTrue(moves)
        self.assertEqual(at[0], (640, 400))

    def test_on_gnome_it_is_sent_only_when_the_one_before_has_gone(self):
        """Fedora and Ubuntu, 2026-12-23: without animations GNOME forgets a banner that waits behind the one it takes away."""
        def looks(application, there):
            asked = []

            def accessible(query):
                asked.append(query['name'])
                return ['a node'] if len(asked) <= there else []

            def wait(ready, words, timeout):
                for _ in range(5):
                    if ready():
                        return
                raise RecipeFailed(words)
            ctx = SimpleNamespace(profile={'notifications': {'accessible': {'application': application}, 'title_name_glob': '*{summary}*'}}, accessible=accessible, wait=wait)
            with mock.patch.object(tray, '_pointer_away') as away:
                try:
                    tray._next_banner_can_come(ctx, {'summary': 'Upload complete'})
                finally:
                    away.assert_called_once_with(ctx)
            return asked
        self.assertEqual(looks('gnome-shell*', 2), ['*Upload complete*'] * 3)
        self.assertEqual(looks('plasmashell*', 2), [])
        with self.assertRaisesRegex(RecipeFailed, 'the banner "Upload complete" leaves the screen'):
            looks('gnome-shell*', 9)


class TheIconOfAFailedCapture(unittest.TestCase):
    """menu_shortcut.closes_tray_menu on Fedora Budgie, 2026-12-31: put.gd shows its failure mark for eight seconds."""

    def test_the_menu_is_looked_for_at_the_icon_that_stays(self):
        def item(sha, title):
            return [{'icon_pixmaps': [{'width': 24, 'height': 24, 'sha256': sha}], 'tooltip': {'title': title}}]
        failed, idle = item('mark', 'Last action failed'), item('tree', 'put.gd - Happy Holidays!')

        def read(*rows, busy=True):
            rows = list(rows)
            ctx = SimpleNamespace(tray=lambda pixels: rows.pop(0) if len(rows) > 1 else rows[0], note=lambda text: None,
                                  call=lambda method: {'diagnostics': {}}, blocked=mock.Mock(side_effect=RecipeBlocked('busy')))
            with mock.patch.object(tray, '_glyphs_of', side_effect=lambda ctx, item: item['icon_pixmaps'][0]['sha256']), mock.patch('time.sleep') as slept:
                return tray._published_glyphs(ctx, busy)[0], slept.call_count
        self.assertEqual(read(failed, failed, failed, idle), ('tree', 4))
        self.assertEqual(read(idle), ('tree', 1))
        self.assertEqual(read(failed), ('mark', 11), 'one that never goes is looked for as it is')
        with self.assertRaises(RecipeBlocked):
            read(failed, busy=False)


class WhichWindow(unittest.TestCase):
    """put.gd 26.1230.12579 began to ask on Hyprland which window "Capture window" in the tray means."""

    def test_the_question_is_expected_on_hyprland_from_that_build_on(self):
        def expected(kind, version):
            ctx = SimpleNamespace(profile={'compositor': {'kind': kind}}, call=lambda method: {'build': {'version': version}})
            return tray._asks_which_window(ctx)
        for version, asks in (('26.1230.12573', False), ('26.1230.12579', True), ('27.105.13001', True), ('26.1221.9027', False), (None, False)):
            self.assertEqual(expected('hyprctl', version), asks, version)
        self.assertFalse(expected('kwin', '26.1230.12579'))

    def test_a_capture_without_the_question_fails_and_nothing_is_clicked(self):
        def expect(ready, words):
            if not ready:
                raise RecipeFailed(words)
        ctx = SimpleNamespace(shell=lambda command: {'stdout': '{}'}, wait=lambda ready, words, timeout: ready(), expect=expect)
        with mock.patch.object(tray, '_recent_state', return_value='completed'), \
                self.assertRaisesRegex(RecipeFailed, 'which of the two windows'):
            tray._pick_window(ctx, {'id': 'one'}, 'trayFixture')


if __name__ == '__main__':
    unittest.main()
