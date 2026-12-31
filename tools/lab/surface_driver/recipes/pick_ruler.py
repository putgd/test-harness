"""Pick screen color and Pixel ruler, by hotkey, tray menu, main window menu and Settings.

Each check draws a known synthetic swatch or reference rectangle on the independent
GTK proof page (fixtures/proof.py), drives put.gd with real keyboard and pointer input,
and verifies what another application actually pastes from the desktop clipboard along
with live on-screen overlay behavior.
"""
from __future__ import annotations

import re
import shlex
import time

from tools.lab.surface_driver import seen
from tools.lab.surface_driver.api import RecipeBlocked, RecipeFailed, recipe
from tools.lab.surface_driver.catalog import image_modules
from tools.lab.surface_driver.recipes import history, in_turn, selectors, settings, text, tray

# Three high-contrast synthetic RGB swatches with unambiguous hex, rgb and hsl values.
SWATCH_A = (42, 140, 78)     # #2A8C4E, rgb(42, 140, 78), hsl(142, 54%, 36%)
SWATCH_B = (204, 84, 36)     # #CC5424, rgb(204, 84, 36), hsl(17, 70%, 47%)
SWATCH_ALT = (36, 96, 204)   # #2460CC, rgb(36, 96, 204), hsl(219, 70%, 47%)

SWATCH_WIDTH, SWATCH_HEIGHT = 360, 120
RULER_W, RULER_H = 240, 120
RULER_ALT_W, RULER_ALT_H = 180, 140
RULER_WRONG_W, RULER_WRONG_H = 90, 50

LABELS = {'pickcolor': 'Pick screen color', 'ruler': 'Pixel ruler'}
FORMAT_CASES = (
    (1, 'rgb', 'hex', 'rgb(42, 140, 78)'),
    (2, 'hsl', 'hex', 'hsl(142, 54%, 36%)'),
    (0, 'hex', 'rgb', '#2A8C4E'),
)
DIMENSIONS_RE = re.compile(r'^(\d+) × (\d+) px$')


def _tool_available(ctx, action):
    """Block clearly if this desktop or GNOME extension build does not support ACTION."""
    capture = ctx.call('capabilities').get('source', {}).get('capture', {})
    entry = capture.get(action)
    if isinstance(entry, dict) and entry.get('available') is False:
        error = entry.get('error')
        reason = error.get('message') if isinstance(error, dict) else str(error or '')
        ctx.blocked('%s is unavailable on this desktop: %s' % (LABELS[action], reason or 'unavailable'))


def _scale(ctx):
    if ctx.profile.get('session') == 'x11':
        return 1
    return next((s.get('scale', 1) for s in ctx.profile.get('screens', ()) if s.get('head', 0) == 0), 1)


def _pt(ctx, x, y):
    scale = _scale(ctx)
    return round(x * scale), round(y * scale)


