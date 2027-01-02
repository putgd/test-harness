#!/usr/bin/env python3
"""Inventory the map and plan ordinary local runs on disposable Kubernetes desktops.

    python3 suite_plan.py --desktop mint-cinnamon-x11 --tier nightly --seed 42

No driver, guest or feed check is started. The plan contains exact recipe IDs
for the local destination, without --red. An optional red callback in a recipe
is a separate mode of the driver. Eligibility says nothing about a pass.
"""
import argparse
import hashlib
import json
import math
import re
from collections import Counter, defaultdict
from functools import cache
from pathlib import Path

from tools.lab.map_suite import suite
from tools.lab.surface_driver import editor_input, profiles, run
from tools.lab.surface_driver.fixtures import virtual_outputs
from tools.lab.surface_driver.recipes import scroll_dolphin, scroll_pane, shell_window
from tools.lab.surface_map import automated

ROOT = Path(__file__).resolve().parent
LAB = ROOT.parent / 'lab/lab.json'
LIMITS = {'pr': 2, 'commit': 4, 'nightly': 32, 'weekly': 32, 'stable': 64}
MAX_SECONDS = 600

# These dedicated jobs always ask for a reference frame when they open
# the editor or history. Absence from this set makes no promise about
# later steps. The driver still refuses any missing reference at runtime.
REFERENCE_REQUIRED = frozenset((*editor_input.RECIPES, 'history.categories'))

# Only these lanes use private test data and local or loopback destinations
# in normal mode, subject to the exclusions below. New lanes need review.
LOCAL_LANES = set("""
    agents albums area_to_bar capture_routes capture_style destination_cards destinations
    destinations_effects destinations_more dialogs editor editor_extras editor_text encrypt_buttons
    encrypt_files encrypted_flows entries error_log everyday history history_copy_delete
    history_view notices outcomes pick_ruler pins recognition recording recording_settings review
    scroll selector_owner selectors settings settings_more settings_pages shell_extras shell_menus
    shortener_flows text tray
""".split())
# Mixed lanes need an exact ID and the declared fixtures we reviewed. An
# empty tuple can still use the driver's private app profile at run time.
# diagnostics-upload routes synthetic files to the per-run loopback S3 server.
LOCAL_RECIPES = {
    'history_links.forget_key': (),
    'hyprland.record_region': ('every-monitor',),
    'hyprland.record_window': ('every-monitor',),
    'menu_shortcut.closes_tray_menu': (),
    'recording_sound.cancel_export': ('file-dialog-fallback', 'counter-desktop'),
    'recording_sound.microphone': ('counter-desktop', 'private-sound'),
    'scroll_inside.no_room': ('scroll',),
    **{name: ("scroll",) for name in scroll_pane.TRIALS | scroll_dolphin.TRIALS},
    'settings_effects.archive_root': ('diagnostics-upload',),
    'settings_effects.capture_after_upload': ('diagnostics-upload',),
    'settings_effects.capture_keep_copies': ('diagnostics-upload',),
    'settings_effects.capture_link_format': ('diagnostics-upload',),
    'settings_effects.capture_region_mode': (),
    'settings_effects.category_folders': ('diagnostics-upload',),
    'settings_effects.notifications': ('diagnostics-upload',),
    'settings_effects.package_close': ('diagnostics-upload',),
    'settings_effects.package_contents': ('diagnostics-upload',),
    'settings_effects.package_create': ('diagnostics-upload',),
    'settings_effects.package_upload': ('diagnostics-upload',),
    'settings_effects.recent_limit': ('diagnostics-upload',),
    'settings_effects.shortcut_backspace': (),
    'settings_effects.shortcut_clear': (),
    'settings_effects.shortcut_escape': (),
    'settings_effects.shortcut_recording': (),
    'settings_folders.config_file': (),
    'settings_folders.saved_package': (),
    'shell_window.drop_image': (),
    # They hold the keyring service that keeps the made-up login still for some seconds. Uploads go to the per-run loopback S3 server.
    'starting.share_album': (),
    'starting.upload_files': ('file-dialog-fallback',),
    'tray_rows.capture_delay': (),
    'tray_rows.capture_monitor': (),
    'tray_rows.edit_sources': (),
    'tray_rows.monitor_hotkey': (),
    'tray_rows.recording_status': (),
    'tray_rows.repeat_hotkey': (),
    'tray_rows.repeat_region': (),
}
GATED = {
    'about_website', 'links', 'settings_updates', 'update_browser', 'update_buttons',
    'scroll.real_pages', 'scroll.browsers', 'outcomes.link_browser',
    'tray.update_available', 'tray_rows.update_row', 'tray.upload_complete',
}
UNSAFE = {
    'events', 'hotkey_back', 'keyring', 'shorteners', 'upload_estimate', 'upload_limit',
    'tray.keyboard_layout_change', 'tray.in_flight_limit', 'tray.locked_session',
    'settings.shortcut_refresh', 'scroll.fractional',
    'scroll.memory', 'text.redact_runaway', 'text.failures', 'text.nothing_on_disk',
    'text.redact_own', 'albums.check_settings',
    'outcomes.file_manager_upload',
    'settings_effects.shortcut_chord', 'settings_effects.launch_at_login',
    'settings_effects.package_names', 'settings_effects.package_save',
}


