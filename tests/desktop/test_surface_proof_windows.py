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

    def reach(self, looks, desktop='Hyprland', front=True):
        """What the page did while each of LOOKS, (active, width), came a tenth of a second after the one before."""
        with mock.patch.dict(sys.modules, {'gi': mock.MagicMock(), 'gi.repository': mock.MagicMock()}):
            spec = importlib.util.spec_from_file_location('proof_windows_under_test', SCRIPT)
            windows = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(windows)
        page, clock, said, asked = windows.Page.__new__(windows.Page), [50.0], [], []
        page.window, page.area, page.monitor, page.beside = mock.Mock(), mock.Mock(), mock.Mock(), False
        page.monitor.get_geometry.return_value = SimpleNamespace(width=1920, height=1080)
        page.area.get_allocated_height.return_value = 1080
        page.window.fullscreen_on_monitor.side_effect = lambda *_: asked.append(round(clock[0] - 50, 1))
        with mock.patch.dict(os.environ, XDG_CURRENT_DESKTOP=desktop), mock.patch.object(windows, 'say', lambda **row: said.append(row)), \
             mock.patch.object(windows.time, 'monotonic', lambda: clock[0]):
            page.reach(front)
            goal, again, ticks = page.goal, True, 0
            for active, width in looks:
                if not again:
                    break
                ticks += 1
                clock[0] = 50 + ticks / 10
                page.window.is_active.return_value, page.area.get_allocated_width.return_value = active, width
                again = page.reached(goal)
        return SimpleNamespace(page=page, said=said, asked=asked, again=again, seconds=round(clock[0] - 50, 1), windows=windows, goal=goal)

    def test_a_page_that_is_there_says_so_at_once(self):
        got = self.reach([(True, 1920)] * 9)
        self.assertEqual((got.said, got.asked, got.seconds), ([dict(state='up', active=True, full=True)], [], .3))

    def test_on_hyprland_a_page_that_stays_behind_comes_as_a_new_window(self):
        """Omarchy, 2026-12-23: the paste window had taken the whole screen, and the page never came back."""
        for behind in ((False, 1920), (True, 930)):     # 930: in front, but beside another window
            got = self.reach([behind] * 9 + [(True, 1920)] * 9)
            self.assertEqual((got.asked, got.page.window.hide.call_count, got.said, got.seconds),
                             ([.6], 1, [dict(state='up', active=True, full=True)], 1.2), behind)

    def test_a_window_that_opens_beside_the_page_later_takes_nothing_for_good(self):
        """Omarchy, 2026-12-31: put.gd's window opened just after the page had asked for the whole screen, and it asked only once."""
        got = self.reach([(True, 1920)] * 2 + [(True, 930)] * 30 + [(True, 1920)] * 9, front=False)
        self.assertEqual((got.asked, got.again, got.said), ([1.5, 3.0], False, []))

    def test_elsewhere_the_page_only_asks_again(self):
        got = self.reach([(True, 930)] * 20 + [(True, 1920)] * 9, desktop='KDE', front=False)
        self.assertEqual((got.asked, got.page.window.hide.called), ([1.5], False))

    def test_a_page_that_never_gets_the_screen_says_that_and_a_newer_command_ends_the_wait(self):
        got = self.reach([(True, 930)] * 200)
        self.assertEqual((got.said, got.again), ([dict(state='up', active=True, full=False)], False))
        self.assertLess(got.seconds, 11)
        got = self.reach([(True, 930)] * 2)
        got.page.goal = dict(got.goal)
        self.assertFalse(got.page.reached(got.goal))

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
        ctx = SimpleNamespace(profile={'compositor': {'kind': kind}}, wait=wait, geometry=geometry)
        with mock.patch.object(proof, '_window', return_value=('/r', lambda state=None: rows, lambda **_: None, None)):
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
    def page(self, rows, timeout=False):
        def wait(look, words, timeout=10):
            sent and rows.extend(answers)
            if answer := look():
                return answer
            raise RecipeFailed(words)
        answers, sent, notes, rows = rows, [], [], []
        ctx = SimpleNamespace(profile={}, wait=wait, note=notes.append)
        with mock.patch.object(proof, '_window', return_value=('/r', lambda state: [r for r in rows if r['state'] == state], lambda **c: sent.append(c['do']), None)):
            return proof.page(SimpleNamespace(ctx=ctx, write=mock.Mock())), sent, notes

    def test_up_waits_for_the_page_itself(self):
        page, sent, notes = self.page([dict(state='up', active=True, full=True)])
        page.up()
        self.assertEqual((sent, notes), (['raise'], []))
        page, sent, notes = self.page([dict(state='up', active=False, full=True)])
        page.up()
        self.assertIn('not the active window', notes[0])

    def test_a_page_without_the_whole_screen_blocks_the_check(self):
        small = dict(state='drawn', serial=1, rect=[0, 0, 9, 9], window=[930, 1004], monitor=[0, 0, 1920, 1080])
        for rows, act in (([], 'up'), ([dict(state='up', active=True, full=False)], 'up'), ([small], 'show')):
            page, _, _ = self.page(rows)
            with self.subTest(rows=rows), self.assertRaisesRegex(RecipeBlocked, "^the lab's page did not "):
                getattr(page, act)()


if __name__ == '__main__':
    unittest.main()
