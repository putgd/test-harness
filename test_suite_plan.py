"""Read registry metadata only. No recipe, check, browser or desktop starts here."""
from contextlib import redirect_stdout
from dataclasses import replace
from io import StringIO
import json
import math
import unittest
from unittest.mock import patch

import suite_plan as planner
from tools.lab.surface_driver import run
from tools.lab.surface_map import automated


MINT = 'mint-cinnamon-x11'
WAYLAND = 'ubuntu-gnome-wayland'


class SuitePlanTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.report = planner.inventory(MINT)
        cls.recipes = {r['id']: r for r in cls.report['recipes']}
        cls.local = {name for name, row in cls.recipes.items() if row['category'] == 'local'}

    def test_inventory_matches_the_registries(self):
        self.assertEqual(set(self.recipes), {r.name for r in run.discover('*')})
        checks = {r['id']: r for r in self.report['map_suite']}
        self.assertEqual(set(checks), {name for name, _ in automated.of_the_guests()} | {'update.feeds-agree'})
        self.assertEqual(checks['proton.sharing']['category'], 'gated')
        self.assertEqual(checks['update.feeds-agree']['category'], 'gated')
        self.assertEqual(checks['lifecycle.login']['category'], 'unported')
        actions = {row['id']: row for row in self.report['interactions']}
        self.assertEqual(set(actions), {i['id'] for i in automated.read('model.json')['interactions']})
        self.assertIn('proton.sharing', actions['destinations.proton-sharing']['recipes'])
        self.assertNotEqual('local', actions['destinations.proton-connect']['category'])
        for section in ('recipes', 'map_suite', 'interactions'):
            rows = self.report[section]
            self.assertEqual(len(rows), len({r['id'] for r in rows}))
            self.assertTrue(all(r['reason'] for r in rows))
            self.assertEqual(len(rows), sum(self.report['counts'][section].values()))
        for row in actions.values():
            self.assertEqual(row['category'] == 'local', bool(self.local.intersection(row['recipes'])), row['id'])

    def test_exclusions_and_normal_mode(self):
        self.assertIn('settings_folders.config_file', self.local)
        self.assertNotIn('outcomes.idle_memory', self.local)
        self.assertIn('outcomes.region_upload', self.local)
        self.assertIn('editor.undo', self.local)  # has a separate red callback
        self.assertEqual('physical', self.recipes['monitors.capture_monitor']['category'])
        for name in ('core_demo.text_tool', 'events.update_links', 'tray.locked_session',
                     'history.blocked_cli_launcher_background', 'links.history_copy_link',
                     'scroll.real_pages', 'outcomes_live.s3_region_upload', 'text.redact_runaway',
                     'update_buttons.open_updater', 'upload_limit.upload_limit', 'recording_long.whole_screen'):
            self.assertIn(name, self.recipes)
            self.assertNotIn(name, self.local)
        for name in self.local:
            self.assertEqual(['local'], self.recipes[name]['destinations'])
            self.assertTrue(0 < self.recipes[name]['timeout'] <= planner.MAX_SECONDS)

    def test_new_or_unbounded_checks_fail_closed(self):
        ordinary = run.discover('editor.undo')[0]
        for timeout in (0, -1, None, math.inf, math.nan, planner.MAX_SECONDS + 1):
            self.assertEqual('unsafe', planner.classify(replace(ordinary, timeout=timeout), MINT)[0])
        for name in ('editor.red_run', 'editor.adversarial', 'editor.dev', 'editor.*', 'other.check'):
            with patch.object(type(ordinary), 'name', name):
                self.assertNotEqual('local', planner.classify(ordinary, MINT)[0])
        for need in ('live-upload', 'release', 'external-write', 'open-wallet'):
            self.assertNotEqual('local', planner.classify(replace(ordinary, needs=(need,)), MINT)[0])
        mixed = replace(ordinary, destinations=('local', 's3'))
        self.assertEqual('gated', planner.classify(mixed, MINT)[0])

    def test_profiles_and_filters(self):
        self.assertIn('scroll.esc', self.local)
        for name in ('scroll.esc', 'selectors.bar_drag', 'selectors.selector_is_a_layer'):
            self.assertNotEqual('local', planner._classified(WAYLAND)[name][0])
        for desktop in planner.desktops():
            batch = planner.plan(desktop, 'PR', 'build')
            self.assertTrue(batch, desktop)
            self.assertFalse(any(planner.suite.parked(name, desktop, 'container') for name in batch))
        for bad in ('mint', '../mint', '', 'control-names'):
            with self.assertRaises(ValueError):
                planner.plan(bad, 'pr', '1')
        for bad in ('dev', 'red', 'adversarial', '*'):
            with self.assertRaises(ValueError):
                planner.plan(MINT, bad, '1')

    def test_rotation_is_bounded_repeatable_and_complete(self):
        self.assertEqual(set(planner.LIMITS), {'pr', 'commit', 'nightly', 'weekly', 'stable'})
        for tier, limit in planner.LIMITS.items():
            if tier == 'nightly':
                self.assertLessEqual(len(self.local), limit * 14)
            first = planner.plan(MINT, tier, 'abc')
            self.assertEqual(first, planner.plan(MINT, tier, 'abc'))
            self.assertEqual(min(limit, len(self.local)), len(set(first)))
            self.assertLessEqual(set(first), self.local)
            seen = []
            for seed in range(math.ceil(len(self.local) / limit)):
                batch = planner.plan(MINT, tier, str(seed))
                self.assertLessEqual(len(batch), limit)
                seen.extend(batch)
            self.assertCountEqual(seen[:len(self.local)], self.local)

    def test_json_cli(self):
        out = StringIO()
        with redirect_stdout(out):
            planner.main(['--desktop', MINT, '--tier', 'PR', '--seed', '007'])
        report = json.loads(out.getvalue())
        self.assertEqual(report['plan'], planner.plan(MINT, 'pr', '007'))
        self.assertEqual(report['seed'], '007')


if __name__ == '__main__':
    unittest.main()