def _two_swatch_png(left=SWATCH_A, right=SWATCH_B, width=SWATCH_WIDTH, height=SWATCH_HEIGHT):
    """Side-by-side solid swatches with a sharp vertical seam at width // 2."""
    Image, _, _ = image_modules()
    image = Image.new('RGB', (width, height), left)
    image.paste(right, (width // 2, 0, width, height))
    return text.png(image)


def _solid_swatch_png(color, width=SWATCH_WIDTH, height=SWATCH_HEIGHT):
    Image, _, _ = image_modules()
    return text.png(Image.new('RGB', (width, height), color))


def _reference_box_png(width, height, fill=SWATCH_A, border=(24, 24, 24)):
    """Known-size reference rectangle with a crisp 2 px dark border."""
    Image, _, _ = image_modules()
    image = Image.new('RGB', (width, height), border)
    image.paste(fill, (2, 2, width - 2, height - 2))
    return text.png(image)


def _rgb_near(observed, expected, tolerance=2):
    return all(abs(a - b) <= tolerance for a, b in zip(observed[:3], expected))


def _show_swatch(ctx, page, png_bytes, sample_frac, expected_rgb):
    """Show PNG_BYTES on PAGE and wait until the framebuffer actually renders EXPECTED_RGB there."""
    page.up()
    rect = page.show(png=png_bytes, top=True)
    sx, sy = _pt(ctx, rect[0] + rect[2] * sample_frac[0], rect[1] + rect[3] * sample_frac[1])
    ctx.wait(lambda: _rgb_near(seen.screen(ctx).getpixel((sx, sy)), expected_rgb),
             'the synthetic swatch is drawn on screen', timeout=6, interval=.1)
    return rect


def _overlay_open(ctx):
    """Whether put.gd's screen-tool overlay (Capture region) is currently visible."""
    return tray._selector(ctx, 'Capture region')


def _overlay_stands(ctx):
    """Verify the overlay is observable before testing that a key dismisses it."""
    try:
        ctx.wait(lambda: _overlay_open(ctx), 'the screen-tool overlay is on screen', timeout=5)
    except RecipeFailed:
        ctx.blocked('nothing reports whether the screen-tool overlay is open on this desktop')


def _overlay_closed(ctx, timeout=8):
    ctx.wait(lambda: not _overlay_open(ctx), 'the screen-tool overlay closed', timeout=timeout)


def _tool_description(ctx):
    """Live accessibility description of the open screen tool, or empty string if unavailable."""
    try:
        nodes = ctx.accessible({'name': 'Capture region'})
    except RecipeBlocked:
        return ''
    for node in nodes:
        if node.get('role') not in ('push button', 'button') and node.get('description'):
            return node['description']
    return ''


def _wait_tool_description(ctx, needle, timeout=3):
    """Wait briefly for the live readout description containing NEEDLE; returns '' if AT-SPI omits it."""
    found = ['']

    def ready():
        text_now = _tool_description(ctx)
        if text_now and needle in text_now:
            found[0] = text_now
            return True
        return False

    try:
        ctx.wait(ready, 'live screen-tool readout', timeout=timeout, interval=.15)
    except RecipeFailed:
        return _tool_description(ctx)
    return found[0]


def _trigger_hotkey(ctx, page):
    if getattr(page, 'witness', None):
        page.witness.key(text.CHORD)
    else:
        ctx.keys(text.CHORD)


def _focus_tool(ctx, page, rect):
    """Focus the open screen-tool overlay and return PAGE's current content rectangle."""
    selectors._focus_selector(ctx, 'region')
    return page.now(rect)


def _close_settings(ctx):
    """Close put.gd's main Settings window and wait until it is actually gone."""
    title = ctx.profile['window_titles']['settings']
    if not ctx.windows({'title': title}):
        return
    box = history._wait_window(ctx, 'settings')
    if ctx.accessible({'role': 'push button', 'name': 'Close window', 'pid': box['pid'],
                       'owned': True, 'visible': True, 'showing': True}):
        ctx.click('text:Close window', window='settings')
    else:
        ctx.focus('settings', raise_window=False)
        ctx.keys('Alt+F4')
    ctx.wait(lambda: not ctx.windows({'title': title}), 'Settings window closed', timeout=10)


def _open_from_window(ctx, page, action):
    """Open ACTION from the main window's Copy text split-button menu."""
    label = LABELS[action]
    ctx.text.page = page
    ctx.view('ui.show', {'view': 'history'})
    if text._hyprland(ctx) and text._leaves_full_screen(ctx, page.role):
        history._wait_window(ctx, 'history')
        places = []
        ctx.wait(lambda: places.append({k: v for k, v in ctx.geometry('history').items() if k in ('x', 'y', 'width', 'height')})
                 or len(places) > 1 and places[-1] == places[-2],
                 "put.gd's window keeps its place", interval=.3)
    box, _, point = history._window_node(ctx, 'history', {'name': 'Copy text from region'})
    ctx.focus('history', raise_window=False)
    ctx.click_at(*point, button='right', head=box.get('head', 0))
    ctx.wait(lambda: history._nodes(ctx, name=label + '*'), 'the Copy text menu shows ' + label)
    ctx.frame('copy-text-menu-' + action)
    ctx.click('text:' + label, window='historyRowMenu')


def _open_from_tray(ctx, page, paste, rect, action):
    """Make the tray reachable without covering the target, then click Copy from region ▸ LABEL."""
    ctx.text.page = page
    rect = text.tray_reachable(ctx, rect, paste)
    text.pick_from_tray(ctx, LABELS[action])
    return rect


def _artifacts_count(ctx):
    rows = len(ctx.call('history.list', {'limit': 100}).get('records', []))
    root = ctx.call('settings.get')['document']['archive']['root']
    files = int(ctx.shell('find ' + shlex.quote(root) + ' -type f 2>/dev/null | wc -l')['stdout'].strip() or 0)
    return rows, files


def _expect_no_artifacts(ctx, before_rows, before_files):
    after_rows, after_files = _artifacts_count(ctx)
    ctx.expect(after_rows == before_rows and after_files == before_files,
               'screen tools leave no History row and no file in the local archive')


def _swatch_point(ctx, rect, index):
    """Centre of swatch 0 (left half) or swatch 1 (right half) in framebuffer coordinates."""
    frac_x = .25 if index == 0 else .75
    return _pt(ctx, rect[0] + rect[2] * frac_x, rect[1] + rect[3] * .5)


def _parse_dimensions(value):
    match = DIMENSIONS_RE.fullmatch((value or '').strip())
    return (int(match.group(1)), int(match.group(2))) if match else None


def _matches_span(dims, expected_w, expected_h, tolerance=1):
    return dims is not None and abs(dims[0] - expected_w) <= tolerance and abs(dims[1] - expected_h) <= tolerance


def _sentinel_holds(ctx, scope, before):
    """Verify the sentinel clipboard owner still holds the selection without spawning wl-paste mid-overlay."""
    proc = scope.values.get('sentinel_owner') if hasattr(scope, 'values') else None
    if proc and ctx.profile.get('session') == 'wayland':
        reply = ctx.shell(
            "python3 -c 'from pathlib import Path; import sys; "
            "p = Path(\"/proc\") / sys.argv[1] / \"stat\"; "
            "f = p.read_text().rsplit(\") \", 1)[1].split(); "
            "sys.exit(0 if f[19] == sys.argv[2] and f[0] != \"Z\" else 1)' "
            + shlex.quote(str(proc['pid'])) + ' ' + shlex.quote(str(proc['start']))
        )
        return reply['returncode'] == 0
    return text.clipboard(scope) == before


def _clean_box(ctx, rect, pad=60):
    """Screen crop box around RECT large enough to contain the ruler line and readout pill."""
    screen = seen.screen(ctx)
    x0, y0 = _pt(ctx, rect[0] - pad, rect[1] - pad)
    x1, y1 = _pt(ctx, rect[0] + rect[2] + pad, rect[1] + rect[3] + pad)
    return (max(0, x0), max(0, y0), min(screen.width, x1), min(screen.height, y1))


# ------------------------------------------------------------------ Color picker

@recipe('shortcut.pick-color', desktop_drawn=True, timeout=300, red=in_turn.red)
@in_turn.check
def pick_color_hotkey(ctx):
    """Pick screen color by its bound hotkey copies each clicked swatch's exact hex color.

    Red: the swatch on screen is replaced with another color before picking, so the
    pasted color differs from the expected swatch.
    """
    with text.lane(ctx) as scope:
        _tool_available(ctx, 'pickcolor')
        text.bind(ctx, scope, 'pickcolor', text.CHORD)
        page, paste = ctx.fixture('proof-page'), ctx.fixture('paste-target')
        ctx.text.page = page
        before_rows, before_files = _artifacts_count(ctx)
        two_swatch = _two_swatch_png()
        wrong_swatch = _solid_swatch_png(SWATCH_ALT)
        state = {'rect': _show_swatch(ctx, page, two_swatch, (.25, .5), SWATCH_A)}

        def swap_to_wrong():
            state['rect'] = _show_swatch(ctx, page, wrong_swatch, (.25, .5), SWATCH_ALT)

        def restore_swatches():
            state['rect'] = _show_swatch(ctx, page, two_swatch, (.25, .5), SWATCH_A)

        def pick_swatch(index, expected, label, shows):
            def check():
                before = text.sentinel(scope)
                page.up()
                text.click_page(ctx, page, state['rect'])
                with selectors._portal_scope(ctx):
                    _trigger_hotkey(ctx, page)
                    cur = _focus_tool(ctx, page, state['rect'])
                    px, py = _swatch_point(ctx, cur, index)
                    ctx.hover(px, py)
                    readout = _wait_tool_description(ctx, '#')
                    ctx.frame('pick-hotkey-' + label + '-overlay')
                    ctx.click_at(px, py)
                    ctx.wait(lambda: text.clipboard(scope) != before, 'put.gd copied a color', timeout=15, interval=.2)
                _overlay_closed(ctx)
                got = paste.paste()
                ctx.frame('pick-hotkey-' + label + '-pasted')
                in_turn.found(ctx, route='hotkey', swatch=label, expected=expected, pasted=got, readout=readout)
                ctx.expect(got == expected, shows)
            return check

        first_shows = 'Pick screen color by hotkey copies the exact hex of the first swatch (#2A8C4E)'
        second_shows = 'Pick screen color by hotkey copies the exact hex of the second swatch (#CC5424)'
        in_turn.look(ctx, swap_to_wrong, pick_swatch(0, '#2A8C4E', 'first', first_shows),
                     restore_swatches, shows=first_shows)
        in_turn.look(ctx, swap_to_wrong, pick_swatch(1, '#CC5424', 'second', second_shows),
                     restore_swatches, shows=second_shows)
        _expect_no_artifacts(ctx, before_rows, before_files)
    in_turn.end(ctx)


@recipe('tray.menu-pick-color', 'shell.copy-menu-pick-color', desktop_drawn=True, timeout=360, red=in_turn.red)
@in_turn.check
def pick_color_tray_and_window(ctx):
    """Pick screen color from the tray submenu and from the main window's Copy text menu.

    Red: each route sees a swapped swatch color on screen, so the pasted color differs.
    """
    with text.lane(ctx) as scope:
        _tool_available(ctx, 'pickcolor')
        tray._begin(ctx, show_ui=False)
        page, paste = ctx.fixture('proof-page'), ctx.fixture('paste-target')
        ctx.text.page = page
        before_rows, before_files = _artifacts_count(ctx)
        two_swatch = _two_swatch_png()
        wrong_swatch = _solid_swatch_png(SWATCH_ALT)
        state = {'png': two_swatch, 'sample': SWATCH_A}

        def use_wrong():
            state.update(png=wrong_swatch, sample=SWATCH_ALT)

        def use_right():
            state.update(png=two_swatch, sample=SWATCH_A)

        def run_route(route, swatch_index, expected, shows):
            def check():
                rect = _show_swatch(ctx, page, state['png'], (.25, .5), state['sample'])
                text.click_page(ctx, page, rect)
                before = text.sentinel(scope)
                with selectors._portal_scope(ctx):
                    if route == 'tray':
                        rect = _open_from_tray(ctx, page, paste, rect, 'pickcolor')
                    else:
                        _open_from_window(ctx, page, 'pickcolor')
                    cur = _focus_tool(ctx, page, rect)
                    px, py = _swatch_point(ctx, cur, swatch_index)
                    ctx.hover(px, py)
                    ctx.frame('pick-' + route + '-overlay')
                    ctx.click_at(px, py)
                    ctx.wait(lambda: text.clipboard(scope) != before, 'put.gd copied a color (' + route + ')', timeout=15, interval=.2)
                _overlay_closed(ctx)
                got = paste.paste()
                ctx.frame('pick-' + route + '-pasted')
                in_turn.found(ctx, route=route, expected=expected, pasted=got)
                ctx.expect(got == expected, shows)
            return check

        tray_shows = 'Pick screen color from Copy from region in the tray copies #2A8C4E'
        window_shows = 'Pick screen color from the main window Copy text menu copies #CC5424'
        in_turn.look(ctx, use_wrong, run_route('tray', 0, '#2A8C4E', tray_shows),
                     use_right, shows=tray_shows, names=['tray.menu-pick-color'])
        in_turn.look(ctx, use_wrong, run_route('window', 1, '#CC5424', window_shows),
                     use_right, shows=window_shows, names=['shell.copy-menu-pick-color'])
        _expect_no_artifacts(ctx, before_rows, before_files)
    in_turn.end(ctx)


@recipe('region.pick-color-controls', desktop_drawn=True, timeout=300, red=in_turn.red)
@in_turn.check
def pick_color_controls(ctx):
    """Color picker overlay controls: arrow-key nudge + Enter copy, Esc cancel, and right-click cancel.

    Red: omits the arrow-key nudge before Enter; checks closed before pressing Esc;
    accepts instead of cancelling on Esc and right-click.
    """
    with text.lane(ctx) as scope:
        _tool_available(ctx, 'pickcolor')
        text.bind(ctx, scope, 'pickcolor', text.CHORD)
        page, paste = ctx.fixture('proof-page'), ctx.fixture('paste-target')
        ctx.text.page = page
        rect = _show_swatch(ctx, page, _two_swatch_png(), (.25, .5), SWATCH_A)

        # 1. Arrow-key nudge across the vertical seam between #2A8C4E and #CC5424, then Enter copies.
        nudge_on = [True]
        shows_nudge = 'arrow keys nudge the color picker across pixels and Enter copies the nudged color (#CC5424)'

        def pick_with_nudge():
            before = text.sentinel(scope)
            page.up()
            text.click_page(ctx, page, rect)
            with selectors._portal_scope(ctx):
                _trigger_hotkey(ctx, page)
                cur = _focus_tool(ctx, page, rect)
                # Hover 2 output px inside the left swatch (#2A8C4E); 3 Right presses cross cleanly into #CC5424.
                seam_x, mid_y = _pt(ctx, cur[0] + cur[2] * .5, cur[1] + cur[3] * .5)
                ctx.hover(seam_x - 2, mid_y)
                before_readout = _wait_tool_description(ctx, '#')
                if nudge_on[0]:
                    ctx.keys('Right', 'Right', 'Right')
                after_readout = _wait_tool_description(ctx, '#')
                ctx.frame('pick-nudged-overlay')
                ctx.keys('Return')
                ctx.wait(lambda: text.clipboard(scope) != before, 'Enter copied the color', timeout=15, interval=.2)
            _overlay_closed(ctx)
            got = paste.paste()
            in_turn.found(ctx, nudged=nudge_on[0], before_readout=before_readout, after_readout=after_readout, pasted=got)
            ctx.expect(got == '#CC5424', shows_nudge)

        in_turn.look(ctx, lambda: nudge_on.__setitem__(0, False), pick_with_nudge,
                     lambda: nudge_on.__setitem__(0, True), shows=shows_nudge)

        # 2. Esc closes the overlay cleanly.
        shows_close = 'Esc closes the color picker overlay'
        page.up()
        text.click_page(ctx, page, rect)
        with selectors._portal_scope(ctx):
            _trigger_hotkey(ctx, page)
            cur = _focus_tool(ctx, page, rect)
            ctx.hover(*_swatch_point(ctx, cur, 0))
            _overlay_stands(ctx)
            in_turn.act(ctx, lambda: ctx.keys('Esc'),
                        lambda: ctx.wait(lambda: not _overlay_open(ctx), shows_close, timeout=4),
                        shows=shows_close, kept=in_turn.SCREEN)

        # 3. Esc cancel leaves the desktop clipboard untouched.
        shows_esc_clip = 'Esc cancels Pick screen color without changing the clipboard'
        accept_on_esc = [False]

        def esc_cancel_clipboard():
            before = text.sentinel(scope, b'putgd picker esc sentinel')
            page.up()
            text.click_page(ctx, page, rect)
            with selectors._portal_scope(ctx):
                _trigger_hotkey(ctx, page)
                cur = _focus_tool(ctx, page, rect)
                ctx.hover(*_swatch_point(ctx, cur, 0))
                ctx.keys('Return' if accept_on_esc[0] else 'Esc')
            _overlay_closed(ctx)
            time.sleep(.5)
            got = text.clipboard(scope)
            in_turn.found(ctx, key='Return' if accept_on_esc[0] else 'Esc', clipboard_unchanged=got == before)
            ctx.expect(got == before, shows_esc_clip)

        in_turn.look(ctx, lambda: accept_on_esc.__setitem__(0, True), esc_cancel_clipboard,
                     lambda: accept_on_esc.__setitem__(0, False), shows=shows_esc_clip)

        # 4. Right-click cancel leaves the desktop clipboard untouched.
        shows_rc_clip = 'right-click cancels Pick screen color without changing the clipboard'
        left_on_rc = [False]

        def right_click_cancel():
            before = text.sentinel(scope, b'putgd picker right-click sentinel')
            page.up()
            text.click_page(ctx, page, rect)
            with selectors._portal_scope(ctx):
                _trigger_hotkey(ctx, page)
                cur = _focus_tool(ctx, page, rect)
                px, py = _swatch_point(ctx, cur, 1)
                ctx.click_at(px, py, button='left' if left_on_rc[0] else 'right')
            _overlay_closed(ctx)
            time.sleep(.5)
            got = text.clipboard(scope)
            in_turn.found(ctx, button='left' if left_on_rc[0] else 'right', clipboard_unchanged=got == before)
            ctx.expect(got == before, shows_rc_clip)

        in_turn.look(ctx, lambda: left_on_rc.__setitem__(0, True), right_click_cancel,
                     lambda: left_on_rc.__setitem__(0, False), shows=shows_rc_clip)
    in_turn.end(ctx)


@recipe('capture.color-picker-format', desktop_drawn=True, timeout=480, red=in_turn.red)
@in_turn.check
def pick_color_format(ctx):
    """Choosing #RRGGBB, rgb(r, g, b) or hsl(h, s%, l%) in Settings · Capture formats the picked color.

    Red: reverts colorPickerFormat behind Settings before each pick, so put.gd copies in
    another format instead of the chosen one.
    """
    with text.lane(ctx) as scope:
        _tool_available(ctx, 'pickcolor')
        text.bind(ctx, scope, 'pickcolor', text.CHORD)
        # Seed through Scope so cleanup always restores the baseline colorPickerFormat.
        scope.patch({'preferences': {'colorPickerFormat': 'hex'}})
        page = paste = None
        solid = _solid_swatch_png(SWATCH_A)

        def saved_format(mode):
            ctx.wait(lambda: settings.get(ctx)['document']['preferences'].get('colorPickerFormat', 'hex') == mode,
                     'resident accepted colorPickerFormat=' + mode)
            ctx.wait(lambda: settings.persisted(ctx)['preferences'].get('colorPickerFormat', 'hex') == mode,
                     'persisted colorPickerFormat=' + mode)
            ctx.expect(settings.page(ctx) == 'Capture', 'Settings Capture page remains active')

        for index, mode, other_mode, expected in FORMAT_CASES:
            if page is not None and text._hyprland(ctx):
                text._leaves_full_screen(ctx, page.role)
            settings.opened(ctx, 1, fixture='app-profile')
            if text._hyprland(ctx):
                places = []
                ctx.wait(lambda: places.append({k: v for k, v in ctx.geometry('settings').items() if k in ('x', 'y', 'width', 'height')})
                         or len(places) > 1 and places[-1] == places[-2],
                         'Settings keeps its place', interval=.3)
            ctx.focus('settings', raise_window=True)
            settings.choose(ctx, 'colorPickerFormat', index)
            saved_format(mode)
            ctx.frame('format-' + mode, window='settings')
            _close_settings(ctx)
            if page is None:
                page, paste = ctx.fixture('proof-page'), ctx.fixture('paste-target')
                ctx.text.page = page

            shows = 'Pick screen color copies the swatch in ' + mode + ' format (' + expected + ')'

            def pick_formatted(wanted=expected, fmt=mode, claim=shows):
                rect = _show_swatch(ctx, page, solid, (.5, .5), SWATCH_A)
                text.click_page(ctx, page, rect)
                before = text.sentinel(scope)
                with selectors._portal_scope(ctx):
                    _trigger_hotkey(ctx, page)
                    cur = _focus_tool(ctx, page, rect)
                    px, py = _pt(ctx, cur[0] + cur[2] * .5, cur[1] + cur[3] * .5)
                    ctx.hover(px, py)
                    readout = _wait_tool_description(ctx, 'px')
                    ctx.frame('pick-format-' + fmt + '-overlay')
                    ctx.click_at(px, py)
                    ctx.wait(lambda: text.clipboard(scope) != before, 'put.gd copied a color', timeout=15, interval=.2)
                _overlay_closed(ctx)
                got = paste.paste()
                in_turn.found(ctx, format=fmt, expected=wanted, pasted=got, readout=readout)
                ctx.expect(got == wanted, claim)

            in_turn.look(
                ctx,
                lambda old=other_mode: settings.patch(ctx, {'preferences': {'colorPickerFormat': old}}),
                pick_formatted,
                lambda cur=mode: settings.patch(ctx, {'preferences': {'colorPickerFormat': cur}}),
                shows=shows,
            )
    in_turn.end(ctx)


# ------------------------------------------------------------------ Pixel ruler

@recipe('shortcut.ruler', desktop_drawn=True, timeout=300, red=in_turn.red)
@in_turn.check
def ruler_hotkey(ctx):
    """Pixel ruler by its bound hotkey measures a 240 × 120 px reference box, holds the readout,
    and copies the dimensions on Enter.

    Red: drags a smaller 90 × 50 px span instead of the 240 × 120 px reference box, so the
    readout and copied dimensions do not match.
    """
    with text.lane(ctx) as scope:
        _tool_available(ctx, 'ruler')
        text.bind(ctx, scope, 'ruler', text.CHORD)
        page, paste = ctx.fixture('proof-page'), ctx.fixture('paste-target')
        ctx.text.page = page
        before_rows, before_files = _artifacts_count(ctx)
        ref_png = _reference_box_png(RULER_W, RULER_H)
        rect = _show_swatch(ctx, page, ref_png, (.5, .5), SWATCH_A)
        span = [(RULER_W, RULER_H)]
        shows = 'Pixel ruler by hotkey shows and copies the 240 × 120 px measurement on Enter'

        def measure():
            before = text.sentinel(scope)
            page.up()
            text.click_page(ctx, page, rect)
            with selectors._portal_scope(ctx):
                _trigger_hotkey(ctx, page)
                cur = _focus_tool(ctx, page, rect)
                dw, dh = span[0]
                x0, y0 = _pt(ctx, cur[0], cur[1])
                ctx.drag((x0, y0), (x0 + dw, y0 + dh))
                # Releasing the drag holds the measurement on screen without copying yet.
                ctx.expect(_overlay_open(ctx), 'the pixel ruler stays open after drag release')
                ctx.expect(_sentinel_holds(ctx, scope, before), 'drag release holds the measurement without copying yet')
                readout = _wait_tool_description(ctx, '×')
                ctx.frame('ruler-hotkey-held')
                ctx.keys('Return')
                ctx.wait(lambda: text.clipboard(scope) != before, 'Enter copied the ruler measurement', timeout=15, interval=.2)
            _overlay_closed(ctx)
            got = paste.paste()
            ctx.frame('ruler-hotkey-pasted')
            dims = _parse_dimensions(got)
            readout_ok = (not readout) or (
                got in readout and 'Diagonal ' in readout and '→' in readout and 'Enter or Ctrl+C to copy' in readout
            )
            in_turn.found(ctx, route='hotkey', dragged=list(span[0]), expected=[RULER_W, RULER_H],
                          pasted=got, readout=readout)
            ctx.expect(_matches_span(dims, RULER_W, RULER_H) and readout_ok, shows)

        in_turn.look(ctx, lambda: span.__setitem__(0, (RULER_WRONG_W, RULER_WRONG_H)), measure,
                     lambda: span.__setitem__(0, (RULER_W, RULER_H)), shows=shows)
        _expect_no_artifacts(ctx, before_rows, before_files)
    in_turn.end(ctx)


@recipe('tray.menu-ruler', 'shell.copy-menu-ruler', desktop_drawn=True, timeout=360, red=in_turn.red)
@in_turn.check
def ruler_tray_and_window(ctx):
    """Pixel ruler from the tray submenu (Return to copy) and the main window Copy text menu (Ctrl+C to copy).

    Red: drags a 90 × 50 px span instead of each route's reference rectangle, so each route's
    copied measurement fails in turn.
    """
    with text.lane(ctx) as scope:
        _tool_available(ctx, 'ruler')
        tray._begin(ctx, show_ui=False)
        page, paste = ctx.fixture('proof-page'), ctx.fixture('paste-target')
        ctx.text.page = page
        before_rows, before_files = _artifacts_count(ctx)
        wrong_span = [False]

        def run_route(route, width, height, copy_key, shows):
            ref_png = _reference_box_png(width, height)

            def check():
                rect = _show_swatch(ctx, page, ref_png, (.5, .5), SWATCH_A)
                text.click_page(ctx, page, rect)
                before = text.sentinel(scope)
                with selectors._portal_scope(ctx):
                    if route == 'tray':
                        rect = _open_from_tray(ctx, page, paste, rect, 'ruler')
                    else:
                        _open_from_window(ctx, page, 'ruler')
                    cur = _focus_tool(ctx, page, rect)
                    dw, dh = (RULER_WRONG_W, RULER_WRONG_H) if wrong_span[0] else (width, height)
                    x0, y0 = _pt(ctx, cur[0], cur[1])
                    ctx.drag((x0, y0), (x0 + dw, y0 + dh))
                    readout = _wait_tool_description(ctx, '×')
                    ctx.frame('ruler-' + route + '-held')
                    ctx.keys(copy_key)
                    ctx.wait(lambda: text.clipboard(scope) != before,
                             'put.gd copied the ruler measurement (' + route + ')', timeout=15, interval=.2)
                _overlay_closed(ctx)
                got = paste.paste()
                ctx.frame('ruler-' + route + '-pasted')
                dims = _parse_dimensions(got)
                in_turn.found(ctx, route=route, copy_key=copy_key, dragged=[dw, dh],
                              expected=[width, height], pasted=got, readout=readout)
                ctx.expect(_matches_span(dims, width, height), shows)
            return check

        tray_shows = 'Pixel ruler from Copy from region in the tray copies 240 × 120 px on Return'
        window_shows = 'Pixel ruler from the main window Copy text menu copies 180 × 140 px on Ctrl+C'
        in_turn.look(ctx, lambda: wrong_span.__setitem__(0, True),
                     run_route('tray', RULER_W, RULER_H, 'Return', tray_shows),
                     lambda: wrong_span.__setitem__(0, False),
                     shows=tray_shows, names=['tray.menu-ruler'])
        in_turn.look(ctx, lambda: wrong_span.__setitem__(0, True),
                     run_route('window', RULER_ALT_W, RULER_ALT_H, 'Ctrl+C', window_shows),
                     lambda: wrong_span.__setitem__(0, False),
                     shows=window_shows, names=['shell.copy-menu-ruler'])
        _expect_no_artifacts(ctx, before_rows, before_files)
    in_turn.end(ctx)


@recipe('region.ruler-controls', desktop_drawn=True, timeout=300, red=in_turn.red)
@in_turn.check
def ruler_controls(ctx):
    """Pixel ruler overlay controls: re-dragging replaces the held measurement, Ctrl+C copies,
    Esc clears the held overlay off screen without touching the clipboard, and right-click cancels.

    Red: skips the second drag before Ctrl+C; checks cleared before pressing Esc; accepts with
    Return instead of cancelling on Esc and right-click.
    """
    with text.lane(ctx) as scope:
        _tool_available(ctx, 'ruler')
        text.bind(ctx, scope, 'ruler', text.CHORD)
        page, paste = ctx.fixture('proof-page'), ctx.fixture('paste-target')
        ctx.text.page = page
        rect = _show_swatch(ctx, page, _reference_box_png(RULER_W, RULER_H), (.5, .5), SWATCH_A)

        # 1. A second drag while held replaces the measurement, and Ctrl+C copies the new span.
        remeasure_on = [True]
        shows_remeasure = 'a second drag replaces the held ruler measurement and Ctrl+C copies 240 × 120 px'

        def remeasure_and_copy():
            before = text.sentinel(scope)
            page.up()
            text.click_page(ctx, page, rect)
            with selectors._portal_scope(ctx):
                _trigger_hotkey(ctx, page)
                cur = _focus_tool(ctx, page, rect)
                x0, y0 = _pt(ctx, cur[0], cur[1])
                ctx.drag((x0, y0), (x0 + RULER_WRONG_W, y0 + RULER_WRONG_H))
                first_readout = _wait_tool_description(ctx, '×')
                if remeasure_on[0]:
                    ctx.drag((x0, y0), (x0 + RULER_W, y0 + RULER_H))
                second_readout = _wait_tool_description(ctx, '×')
                ctx.frame('ruler-remeasured')
                ctx.keys('Ctrl+C')
                ctx.wait(lambda: text.clipboard(scope) != before, 'Ctrl+C copied the measurement', timeout=15, interval=.2)
            _overlay_closed(ctx)
            got = paste.paste()
            dims = _parse_dimensions(got)
            in_turn.found(ctx, remeasured=remeasure_on[0], first_readout=first_readout,
                          second_readout=second_readout, pasted=got)
            ctx.expect(_matches_span(dims, RULER_W, RULER_H), shows_remeasure)

        in_turn.look(ctx, lambda: remeasure_on.__setitem__(0, False), remeasure_and_copy,
                     lambda: remeasure_on.__setitem__(0, True), shows=shows_remeasure)

        # 2. Esc closes a held pixel ruler and clears its overlay off screen.
        shows_clear = 'Esc closes the held pixel ruler and clears the overlay off screen'
        rect = _show_swatch(ctx, page, _reference_box_png(RULER_W, RULER_H), (.5, .5), SWATCH_A)
        text.click_page(ctx, page, rect)
        box = _clean_box(ctx, rect)
        clean = seen.screen(ctx).crop(box)
        with selectors._portal_scope(ctx):
            _trigger_hotkey(ctx, page)
            cur = _focus_tool(ctx, page, rect)
            x0, y0 = _pt(ctx, cur[0], cur[1])
            ctx.drag((x0, y0), (x0 + RULER_W, y0 + RULER_H))
            ctx.frame('ruler-before-esc')
            _overlay_stands(ctx)

            def cleared():
                ctx.wait(lambda: not _overlay_open(ctx) and seen.alike(seen.screen(ctx).crop(box), clean) >= .97,
                         shows_clear, timeout=4)

            in_turn.act(ctx, lambda: ctx.keys('Esc'), cleared, shows=shows_clear, kept=in_turn.SCREEN)

        # 3. Esc leaves the desktop clipboard untouched.
        shows_esc_clip = 'Esc closes a held pixel ruler without changing the clipboard'
        accept_on_esc = [False]

        def esc_clipboard():
            before = text.sentinel(scope, b'putgd ruler esc sentinel')
            page.up()
            text.click_page(ctx, page, rect)
            with selectors._portal_scope(ctx):
                _trigger_hotkey(ctx, page)
                cur = _focus_tool(ctx, page, rect)
                x0, y0 = _pt(ctx, cur[0], cur[1])
                ctx.drag((x0, y0), (x0 + RULER_W, y0 + RULER_H))
                ctx.keys('Return' if accept_on_esc[0] else 'Esc')
            _overlay_closed(ctx)
            time.sleep(.5)
            got = text.clipboard(scope)
            in_turn.found(ctx, key='Return' if accept_on_esc[0] else 'Esc', clipboard_unchanged=got == before)
            ctx.expect(got == before, shows_esc_clip)

        in_turn.look(ctx, lambda: accept_on_esc.__setitem__(0, True), esc_clipboard,
                     lambda: accept_on_esc.__setitem__(0, False), shows=shows_esc_clip)

        # 4. Right-click cancels the pixel ruler without changing the clipboard.
        shows_rc_clip = 'right-click cancels the pixel ruler without changing the clipboard'
        accept_on_rc = [False]

        def right_click_cancel():
            before = text.sentinel(scope, b'putgd ruler right-click sentinel')
            page.up()
            text.click_page(ctx, page, rect)
            with selectors._portal_scope(ctx):
                _trigger_hotkey(ctx, page)
                cur = _focus_tool(ctx, page, rect)
                x0, y0 = _pt(ctx, cur[0], cur[1])
                ctx.drag((x0, y0), (x0 + RULER_W, y0 + RULER_H))
                if accept_on_rc[0]:
                    ctx.keys('Return')
                else:
                    ctx.click_at(*_pt(ctx, cur[0] + cur[2] * .5, cur[1] + cur[3] * .5), button='right')
            _overlay_closed(ctx)
            time.sleep(.5)
            got = text.clipboard(scope)
            in_turn.found(ctx, accepted=accept_on_rc[0], clipboard_unchanged=got == before)
            ctx.expect(got == before, shows_rc_clip)

        in_turn.look(ctx, lambda: accept_on_rc.__setitem__(0, True), right_click_cancel,
                     lambda: accept_on_rc.__setitem__(0, False), shows=shows_rc_clip)
    in_turn.end(ctx)