def desktops():
    """Use the lab's profile IDs, not its VM labels or the map's historical desktop list."""
    if not LAB.exists():
        return {p.stem: {} for p in sorted((profiles.HERE / 'profiles').glob('*.json'))
                if p.name != 'control-names.json'}
    lab = json.loads(LAB.read_text())
    nightly = dict(lab['nightly'])
    return {d['checks']: {'desktop': name, 'package': d['package'], 'nightly': d.get('checksPackage') or nightly.get(name)}
            for name, d in lab['desktops'].items() if d.get('checks')}


# Parsing a function's source is relatively expensive and independent of desktop.
_never_passes = cache(suite.never_passes)

# The lab's desktops with Google Chrome or Chromium: the images the scrolling checks use (lab, images/README.md).
CHROME = ('ubuntu2610-gnome-wayland', 'kubuntu2610-kde-wayland',
          'fedora-gnome-wayland', 'fedora45-gnome-wayland', 'fedora45-kde-wayland', 'ubuntu-gnome-wayland', 'kubuntu-kde-wayland',
          'mint-cinnamon-x11', 'omarchy-hyprland-wayland', 'nixos-kde-wayland', 'nixos-hyprland-wayland')


def classify(recipe, desktop):
    name = recipe.name
    lane, _, action = name.partition('.')
    if name in (editor_input.LINE, editor_input.PAN) and desktop != editor_input.DESKTOP:
        return 'unported', 'Needs scoped held-key cleanup on container input.'
    if 'chooser-failure' in recipe.needs:
        return 'unported', 'The stand-in chooser currently refuses container sessions.'
    if name == 'tray.shortcut_suffix' and desktop in {'nixos-hyprland-wayland', 'mint-cinnamon-x11'}:
        return 'gated', 'This tray does not display the keyboard shortcut labels.'
    if name == 'tray.click_opens_putgd' and not desktop.startswith('omarchy'):
        return 'gated', 'Only Omarchy opens a website for a click that put.gd offers nothing for.'
    if name in {'outcomes.idle_memory', 'outcomes.copy_text', 'outcomes.survives_exit'}:
        return 'unported', 'The measured outcome does not prove the entire mapped action.'
    if recipe.destinations != ('local',):
        return 'gated', 'Declares a live provider destination.'
    if name in virtual_outputs.RECIPES and desktop == virtual_outputs.DESKTOP and recipe.needs == ('two-monitors',):
        return 'gated', 'Needs two virtual outputs in a dedicated Debian KDE Wayland checks pod with the published DEB.'
    if set(recipe.needs) & {'two-monitors', 'second-monitor'} or name == 'hyprland.rotated_monitor':
        return 'physical', 'Needs a multi-output or rotated display setup beyond the single lab screen.'
    if action.startswith('blocked_') or _never_passes(recipe):
        return 'unported', 'The driver declares a blocker instead of a complete check.'
    if name == 'selector_owner.selector_of_this_desktop' and desktop.endswith('-x11') and 'cinnamon' not in desktop:
        return 'unported', 'This X11 selector check only knows Cinnamon.'
    if name == 'selectors.selector_is_a_layer' and '-hyprland-' not in desktop:
        return 'gated', 'Only Hyprland lists the surfaces this check inspects.'
    if name == 'history.minimize' and '-hyprland-' in desktop:
        return 'gated', 'Hyprland does not minimize windows.'
    if name == 'history.minimize' and desktop.startswith('fedora') and '-gnome-' in desktop:
        return 'gated', "Fedora's GNOME shows no Minimize button, and the check changes no settings of a container."
    if name == 'scroll.long_page' and desktop not in CHROME:
        return 'gated', 'This check scrolls a page in Google Chrome or Chromium, which this desktop does not have.'
    if name == 'tray.resident_close':
        profile = profiles.load_profile(desktop)
        if not {**profile.get('tray', {}), **profile.get('map_checks', {}).get('tray', {})}.get('resident_notifications'):
            return 'gated', 'This desktop closes a used notification by itself.'
    if name == 'selectors.bar_drag' and not profiles.load_profile(desktop).get('selectors', {}).get('bar_drag'):
        return 'gated', 'This profile does not support dragging the recording bar.'
    if set(recipe.needs) & {'release', 'settings-update-feed', 'events.update-feed', 'open-wallet'}:
        return 'gated', 'Needs a release, browser, update service or desktop wallet fixture.'
    if {lane, name} & GATED:
        return 'gated', 'Needs a browser, external site or update service.'
    if name in {'shell_window.button_layout', 'shell_window.in_app_notices'}:
        if name == 'shell_window.button_layout' and '-hyprland-' in desktop:
            return 'unported', 'This desktop has no supported window button layout setting.'
        return 'gated', 'Needs a fresh checks pod for this exact recipe alone.'
    if {lane, name} & UNSAFE:
        return 'unsafe', 'Session changes, fault injection or resource stress need separate isolation.'
    if name in editor_input.RECIPES and (desktop != editor_input.DESKTOP or recipe.needs != ('image',)):
        return 'unsafe', 'Held editor gestures require the synthetic image on a dedicated Mint X11 desktop.'
    if lane == 'text' and action not in {'three_ways', 'copy_image', 'x11_hotkey'}:
        return 'gated', 'Requires a separate review of recognition fixtures and external corpus files.'
    if type(recipe.timeout) not in (float, int) or not 0 < recipe.timeout <= MAX_SECONDS:
        return 'unsafe', f'Needs a positive deadline of at most {MAX_SECONDS} seconds.'
    # selectors.region_mode_live is a display mode, independent of providers.
    subject = lane if name == 'selectors.region_mode_live' else name
    tokens = set(re.split(r'[._-]', '.'.join((subject, *recipe.needs))))
    if not re.fullmatch(r'[a-z0-9_]+\.[a-z0-9_]+', name) or tokens & {
            'dev', 'red', 'adversarial', 'fuzz', 'external', 'live', 'unbounded'}:
        return 'unsafe', 'Only exact ordinary driver names and local fixtures are eligible.'
    if name in scroll_dolphin.TRIALS and desktop != scroll_dolphin.PROFILE:
        return 'unported', 'Requires the Kubuntu Dolphin Details layout.'
    if name == 'shell_window.drop_image' and desktop != shell_window.DROP_DESKTOP:
        return 'unported', 'The container file drop requires Dolphin on Kubuntu Wayland.'
    if lane == 'shell_window' and name not in LOCAL_RECIPES:
        return 'unported', 'Requires a guest. Container desktops use native placement.'
    if lane not in LOCAL_LANES:
        if name not in LOCAL_RECIPES:
            return 'unported', 'This recipe has no reviewed local container policy.'
        if recipe.needs != LOCAL_RECIPES[name]:
            return 'unported', 'The declared fixtures have changed since review.'
        # every-monitor reads the existing output via hyprctl. It needs no second screen.
        if lane == 'hyprland' and '-hyprland-' not in desktop:
            return 'gated', 'Requires the Hyprland monitor and window lists.'
    # The lab starts the driver with --parked, so filter before handing it the IDs.
    if reason := suite.parked(name, desktop, 'container'):
        return 'gated', reason
    made_for = getattr(recipe.function, 'made_for', None)
    if made_for and not made_for(desktop, None):
        return 'gated', 'Requires another desktop or a specific package not fixed by this plan.'
    if name in editor_input.RECIPES:
        return 'local', 'Exact name only in a dedicated Mint X11 checks job, excluded from rotation.'
    return 'local', 'Ordinary run using private fixtures on one disposable desktop.'


