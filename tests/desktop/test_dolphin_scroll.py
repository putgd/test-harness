"""Offline #2822 tests. No session, display, or input devices."""
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from PIL import Image, ImageDraw, ImageFont

from tools.lab import dolphin_scroll as d, dolphin_window as w
from tools.lab.desktop_input import NoInput
from tools.lab.surface_driver import probe


class Clock:
    now = 0.

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class Fixture(unittest.TestCase):
    def test_file_identity(self):
        root = d.prepare()
        self.addCleanup(shutil.rmtree, root)
        d.verify_folder(root)
        self.assertTrue((root / "archive").is_dir())
        self.assertEqual((root / "archive").stat().st_mode & 0o077, 0)
        files = sorted((root / "files").iterdir())
        self.assertEqual([f.name for f in files], [f"{i:04d} Test file.txt" for i in range(200)])
        self.assertEqual({f.stat().st_size for f in files}, {15})
        self.assertEqual({f.stat().st_mtime for f in files}, {d.STAMP})
        files[43].write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "0043"):
            d.verify_folder(root)

    def test_absolute_wheel_timing(self):
        clock = Clock()
        seen = []

        def wheel(direction):
            seen.append((round(clock() - .35, 9), direction))
            clock.advance(.012)

        self.assertEqual(d.replay(wheel, lambda: None, clock, clock.advance), 0)
        self.assertEqual(seen, [tuple(event) for event in d.REPLAY])
        self.assertEqual(len(seen), 77)
        self.assertEqual([i for i, (_, sign) in enumerate(seen) if sign == 1], [7, 8])
        self.assertAlmostEqual(clock(), .35 + 22.28274568 + .012 + .55)

    def test_staged_guard_samples_live_windows_at_each_pulse(self):
        clock = Clock()
        samples, events = [], []

        def guard(*, before_read):
            clock.advance(.013)
            before_read()
            samples.append(round(clock() - .35, 9))
            clock.advance(.012)

        d.replay(lambda sign: None, guard, clock, clock.advance, events=events, stage_probe=True)
        self.assertEqual(samples, [due for due, _ in d.REPLAY])
        self.assertEqual(events, [[due, sign, round(due + .012, 9)] for due, sign in d.REPLAY])

    def test_staged_guard_never_allows_a_late_or_obscured_pulse(self):
        for obscured in (False, True):
            clock = Clock()
            wheel = Mock()

            def guard(*, before_read):
                before_read()
                if obscured:
                    raise RuntimeError("covered")
                clock.advance(.025)

            with self.assertRaisesRegex(RuntimeError if obscured else ValueError,
                                        "covered" if obscured else "dispatch"):
                d.replay(wheel, guard, clock, clock.advance, stage_probe=True)
            wheel.assert_not_called()

    def test_stalled_guard_stops_before_dispatch(self):
        clock = Clock()
        wheel = Mock()
        with self.assertRaisesRegex(ValueError, "dispatch"):
            d.replay(wheel, lambda: clock.advance(.025), clock, clock.advance)
        wheel.assert_not_called()

    def test_stop_before_next_pulse_on_focus_loss(self):
        guard = Mock(side_effect=[None, RuntimeError("lost focus")])
        wheel = Mock()
        clock = Clock()
        with self.assertRaisesRegex(RuntimeError, "lost focus"):
            d.replay(wheel, guard, clock, clock.advance)
        wheel.assert_called_once_with(-1)

    def test_no_desktop_by_default(self):
        with patch.object(Path, "read_text", return_value="other"):
            with self.assertRaisesRegex(ValueError, "lab pod"):
                d.target(Path("/tmp"), 1)

    def test_standalone_requires_this_private_archive_before_input(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(d, "target"), \
                patch("tools.lab.desktop_input.Plasma") as mouse:
            root = Path(folder)
            archive = root / "archive"
            archive.mkdir(mode=0o700)
            storage = dict(root=str(archive), keepUploads=True,
                           folders=dict.fromkeys(("images", "videos", "text", "other")))
            scroll = {"destination": "local"}
            replies = [{"available": True, "frames": "kde-screencast"},
                       {"document": {"archive": storage, "actions": {"scroll": scroll}}}]
            with patch.object(d, "call", side_effect=replies) as api:
                d.local_session(root)
                self.assertEqual(api.call_args_list, [call("scroll.capabilities"), call("settings.get")])
            with patch.dict(scroll, destination="default"), patch.object(d, "call", side_effect=replies), \
                    self.assertRaisesRegex(ValueError, "local"):
                d.capture(root, "new", 1)
            for change in (dict(root=folder), dict(keepUploads=False), dict(keepUploads=1),
                           dict(folders=dict(storage["folders"], images=folder))):
                with self.subTest(change=change), patch.dict(storage, change), \
                        patch.object(d, "call", side_effect=replies), self.assertRaisesRegex(ValueError, "private"):
                    d.capture(root, "new", 1)
            (archive / "images").symlink_to(root)
            with patch.object(d, "call", side_effect=replies), self.assertRaisesRegex(ValueError, "private"):
                d.capture(root, "new", 1)
            mouse.assert_not_called()

    def test_blockers_are_never_reported_as_capture_failures(self):
        for error in (NoInput("input"), Exception("desktop service"), TypeError("bad result")):
            with self.subTest(error=error), patch("sys.argv", ["fixture", "fresh"]), \
                    patch.object(d, "fresh", side_effect=error), patch("sys.stderr", new_callable=io.StringIO) as log, \
                    self.assertRaises(SystemExit) as exit_status:
                d.main()
            self.assertEqual(exit_status.exception.code, 2)
            self.assertIn(f"Unusable run: {error}", log.getvalue())

    def test_failed_cancel_and_close_preserve_stop_error(self):
        replies = [{"id": "own", "driver": "user", "state": "ready", "rect": d.RECT},
                   {"driver": "user", "state": "capturing"},
                   RuntimeError("stop failed"), RuntimeError("cancel failed")]
        with tempfile.TemporaryDirectory() as root, patch.object(d, "target"), patch.object(d, "local_session"), \
                patch.object(d, "screen"), patch.object(d, "check_start"), patch.object(d, "replay"), \
                patch("tools.lab.desktop_input.Plasma") as mouse, patch.object(d, "call", side_effect=replies) as api, \
                patch("sys.stderr", new_callable=io.StringIO) as log:
            mouse.return_value.close.side_effect = NoInput("close failed")
            with self.assertRaisesRegex(RuntimeError, "stop failed"):
                d.capture(Path(root), "new", 1)
            self.assertEqual(api.call_args_list[-2:], [call("scroll.stop", id="own"), call("scroll.cancel", id="own")])
            self.assertIn("cancel failed", log.getvalue())
            self.assertIn("close failed", log.getvalue())

    def test_lost_focus_cancels_only_this_manual_session(self):
        guard = Mock(side_effect=[None, None, RuntimeError("lost focus")])
        replies = [
            {"id": "own", "driver": "user", "state": "ready", "rect": d.RECT},
            {"driver": "user", "state": "capturing"},
            {"state": "cancelled"},
        ]
        with tempfile.TemporaryDirectory() as root, patch.object(d, "target", return_value=guard), \
                patch.object(d, "local_session"), patch.object(d, "screen"), patch.object(d, "check_start"), \
                patch("tools.lab.desktop_input.Plasma") as mouse, patch.object(d, "call", side_effect=replies) as call:
            with self.assertRaisesRegex(RuntimeError, "lost focus"):
                d.capture(Path(root), "new", 1)
            self.assertEqual(call.call_args_list[0].kwargs["driver"], "user")
            self.assertEqual(call.call_args_list[0].kwargs["rect"], [300, 101, 1418, 905])
            call.assert_called_with("scroll.cancel", id="own")
            mouse.return_value.wheel.assert_not_called()
            mouse.return_value.close.assert_called_once()


class Window(unittest.TestCase):
    def setUp(self):
        self.window = dict(pid=42, normal=True, id="own", wm_class="org.kde.dolphin",
                           surface_class="KWin::XdgToplevelWindow", focus=True, minimized=False,
                           output=[0, 0, 1920, 1080], content=[128, 53, 1642, 953], stack=1)
        self.desktop = dict(windows=[self.window], cursor=[1000, 465])
        self.local = [163, 48, 1458, 875]

    def guard(self, parked=True):
        return w.pointer(self.desktop, 42, "own", self.local, parked)

    def fixture_bus(self):
        # Only the bus daemon can see other peers. Reject even constructing
        # a proxy for the registry, shell or an embedded foreign object.
        daemon = "org.freedesktop.DBus"
        self.pids = {":1.3": 8, ":1.7": 42}
        self.broker = Mock()
        self.broker.ListNames.side_effect = lambda **kw: [probe.REGISTRY, *self.pids]
        self.broker.GetConnectionUnixProcessID.side_effect = lambda name, **kw: self.pids[name]
        self.service = Mock()
        self.service.GetConnectionUnixProcessID.return_value = 42
        session = Mock()
        session.get_name_owner.return_value = ":1.12"
        self.dolphin = Mock()
        self.dolphin.isUrlOpen.return_value = True
        session.get_object.side_effect = lambda bus, path: {daemon: self.service, ":1.12": self.dolphin}[bus]
        dbus = SimpleNamespace(SessionBus=lambda: session, Interface=lambda obj, iface: obj,
                               DBusException=OSError, UInt32=int)
        states = SimpleNamespace(STATE_ACTIVE=1, STATE_SELECTED=23, STATE_SHOWING=25, WINDOW_COORDS=1)
        self.enterContext(patch.dict("sys.modules", dbus=dbus, pyatspi=states))
        self.enterContext(patch.dict(probe._A11Y, clear=True))
        self.enterContext(patch.object(probe, "role_name", side_effect=lambda role, fallback: fallback()))
        self.enterContext(patch.object(w, "kwin_windows", return_value=self.desktop))

        self.rows = [(":1.7", f"/row{i}") for i in range(len(d.NAMES))]
        self.children = {probe.ROOT_PATH: [(":1.7", "/frame")], "/frame": [(":1.7", "/list")], "/list": self.rows}
        self.flags = {"/frame": (1 << 25) | (1 << 1), "/list": 1 << 25, "/row0": 1 << 23}
        names = {path: name for (_, path), name in zip(self.rows, d.NAMES)}
        names["/list"] = "files"

        def object_for(bus, path, introspect=False):
            if bus == daemon:
                return self.broker
            self.assertEqual(bus, ":1.7")
            self.assertFalse(introspect)

            def method(key, interface):
                self.assertNotEqual(interface, "org.a11y.atspi.Cache")
                return {
                    "GetChildren": lambda **kw: self.children[path],
                    "GetRole": lambda **kw: 0,
                    "GetRoleName": lambda **kw: {"/frame": "frame", "/list": "list"}[path],
                    "GetState": lambda **kw: [self.flags.get(path, 0), 0],
                    "Get": lambda iface, prop, **kw: names[path] if prop == "Name" else len(self.children[path]),
                    "GetExtents": lambda coord, **kw: {1: self.local}[coord],
                }[key]
            return SimpleNamespace(get_dbus_method=method)

        bus = SimpleNamespace(get_object=object_for)
        self.enterContext(patch.object(probe, "a11y_bus", return_value=bus))
        return Path("/tmp/d28-example")

    def test_align_reads_only_the_owned_list_and_guard_rechecks_live_state(self):
        self.fixture_bus()
        self.window["frame"] = [128, 25, 1642, 981]
        process = Mock(pid=42)
        process.poll.return_value = None
        with tempfile.TemporaryDirectory() as folder, patch.object(w, "place") as place, patch.object(w.time, "sleep"):
            root = Path(folder)
            guard = w.align(root, process, d.NAMES)
            place.assert_called_once_with(root, self.window, self.window["frame"])
            self.assertEqual(guard(), w.POINTER)
            self.dolphin.isUrlOpen.assert_called_with((root / "files").as_uri())
            with patch.object(self.dolphin, "isUrlOpen", return_value=False), self.assertRaisesRegex(RuntimeError, "active"):
                guard()
            for path, flags in (("/frame", 1 << 25), ("/list", 0)):
                with patch.dict(self.flags, {path: flags}), self.assertRaisesRegex(RuntimeError, "active"):
                    guard()
            self.rows.pop()
            with self.assertRaisesRegex(RuntimeError, "active"):
                guard()
            self.broker.ListNames.assert_called_once()

    def test_only_a_vanished_peer_can_be_skipped_during_discovery(self):
        self.fixture_bus()

        class BusError(OSError):
            def get_dbus_name(self):
                return "org.freedesktop.DBus.Error." + str(self)

        lookup = self.broker.GetConnectionUnixProcessID
        lookup.side_effect = [BusError("NameHasNoOwner"), 42]
        self.assertEqual(probe.process_root(42).bus, ":1.7")
        self.assertNotIn(":1.3", probe._A11Y["pids"])
        for reason in ("NoReply", "AccessDenied", "Disconnected"):
            lookup.side_effect = BusError(reason)
            with self.subTest(reason=reason), self.assertRaisesRegex(NotImplementedError, reason):
                probe.process_root(42)

    def test_wrong_selection_blocks_placement(self):
        root = self.fixture_bus()
        self.flags["/row1"] = 1 << 23
        process = Mock(pid=42)
        process.poll.return_value = None
        with patch.object(w.time, "monotonic", side_effect=[0, 13]), patch.object(w, "place") as place, \
                self.assertRaisesRegex(RuntimeError, "first file selected"):
            w.align(root, process, d.NAMES)
        place.assert_not_called()

    def test_refuse_foreign_service_or_ambiguous_accessibility_peer(self):
        root = self.fixture_bus()
        self.service.GetConnectionUnixProcessID.return_value = 8
        with self.assertRaisesRegex(RuntimeError, "another process"):
            w.inspect_window(root, 42, d.NAMES)
        self.broker.ListNames.assert_not_called()
        self.service.GetConnectionUnixProcessID.return_value = 42
        for peers in ({":1.3": 8}, {":1.7": 42, ":1.8": 42}):
            with patch.dict(self.pids, peers, clear=True), self.assertRaisesRegex(RuntimeError, "one accessibility"):
                w.inspect_window(root, 42, d.NAMES)

    def test_refuse_foreign_rows_wrong_order_and_duplicate_lists(self):
        root = self.fixture_bus()
        self.rows[0] = (":1.3", "/row0")
        with self.assertRaisesRegex(RuntimeError, "another connection"):
            w.inspect_window(root, 42, d.NAMES)
        self.rows[0] = (":1.7", "/row0")
        self.rows.reverse()
        with self.assertRaisesRegex(RuntimeError, "ordered"):
            w.inspect_window(root, 42, d.NAMES)
        self.rows.reverse()
        self.children["/frame"] *= 2
        with self.assertRaisesRegex(RuntimeError, "ordered"):
            w.inspect_window(root, 42, d.NAMES)

    def test_align_from_actual_chrome(self):
        initial = dict(frame=[580, 224, 760, 578], content=[580, 252, 760, 550])
        self.assertEqual(w.aligned_frame(initial, [163, 48, 576, 472]), [128, 25, 1642, 981])
        self.assertEqual(w.global_rect(self.window, self.local), [291, 101, 1458, 875])

    def test_park_once_then_require_exact_hit(self):
        self.desktop["cursor"] = [960, 540]
        mouse = Mock()
        mouse.rel.side_effect = lambda x, y: self.desktop.update(cursor=[960 + x, 540 + y])
        with patch.object(w.time, "sleep"):
            w.park(mouse, self.guard)
        mouse.rel.assert_called_once_with(40, -75)
        self.assertEqual(self.guard(), [1000, 465])
        self.desktop["cursor"] = [999, 465]
        with self.assertRaisesRegex(RuntimeError, "left"):
            self.guard()

    def test_refuse_motion_from_outside_and_abort_on_drift(self):
        mouse = Mock()
        for pos in (None, [290, 540], [1000, 130], [1000, 976], [1718, 465]):
            self.desktop["cursor"] = pos
            with self.assertRaises(RuntimeError):
                w.park(mouse, self.guard)
        mouse.rel.assert_not_called()
        self.desktop["cursor"] = [960, 540]
        with patch.object(w.time, "sleep"), self.assertRaises(RuntimeError):
            w.park(mouse, self.guard)
        mouse.wheel.assert_not_called()

    def test_reject_wrong_process_window_focus_or_geometry(self):
        for change in (dict(pid=43), dict(id="other"), dict(focus=False), dict(minimized=True),
                       dict(surface_class="XWayland"), dict(content=[129, 53, 1642, 953]),
                       dict(wm_class="other"), dict(output=[0, 0, 960, 540])):
            with self.subTest(change=change), patch.dict(self.window, change), self.assertRaises(RuntimeError):
                self.guard()

    def test_stop_on_popup_even_with_focus_and_cursor_unchanged(self):
        self.desktop["windows"].append(dict(pid=8, minimized=False, stack=2, frame=[1718, 101, 202, 905]))
        def wheel(sign):
            self.desktop["windows"].append(dict(pid=42, normal=False, minimized=False, stack=3,
                                                frame=[990, 460, 50, 50]))
        events = []
        clock = Clock()
        with self.assertRaisesRegex(RuntimeError, "covers"):
            d.replay(wheel, self.guard, clock, clock.advance, events=events)
        self.assertEqual(len(events), 1)

    def test_one_pixel_of_header_or_status_bar_must_be_clear(self):
        popup = dict(pid=42, normal=False, minimized=False, stack=2)
        self.desktop["windows"].append(popup)
        for y in (101, 130, 976, 1005):
            popup["frame"] = [1717, y, 1, 1]
            with self.subTest(y=y), self.assertRaisesRegex(RuntimeError, "covers"):
                self.guard()
        for y in (100, 1006):
            popup["frame"] = [1717, y, 1, 1]
            self.assertEqual(self.guard(), w.POINTER)

    def test_content_must_include_status_bar_and_full_width(self):
        for width, height in ((1642, 923), (1642, 952), (1589, 953)):
            self.window["content"] = [128, 53, width, height]
            with self.assertRaisesRegex(RuntimeError, "content"):
                self.guard()

    def test_launch_isolates_state_and_cache_too(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(Path, "read_text", return_value="[General]"), \
                patch.object(w.subprocess, "Popen") as launch, \
                patch.dict(os.environ, XDG_STATE_HOME="/outside", XDG_CACHE_HOME="/outside"):
            root = Path(folder)
            w.launch(root, d.NAMES[0])
            env = launch.call_args.kwargs["env"]
            for name in ("config", "data", "state", "cache"):
                self.assertEqual(env[f"XDG_{name.upper()}_HOME"], str(root / name))
                self.assertTrue((root / name).is_dir())
            self.assertEqual(os.environ["XDG_STATE_HOME"], "/outside")

    def test_no_reuse_or_setting_changes_on_an_existing_desktop(self):
        with patch.object(w, "pod"), patch.object(w, "kwin_windows", return_value=self.desktop), \
                patch.object(d, "call") as call, self.assertRaisesRegex(ValueError, "fresh"):
            d.fresh()
        call.assert_not_called()

    def test_local_archive_is_read_back_before_launch(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(d, "call", side_effect=[
            {"available": True, "frames": "kde-screencast"}, {"metadata": {"observedRevision": "r"}},
            {}, {"document": {"archive": {"root": "elsewhere"}}}
        ]) as call, self.assertRaisesRegex(ValueError, "private"):
            (Path(folder) / "archive").mkdir(mode=0o700)
            d.local_session(Path(folder), configure=True)
        change = call.call_args_list[2].kwargs
        self.assertEqual(change["expectedRevision"], "r")
        self.assertEqual(change["patch"]["actions"]["scroll"]["destination"], "local")

    def test_fresh_uses_one_process_and_closes_it_on_failure(self):
        process = Mock(pid=123)
        process.poll.return_value = None
        guard = Mock()
        root = Path("/tmp/d28-example")
        with patch.object(w, "pod"), patch.object(w, "kwin_windows", return_value={"windows": []}), \
                patch.object(d, "prepare", return_value=root), patch.object(d, "local_session") as route, \
                patch.object(d, "verify_folder") as verify, patch.object(w, "launch", return_value=process) as launch, \
                patch.object(w, "align", return_value=guard) as align, patch("builtins.print"), \
                patch.object(d, "capture", side_effect=RuntimeError("lost focus")) as capture, \
                self.assertRaisesRegex(RuntimeError, "lost focus"):
            d.fresh()
        route.assert_called_once_with(root, configure=True)
        verify.assert_called_once_with(root)
        launch.assert_called_once_with(root, "0000 Test file.txt")
        align.assert_called_once_with(root, process, d.NAMES)
        capture.assert_called_once_with(root, "new", 123, guard=guard)
        process.terminate.assert_called_once()
        process.wait.assert_called_once_with(timeout=5)

    def test_terminate_timeout_kills_and_reaps_the_launched_process(self):
        process = Mock()
        process.poll.return_value = None
        process.wait.side_effect = [subprocess.TimeoutExpired("dolphin", 5), -9]
        with self.assertRaises(subprocess.TimeoutExpired):
            d.stop_dolphin(process)
        self.assertEqual(process.method_calls, [call.poll(), call.terminate(), call.wait(timeout=5),
                                                call.kill(), call.wait(timeout=5)])

    def test_no_input_with_service_account_mount(self):
        with patch.object(Path, "read_text", return_value="kubernetes"), \
                patch.object(Path, "is_file", return_value=True), patch.object(Path, "exists", return_value=True), \
                patch.object(w, "kwin_windows") as observe, self.assertRaisesRegex(ValueError, "tokenless"):
            d.fresh()
        observe.assert_not_called()


class Images(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # fc-match silently substitutes other fonts whose digits can spill into the suffix.
        path = subprocess.check_output(["fc-match", "-f", "%{file}", "Noto Sans"], text=True)
        font = ImageFont.truetype(path, 13)
        if font.getname()[0] != "Noto Sans":
            raise RuntimeError(f"Dolphin fixture requires Noto Sans (fonts-noto-core), got {path}")
        cls.page = Image.new("RGB", (1418, 10460), "#272b30")
        draw = ImageDraw.Draw(cls.page)
        for i in range(200):
            y = 30 + i * 52
            draw.rectangle((0, y, 1417, y + 51), fill="#141618" if i % 2 == 0 else "#1d1f22")
            draw.text((117, y + 26), f"{i:04d} Test file.txt", anchor="lm", font=font, fill="#f1f3f6")
        cls.start = cls.page.crop((0, 0, 1418, 905))
        cls.end = cls.page.crop((0, 9555, 1418, 10460))
        cls.reader = d.Reader(cls.start)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.out = Path(temp.name) / "used"
        self.out.mkdir()
        self.start.save(self.out / "start.png")
        self.end.save(self.out / "end.png")
        (self.out / "events.json").write_text(json.dumps([[t, sign, t] for t, sign in d.REPLAY]))
        (self.out / "timing.json").write_text('{"maxLateMs": 0}')

    def save(self, image, **changes):
        path = self.out / "saved.png"
        image.save(path, compress_level=1)
        view = dict(state="done", endReason="done", scrolledBy="user", truncated=False,
                    mismatched=0, orderUnsure=0, rect=d.RECT, driver="user",
                    endedLost=False, reachedEnd=False, result={"sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
        view.update(changes)
        (self.out / "inspect.json").write_text(json.dumps(view))

    def test_complete(self):
        self.save(self.page)
        self.assertEqual(d.check(self.out)["problems"], [])

    def test_uncertain_order_fails_even_with_complete_image(self):
        self.save(self.page, orderUnsure=1)
        result = d.check(self.out)
        self.assertEqual(result["problems"], ["orderUnsure"])
        self.assertEqual(result["orderUnsure"], 1)

    def test_missing_order_or_null_result_is_unusable(self):
        self.save(self.start)
        path = self.out / "inspect.json"
        view = json.loads(path.read_text())
        del view["orderUnsure"]
        for row in (view, dict(view, orderUnsure=False), dict(view, orderUnsure=0, result=None)):
            path.write_text(json.dumps(row))
            with patch("sys.argv", ["fixture", "check", str(self.out)]), \
                    patch("sys.stderr", new_callable=io.StringIO) as log, self.assertRaises(SystemExit) as exit_status:
                d.main()
            self.assertEqual(exit_status.exception.code, 2)
            self.assertIn("Unusable run", log.getvalue())

    def test_selected_start(self):
        other = self.out.with_name("new")
        self.out.rename(other)
        image = self.start.copy()
        image.paste("#22475b", (250, 30, 1100, 82))
        image.save(other / "start.png")
        d.check_start(other)

    def test_missing_digit_or_suffix(self):
        row = self.page.crop((0, 82, 1418, 134))
        for left, right in [(139, 148), (148, 230)]:
            damaged = row.copy()
            damaged.paste("#1d1f22", (left, 0, right, 52))
            self.assertIsNone(self.reader.read(d.label(damaged, 0)))

    def test_prefix_warns_but_still_fails(self):
        self.save(self.page.crop((0, 0, 1418, 996)), endReason="lost_track", endedLost=True, truncated=True)
        result = d.check(self.out)
        self.assertEqual(result["prefix"], 18)
        self.assertIn("names", result["problems"])
        self.assertIn("height", result["problems"])

    def test_no_terminal_proof(self):
        self.start.save(self.out / "end.png")
        with self.assertRaisesRegex(ValueError, "terminal"):
            d.check(self.out)

    def test_wrong_start(self):
        other = self.out.with_name("new")
        self.out.rename(other)
        with self.assertRaisesRegex(ValueError, "selection"):
            d.check(other)

    def test_filename_damage_and_wrong_joins(self):
        # Same height, same final file. Duplicate, wrong hundred, swap, extra line and a one-pixel seam.
        for source, offset in ((29, 0), (143, 0), (44, 0), (43, 15), (43, 1)):
            with self.subTest(source=source, offset=offset):
                y = 30 + 52 * source
                row = self.page.crop((0, y, 1418, y + 52))
                target = self.page.crop((0, 30 + 52 * 43, 1418, 30 + 52 * 44))
                if offset == 15:
                    row = row.crop((0, 18, 1418, 34))
                    offset += 18
                target.paste(row, (0, offset))
                self.assertNotEqual(self.reader.names(target, 0, 1), ["0043 Test file.txt"])

    def test_full_height_repeat(self):
        page = self.page.copy()
        page.paste(page.crop((0, 30, 1418, 30 + 14 * 52)), (0, 30 + 14 * 52))
        self.save(page)
        result = d.check(self.out)
        self.assertEqual(result["prefix"], 14)
        self.assertEqual(result["problems"], ["names"])

    def test_extra_pixel_and_wrong_driver(self):
        self.save(self.page.crop((0, 0, 1418, 10461)), scrolledBy="putgd")
        self.assertEqual(d.check(self.out)["problems"], ["scrolledBy", "height"])

    def test_wrong_file(self):
        self.save(self.start, result={"sha256": "0" * 64})
        with self.assertRaisesRegex(ValueError, "scroll.inspect"):
            d.check(self.out)

    def test_history_skips_stale_copy_even_with_matching_checksum(self):
        self.save(self.start)
        path = self.out.parent / "archive/images/scroll.png"
        path.parent.mkdir(parents=True)
        (self.out / "saved.png").rename(path)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        record = {"sha256": digest, "operationId": "own", "uploadStatus": "local_only",
                  "local": {"status": "saved", "path": str(path)}}
        with patch.object(d, "call", return_value={"records": [record]}), \
                patch.object(d.time, "monotonic", side_effect=[0, 1, 26]), patch.object(d.time, "sleep"):
            with self.assertRaisesRegex(RuntimeError, "no new local file"):
                d.saved(self.out, digest, path.stat().st_mtime_ns + 1, "own")

    def test_history_requires_the_same_private_archive(self):
        path = self.out.parent / "other.png"
        self.start.save(path)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        record = {"sha256": digest, "operationId": "own", "uploadStatus": "local_only",
                  "local": {"status": "saved", "path": str(path)}}
        with patch.object(d, "call", return_value={"records": [record]}):
            with self.assertRaisesRegex(ValueError, "private"):
                d.saved(self.out, digest, 0, "own")
            actual = self.out.parent / "archive/images/scroll.png"
            actual.parent.mkdir(parents=True)
            actual.symlink_to(path)
            record["local"]["path"] = str(actual)
            with self.assertRaisesRegex(ValueError, "private"):
                d.saved(self.out, digest, 0, "own")
            actual.unlink()
            path.rename(actual)
            d.saved(self.out, digest, 0, "own")
            self.assertEqual((self.out / "saved.png").read_bytes(), actual.read_bytes())

    def test_no_credit_for_other_operations_or_uploads(self):
        self.save(self.start)
        path = self.out / "saved.png"
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        row = dict(sha256=digest, local={"status": "saved", "path": str(path)})
        records = [dict(row, operationId="other", uploadStatus="local_only"),
                   dict(row, operationId="own", uploadStatus="uploaded")]
        with patch.object(d, "call", return_value={"records": records}), \
                patch.object(d.time, "monotonic", side_effect=[0, 1, 26]), patch.object(d.time, "sleep"):
            with self.assertRaisesRegex(RuntimeError, "no new local file"):
                d.saved(self.out, digest, 0, "own")

    def test_bad_trace_cannot_pass_with_a_complete_png(self):
        self.save(self.page)
        path = self.out / "events.json"
        events = json.loads(path.read_text())
        events[7][1] = -1
        path.write_text(json.dumps(events))
        with self.assertRaisesRegex(ValueError, "pulses"):
            d.check(self.out)

    def test_late_and_irregular_dispatches_invalidate_complete_image(self):
        self.save(self.page)
        for delay, reported, reason in ((.025, 25, "dispatch"), (.017, 17, "interval"),
                                        (-.001, 0, "dispatch"), (.010, 0, "timing")):
            events = [[t, sign, t] for t, sign in d.REPLAY]
            events[8][2] += delay
            (self.out / "events.json").write_text(json.dumps(events))
            (self.out / "timing.json").write_text(json.dumps({"maxLateMs": reported}))
            with self.subTest(delay=delay), self.assertRaisesRegex(ValueError, reason):
                d.check(self.out)

    def test_reject_slow_stepping_even_with_matching_summary(self):
        self.save(self.page)
        events = [[t, sign, t + i * .1] for i, (t, sign) in enumerate(d.REPLAY)]
        (self.out / "events.json").write_text(json.dumps(events))
        (self.out / "timing.json").write_text('{"maxLateMs": 7600}')
        with patch("sys.argv", ["fixture", "check", str(self.out)]), \
                patch("sys.stderr", new_callable=io.StringIO) as log, self.assertRaises(SystemExit) as exit_status:
            d.main()
        self.assertEqual(exit_status.exception.code, 2)
        self.assertIn("Unusable run", log.getvalue())

    def test_invalid_dispatch_or_timing_cannot_count_as_zero(self):
        path = self.out / "events.json"
        events = json.loads(path.read_text())
        for invalid in (None, False, "0", float("nan"), float("inf"), events[1][2]):
            events[0][2] = invalid
            path.write_text(json.dumps(events))
            with self.subTest(sent=invalid), self.assertRaisesRegex(ValueError, "dispatch"):
                d.check_replay(self.out)
        events[0][2] = 0
        path.write_text(json.dumps(events))
        for invalid in ({}, None, {"maxLateMs": False}, {"maxLateMs": float("nan")}):
            (self.out / "timing.json").write_text(json.dumps(invalid))
            with self.subTest(timing=invalid), self.assertRaisesRegex(ValueError, "timing"):
                d.check_replay(self.out)

    def test_recorded_dispatches_round_trip_with_guard_overhead(self):
        clock = Clock()
        events = []
        late = d.replay(lambda sign: clock.advance(.012), lambda: clock.advance(.012345678),
                        clock, clock.advance, events=events)
        self.assertEqual(late, 12.346)
        (self.out / "events.json").write_text(json.dumps(events))
        (self.out / "timing.json").write_text(json.dumps({"maxLateMs": late}))
        d.check_replay(self.out)
