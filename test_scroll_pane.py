"""Offline #2706 pixel and isolation checks. No browser or desktop starts."""
from dataclasses import replace
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, call, patch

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
            with patch.object(pane.trial, "admit", side_effect=RecipeBlocked("wrong job")):
                with self.assertRaisesRegex(RecipeBlocked, "wrong job"):
                    pane.chrome(ctx)
                scroll.scope.json.assert_not_called()
            with patch.object(pane.trial, "admit"):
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


class RecorderLayers(unittest.TestCase):
    """Synthetic KWin snapshots and process identities. No real socket or desktop."""
    def setUp(self):
        from tools.lab.surface_driver import probe, target
        self.s = Mock(id="capture", rect=[345, 170, 1213, 774], windows=[dict(pid=42, start="87")])
        self.s.ctx.target.root = "/private"
        self.s.buttons.return_value = {"bar": (345, 954, 591, 52)}
        self.s.view = dict(id="capture", operationId="capture", state="ready", driver="putgd", rect=self.s.rect)
        self.browser = dict(pid=42, id="mine", stack=1, focus=True, normal=True, minimized=False,
                            content=pane.SCREEN, output=pane.SCREEN, frame=pane.SCREEN,
                            surface_class="KWin::XdgToplevelWindow")
        self.windows = [self.browser, self.layer("bar", [345, 954, 591, 52])]
        self.recorder = pane.Recorder()
        self.enterContext(patch.object(probe, "kwin_windows", return_value={"windows": self.windows}))
        self.enterContext(patch.object(Path, "read_text", return_value="42 (chrome) S " + "0 " * 18 + "87"))
        self.enterContext(patch.object(pane, "_resident", return_value=(80, 90)))
        self.processes = {80: (1, 90), 81: (80, 91)}
        self.enterContext(patch.object(pane, "_process", side_effect=lambda pid, *_: self.processes[pid]))
        self.digest = self.enterContext(patch.object(target, "installed_helper_digests",
                                                     return_value={"putgd-record": hashlib.sha256(b"fake").hexdigest()}))
        self.enterContext(patch.object(Path, "open", side_effect=lambda *args: io.BytesIO(b"fake")))

    @staticmethod
    def layer(identity, frame):
        return dict(pid=81, id=identity, stack=2, focus=False, normal=True, minimized=False,
                    content=frame, frame=frame, output=pane.SCREEN, surface_class="KWin::LayerShellV1Window",
                    title="", wm_class="putgd-record", popup=False, dock=False, desktop=False, notification=False,
                    transient_for=None)

    def check(self, running=False):
        return pane.kiosk(self.s, "mine", recorder=self.recorder, running=running)

    def test_ready_bounds_and_capture_watch_for_both_layer_flags(self):
        # Hand-computed Firefox body edges, outside the selection, inside the guarded pane.
        for i, frame in enumerate(([342, 167, 1219, 3], [1558, 170, 1, 774], [0, 944, 1920, 136],
                                   [0, 170, 345, 774], [1558, 170, 362, 774], [344, 944, 1215, 1])):
            self.windows.append(self.layer(str(i), frame))
        self.assertEqual(self.check(), "mine")
        watch = self.layer("watch", pane.SCREEN)
        self.windows.append(watch)
        with self.assertRaisesRegex(RecipeBlocked, "ready.*geometry"):
            self.check()
        self.s.view["state"] = "capturing"
        for flag in (True, False):
            watch["normal"] = flag
            self.assertEqual(self.check(True), "mine")
        with self.assertRaisesRegex(RecipeBlocked, "click"):
            pane.kiosk(self.s, "mine", point=(375, 980))
        with self.assertRaisesRegex(RecipeBlocked, "source"):
            pane.kiosk(self.s, "mine")

    def test_spoofs_and_duplicate_watch_block_even_with_a_verified_layer(self):
        self.check()
        self.s.view["state"] = "capturing"
        watch = self.layer("watch", pane.SCREEN)
        self.windows.append(watch)
        for change in (dict(pid=82), dict(pid=None), dict(title="private-caption"),
                       dict(surface_class="KWin::XdgToplevelWindow"), dict(wm_class="private-class"),
                       dict(focus=True), dict(notification=True), dict(dock=True), dict(popup=True),
                       dict(output=None), dict(content=[0, 0, 1919, 1080]), dict(id=""),
                       dict(transient_for="mine"), dict(frame=[0, 0, 1919, 1080], content=[0, 0, 1919, 1080])):
            with self.subTest(change=change), patch.dict(watch, change), self.assertRaises(RecipeBlocked) as error:
                self.check(True)
            self.assertNotIn("private-", str(error.exception))
        for extra in (self.layer("duplicate", pane.SCREEN), self.layer("one pixel", [120, 114, 1, 1]),
                      dict(self.layer("notification", [1739, 1005, 20, 20]), notification=True)):
            self.windows.append(extra)
            with self.assertRaisesRegex(RecipeBlocked, "capturing"):
                self.check(True)
            self.windows.pop()

    def test_replaced_parent_child_or_session_and_nonautomatic_watch_block(self):
        self.check()
        self.s.view["state"] = "capturing"
        self.windows.append(self.layer("watch", pane.SCREEN))
        for pid, proc in ((81, (79, 91)), (81, (80, 92)), (80, (1, 92))):
            with patch.dict(self.processes, {pid: proc}), self.assertRaisesRegex(RecipeBlocked, "ancestry"):
                self.check(True)
        for change in (dict(driver="user"), dict(state="ready"), dict(operationId="old"), dict(rect=pane.PANE)):
            with patch.dict(self.s.view, change), self.assertRaises(RecipeBlocked):
                self.check(True)

    def test_whole_pane_pins_helper_before_input_even_when_bar_is_outside(self):
        self.s.rect = self.s.view["rect"] = pane.PANE
        self.s.buttons.return_value = {"bar": (120, 1016, 591, 52)}
        self.windows[1] = self.layer("bar", [120, 1016, 591, 52])
        self.assertEqual(self.check(), "mine")
        with patch.dict(self.processes, {81: (700, 91)}), self.assertRaisesRegex(RecipeBlocked, "ancestry"):
            self.check()
        self.digest.return_value = {}
        with self.assertRaisesRegex(RecipeBlocked, "executable"):
            self.check()
        self.windows.append(dict(self.windows[1], id="second"))
        with self.assertRaisesRegex(RecipeBlocked, "ambiguous"):
            self.check()

    def test_ready_foreign_overlap_cancels_before_start(self):
        bar = self.windows.pop()

        def prepare(*args, **kwargs):
            self.windows.extend((bar, dict(self.layer("foreign", [121, 115, 1, 1]), pid=82)))
            return self.s.view

        self.s.begin.side_effect = prepare
        with self.assertRaisesRegex(RecipeBlocked, "ready.*foreign"):
            pane.automatic(self.s, "mine")
        self.s.ctx.call.assert_called_once_with("scroll.cancel", {"id": "capture"})
        self.s.by_itself.assert_not_called()

    def test_notification_during_capture_cancels_even_below_own_watch(self):
        bar = self.windows.pop()

        def prepare(*args, **kwargs):
            self.windows.append(bar)
            return self.s.view

        def capture(guard):
            self.s.view["state"] = "capturing"
            self.windows.append(dict(self.layer("watch", pane.SCREEN), stack=4))
            guard()
            self.windows.insert(2, dict(self.layer("popup", [740, 400, 100, 45]), stack=3, notification=True))
            guard()

        self.s.begin.side_effect = prepare
        self.s.by_itself.side_effect = capture
        with self.assertRaisesRegex(RecipeBlocked, "capturing.*notification"):
            pane.automatic(self.s, "mine")
        self.assertEqual(self.s.ctx.call.call_args_list, [call("scroll.start", {"id": "capture"}),
                                                        call("scroll.cancel", {"id": "capture"})])