@cache
def _recipes():
    recipes = sorted(run.discover('*'), key=lambda r: r.name)
    if len({r.name for r in recipes}) != len(recipes):
        raise ValueError('duplicate surface driver recipe ID')
    return recipes


@cache
def _classified(desktop):
    if desktop not in desktops():
        raise ValueError(f'unknown check profile {desktop!r}')
    profiles.load_profile(desktop)
    rows = {r.name: classify(r, desktop) for r in _recipes()}
    run.validate_recipes([r for r in _recipes() if rows[r.name][0] == 'local'])
    return rows


def _rank(desktop, value):
    return hashlib.sha256((desktop + '\0' + value).encode()).digest()


@cache
def _pool(desktop):
    local = [name for name, (kind, _) in _classified(desktop).items()
             if kind == 'local' and name not in editor_input.RECIPES]
    return sorted(local, key=lambda name: _rank(desktop, name))


def _rotation(pools, actions, limit):
    """Greedily spread each profile's full pass over a common cycle of nights.

    Each recipe can move between nights only on its own eligible profiles.
    Fill spare slots after the full pass so every window of one cycle covers
    every eligible pair, even when the window crosses the end of the cycle.
    """
    nights = range(math.ceil(max(map(len, pools.values())) / limit))
    rows = {d: [[] for _ in nights] for d in pools}
    names = [Counter() for _ in nights]
    covered = [set() for _ in nights]
    eligible = defaultdict(list)
    for desktop in sorted(pools):
        for name in pools[desktop]:
            eligible[name].append(desktop)

    loads = [0 for _ in nights]

    def gain(i, name):
        return len(actions[name] - covered[i]), name not in names[i]

    def add(d, i, name):
        rows[d][i].append(name)
        names[i][name] += 1
        loads[i] += 1
        covered[i].update(actions[name])

    def make_room(d, night, name):
        # Only nights already running this recipe have a vacancy on d. Move
        # another recipe on the same desktop so both get a distinct night.
        for i in nights:
            if name in names[i]:
                continue
            for other in reversed(rows[d][i]):
                # A duplicate can move without losing its action on this night.
                if names[i][other] > 1 or (other not in names[night] and actions[other].isdisjoint(covered[night])):
                    rows[d][i].remove(other)
                    names[i][other] -= 1
                    loads[i] -= 1
                    if not names[i][other]:
                        del names[i][other]
                        covered[i] = {a for n in names[i] for a in actions[n]}
                    add(d, night, other)
                    return i
        return night

    # Place restricted recipes and overlapping claims first. Leave single
    # actions until last, when the choice of nights is narrowest.
    owners = Counter(a for name in eligible for a in actions[name])

    def priority(name):
        shared = any(owners[a] > 1 for a in actions[name])
        return len(eligible[name]), not shared, -len(actions[name]), _rank('nightly', name)

    for name in sorted(eligible, key=priority):
        for d in eligible[name]:
            # Keep the first pass contiguous, including the partial last batch.
            choices = [i for i in nights if len(rows[d][i]) < min(limit, len(pools[d]) - i * limit)]
            night = max(choices, key=lambda i: (gain(i, name), -len(rows[d][i]), -loads[i], -len(covered[i])))
            if name in names[night]:
                night = make_room(d, night, name)
            add(d, night, name)

    for i in nights:
        for d in sorted(pools):
            batch = rows[d][i]
            while len(batch) < min(limit, len(pools[d])):
                # Break ties in the profile's stable pool order.
                candidates = (n for n in pools[d] if n not in batch)
                add(d, i, max(candidates, key=lambda n: gain(i, n)))
    return rows


