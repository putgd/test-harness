"""Where the lab's own two windows have to be shown anew to come to the front."""
import importlib.util
import os
from pathlib import Path
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tools.lab.surface_driver.api import RecipeBlocked, RecipeFailed  # noqa: E402
from tools.lab.surface_driver.fixtures import proof  # noqa: E402

SCRIPT = Path(__file__).resolve().parents[2] / 'tools/lab/surface_driver/fixtures/proof_windows.py'


class Raising(unittest.TestCase):
    def test_a_window_is_shown_anew_where_no_program_may_raise_its_own(self):
        """Kubuntu, 2026-12-23: the paste window stayed in front of the page that the check wanted to click."""
        with mock.patch.dict(sys.modules, {'gi': mock.MagicMock(), 'gi.repository': mock.MagicMock()}):
            spec = importlib.util.spec_from_file_location('proof_windows_under_test', SCRIPT)
            windows = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(windows)
        for desktop, display, anew in (('KDE', 'GdkWaylandDisplay', True), ('ubuntu:GNOME', 'GdkWaylandDisplay', True), ('Budgie:GNOME', 'GdkWaylandDisplay', True),
                                       ('Hyprland', 'GdkWaylandDisplay', False), ('KDE', 'GdkX11Display', False), ('X-Cinnamon', 'GdkX11Display', False)):
            window = mock.Mock()
            windows.Gdk.Display.get_default.return_value = type(display, (), {})()
            with self.subTest(desktop=desktop, display=display), mock.patch.dict(os.environ, XDG_CURRENT_DESKTOP=desktop):
                windows.bring_up(window)
            self.assertEqual((window.hide.called, window.present.called), (anew, True))

    def reach(self, looks, desktop='Hyprland', do='raise', beside=False, drawn=0, mapped=0):
        """What the page did after the command DO, while each of LOOKS, (active, width), came a tenth of a second after the one before."""
        with mock.patch.dict(sys.modules, {'gi': mock.MagicMock(), 'gi.repository': mock.MagicMock()}):
            spec = importlib.util.spec_from_file_location('proof_windows_under_test', SCRIPT)
            windows = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(windows)
        page, clock, said, asked = windows.Page.__new__(windows.Page), [50.0], [], []
        page.window, page.area, page.monitor, page.beside, page.serial, page.goal, page.draws = mock.Mock(), mock.Mock(), mock.Mock(), beside, 0, None, 3
        windows.Gdk.Display.get_default.return_value = type('GdkWaylandDisplay', (), dict(get_default_screen=lambda self: 'screen'))()
        shown = []      # when it was shown as a new window: DRAWN seconds later it is drawn for the first time
        page.window.show.side_effect = lambda: shown.append(clock[0])
        page.window.get_mapped.side_effect = lambda: not shown or clock[0] >= shown[-1] + mapped
        page.monitor.get_geometry.return_value = SimpleNamespace(x=0, y=0, width=1920, height=1080)
        page.content, page.pixbuf, page.area.get_scale_factor.return_value = {'image': 'a'}, mock.Mock(), 1
        page.pixbuf.get_width.return_value = page.pixbuf.get_height.return_value = 9
        page.area.get_allocated_width.return_value = 1920
        page.area.get_allocated_height.return_value = 1080
        page.window.fullscreen_on_monitor.side_effect = page.window.maximize.side_effect = lambda *_: asked.append(round(clock[0] - 50, 1))
        with mock.patch.dict(os.environ, XDG_CURRENT_DESKTOP=desktop), mock.patch.object(windows, 'say', lambda **row: row['state'] == 'there' and said.append(row)), \
             mock.patch.object(windows.time, 'monotonic', lambda: clock[0]):
            page.do(dict(do=do, ask=7, image='a'))
            (delay, look, goal), = [call.args for call in windows.GLib.timeout_add.call_args_list]
            self.assertEqual((delay, look, said), (100, page.reached, []))      # it says nothing before it has looked
            again, ticks = True, 0
            for active, width in looks:
                if not again:
                    break
                ticks += 1
                clock[0] = 50 + ticks / 10
                if shown and clock[0] >= shown[-1] + drawn:
                    page.draw(page.area, mock.Mock())
                page.window.is_active.return_value, page.area.get_allocated_width.return_value = active, width
                again = look(goal)
        return SimpleNamespace(page=page, said=said, asked=asked, again=again, seconds=round(clock[0] - 50, 1), goal=goal)
    THERE = [dict(state='there', ask=7, active=True, full=True)]

    def test_a_page_that_is_there_says_so_at_once_and_asks_no_more(self):
        """A window that the check opens beside it afterwards keeps its place: nothing of the page still runs."""
        for desktop in 'Hyprland', 'KDE', 'GNOME', 'Budgie:labwc', 'X-Cinnamon':
            for do in 'raise', 'show':
                with self.subTest(desktop=desktop, do=do):
                    got = self.reach([(True, 1920)] * 9, desktop, do)
                    anew = do == 'raise' and desktop in ('KDE', 'GNOME', 'Budgie:labwc')      # these need a new window to come to the front
                    self.assertEqual((got.said, got.asked, got.seconds, got.again, got.page.goal), (self.THERE, [0] * anew, .2, False, None))

    def test_on_hyprland_a_page_that_stays_behind_comes_as_a_new_window(self):
        """Omarchy, 2026-12-23: the paste window had taken the whole screen, and the page never came back."""
        for behind in ((False, 1920), (True, 930)):     # 930: in front, but beside another window
            got = self.reach([behind] * 9 + [(True, 1920)] * 9)
            self.assertEqual((got.asked, got.page.window.hide.call_count, got.said, got.seconds), ([.6], 1, self.THERE, 1.1), behind)

    def test_a_window_that_opens_beside_the_page_later_takes_nothing_for_good(self):
        """Omarchy, 2026-12-31: put.gd's window opened just after the page had asked for the whole screen, and it asked only once."""
        got = self.reach([(True, 1920)] + [(True, 930)] * 25 + [(True, 1920)] * 9, do='show')
        self.assertEqual((got.asked, got.again, got.said), ([.6, 2.1], False, self.THERE))

    def test_elsewhere_the_page_only_asks_again_and_need_not_be_the_active_window(self):
        got = self.reach([(False, 930)] * 9 + [(False, 1920)] * 9, desktop='sway')
        self.assertEqual((got.asked, got.page.window.hide.called, got.said), ([.6], False, [dict(self.THERE[0], active=False)]))
        got = self.reach([(True, 1880)] * 9, desktop='KDE', beside=True)      # beside the panel it has all that it wants
        self.assertEqual((got.asked, got.page.window.fullscreen_on_monitor.called, got.said), ([0], False, self.THERE))

    def test_the_size_of_the_window_that_went_away_does_not_count(self):
        """GTK tells the old size until the window that was shown anew is drawn."""
        for how in dict(drawn=.5), dict(mapped=.5):
            for desktop in 'KDE', 'GNOME', 'Budgie:labwc':
                for beside in False, True:
                    with self.subTest(how=how, desktop=desktop, beside=beside):
                        got = self.reach([(True, 1920)] * 9, desktop, beside=beside, **how)
                        self.assertEqual((got.said, got.seconds, got.asked), (self.THERE, .6, [0]))
                        window = got.page.window
                        self.assertEqual((window.maximize.called, window.fullscreen_on_monitor.called), (beside, not beside))
        got = self.reach([(True, 930)] * 6 + [(True, 1920)] * 9, drawn=.3)       # and the same where Hyprland gets a new window
        self.assertEqual((got.asked, got.said, got.seconds), ([.6], self.THERE, 1.0))

    def test_a_page_that_never_gets_the_screen_says_that_and_a_newer_command_ends_the_wait(self):
        got = self.reach([(True, 930)] * 200)
        self.assertEqual((got.said, got.again), ([dict(self.THERE[0], full=False)], False))
        self.assertLess(got.seconds, 11)
        got = self.reach([(True, 930)] * 2)
        got.page.goal = dict(got.goal)
        self.assertFalse(got.page.reached(got.goal))
        self.assertEqual(got.said, [])

    def test_beside_the_panel_the_page_is_shown_anew_and_maximized_before_it_is_on_the_screen(self):
        """GNOME left a page that was still full screen as high as the monitor, and the check waited for a smaller one."""
        with mock.patch.dict(sys.modules, {'gi': mock.MagicMock(), 'gi.repository': mock.MagicMock()}):
            spec = importlib.util.spec_from_file_location('proof_windows_under_test', SCRIPT)
            windows = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(windows)
        page = SimpleNamespace(window=mock.Mock(), area=mock.Mock(), serial=4, beside=False, goal={})
        windows.Page.do(page, {'do': 'beside panel'})
        self.assertEqual([call[0] for call in page.window.method_calls], ['hide', 'unfullscreen', 'maximize', 'show', 'present'])
        self.assertEqual((page.serial, page.beside, page.goal), (5, True, None))      # and it no longer wants the whole screen


