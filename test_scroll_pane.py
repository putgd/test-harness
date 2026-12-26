"""Offline #2706 pixel and isolation checks. No browser or desktop starts."""
from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw

import map_export
import suite_plan
from tools.lab.map_suite import results
from tools.lab.map_suite.api import recipe_version
from tools.lab.surface_driver import run
from tools.lab.surface_driver.api import RecipeBlocked, RecipeFailed
from tools.lab.surface_driver.fixtures import scroll_host
from tools.lab.surface_driver.recipes import scroll_pane as pane
from tools.lab.surface_map import automated


def state():
    return dict(size=[1920, 1080], focus=True, ready=True, dpr=1, rows=240, max=8826, width=1210,
                pane=[120, 114, 1620, 892], body=[345, 170, 1225, 774], y=0, wheels=0, browser="Chrome/159.0")


END = dict(state="done", endReason="end_of_content", scrolledBy="putgd", reachedEnd=True,
           truncated=False, endedLost=False, framesPlaced=530, framesSkipped=0, mismatched=0)


class Admission(unittest.TestCase):
    def test_no_export_of_private_trials_even_on_published_builds(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (root / 'run.json').write_text(json.dumps(dict(tag='v26.1225.11794-nightly', red=False)))
        for result in ('passed', 'failed', 'couldnt-run'):
            attempts = [dict(recipe=name, result=result) for name in pane.TRIALS]
            (root / 'results.json').write_text(json.dumps(dict(results=attempts)))
            self.assertEqual(list(results.rows(root)), [])
            self.assertIsNone(map_export.export([root], root / 'public'))
            self.assertFalse((root / 'public').exists())

    def test_explicit_private_checks_only(self):
        names = set(pane.TRIALS)
        self.assertEqual(names, {"scroll_pane." + case for case in ("firefox", "firefox_body", "chrome", "chrome_body")})
        self.assertTrue(names.isdisjoint(automated.claims()))
        self.assertTrue(names.isdisjoint(r.name for r in run.discover("*")))
        self.assertEqual(names, {r.name for r in run.discover(",".join(sorted(names)))})
        for selection in ("scroll_pane.*", "scroll_pane.chrome,scroll.by_itself"):
            with self.assertRaises(RecipeBlocked):
                run.discover(selection)
        for desktop in pane.PROFILES:
            inventory = suite_plan.inventory(desktop)
            self.assertTrue(names.isdisjoint(suite_plan._pool(desktop)))
            rows = [r for r in inventory["recipes"] if r["id"] in names]
            self.assertEqual(len(rows), 4)
            for row in rows:
                self.assertEqual(row["category"], "local")
                self.assertEqual(row["destinations"], ["local"])
                self.assertFalse(row["checks"] or row["interactions"])
                trial, = suite_plan.suite.choose(row["id"], desktop)
                self.assertIn("recipes/scroll_pane.py@", recipe_version(trial.name))
                with self.assertRaises(ValueError):
                    run.validate_recipes([replace(trial, needs=())])

    def test_missing_browser_wrong_session_or_unverified_page_block_input(self):
        ctx = Mock(host="container", destination="local", desktop=pane.PROFILES[0], placement="native")
        scroll = ctx.fixture.return_value
        with patch.object(pane.desktop_lock, "in_container", return_value=False):
            with self.assertRaises(RecipeBlocked):
                pane.chrome(ctx)
            ctx.fixture.assert_not_called()
        with patch.object(pane.desktop_lock, "in_container", return_value=True):
            for key, value in (("host", "other"), ("destination", "remote"), ("placement", "guest"), ("desktop", "other")):
                with patch.object(ctx, key, value), self.assertRaises(RecipeBlocked):
                    pane.chrome(ctx)
            for reply in (None, "Chromium 159", "Mozilla Firefox 162"):
                scroll.scope.json.return_value = reply
                with self.assertRaisesRegex(RecipeBlocked, "native Chrome"):
                    pane.chrome(ctx)
            scroll.open.assert_not_called()
            scroll.begin.assert_not_called()
        for key, value in (("rows", 239), ("dpr", 1.25), ("width", 1199), ("max", 8825), ("focus", False),
                           ("browser", "Firefox/162"), ("body", [345, 171, 1225, 774])):
            with self.assertRaises(RecipeBlocked):
                pane.geometry({**state(), key: value}, "Chrome")

    def test_original_ruler_only_on_loopback(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            html = pane.page()
            self.assertIn(b"g.fillRect(10+i*12,0,9,40)", html)
            self.assertIn(b"body.scrollTop", html)
            (folder / "chat.html").write_bytes(html)
            with patch("http.server.ThreadingHTTPServer") as server, patch.object(scroll_host, "copied_html") as copy:
                server.return_value.server_port = 4567
                scroll_host.serve_page(folder, {"chat": True})
                self.assertEqual(server.call_args.args[0], ("127.0.0.1", 0))
                self.assertEqual(json.loads((folder / "address.json").read_text())["url"],
                                 "http://127.0.0.1:4567/chat.html?ruler&n=240")
                copy.assert_not_called()
            with patch.object(pane, "FIXTURES", folder):
                with self.assertRaises(RecipeBlocked):
                    pane.page()
                (folder / "chat_probe.js").write_bytes(b"a")
                with self.assertRaises(RecipeBlocked):
                    pane.page()

    def test_natural_end_and_real_motion_required(self):
        end = dict(y=8826, wheels=45)
        self.assertFalse(pane.check_end(END, end))
        for key, value in (("endReason", "done"), ("framesSkipped", 1), ("mismatched", 1), ("truncated", True),
                           ("reachedEnd", False), ("framesPlaced", 1), ("scrolledBy", "user"), ("endedLost", True)):
            self.assertTrue(pane.check_end({**END, key: value}, end))
        for bad in ({}, dict(y=0, wheels=45), dict(y=8826, wheels=0)):
            self.assertTrue(pane.check_end(END, bad))


class SavedPixels(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.body = Image.new("RGB", (1210, 9600), "#232730")
        cls.body.paste("white", (0, 0, 600, 9600))
        draw = ImageDraw.Draw(cls.body)
        for row in range(240):
            y = 40 * row
            draw.line((0, y, 599, y), "black")
            draw.text((240, y + 10), f"ROW {row}", fill="black")
            for bit, digit in enumerate(reversed(f"{row:016b}")):
                if digit == "1":
                    start = 10 + bit * 12
                    cls.body.paste("black", (start, y, start + 9, y + 40))
        cls.saved = Image.new("RGB", (1620, 9718), "#161b26")
        draw = ImageDraw.Draw(cls.saved)
        draw.text((250, 15), "Field notes", fill="white")
        draw.text((250, 9680), "Message", fill="white")
        cls.saved.paste(cls.body, (225, 56))
        cls.first = cls.saved.crop((0, 0, 1620, 892))
        cls.first.paste(cls.saved.crop((0, 9656, 1620, 9718)), (0, 830))

    def score(self, image, pane_case=True):
        return pane.score(image, self.body, self.first, pane_case)

    def test_clean_reference_pane_and_control(self):
        pane.verify_source(self.body, self.first)
        for image, full in ((self.saved, True), (self.body, False)):
            report, errors = self.score(image, full)
            self.assertEqual(errors, [])
            self.assertEqual((report["readable"], report["pinPixels"]), (240, 0))

    def test_small_notch_and_last_line_fail_even_with_all_codes(self):
        image = self.saved.copy()
        image.paste("#161b26", (616, 57, 825, 58))
        image.putpixel((1434, 9655), (25, 24, 38))
        report, errors = self.score(image)
        self.assertTrue(errors)
        self.assertEqual(report["readable"], 240)
        self.assertEqual(report["pinRows"], 1)
        self.assertEqual(report["pinPixels"], 210)
        self.assertEqual(report["pinAt"], [1, 9599])

    def test_single_pixel_on_dark_background_alone_fails(self):
        image = self.body.copy()
        image.putpixel((1209, 0), pane.PIN)
        report, errors = self.score(image, False)
        self.assertEqual(report["wrongPixels"], 0)
        self.assertEqual(errors, ["pinPixels=1"])

    def test_viewport_footer_stamp_and_damaged_barcodes(self):
        image = self.saved.copy()
        image.paste(pane.PIN, (225, 830, 616, 880))
        report, errors = self.score(image)
        self.assertTrue(errors)
        self.assertEqual(report["pinRows"], 50)
        self.assertEqual(report["badRows"], [19, 20])

    def test_geometry_is_a_separate_failure(self):
        for image in (self.saved.crop((0, 0, 1620, 9680)), self.saved.crop((0, 0, 1619, 9718))):
            report, errors = self.score(image)
            self.assertNotIn("pinPixels", report)
            self.assertIn("bleed unscored", errors[0])

    def test_header_footer_and_body_required_even_without_pin_colour(self):
        image = self.saved.copy()
        for box in ((0, 0, 1620, 56), (0, 9656, 1620, 9718), (225, 96, 825, 136)):
            image.paste("white", box)
        report, errors = self.score(image)
        self.assertEqual(report["pinPixels"], 0)
        self.assertEqual(report["badRows"], [1])
        self.assertTrue(errors and report["headerWrong"] and report["footerWrong"])

    def test_covered_reference_blocks(self):
        image = self.body.copy()
        image.putpixel((599, 1), pane.PIN)
        with self.assertRaises(RecipeBlocked):
            pane.verify_source(image, self.first)

    @patch.object(pane.time, "sleep")
    @patch.object(pane.desktop_lock, "in_container", return_value=True)
    def test_run_scores_the_history_image_after_sampling_every_viewport(self, *_):
        ctx = Mock(host="container", destination="local", desktop=pane.PROFILES[0], placement="native")
        s = ctx.fixture.return_value
        s.ctx = ctx
        s.rect = pane.PANE
        s.begin.return_value = dict(state="ready", rect=s.rect, driver="putgd")
        s.scope.root = "/tmp/fx-test"
        s.scope.json.return_value = "Google Chrome 159.0.8154.112"
        s.open.return_value = state()
        s.page.side_effect = lambda _, y: dict(state(), y=y)
        s.state.side_effect = [state(), dict(state(), y=8826, wheels=50)]
        s.by_itself.return_value = END
        def screen():
            y = s.page.call_args.kwargs["y"]
            image = self.first.copy()
            image.paste(self.body.crop((0, y, 1210, y+774)), (225, 56))
            return image
        s.on_screen.side_effect = screen
        s.saved.return_value = self.saved.copy()
        s.saved.return_value.putpixel((810, 57), pane.PIN)
        def expect(right, _, reason):
            if not right:
                raise RecipeFailed(reason)
        s.expect.side_effect = expect
        with patch.object(pane.trial, "admit"), patch.object(pane.trial, "archive"), \
                patch.object(pane, "kiosk", return_value="mine"), \
                patch.object(pane.trial, "saved", return_value=s.saved.return_value) as saved, \
                patch.object(pane.trial, "proves"), self.assertRaisesRegex(RecipeFailed, "pinPixels=1"):
            pane.chrome(ctx)
        s.begin.assert_called_once_with("putgd", max_height=30000, start=False)
        ctx.call.assert_called_once_with("scroll.start", {"id": s.id})
        saved.assert_called_once_with(s)
        self.assertEqual(s.page.call_args.kwargs["y"], 0)


if __name__ == "__main__":
    unittest.main()