def _driver_actions(recipe, declared):
    # Container results carry the driver's explicit interactions, even when
    # empty. Only a missing field lets the map infer actions from a check.
    return declared.intersection(recipe.interactions)


@cache
def _nightly():
    # The controller asks for one profile at a time, even when replaying a
    # single desktop. Derive the same calendar regardless of the request order.
    declared = {item['id'] for item in automated.read('model.json')['interactions']}
    actions = {r.name: _driver_actions(r, declared) for r in _recipes()}
    return _rotation({d: _pool(d) for d in desktops()}, actions, LIMITS['nightly'])


def plan(desktop: str, tier: str, seed: str) -> list[str]:
    """Consecutive decimal seeds walk the entire pool. Other seeds choose a stable offset."""
    tier = tier.lower()
    if tier not in LIMITS:
        raise ValueError(f'unknown tier {tier!r}')
    if not isinstance(seed, str):
        raise TypeError('seed must be a string')
    local = _pool(desktop)
    if not local:
        return []
    if tier == 'nightly':
        rows = _nightly()[desktop]
        index = int(seed) if seed.isdecimal() else int.from_bytes(_rank(tier, seed), 'big')
        return list(rows[index % len(rows)])
    offset = int(seed) * LIMITS[tier] if seed.isdecimal() else int.from_bytes(_rank(desktop, seed), 'big')
    start = offset % len(local)
    return (local[start:] + local[:start])[:LIMITS[tier]]