class WhereThePageIs(unittest.TestCase):
    """NixOS and Omarchy, 2026-12-23: put.gd's window opened beside the page, and the check selected where the picture had been."""
    BESIDE = {'x': 10, 'y': 50, 'width': 930, 'height': 1004}

    def now(self, boxes, drawn, kind='hyprctl', wanted=(780, 194, 360, 120)):
        boxes = list(boxes)

        def wait(look, words, timeout=10):
            for _ in range(6):
                if answer := look():
                    return answer
            raise RecipeFailed(words)

        def geometry(_role):
            box = boxes.pop(0) if len(boxes) > 1 else boxes[0]
            if box is None:
                raise RecipeBlocked('no place yet')
            return box
        rows = [dict(state='drawn', serial=1, rect=list(rect), window=size, monitor=[0, 0, 1920, 1080]) for rect, size in drawn]
        there = [dict(state='there', ask=1, active=True, full=True)]
        ctx = SimpleNamespace(profile={'compositor': {'kind': kind}}, wait=wait, geometry=geometry)
        with mock.patch.object(proof, '_window', return_value=('/r', lambda state=None: there if state == 'there' else rows, lambda **_: None, None)):
            page = proof.page(SimpleNamespace(ctx=ctx, write=mock.Mock()))
            page.show(png=b'')
            return page.now(list(wanted))
    FULL = ((780, 194, 360, 120), [1920, 1080])
    HALF = ((285, 180, 360, 120), [930, 1004])

    def test_it_is_where_the_compositor_has_the_page(self):
        self.assertEqual(self.now([None, self.BESIDE], [self.FULL, self.HALF]), [295, 230, 360, 120])
        self.assertEqual(self.now([{'x': 0, 'y': 0, 'width': 1920, 'height': 1080}], [self.FULL]), [780, 194, 360, 120])

    def test_other_desktops_keep_the_place_they_had(self):
        self.assertEqual(self.now([None], [self.FULL], kind='kwin-script'), [780, 194, 360, 120])

    def test_without_one_certain_place_the_check_cannot_run(self):
        moving = [dict(self.BESIDE, x=n) for n in range(9)]
        for words, boxes, drawn in (('did not keep one place', [self.BESIDE], [self.FULL]),        # not drawn in its new size
                                    ('did not keep one place', moving, [self.FULL, self.HALF]),
                                    ('too small for its content', [dict(self.BESIDE, width=300)], [self.FULL, ((-30, 180, 360, 120), [300, 1004])])):
            with self.subTest(words=words), self.assertRaisesRegex(RecipeBlocked, words):
                self.now(boxes, drawn)