class RecorderProcess(unittest.TestCase):
    def test_private_socket_peer_must_be_owned_and_readable(self):
        target = Mock(socket="/private/runtime/putgd/session.sock", root="/private")
        with patch.object(pane.socket, "socket") as connect, patch.object(pane, "_process", return_value=(1, 90)):
            peer = connect.return_value.__enter__.return_value
            peer.getsockopt.return_value = pane.struct.pack("3i", 80, os.getuid(), 1)
            self.assertEqual(pane._resident(target), (80, 90))
            peer.connect.assert_called_once_with(target.socket)
            peer.getsockopt.return_value = pane.struct.pack("3i", 80, os.getuid() + 1, 1)
            with self.assertRaisesRegex(RecipeBlocked, "owner"):
                pane._resident(target)
            peer.connect.side_effect = OSError("private-path")
            with self.assertRaisesRegex(RecipeBlocked, "socket"):
                pane._resident(target)

    def test_wrong_runtime_lookalike_executable_and_dead_or_unreadable_owner(self):
        stat = "81 (name with ) space) S 80 " + "0 " * 17 + "91"
        with patch.object(Path, "read_text", return_value=stat) as read, \
                patch.object(Path, "stat", return_value=Mock(st_uid=os.getuid())), \
                patch.object(Path, "readlink", return_value=Path("/usr/bin/putgd-record")) as exe, \
                patch.object(Path, "read_bytes", return_value=b"XDG_RUNTIME_DIR=/private/runtime\0") as env:
            def process():
                return pane._process(81, "putgd-record", "/private")
            self.assertEqual(process(), (80, 91))
            for bad in (b"", b"XDG_RUNTIME_DIR=/private/runtime2", env.return_value * 2):
                with patch.object(Path, "read_bytes", return_value=bad), self.assertRaisesRegex(RecipeBlocked, "runtime"):
                    process()
            exe.return_value = Path("/tmp/putgd-record")
            with self.assertRaises(RecipeBlocked):
                process()
            exe.return_value = Path("/usr/bin/putgd-record")
            read.return_value = stat.replace(" S ", " Z ")
            with self.assertRaises(RecipeBlocked):
                process()
            read.side_effect = PermissionError("private-path")
            with self.assertRaisesRegex(RecipeBlocked, "unreadable") as error:
                process()
            self.assertNotIn("private-path", str(error.exception))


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