def inventory(desktop, tier='pr', seed='0'):
    """Link every interaction to all its declared implementations, including excluded ones."""
    selected = plan(desktop, tier, seed)
    decisions = _classified(desktop)
    model = automated.read('model.json')['interactions']
    declared = {item['id'] for item in model}
    policy = automated.read('automation.json')['interactions']
    drivers, checks, by_action = [], [], defaultdict(list)

    def row(name, kind, reason, actions):
        for action in actions:
            by_action[action].append((name, kind))
        return dict(id=name, category=kind, reason=reason, interactions=sorted(actions))

    for r in _recipes():
        actions = _driver_actions(r, declared)
        drivers.append(dict(row(r.name, *decisions[r.name], actions),
                            **({'requiresReference': True} if r.name in REFERENCE_REQUIRED else {}),
                            destinations=list(r.destinations), needs=list(r.needs), checks=list(r.checks),
                            timeout=r.timeout if isinstance(r.timeout, (int, float)) and math.isfinite(r.timeout) else None))
    # Private source checks accept exact local IDs from this inventory. Keep
    # these issue trials out of the registry, the rotation and the map.
    if desktop in scroll_pane.PROFILES:
        trials = list(scroll_pane.TRIALS.values())
        if desktop == scroll_dolphin.PROFILE:
            trials.extend(scroll_dolphin.TRIALS.values())
        for r in trials:
            drivers.append(dict(row(r.name, *classify(r, desktop), ()), destinations=list(r.destinations),
                                needs=list(r.needs), checks=[], timeout=r.timeout))
    # Historical guest checks and the feed check keep the map's broader claims.
    claims = automated.claims()
    for name in sorted(claims.keys() - decisions.keys()):
        if name == 'update.feeds-agree':
            kind, reason = 'gated', 'Reads public release feeds outside the desktop.'
        elif name.startswith('proton.'):
            kind, reason = 'gated', 'Requires a live Proton session.'
        else:
            kind, reason = 'unported', 'Requires the whole-guest map suite with VM snapshots.'
        checks.append(row(name, kind, reason, claims[name] & declared))

    interactions = []
    for item in model:
        name = item['id']
        owners = by_action[name]
        if owners:
            kind = next(k for k in ('local', 'gated', 'physical', 'unsafe', 'unported')
                        if any(category == k for _, category in owners))
            reason = ('Has a local recipe.' if kind == 'local' else
                      'No local recipe. See the reasons for the listed checks and recipes.')
        else:
            note = policy.get(name, {})
            kind = 'gated' if note.get('state') in ('manual', 'lab') else 'unported'
            reason = note.get('why', 'No driver or map suite check declares this interaction.')
        interactions.append(dict(id=name, label=item['label'], surface=item['surface'], category=kind,
                                 reason=reason, recipes=sorted(n for n, _ in owners)))
    return dict(desktop=desktop, profiles=desktops(), tier=tier.lower(), seed=seed, plan=selected,
                limits=LIMITS, max_recipe_seconds=MAX_SECONDS, recipes=drivers, map_suite=checks,
                interactions=interactions,
                counts={key: dict(Counter(r['category'] for r in rows))
                        for key, rows in [('recipes', drivers), ('map_suite', checks), ('interactions', interactions)]})


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--desktop', choices=sorted(desktops()), default='mint-cinnamon-x11')
    parser.add_argument('--tier', type=str.lower, choices=LIMITS, default='pr')
    parser.add_argument('--seed', default='0')
    args = parser.parse_args(argv)
    print(json.dumps(inventory(args.desktop, args.tier, args.seed), sort_keys=True, allow_nan=False, indent=2))


if __name__ == '__main__':
    main()