class InFront(unittest.TestCase):
    """The next step comes when the page says that it is there, and a page that isn't says nothing about put.gd."""
    def page(self, *rows):
        """ROWS come into the page's log with its first command."""
        def wait(look, words, timeout=10):
            if answer := look():
                return answer
            raise RecipeFailed(words)
        sent, notes = [], []
        ctx = SimpleNamespace(profile={}, wait=wait, note=notes.append)
        with mock.patch.object(proof, '_window', return_value=('/r', lambda state: [r for r in rows if sent and r['state'] == state], lambda **c: sent.append(c), None)):
            return proof.page(SimpleNamespace(ctx=ctx, write=mock.Mock())), sent, notes
    THERE = dict(state='there', ask=1, active=True, full=True)

    def test_up_waits_for_the_answer_to_its_own_command(self):
        page, sent, notes = self.page(self.THERE)
        page.up()
        self.assertEqual((sent, notes), ([dict(do='raise', ask=1)], []))
        with self.assertRaisesRegex(RecipeBlocked, 'did not answer'):       # an answer that came late belongs to the first
            page.up()
        page, sent, notes = self.page(dict(self.THERE, active=False))
        page.up()
        self.assertIn('not the active window', notes[0])

    def test_a_page_without_the_whole_screen_blocks_the_check(self):
        small = dict(state='drawn', serial=1, rect=[0, 0, 9, 9], window=[930, 1004], monitor=[0, 0, 1920, 1080])
        for rows, act in (([], 'up'), ([dict(self.THERE, full=False)], 'up'), ([], 'show'), ([dict(self.THERE, full=False), small], 'show'), ([self.THERE, small], 'show')):
            page, _, _ = self.page(*rows)
            with self.subTest(rows=rows, act=act), self.assertRaisesRegex(RecipeBlocked, "^the lab's page (did|was) not "):
                getattr(page, act)()


if __name__ == '__main__':
    unittest.main()
