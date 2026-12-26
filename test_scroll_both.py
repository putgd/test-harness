"""Offline comparisons. Synthetic History and KWin observations only."""
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

from PIL import Image

import map_export
import suite_plan
from tools.lab import dolphin_scroll as d
from tools.lab.map_suite import results
from tools.lab.surface_driver import run, probe
from tools.lab.surface_driver.api import RecipeBlocked, RecipeFailed
from tools.lab.surface_driver.context import DriverContext
from tools.lab.surface_driver.fixtures import scroll_trial as trial
from tools.lab.surface_driver.fixtures.scroll import Scroll
from tools.lab.surface_driver.receipts import Evidence
from tools.lab.surface_driver.recipes import scroll_dolphin as dolphin, scroll_pane as pane
from tools.lab.surface_map import automated


class Admission(unittest.TestCase):
    def test_private_kubuntu_only(self):
        names = set(dolphin.TRIALS)
        self.assertEqual(names, {"scroll_dolphin.numbered", "scroll_dolphin.varied_sizes"})
        self.assertTrue(names.isdisjoint(automated.claims()))
        self.assertTrue(names.isdisjoint(r.name for r in run.discover("*")))
        for selection in ("scroll_dolphin.*", ",".join(names), "scroll_dolphin.numbered,scroll_pane.chrome"):
            with self.assertRaises(RecipeBlocked):
                run.discover(selection)
        for profile in pane.PROFILES:
            rows = [r for r in suite_plan.inventory(profile)["recipes"] if r["id"] in names]
            self.assertEqual(len(rows), 2 if profile == dolphin.PROFILE else 0)
            self.assertTrue(names.isdisjoint(suite_plan._pool(profile)))
            for row in rows:
                self.assertEqual((row["category"], row["destinations"], row["needs"]), ("local", ["local"], ["scroll"]))
                self.assertFalse(row["checks"] or row["interactions"])
                recipe, = suite_plan.suite.choose(row["id"], profile)
                self.assertIs(recipe, dolphin.TRIALS[row["id"]])
                with self.assertRaises(ValueError):
                    run.validate_recipes([replace(recipe, needs=())])

    def test_private_even_after_failure_on_published_package(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (root / "run.json").write_text(json.dumps(dict(tag="v26.1225.11794-nightly", red=False)))
        for outcome in ("passed", "failed", "couldnt-run"):
            for name in dolphin.TRIALS:
                (root / "results.json").write_text(json.dumps(dict(results=[dict(recipe=name, result=outcome)])))
                self.assertEqual(list(results.rows(root)), [])
                self.assertIsNone(map_export.export([root], root / "public"))
                self.assertTrue(results.private_trial([], [dict(name=name)]))

    def test_control_cannot_substitute_for_numbered(self):
        root = d.prepare(varied=True)
        self.addCleanup(shutil.rmtree, root)
        d.verify_folder(root, varied=True)
        sizes = {(root / "files" / name).stat().st_size for name in d.NAMES}
        self.assertEqual((len(sizes), min(sizes), max(sizes)), (200, 1229, 122880))
        with self.assertRaises(ValueError):
            d.verify_folder(root)

    def test_no_desktop_probe_for_wrong_job(self):
        ctx = Mock(host="container", placement="native", destination="local", desktop=dolphin.PROFILE,
                   recipe=dolphin.TRIALS["scroll_dolphin.numbered"], red=False, profile={})
        ctx.target.physical.config = dict(transport="local", host="127.0.0.1", vnc_port=5900)
        settings = dict(profile=ctx.desktop, recipes=ctx.recipe.name, red=False)
        with patch.object(dolphin.desktop_lock, "in_container", return_value=True), patch.object(dolphin.window, "pod"), \
                patch.object(dolphin.window, "kwin_windows") as observe, patch.object(os, "getuid", return_value=1000), \
                patch.object(os, "geteuid", return_value=1000), patch("os.path.lexists", return_value=False), \
                patch.object(Path, "read_text") as read, patch.object(trial, "check_profile"):
            read.return_value = json.dumps(settings)
            trial.admit(ctx, dolphin.TRIALS)
            for key, bad in (("host", "f44"), ("placement", "guest"), ("destination", "s3"), ("desktop", "other")):
                with patch.object(ctx, key, bad), self.assertRaises(RecipeBlocked):
                    dolphin.numbered(ctx)
            for change in (dict(red=True), dict(profile="other"), dict(recipes="scroll_pane.chrome"),
                           dict(recipes=ctx.recipe.name + ",scroll.by_itself"),
                           dict(recipes=",".join(dolphin.TRIALS))):
                read.return_value = json.dumps(settings | change)
                with self.assertRaises(RecipeBlocked):
                    dolphin.numbered(ctx)
            observe.assert_not_called()


class Browser(unittest.TestCase):
    def test_exact_window_and_unobscured_selection(self):
        s = Mock(windows=[{"pid": 42, "start": "87"}])
        screen = [0, 0, 1920, 1080]
        w = dict(pid=42, id="mine", stack=2, focus=True, normal=True, minimized=False, content=screen,
                 output=screen, frame=screen, surface_class="KWin::XdgToplevelWindow")
        with patch.object(Path, "read_text", return_value="42 (chrome) S " + "0 " * 18 + "87"), \
                patch.object(probe, "kwin_windows", return_value={"windows": [w]}) as snapshot:
            self.assertEqual(pane.kiosk(s), "mine")
            for change in (dict(id="other"), dict(focus=False), dict(minimized=True), dict(pid=41),
                           dict(content=[0, 1, 1920, 1080]), dict(surface_class="XWayland")):
                with patch.dict(w, change), self.assertRaises(RecipeBlocked):
                    pane.kiosk(s, "mine")
            popup = dict(w, id="popup", normal=False, stack=3, frame=[1739, 1005, 20, 20], wm_class="fake")
            snapshot.return_value["windows"].append(popup)
            with self.assertRaises(RecipeBlocked):
                pane.kiosk(s, "mine", running=True)
            popup["stack"] = 1
            self.assertEqual(pane.kiosk(s, "mine"), "mine")
            s.windows[0]["start"] = "88"
            with self.assertRaises(RecipeBlocked):
                pane.kiosk(s)

    def test_cancel_only_owned_capture_before_start_or_on_lost_focus(self):
        for before in (True, False):
            s = Mock(id="capture", view=dict(state="ready"), rect=pane.PANE)
            s.begin.return_value = dict(state="ready", rect=s.rect, driver="putgd")
            s.by_itself.side_effect = lambda guard: guard()
            checks = ["mine"] * (1 if before else 2) + [RecipeBlocked("lost focus")]
            with patch.object(pane, "kiosk", side_effect=checks), self.assertRaisesRegex(RecipeBlocked, "lost focus"):
                pane.automatic(s, "mine")
            methods = ["scroll.cancel"] if before else ["scroll.start", "scroll.cancel"]
            self.assertEqual(s.ctx.call.call_args_list, [call(method, {"id": "capture"}) for method in methods])


class Saved(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        ctx = self.ctx = DriverContext.__new__(DriverContext)
        ctx.out = self.root / "recipe"
        ctx.recipe = dolphin.TRIALS["scroll_dolphin.numbered"]
        ctx.environment = dict(comparison=dict(theme="dark", frames=[], steps=[]))
        ctx.evidence = Evidence(ctx.out)
        ctx.frames, ctx.notes, ctx.proved, ctx.broken, ctx.red = [], [], [], False, False
        ctx.call = Mock(side_effect=self.reply)
        ctx.wait = lambda predicate, what, timeout: predicate() or ctx.expect(False, what)
        s = self.s = Scroll(SimpleNamespace(ctx=ctx, root=str(self.root)))
        s.lines = lambda *words: []
        s.spec = dict(zip(("left", "top", "width", "height"), d.RECT))
        s.id = "own"
        folder = self.root / "out" / "images"
        folder.mkdir(parents=True)
        self.path = folder / "capture.png"
        Image.new("RGB", (25, 45), "#123456").save(self.path)
        sha = hashlib.sha256(self.path.read_bytes()).hexdigest()
        s.view = dict(id=s.id, operationId=s.id, result=dict(id=s.id, sha256=sha))
        self.record = dict(operationId=s.id, sha256=sha, uploadStatus="local_only",
                           local=dict(path=str(self.path), status="saved"))
        self.enterContext(patch.object(trial, "check_profile"))
        self.archive = dict(root=str(folder.parent), keepUploads=True,
                            folders=dict.fromkeys(("images", "videos", "text", "other")))

    def reply(self, method, params=None):
        if method == "settings.get":
            return dict(document=dict(archive=self.archive, actions={"scroll": dict(destination="local")},
                                      preferences={"appearance": {"theme": "dark"}}))
        if method == "history.list":
            return dict(records=[self.record])
        if method == "ui.viewState":
            return dict(state="stopped")
        raise AssertionError(method)

    def test_optional_nested_id_must_match_when_present(self):
        with patch.dict(self.s.view["result"], id="other"), self.assertRaises(RecipeFailed):
            trial.saved(self.s)
        self.s.view["result"].pop("id")
        trial.saved(self.s)

    def test_wrong_operation_state_bytes_or_age(self):
        for value in (dict(operationId="earlier"), dict(uploadStatus="uploaded"), dict(sha256="0" * 64)):
            with patch.dict(self.record, value), self.assertRaises(RecipeFailed):
                trial.saved(self.s)
        with patch.dict(self.s.view, operationId="other"), self.assertRaises(RecipeFailed):
            trial.saved(self.s)
        with patch.object(self.s, "asked", self.path.stat().st_mtime + 1), self.assertRaises(RecipeBlocked):
            trial.saved(self.s)
        self.path.write_bytes(b"bad")
        with self.assertRaises(RecipeFailed):
            trial.saved(self.s)
        self.assertFalse(self.ctx.frames)

    def test_unowned_archive_and_linked_image(self):
        with patch.dict(self.archive, root="/tmp"), self.assertRaises(RecipeBlocked):
            trial.saved(self.s)
        other = self.path.rename(self.root / "foreign.png")
        self.path.symlink_to(other)
        with self.assertRaises(RecipeBlocked):
            trial.saved(self.s)
        self.path.unlink()
        os.link(other, self.path)
        with self.assertRaises(RecipeBlocked):
            trial.saved(self.s)

    def test_miss_and_pass_same_audited_assertion_and_saved_frame(self):
        s, ctx = self.s, self.ctx
        for name in ("before", "start", "end"):
            s.keep(name, Image.new("RGB", (10, 10), "red"))
        trial.saved(s)
        comparison = ctx.environment["comparison"]
        path = f"frames/{ctx.recipe.name}/03-saved.png"
        digest = hashlib.sha256((ctx.out / path).read_bytes()).hexdigest()
        self.assertEqual(comparison["frames"][-1], dict(path=path, sha256=digest, theme="dark", source="settings"))
        with self.assertRaisesRegex(RecipeFailed, "lost_track"):
            trial.verdict(s, "complete list", ["lost_track"])
        trial.verdict(s, "complete list", [])
        missed, shown = comparison["steps"]
        self.assertEqual(missed, dict(shown, result="missed"))
        self.assertEqual((shown["result"], shown["path"]), ("shown", path))

    def test_guarded_manual_run_keeps_a_warned_prefix_as_a_failure(self):
        s, ctx = self.s, self.ctx
        s.keep("before", Image.new("RGB", (10, 10), "blue"))
        Image.new("RGB", (1418, 1997), "#232730").save(self.path)
        self.record["sha256"] = s.view["result"]["sha256"] = hashlib.sha256(self.path.read_bytes()).hexdigest()
        view = dict(s.view, state="done", driver="user", scrolledBy="user", rect=d.RECT,
                    endReason="lost_track", endedLost=True, reachedEnd=False, truncated=True,
                    note="incomplete", framesSkipped=471, mismatched=0, orderUnsure=0)
        replies = {"scroll.prepare": dict(id=s.id, state="ready", driver="user", rect=d.RECT),
                   "scroll.start": dict(state="capturing", driver="user"), "scroll.stop": {}, "scroll.inspect": view}
        ctx.call.side_effect = lambda method, params=None: replies[method] if method in replies else self.reply(method, params)
        reader = Mock()
        reader.names.side_effect = [d.NAMES[-16:], d.NAMES[:37]]
        clock = [0.]
        replay = d.replay
        def pulses(wheel, guard, events, stage_probe):
            self.assertTrue(stage_probe)
            return replay(wheel, guard, lambda: clock[0], lambda n: clock.__setitem__(0, clock[0] + n),
                          events=events, stage_probe=stage_probe)
        def screen(path):
            Image.new("RGB", (1418, 905), "green").save(path)

        guard = Mock(side_effect=lambda before_read=None: before_read() if before_read else None)
        s.lines = Mock(side_effect=RecipeBlocked("log unavailable"))
        with patch.object(d, "screen", side_effect=screen), patch.object(d, "check_start", return_value=reader), \
                patch.object(d, "replay", side_effect=pulses), patch.object(s, "asks"), \
                patch.object(dolphin.window, "park"), patch("tools.lab.desktop_input.Plasma") as mouse, \
                self.assertRaisesRegex(RecipeFailed, "37/200 prefix.*lost_track"):
            dolphin.play(s, d, self.root, guard)
        self.assertEqual(mouse.return_value.wheel.call_args_list, [call(direction) for _, direction in d.REPLAY])
        self.assertEqual(guard.call_count, 80)
        mouse.return_value.close.assert_called_once()
        self.assertEqual([c for c in ctx.call.call_args_list if c.args[0].startswith("scroll.")],
                         [call("scroll.prepare", dict(rect=d.RECT, driver="user", maxHeight=20000)),
                          call("scroll.start", {"id": "own"}), call("scroll.stop", {"id": "own"}),
                          call("scroll.inspect", {"id": "own"})])
        self.assertEqual([frame.label for frame in ctx.frames], ["before", "start", "end", "saved"])
        step, = ctx.environment["comparison"]["steps"]
        self.assertEqual((step["result"], step["path"]), ("missed", ctx.frames[-1].path))
