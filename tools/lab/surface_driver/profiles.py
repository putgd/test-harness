"""Desktop policy, with deterministic recursive lane-fragment overrides."""
import copy
import functools
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
# Plasma on Wayland draws put.gd's own windows alike everywhere, and so do GNOME and Hyprland: these selectors for them serve the others too.
# Budgie takes them from GNOME. What a desktop has of its own in such a file goes on top.
OWN_WINDOWS_AS = {'aurora-kde-wayland': 'kubuntu-kde-wayland', 'debian-kde-wayland': 'kubuntu-kde-wayland',
                  'fedora-gnome-wayland': 'ubuntu-gnome-wayland', 'fedora-budgie-wayland': 'ubuntu-gnome-wayland',
                  'omarchy-hyprland-wayland': 'nixos-hyprland-wayland'}
OWN_WINDOWS = ('editor.json', 'history.json', 'settings.json')
# Share Settings list items and History menus without replacing the desktop's other windows or input policy.
SETTINGS_AS = {'omarchy-hyprland-wayland': 'kubuntu-kde-wayland', 'neon-kde-wayland': 'kubuntu-kde-wayland'}
EDITOR_AS = {'neon-kde-wayland': 'kubuntu-kde-wayland'}     # the same for the editor's colour, menu and discard windows

# These container images share shell and widget selectors. Each profile supplies
# its own identity, session, browser and file manager. Never copy a guest's paths.
CONTAINER_SHELL = {
    'fedora45-gnome-wayland': 'ubuntu-gnome-wayland',
    'fedora45-kde-wayland': 'kubuntu-kde-wayland',
    'neon-unstable-kde-wayland': 'kubuntu-kde-wayland',
    'nixos-kde-wayland': 'kubuntu-kde-wayland',
    'fedora44-budgie-wayland': 'fedora-budgie-wayland',
    'ubuntu-budgie-wayland': 'fedora-budgie-wayland',
    'ubuntu-budgie-x11': 'fedora-budgie-wayland',
}


def merge(base, fragment):
    result = copy.deepcopy(base)
    for key, value in fragment.items():
        result[key] = merge(result[key], value) if isinstance(value, dict) and isinstance(result.get(key), dict) else copy.deepcopy(value)
    return result


def _x11_selectors(directory, desktop):
    """Share put.gd's X11 windows without Cinnamon's placement, scripts or shortcuts."""
    selectors = {}
    fields = ('window_titles', 'windows', 'control_names', 'catalog_windows')
    for name in OWN_WINDOWS:
        path = directory / 'mint-cinnamon-x11.d' / name
        if path.exists():
            fragment = json.loads(path.read_text())
            selectors = merge(selectors, {key: fragment[key] for key in fields if key in fragment})
    # These desktops use the driver's exact name/role lookup, like their
    # Wayland counterparts. Mint's nested queries require its own input scripts.
    path = directory / (desktop.removesuffix('-x11') + '-wayland.d') / 'settings.json'
    if path.exists():
        selectors['live_controls'] = json.loads(path.read_text()).get('live_controls', {})
    # Keep the exact main window expression from this desktop.
    selectors.get('window_titles', {}).pop('settings', None)
    return selectors


