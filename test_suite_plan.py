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
        for name in ('update_browser.update_links', 'update_browser.update_notification'):
            self.assertEqual('gated', self.recipes[name]['category'])
        for name in ('core_demo.text_tool', 'tray.locked_session',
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

    def test_reviewed_recipes_in_mixed_lanes(self):
        expected = {
            'history_links': {'forget_key'},
            'menu_shortcut': {'closes_tray_menu'},
            'scroll_inside': {'no_room'},
            'settings_effects': {
                'archive_root', 'capture_after_upload', 'capture_keep_copies', 'capture_link_format',
                'capture_region_mode', 'category_folders', 'notifications', 'package_close',
                'package_contents', 'package_create', 'package_upload', 'recent_limit',
                'shortcut_backspace', 'shortcut_clear', 'shortcut_escape', 'shortcut_recording',
            },
            'settings_folders': {'config_file', 'saved_package'},
            'shell_window': set(),
            'tray_rows': {'capture_delay', 'capture_monitor', 'edit_sources', 'recording_status', 'repeat_region'},
        }
        for lane, actions in expected.items():
            self.assertEqual({lane + '.' + action for action in actions},
                             {name for name in self.local if name.startswith(lane + '.')}, lane)
        for name in ('settings_effects.shortcut_chord', 'settings_effects.launch_at_login',
                     'settings_effects.package_names', 'settings_effects.package_save',
                     'recording_sound.microphone', 'recording_sound.cancel_export',
                     'recording_long.whole_monitor', 'tray_rows.tooltip', 'tray_rows.attention'):
            self.assertEqual('unsafe', self.recipes[name]['category'], name)
        for name in ('settings_effects.update_toggle', 'tray_rows.update_row'):
            self.assertEqual('gated', self.recipes[name]['category'], name)
        actions = {row['id'] for row in self.report['interactions'] if row['category'] == 'local'}
        self.assertLessEqual({'capture.archive-root', 'diagnostics.upload', 'diagnostics.show-in-folder',
                              'tray.menu-capture-delay', 'shortcut.closes-tray-menu', 'scrollbar.inside'}, actions)

    def test_tray_actions_do_not_admit_the_two_screen_check(self):
        menus = self.recipes['monitors.menus']
        self.assertEqual('physical', menus['category'])
        self.assertIn('two.menus', menus['checks'])
        for name in ('tray_rows.capture_monitor', 'tray_rows.capture_delay', 'tray_rows.repeat_region'):
            row = self.recipes[name]
            self.assertTrue(set(row['interactions']).intersection(menus['interactions']))
            self.assertNotIn('two.menus', row['checks'])

    def test_container_driver_selects_only_the_requested_recipes(self):
        for desktop, package in ((MINT, 'deb'), ('omarchy-hyprland-wayland', 'appimage')):
            reviewed = set(planner._pool(desktop)).intersection(planner.LOCAL_RECIPES)
            with patch.object(planner.suite.desktop_lock, 'in_container', return_value=True):
                chosen = planner.suite.choose(','.join(sorted(reviewed)), desktop, package=package)
            self.assertCountEqual([r.name for r in chosen], reviewed)

    def test_exact_ids_still_require_reviewed_fixtures_and_driver_eligibility(self):
        recipe, = run.discover('settings_effects.package_upload')
        self.assertEqual(('diagnostics-upload',), recipe.needs)
        for need in ('new-fixture', 'open-wallet', 'external-write', 'live-upload', 'two-monitors'):
            changed = replace(recipe, needs=recipe.needs + (need,))
            self.assertNotEqual('local', planner.classify(changed, MINT)[0], need)
        for changed in (replace(recipe, needs=()), replace(recipe, destinations=('local', 's3')),
                        replace(recipe, timeout=planner.MAX_SECONDS + 1)):
            self.assertNotEqual('local', planner.classify(changed, MINT)[0])
        with patch.object(type(recipe), 'name', 'settings_effects.new_check'):
            self.assertEqual('unported', planner.classify(recipe, MINT)[0])
        with patch.object(planner.suite, 'parked', return_value='under repair') as parked:
            self.assertEqual(('gated', 'under repair'), planner.classify(recipe, MINT))
            parked.assert_called_once_with(recipe.name, MINT, 'container')
        with patch.object(recipe.function, 'made_for', lambda *_: False, create=True):
            self.assertEqual('gated', planner.classify(recipe, MINT)[0])

    def test_profiles_and_filters(self):
        self.assertIn('scroll.esc', self.local)
        for name in ('scroll.esc', 'selectors.bar_drag', 'selectors.selector_is_a_layer'):
            self.assertNotEqual('local', planner._classified(WAYLAND)[name][0])
        for desktop in planner.desktops():
            pool = set(planner._pool(desktop))
            self.assertLessEqual(len(pool), planner.LIMITS['nightly'] * 14, desktop)
            recordings = {'hyprland.record_region', 'hyprland.record_window'}
            self.assertEqual({name for name in pool if name.startswith('hyprland.')},
                             recordings if '-hyprland-' in desktop else set(), desktop)
            self.assertEqual('physical', planner._classified(desktop)['hyprland.rotated_monitor'][0])
            self.assertTrue(pool.isdisjoint({'monitors.menus', 'settings_effects.unlock_at_startup',
                                             'history_links.unlock_for_a_link', 'shell_window.drop_image'}))
            for name in pool:
                self.assertFalse(planner.suite.parked(name, desktop, 'container'), (desktop, name))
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
