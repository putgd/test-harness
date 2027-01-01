"""Read registry metadata only. No recipe, check, browser or desktop starts here."""
import ast
from contextlib import redirect_stdout
from dataclasses import replace
from io import StringIO
import json
import math
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import suite_plan as planner
from tools.lab.surface_driver import run
from tools.lab.surface_map import automated, evidence_results, proven


MINT = 'mint-cinnamon-x11'
WAYLAND = 'ubuntu-gnome-wayland'
NIGHTLY_ROTATION_NIGHTS = 18


class LegacyGuestClaimsTests(unittest.TestCase):
    def test_map_without_guest_sources_matches_every_original_declaration(self):
        # Keep the old reader here until the guest implementations are retired.
        declared = []
        for path in sorted((automated.HERE.parent / 'map_suite/checks').glob('*.py')):
            for node in ast.parse(path.read_text(encoding='utf-8')).body:
                for call in getattr(node, 'decorator_list', ()):
                    if getattr(getattr(call, 'func', None), 'id', None) == 'guest_check':
                        actions = next((ast.literal_eval(k.value) for k in call.keywords if k.arg == 'interactions'), ())
                        declared.append((ast.literal_eval(call.args[0]), actions))
        self.assertEqual(len(dict(declared)), 39)
        # The code of these three is gone. The map still shows their old results.
        removed = {'proton.folder', 'proton.sharing', 'proton.history-link'}
        kept = list(automated.of_the_guests())
        self.assertEqual({name for name, _ in kept} - set(dict(declared)), removed)
        original = automated.claims()
        with tempfile.TemporaryDirectory() as folder:
            here = Path(folder) / 'surface_map'
            here.symlink_to(automated.HERE, target_is_directory=True)
            with patch.object(automated, 'HERE', here):
                self.assertEqual(list(automated.of_the_guests()), kept)
                self.assertEqual([row for row in kept if row[0] not in removed], declared)
                self.assertEqual(automated.claims(), original)

    def test_guest_pass_keeps_only_actions_both_claimed_and_proven(self):
        row = dict(recipe='update.appimage-in-app', desktop=MINT, package='appimage', placement='guest',
                   scale=125, result='passed',
                   interactions=['settings.update-install', 'settings.update-restart', 'settings.update-links'],
                   proof=[dict(name='settings.update-install'), dict(name='settings.update-links')])
        claims, required = automated.claims(), proven.required()
        self.assertEqual(evidence_results.still_claimed(row, claims, required),
                         dict(row, interactions=['settings.update-install']))
        self.assertIsNone(evidence_results.still_claimed(dict(row, recipe='unknown.recipe'), claims, required))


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
        self.assertTrue(all(row['category'] in ('unported', 'gated') for row in checks.values()))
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
        for name in ('core_demo.text_tool', 'tray.locked_session', 'links.history_copy_link',
                     'scroll.real_pages', 'outcomes_live.s3_region_upload', 'text.redact_runaway',
                     'update_buttons.open_updater', 'upload_limit.upload_limit', 'recording_long.whole_screen'):
            self.assertIn(name, self.recipes)
            self.assertNotIn(name, self.local)
        for name in self.local:
            self.assertEqual(['local'], self.recipes[name]['destinations'])
            self.assertTrue(0 < self.recipes[name]['timeout'] <= planner.MAX_SECONDS)

    def test_background_launch_is_local_only_on_cinnamon_and_separate_from_login(self):
        name, action = 'history.launcher_background', 'cli.launcher-background'
        self.assertNotIn('history.blocked_cli_launcher_background', self.recipes)
        self.assertIn(name, self.local)
        self.assertEqual([action], self.recipes[name]['interactions'])
        self.assertEqual([], self.recipes[name]['checks'])
        self.assertEqual({MINT}, {d for d in planner.desktops() if name in planner._pool(d)})
        for package in ('deb', 'appimage'):
            with self.subTest(package=package):
                self.assertTrue(planner.suite.parked(name, MINT, 'physical', package))
                self.assertTrue(planner.suite.parked(name, MINT, 'guest', package))
                self.assertIsNone(planner.suite.parked(name, MINT, 'container', package))
        self.assertNotIn('outcomes.survives_exit', self.local)
        claims = automated.claims()
        self.assertEqual({action}, claims[name])
        self.assertIn(action, claims['background.start'])
        self.assertNotIn('background.start', self.recipes)

    def test_missing_container_fixtures_remain_in_the_untested_inventory(self):
        for name in ('history.edit_chooser_failure', 'dialogs.failure_strip_portal'):
            self.assertEqual(self.recipes[name]['category'], 'unported')
            self.assertNotIn(name, self.local)
        suffix = run.discover('tray.shortcut_suffix')[0]
        for desktop in (MINT, 'nixos-hyprland-wayland'):
            self.assertEqual(planner.classify(suffix, desktop)[0], 'gated')
        self.assertEqual(planner.classify(suffix, 'kubuntu-kde-wayland')[0], 'local')

    def test_the_click_that_opens_putgd_is_only_for_omarchy_and_says_why(self):
        recipe, = run.discover('tray.click_opens_putgd')
        self.assertEqual('local', planner.classify(recipe, 'omarchy-hyprland-wayland')[0])
        for desktop in (MINT, 'ubuntu-gnome-wayland', 'nixos-hyprland-wayland'):
            category, reason = planner.classify(recipe, desktop)
            self.assertEqual('gated', category)
            self.assertIn('Only Omarchy', reason)
        told = {entry['desktop'] for entry in proven.agreed() if entry['recipe'] == recipe.name and 'notHere' in entry}
        every = {d['id'] for d in json.loads((automated.HERE / 'model.json').read_text(encoding='utf-8'))['desktops']}
        self.assertEqual(every - {'omarchy-hyprland-wayland'}, told)

    def test_checks_stay_away_from_desktops_that_lack_what_they_need(self):
        every = {path.stem for path in (Path(planner.__file__).parent / 'tools/lab/surface_driver/profiles').glob('*.json')} - {'control-names'}
        self.assertLessEqual(set(planner.CHROME), every)
        recipes = {r.name: r for r in planner._recipes()}
        for name, here, elsewhere in (('scroll.long_page', sorted(every - set(planner.CHROME)), planner.CHROME),
                                      ('history.minimize', ['fedora-gnome-wayland', 'fedora45-gnome-wayland'], ['ubuntu-gnome-wayland', 'fedora45-kde-wayland']),
                                      ('tray.resident_close', ['neon-unstable-kde-wayland', 'ubuntu-gnome-x11', 'fedora-budgie-wayland'],
                                       ['mint-cinnamon-x11', 'omarchy-hyprland-wayland', 'nixos-hyprland-wayland'])):
            for desktop in here:
                self.assertEqual(planner.classify(recipes[name], desktop)[0], 'gated', (name, desktop))
            for desktop in elsewhere:
                self.assertEqual(planner.classify(recipes[name], desktop)[0], 'local', (name, desktop))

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

    def test_destinations_set_up_by_hand_are_in_the_rotation(self):
        for name in ('webdav', 'sftp', 'nextcloud', 'r2_fields', 'encrypted_links'):
            recipe, = run.discover('destination_cards.' + name)
            self.assertEqual(('local', name), (planner.classify(recipe, MINT)[0], name))

    def test_reviewed_recipes_in_mixed_lanes(self):
        expected = {
            'history_links': {'forget_key'},
            'menu_shortcut': {'closes_tray_menu'},
            'recording_sound': {'cancel_export', 'microphone'},
            'scroll_inside': {'no_room'},
            'settings_effects': {
                'archive_root', 'capture_after_upload', 'capture_keep_copies', 'capture_link_format',
                'capture_region_mode', 'category_folders', 'notifications', 'package_close',
                'package_contents', 'package_create', 'package_upload', 'recent_limit',
                'shortcut_backspace', 'shortcut_clear', 'shortcut_escape', 'shortcut_recording',
            },
            'settings_folders': {'config_file', 'saved_package'},
            'shell_window': set(),
            'tray_rows': {'capture_delay', 'capture_monitor', 'edit_sources', 'monitor_hotkey',
                          'recording_status', 'repeat_hotkey', 'repeat_region'},
        }
        for lane, actions in expected.items():
            self.assertEqual({lane + '.' + action for action in actions},
                             {name for name in self.local if name.startswith(lane + '.')}, lane)
        for name in ('settings_effects.shortcut_chord', 'settings_effects.launch_at_login',
                     'settings_effects.package_names', 'settings_effects.package_save',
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
        self.assertEqual([], menus['interactions'])
        required = proven.required()['two.menus']
        for name in ('tray_rows.capture_monitor', 'tray_rows.capture_delay', 'tray_rows.repeat_region'):
            row = self.recipes[name]
            self.assertTrue(set(row['interactions']).intersection(required))
            self.assertNotIn('two.menus', row['checks'])

    def test_scroll_checks_credit_only_exported_actions_in_inventory_and_rotation(self):
        with patch.object(planner, '_rotation') as rotate:
            planner._nightly.__wrapped__()  # inspect the inputs without caching a mock
        actions = rotate.call_args.args[1]
        for name, key, expected in (
            ('scroll.full_screen', 'scroll.full-region', []),
            ('scroll.rearranging_page', 'scroll.rearranging-page', []),
            ('scroll.scrollbar_jump', 'scroll.jump-and-return', ['scrollbar.user-scrolls']),
        ):
            self.assertIn(name, self.local)
            self.assertEqual([key], self.recipes[name]['checks'])
            self.assertEqual(expected, self.recipes[name]['interactions'])
            self.assertEqual(set(expected), actions[name])

    def test_scroll_actions_stay_with_their_over_limit_drivers(self):
        actions = {row['id']: row for row in self.report['interactions']}
        for action, driver in (('scrollbar.cancel', 'scroll.cancel'),
                               ('scrollbar.done', 'scroll.done_halfway'),
                               ('scrollbar.states', 'scroll.states')):
            self.assertGreater(self.recipes[driver]['timeout'], planner.MAX_SECONDS)
            self.assertEqual([driver], actions[action]['recipes'])
            self.assertEqual('unsafe', actions[action]['category'])
            self.assertNotIn(driver, self.local)
        self.assertIn('scroll_inside.no_room', actions['scrollbar.inside']['recipes'])
        self.assertEqual('local', actions['scrollbar.inside']['category'])

    def test_historical_scroll_claims_distinguish_missing_and_empty_actions(self):
        row = dict(recipe='scroll.full_screen', key='scroll.full-region', desktop=MINT, package='deb')
        claims, required = automated.claims(), proven.required()
        historical = evidence_results.still_claimed(row, claims, required)
        explicit = evidence_results.still_claimed(dict(row, interactions=[]), claims, required)
        self.assertCountEqual(['scrollbar.inside', 'scrollbar.done', 'scrollbar.cancel'], historical['interactions'])
        self.assertEqual([], explicit['interactions'])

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

    def test_drop_image_keeps_the_mapped_gesture_and_the_local_recipe_gates(self):
        desktop = 'kubuntu-kde-wayland'
        recipe, = run.discover('shell_window.drop_image')
        self.assertEqual(recipe.interactions, ('shell.drop-image',))
        self.assertTrue(recipe.desktop_drawn)
        self.assertIsNotNone(recipe.red)
        self.assertEqual('local', planner.classify(recipe, desktop)[0])
        for changed in (replace(recipe, needs=('extra',)), replace(recipe, destinations=('local', 's3')),
                        replace(recipe, timeout=planner.MAX_SECONDS + 1)):
            self.assertNotEqual('local', planner.classify(changed, desktop)[0])
        with patch.object(planner.suite, 'parked', return_value='under repair'):
            self.assertEqual(('gated', 'under repair'), planner.classify(recipe, desktop))
        for name in ('shell_window.button_layout', 'shell_window.in_app_notices'):
            self.assertNotEqual('local', planner.classify(run.discover(name)[0], desktop)[0])

    def test_profiles_and_filters(self):
        self.assertIn('scroll.esc', self.local)
        for name in ('scroll.esc', 'selectors.bar_drag', 'selectors.selector_is_a_layer'):
            self.assertNotEqual('local', planner._classified(WAYLAND)[name][0])
        for desktop in planner.desktops():
            pool = set(planner._pool(desktop))
            self.assertLessEqual(len(pool), planner.LIMITS['nightly'] * NIGHTLY_ROTATION_NIGHTS, desktop)
            recordings = {'hyprland.record_region', 'hyprland.record_window'}
            self.assertEqual({name for name in pool if name.startswith('hyprland.')},
                             recordings if '-hyprland-' in desktop else set(), desktop)
            self.assertEqual('physical', planner._classified(desktop)['hyprland.rotated_monitor'][0])
            self.assertTrue(pool.isdisjoint({'monitors.menus', 'settings_effects.unlock_at_startup',
                                             'history_links.unlock_for_a_link'}))
            self.assertEqual('shell_window.drop_image' in pool, desktop == 'kubuntu-kde-wayland', desktop)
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

    def test_viewer_covers_stays_out_of_every_rotation(self):
        name = 'review.viewer_covers'
        recipe, = run.discover(name)
        self.assertEqual((recipe.interactions, recipe.needs, recipe.timeout), (('review.frame',), ('recording',), 1500))
        for desktop in planner.desktops():
            self.assertNotEqual(planner.classify(recipe, desktop)[0], 'local')
            self.assertNotIn(name, planner._pool(desktop))
        with patch.object(planner.suite.desktop_lock, 'in_container', return_value=True):
            self.assertEqual(planner.suite.choose(name, MINT, package='deb'), [recipe])
        self.assertIsNone(planner.suite.parked(name, MINT, 'container', 'deb'))

    def test_held_editor_is_exact_name_only_on_mint(self):
        name = 'editor.held_modifiers'
        recipe, = run.discover(name)
        self.assertIn(name, self.local)
        self.assertEqual(recipe.interactions, ('editor.mouse-square', 'editor.key-pan-space',
                                               'editor.mouse-zoom', 'editor.mouse-draw'))
        for changed in (replace(recipe, needs=()), replace(recipe, destinations=('s3',)),
                        replace(recipe, timeout=planner.MAX_SECONDS + 1)):
            self.assertNotEqual('local', planner.classify(changed, MINT)[0])
        for desktop in planner.desktops():
            self.assertEqual(planner.classify(recipe, desktop)[0] == 'local', desktop == MINT)
            self.assertNotIn(name, planner._pool(desktop))

    def test_ctrl_cursor_is_a_separate_dedicated_mint_check(self):
        recipe, = run.discover('editor.ctrl_cursor')
        self.assertEqual(recipe.interactions, ('editor.key-ctrl-cursor',))
        self.assertNotEqual(planner.classify(replace(recipe, needs=()), MINT)[0], 'local')
        for desktop in planner.desktops():
            self.assertEqual(planner.classify(recipe, desktop)[0] == 'local', desktop == MINT)
            self.assertNotIn(recipe.name, planner._pool(desktop))

    def test_reference_requirements_do_not_change_local_eligibility(self):
        required = {'editor.held_modifiers', 'editor.ctrl_cursor', 'editor.mouse_pan',
                    'editor.tool_line', 'history.categories'}
        for desktop in (MINT, 'debian-kde-wayland'):
            rows = planner.inventory(desktop)['recipes']
            self.assertEqual({r['id'] for r in rows if r.get('requiresReference') is True}, required)
            self.assertTrue(all('requiresReference' not in r for r in rows if r['id'] not in required))
        self.assertTrue(set(planner.editor_input.RECIPES) <= self.local)
        self.assertNotIn('requiresReference', self.recipes['settings_folders.config_file'])

    def test_shift_wheel_and_line_are_dedicated_mint_checks(self):
        for name in ('editor.mouse_pan', 'editor.tool_line'):
            recipe, = run.discover(name)
            self.assertEqual(recipe.interactions, (name.replace('_', '-'),))
            self.assertIn(name, self.local)
            for changed in (replace(recipe, needs=()), replace(recipe, destinations=('s3',)),
                            replace(recipe, timeout=planner.MAX_SECONDS + 1)):
                self.assertNotEqual('local', planner.classify(changed, MINT)[0])
            for desktop in planner.desktops():
                self.assertEqual(planner.classify(recipe, desktop)[0], 'local' if desktop == MINT else 'unported')
                self.assertNotIn(name, planner._pool(desktop))

    def test_held_editor_recipes_are_parked_only_on_physical_desktops(self):
        for name in planner.editor_input.RECIPES:
            self.assertIsNone(planner.suite.parked(name, MINT, 'container'), name)
            for desktop in planner.desktops():
                with self.subTest(name=name, desktop=desktop):
                    self.assertTrue(planner.suite.parked(name, desktop, 'physical'))
                    self.assertIsNone(planner.suite.parked(name, desktop, 'guest'))
        self.assertIsNone(planner.suite.parked('editor.undo', MINT, 'physical'))

    def test_rotation_is_bounded_repeatable_and_complete(self):
        rotating = self.local - {'editor.held_modifiers', 'editor.ctrl_cursor', 'editor.mouse_pan', 'editor.tool_line'}
        self.assertEqual(set(planner._pool(MINT)), rotating)
        self.assertEqual(set(planner.LIMITS), {'pr', 'commit', 'nightly', 'weekly', 'stable'})
        for tier, limit in planner.LIMITS.items():
            if tier == 'nightly':
                self.assertLessEqual(len(rotating), limit * NIGHTLY_ROTATION_NIGHTS)
            first = planner.plan(MINT, tier, 'abc')
            self.assertEqual(first, planner.plan(MINT, tier, 'abc'))
            self.assertEqual(min(limit, len(rotating)), len(set(first)))
            self.assertLessEqual(set(first), rotating)
            seen = []
            for seed in range(math.ceil(len(rotating) / limit)):
                batch = planner.plan(MINT, tier, str(seed))
                self.assertLessEqual(len(batch), limit)
                seen.extend(batch)
            self.assertCountEqual(seen[:len(rotating)], rotating)

    def test_nightly_matrix_covers_local_actions_and_rotates_each_profile(self):
        profiles = sorted(planner.desktops())
        pools = {d: set(planner._pool(d)) for d in profiles}
        limit = planner.LIMITS['nightly']
        nights = math.ceil(max(map(len, pools.values())) / limit)
        names = set.union(*pools.values())
        common = set.intersection(*pools.values())
        actions = {n: set(self.recipes[n]['interactions']) for n in names}
        mapped = set.union(*actions.values())
        seen = {d: set() for d in profiles}
        slots = sum(min(limit, len(pool)) for pool in pools.values())
        for seed in range(1, nights + 1):  # start mid-cycle
            selected = set()
            for d in profiles:
                batch = planner.plan(d, 'nightly', str(seed))
                self.assertEqual(len(batch), min(limit, len(pools[d])))
                self.assertEqual(len(batch), len(set(batch)))
                self.assertLessEqual(set(batch), pools[d])
                selected.update(batch)
                seen[d].update(batch)
            covered = set().union(*(actions[n] for n in selected))
            # No nightly duplicates while there are enough universally
            # eligible recipes. Larger matrices can exhaust that supply.
            self.assertGreaterEqual(len(selected), min(slots, len(common)), seed)
            self.assertGreaterEqual(len(covered), .95 * min(slots, len(mapped)), seed)
        self.assertEqual(seen, pools)

    def test_nightly_replay_is_independent_of_request_order_and_caller_edits(self):
        first = planner.plan(MINT, 'nightly', 'replay')
        expected = first.copy()
        first.clear()
        planner._nightly.cache_clear()
        planner.plan(WAYLAND, 'nightly', 'replay')
        self.assertEqual(expected, planner.plan(MINT, 'nightly', 'replay'))
        self.assertEqual(planner.plan(MINT, 'nightly', '007'), planner.plan(MINT, 'nightly', '7'))

    def test_more_desktops_than_nights_can_share_redundant_slots(self):
        for desktops, recipes, limit in ((4, 3, 1), (19, 42, 3)):
            pool = [str(i) for i in range(recipes)]
            rows = planner._rotation({str(d): pool for d in range(desktops)}, {n: {n} for n in pool}, limit)
            for cycle in rows.values():
                self.assertCountEqual([n for batch in cycle for n in batch], pool)
            for night in zip(*rows.values()):
                self.assertEqual({n for batch in night for n in batch}, set(pool))

    def test_nightly_spare_slots_prefer_new_actions_then_new_recipes(self):
        pools = {'a': ['one'], 'b': ['one', 'two', 'three', 'four', 'five']}
        actions = {'one': {'x'}, 'two': {'x'}, 'three': {'y'}, 'four': {'z'}, 'five': {'w'}}
        rows = planner._rotation(pools, actions, 3)
        self.assertEqual(rows['a'], [['one'], ['one']])
        self.assertCountEqual(rows['b'][0] + rows['b'][1][:2], pools['b'])
        self.assertNotIn(rows['b'][1][-1], ('one', 'two'))
        self.assertEqual(len(set(rows['b'][1])), 3)

        # With every action already covered, still avoid repeating a recipe.
        same = {name: {'x'} for name in actions}
        rows = planner._rotation({'a': ['one', 'two'], 'b': ['one', 'two', 'three']}, same, 2)
        self.assertEqual(rows['b'][1][-1], 'three')

    def test_daily_scrolling_cases_enter_the_local_rotation(self):
        cases = {
            'scroll.done_back_up': 'scroll.done-back-up',
            'scroll.done_after_auto': 'scroll.done-after-auto',
            'scroll.late_picture_mid_scroll': 'scroll.late-picture-mid-scroll',
            'scroll.late_picture_at_rest': 'scroll.late-picture-at-rest',
            'scroll.chat_sidebar': 'scroll.chat-sidebar',
        }
        for desktop in ('kubuntu-kde-wayland', 'fedora-gnome-wayland', 'fedora45-gnome-wayland'):
            pool = set(planner._pool(desktop))
            rows = {r['id']: r for r in planner.inventory(desktop)['recipes']}
            for name, key in cases.items():
                self.assertIn(name, pool, (desktop, name))
                self.assertEqual(rows[name]['checks'], [key])
                self.assertEqual(rows[name]['interactions'], [])
                self.assertEqual(rows[name]['destinations'], ['local'])

    def test_json_cli(self):
        out = StringIO()
        with redirect_stdout(out):
            planner.main(['--desktop', MINT, '--tier', 'PR', '--seed', '007'])
        report = json.loads(out.getvalue())
        self.assertEqual(report['plan'], planner.plan(MINT, 'pr', '007'))
        self.assertEqual(report['seed'], '007')


if __name__ == '__main__':
    unittest.main()