def load_profile(desktop, directory=None):
    directory = Path(directory or HERE / 'profiles')
    if Path(desktop).name != desktop:
        raise ValueError('desktop must be an id, not a path')
    value = json.loads((directory / (desktop + '.json')).read_text())
    if desktop in CONTAINER_SHELL:
        shell = load_profile(CONTAINER_SHELL[desktop], directory)
        for key in ('desktop', 'session', 'browser', 'file_manager', 'mcp_python', 'mcp_helper', 'updates'):
            shell.pop(key, None)
        if desktop == 'ubuntu-budgie-x11':
            # Budgie 10.9 has the same panel and GTK dialogs, but no labwc.
            for key in ('compositor', 'focus', 'notifications', 'recording', 'known_gaps'):
                shell.pop(key, None)
        value = merge(shell, value)
    if desktop == 'nixos-hyprland-wayland':
        # Share the compositor witness and widget selectors. The bar,
        # notification service, browser, file manager and file window belong to the guest.
        base = load_profile('omarchy-hyprland-wayland', directory)
        for key in ('notifications', 'file_manager', 'tray', 'dialogs'):
            base.pop(key, None)
        value = merge(base, value)
    if desktop in ('kubuntu-kde-x11', 'ubuntu-gnome-x11'):
        value = merge(value, _x11_selectors(directory, desktop))
    if desktop == 'ubuntu-budgie-x11':
        # Its windows are Budgie's own, but the words on the editor's buttons are the same as on the other X11 desktops.
        value = merge({'control_names': _x11_selectors(directory, desktop)['control_names']}, value)
    fragments = {path.name: path for path in (directory / (desktop + '.d')).glob('*.json')}
    if desktop in OWN_WINDOWS_AS:
        for name in OWN_WINDOWS:
            shared = directory / (OWN_WINDOWS_AS[desktop] + '.d') / name
            if shared.exists():
                fragments.setdefault(name, shared)
    for name in sorted(fragments):
        fragment = json.loads(fragments[name].read_text())
        shared = directory / (OWN_WINDOWS_AS.get(desktop, desktop) + '.d') / name
        if name in OWN_WINDOWS and shared != fragments[name] and shared.exists():
            fragment = merge(json.loads(shared.read_text()), fragment)
        value = merge(value, fragment)
    for name, others in (('settings.json', SETTINGS_AS), ('history.json', SETTINGS_AS), ('editor.json', EDITOR_AS)):
        shared = directory / (others.get(desktop, '') + '.d') / name
        if desktop in others and shared.exists():
            theirs = json.loads(shared.read_text())
            for key in ('mcp_python', 'mcp_helper'):    # where Kubuntu's guest has them
                theirs.pop(key, None)
            value = merge(theirs, value)
    if desktop in ('ubuntu-gnome-x11', 'ubuntu-budgie-x11'):
        # The Qt of Ubuntu 24.04 and of Mint tells no object names, and the page has one button for each hotkey.
        theirs = json.loads((directory / 'mint-cinnamon-x11.d/settings.json').read_text())['settings']['live_controls']
        value = merge({'live_controls': {name: query for name, query in theirs.items()
                                         if name.startswith(('record', 'clear')) and name.endswith('Shortcut')}}, value)
    if value.get('desktop') != desktop:
        raise ValueError('profile desktop does not match requested desktop')
    tolerance = value.get('catalog_tolerance')
    if isinstance(tolerance, bool) or not isinstance(tolerance, (int, float)) or not 0 <= tolerance < 1:
        raise ValueError('catalog_tolerance must be a normalized image distance in [0, 1)')
    return value


def allow_missing_object_names(ctx):
    """Ubuntu 24.04 with GNOME or Budgie on X11 can omit object names with the distribution’s Qt."""
    if ctx.profile.get('desktop') not in ('ubuntu-gnome-x11', 'ubuntu-budgie-x11') or ctx.package != 'deb':
        return False
    if ctx.profile.get('at_spi', {}).get('object_names') is True:
        return False
    target = ctx.environment.get('target', {})
    release = target.get('os', {})
    return target.get('session_type') == 'x11' and release.get('ID') == 'ubuntu' and release.get('VERSION_ID') == '24.04'


def settings_alias(ctx, control):
    """The same Error log step can mean different things in different recipes."""
    recipe = getattr(ctx, 'recipe', None)
    if recipe and ctx.profile.get('session') == 'x11':
        alias = ctx.profile.get('settings_aliases', {}).get(recipe.name, {}).get(control)
        if alias and allow_missing_object_names(ctx):
            return alias


@functools.cache
def _mint_settings():
    return load_profile('mint-cinnamon-x11')['settings']


def settings_input(ctx, control):
    """The Settings scripts and queries that find CONTROL: the desktop's own, or Mint's for one that is known only by the words beside it.

    Ubuntu 24.04 has the same Qt as Mint, which leaves out put.gd's own names for its controls. A button is still known by
    its text, unless another one says the same (Test upload and link), but a drop-down only by the words beside it. Mint's
    profile lists those words, and so do some recipes.
    """
    own = ctx.profile.get('settings', {})
    if own.get('foreground_script') or not allow_missing_object_names(ctx) or settings_alias(ctx, control):
        return own
    mint = _mint_settings()
    for table in (own.get('live_controls', {}), mint['live_controls']):
        query = table.get(control)
        if query and 'label' in query:
            # Only look which window is in front. Mint's other script would push away another program's window without a word.
            return {**mint, 'foreground_script': mint['input_state_script'], 'live_controls': {control: query}}
    return own


def own_desktop(desktop, package, directory=None):
    """What a desktop that belongs to one run has on top of its profile: the window witness, which no lab machine's own GNOME has."""
    value = {}
    if desktop in ('aurora-kde-wayland', 'neon-kde-wayland'):
        kde = load_profile('kubuntu-kde-wayland', directory)
        value.update(focus=kde['focus'], compositor=kde['compositor'], shell_health=kde['shell_health'])
    if desktop == 'fedora-gnome-wayland':
        gnome = load_profile('ubuntu-gnome-wayland', directory)
        # Fedora does not grant focus to every CLI-opened private window.
        # Request the witness's explicit dock-like activation before each
        # guarded gesture; the compositor hit-test/focus check still applies.
        value.update(focus=dict(gnome['focus'], raise_before_input=True), compositor=gnome['compositor'])
    if package == 'appimage' and load_profile(desktop, directory).get('file_manager', {}).get('process') == 'nautilus':
        # The packages bring Nautilus an extension. The AppImage has a script, one menu further down.
        value['file_manager'] = {'submenu': 'Scripts'}
    return value
