"""What the rest of Settings does: redaction list, annotation defaults, preview storage,
hotkey delay, auto-scroll from the top, AppImage command-line tools, version count and
recording names.

Every choice is made through the Settings window with real input and judged by what a person
gets afterward (saved pixels, disk files, measured wait, stitched rows, executable shims or
saved recording filenames), never by put.gd's word alone.
"""
from __future__ import annotations

import contextlib
from datetime import datetime
import json
import re
import shlex
import time

from tools.lab.surface_driver.api import recipe
from tools.lab.surface_driver.fixtures import recordings, text_truth as truth
from tools.lab.surface_driver.profiles import allow_missing_object_names
from . import breaks, editor, history, in_turn, settings, settings_effects, text
from .settings_input import click as live_click, collapse, enter_text, field_click

_MISSING = object()

# Settings sections by index in settings.SECTIONS.
GENERAL = 0
CAPTURE = 1
ADVANCED = 3
SAVE_SHARE = 4
TEXT_REDACTION = 5


def _register_controls(ctx):
    """Register Settings controls for desktops whose Qt does not export objectName to AT-SPI."""
    known = ctx.profile.get('settings', {}).get('live_controls')
    if known is not None:
        for control, query in (
            ('quickRedactTerms', {'name': 'Words and phrases', 'role': 'text'}),
            ('quickRedactPatterns', {'name': 'Regular expressions', 'role': 'text'}),
            ('annotationEditor', {'name': '*', 'role': 'combo box', 'label': 'Editor'}),
            ('annotationTool', {'name': '*', 'role': 'combo box', 'label': 'Tool'}),
            ('annotationColor', {'name': '#*', 'role': 'push button'}),
            ('annotationSize', {'name': 'Line width', 'role': 'spin button'}),
            ('resetAnnotations', {'name': 'Reset Photo', 'role': 'push button'}),
            ('previewCacheChoice', {'name': '*', 'role': 'combo box', 'label': 'Rolling cache limit'}),
            ('unlimitedPreviews', {'name': 'No storage limit', 'role': 'check box'}),
            ('scanPreviews', {'name': 'Regenerate missing previews\u2026', 'role': 'push button'}),
            ('restorePreviews', {'name': 'Restore previews', 'role': 'push button'}),
            ('previewCleanup', {'name': 'Clear previews', 'role': '*'}),
            ('captureDelaySeconds', {'name': '*', 'role': 'combo box', 'label': 'Wait before capturing'}),
            ('captureDelayShortcuts', {'name': 'Also delay captures started by a hotkey', 'role': 'check box'}),
            ('scrollCaptureAutoScroll', {'name': 'Start with auto-scroll', 'role': 'check box'}),
            ('scrollCaptureFromTop', {'name': 'Auto-scroll goes to the top first', 'role': 'check box'}),
            ('commandLineTools', {'name': 'Add putgd and putgd-cli to ~/.local/bin', 'role': 'check box'}),
            ('sendVersionCount', {'name': 'Send an anonymous version count', 'role': 'check box'}),
            ('versionCountDetails', {'name': 'What the count sends', 'role': 'push button'}),
            ('customFileNamePatternToggle', {'name': 'Custom file-name pattern', 'role': 'push button'}),
            ('recordingTemplate', {'name': 'Recordings', 'role': 'text'}),
        ):
            known.setdefault(control, query)
    live = ctx.profile.get('live_controls')
    if live is not None:
        live.setdefault('versionCountFields', {'name': 'Daily for app.put.gd/versions*', 'role': 'label'})
        live.setdefault('commandLineToolsStatus', {'name': '*~/.local/bin*', 'role': 'label'})


def _at_or_default(document, path, default):
    try:
        return settings.at(document, path)
    except KeyError:
        return default


def _saved(ctx, path, value, section, *, default=_MISSING):
    """Wait until the resident and config.json both hold VALUE, respecting omitted defaults."""
    def matches(document):
        if default is _MISSING:
            return settings.value_is(document, path, value)
        return _at_or_default(document, path, default) == value

    ctx.wait(lambda: matches(settings.get(ctx)['document']), path + ' accepted by resident')
    ctx.wait(lambda: matches(settings.persisted(ctx)), path + ' persisted')
    ctx.expect(settings.page(ctx) == settings.SECTIONS[section], 'expected Settings page remains active')


def _replace_field(ctx, control, value):
    """Replace text in a Settings text or multi-line field with real input; empty clears it."""
    field_click(ctx, control)
    ctx.keys('Ctrl+A')
    if not value:
        ctx.keys('BackSpace')
    elif any(ch in value for ch in '\\{}') and (
        ctx.profile.get('settings', {}).get('clipboard_write_command')
        or ctx.profile.get('desktop') == 'ubuntu-gnome-x11'
    ):
        breaks.write_clipboard(ctx, value)
        ctx.wait(lambda: ctx.clipboard_matches(value), 'the clipboard holds the text to paste')
        ctx.keys('Ctrl+A', 'Ctrl+V')
    else:
        enter_text(ctx, value)
    ctx.keys('Tab')
    ctx.frame('keys-after-' + control, window='settings')


@contextlib.contextmanager
def _window(ctx, name, title_regex, accessible_query):
    """Temporarily register a modal child window for X11 and Wayland profiles alike."""
    windows = ctx.profile.setdefault('windows', {})
    titles = ctx.profile.setdefault('window_titles', {})
    old_win = windows.get(name)
    old_title = titles.get(name)
    entry = dict(old_win or {})
    entry['title'] = title_regex
    if ctx.profile.get('session') == 'wayland' and accessible_query:
        entry['accessible'] = accessible_query
    windows[name] = entry
    titles[name] = title_regex
    try:
        yield
    finally:
        if old_win is None:
            windows.pop(name, None)
        else:
            windows[name] = old_win
        if old_title is None:
            titles.pop(name, None)
        else:
            titles[name] = old_title


def _setting(ctx, broken, restored, seen, *, shows):
    """Like in_turn.setting, with explicit RESTORED values so omitted optional keys never patch as null."""
    return in_turn.look(
        ctx,
        lambda: settings.patch(ctx, broken),
        seen,
        lambda: settings.patch(ctx, restored),
        shows=shows,
    )


def _missing_object_names(ctx):
    return ctx.profile.get('at_spi', {}).get('object_names') is False or allow_missing_object_names(ctx)


def _label_text(ctx, name, fallback_substring=None, *, require_showing=True):
    """Visible text of a Settings label, supporting desktops without objectName export."""
    pid = ctx.geometry('settings')['pid']
    base = {'owned': True, 'visible': True, 'pid': pid}
    if require_showing:
        base['showing'] = True
    if _missing_object_names(ctx) and fallback_substring:
        nodes = ctx.accessible({**base, 'role': 'label'})
        for node in nodes:
            body = (node.get('text') or node.get('name') or '').replace('\u2011', '-')
            if fallback_substring in body:
                return body
        return ''
    nodes = ctx.accessible({**base, 'objectName': name})
    return (nodes[0].get('text') or nodes[0].get('name') or '').replace('\u2011', '-') if len(nodes) == 1 else ''


# --- 1. Redaction list (Text & redaction)

REDACT_SIZE = 22
REDACT_TERM = 'SYNTHWORD42'
REDACT_PATTERN = r'\bCASE-\d{4}\b'
REDACT_MATCH = 'CASE-7391'
REDACT_ORDINARY = 'lemons'
# Four lines with ordinary_lines(width=640) produce 640x320, matching editor._session's fixture check.
REDACT_LINES = [
    'Bright lemons grow in summer.',
    'Code ' + REDACT_TERM + ' and ' + REDACT_MATCH + ' here.',
    'Before the kettle boils.',
    'The hillside is green.',
]


@recipe('settings.redaction-list', needs=editor.IMAGE, timeout=480, red=in_turn.red)
@in_turn.check
def redaction_list(ctx):
    """Adding a word and a regular expression in Settings makes Quick redact > My redaction list
    cover both in the saved image while leaving other text intact; removing them stops redacting.
    Red: put.gd goes on with the old list behind the page."""
    _register_controls(ctx)
    with text.lane(ctx) as scope:
        text.text_available(ctx)
        path = text.ordinary_lines(ctx, scope, 'redact-list', REDACT_LINES, size=REDACT_SIZE, width=640)
        term_box, pattern_box, ordinary_box = text.word_boxes(
            ctx, REDACT_LINES, REDACT_SIZE, [REDACT_TERM, REDACT_MATCH, REDACT_ORDINARY]
        )
        original = text.pixels(text.read_file(ctx, path))

        settings.opened(ctx, TEXT_REDACTION, fixture='app-profile')
        ctx.focus('settings', raise_window=True)
        _replace_field(ctx, 'quickRedactTerms', REDACT_TERM)
        _saved(ctx, 'preferences.quickRedactTerms', [REDACT_TERM], TEXT_REDACTION, default=[])
        _replace_field(ctx, 'quickRedactPatterns', REDACT_PATTERN)
        _saved(ctx, 'preferences.quickRedactPatterns', [REDACT_PATTERN], TEXT_REDACTION, default=[])
        settings.frame(ctx, 'list-added', TEXT_REDACTION)
        history._close_window(ctx, 'settings')

        def run_list(label):
            with editor._session(ctx, path=path) as operation:
                editor._tool(ctx, operation, 'redact')
                marks = lambda: editor._inspect(ctx, operation)['shapes']
                pid = ctx.geometry('editor')['pid']

                def editor_labels():
                    return {
                        (n.get('text') or n.get('name') or '').strip()
                        for n in ctx.accessible({'owned': True, 'pid': pid, 'visible': True, 'showing': True, 'role': 'label'})
                        if (n.get('text') or n.get('name') or '').strip()
                    }

                before_labels = editor_labels()
                ctx.click('quickRedact', window='editor')
                ctx.profile.setdefault('windows', {})['quickRedactMenu'] = {'owner': 'editor', 'popup': True, 'title': '.*'}
                ctx.click('text:My redaction list', window='quickRedactMenu')

                def finished():
                    fresh = [line for line in editor_labels() - before_labels if not line.startswith('Recognizing')]
                    return bool(fresh)

                ctx.wait(finished, 'Quick redact finishes', timeout=40)
                placed = marks()
                saved = editor._saved(ctx, operation)
                in_turn.picture(ctx, label, saved)
                return placed, saved

        covers = 'Quick redact covers both the saved word and the saved pattern while sparing other words'
        uncovers = 'clearing the redaction list leaves the word and pattern readable'

        def covered():
            placed, saved = run_list('redacted-by-list')
            still_visible = [item['kind'] for item in truth.visible(saved, original, [term_box, pattern_box])]
            ordinary_seen = bool(truth.visible(saved, original, [ordinary_box]))
            in_turn.found(
                ctx,
                marks=len(placed),
                still_readable=still_visible,
                ordinary_word_readable=ordinary_seen,
            )
            ctx.expect(
                len(placed) >= 2
                and not still_visible
                and ordinary_seen
                and not truth.blackened(saved, placed)
                and not truth.outside_changed(saved, original, placed),
                covers,
            )

        _setting(
            ctx,
            {'preferences': {'quickRedactTerms': [], 'quickRedactPatterns': []}},
            {'preferences': {'quickRedactTerms': [REDACT_TERM], 'quickRedactPatterns': [REDACT_PATTERN]}},
            covered,
            shows=covers,
        )

        settings.opened(ctx, TEXT_REDACTION, fixture='app-profile')
        ctx.focus('settings', raise_window=True)
        _replace_field(ctx, 'quickRedactTerms', '')
        _saved(ctx, 'preferences.quickRedactTerms', [], TEXT_REDACTION, default=[])
        _replace_field(ctx, 'quickRedactPatterns', '')
        _saved(ctx, 'preferences.quickRedactPatterns', [], TEXT_REDACTION, default=[])
        settings.frame(ctx, 'list-cleared', TEXT_REDACTION)
        history._close_window(ctx, 'settings')

        def uncovered():
            placed, saved = run_list('unredacted-after-clear')
            readable = [item['kind'] for item in truth.visible(saved, original, [term_box, pattern_box])]
            in_turn.found(ctx, marks=len(placed), readable_words=readable)
            ctx.expect(len(placed) == 0 and len(readable) == 2, uncovers)

        _setting(
            ctx,
            {'preferences': {'quickRedactTerms': [REDACT_TERM], 'quickRedactPatterns': [REDACT_PATTERN]}},
            {'preferences': {'quickRedactTerms': [], 'quickRedactPatterns': []}},
            uncovered,
            shows=uncovers,
        )
    in_turn.end(ctx)


# --- 2. Annotation defaults (Advanced)

ANNOTATION_COLOR = '#12ab34'
ANNOTATION_RGB = (0x12, 0xAB, 0x34)
ANNOTATION_DEFAULT_RGB = (0xDC, 0x26, 0x26)
ANNOTATION_SIZE = 12


@recipe('advanced.annotation-defaults', needs=editor.IMAGE, timeout=420, red=in_turn.red)
@in_turn.check
def annotation_defaults(ctx):
    """Changing the Photo Rectangle default colour and thickness in Settings makes a freshly opened
    editor draw a new rectangle in that colour and thickness without touching any editor style controls.
    Red: put.gd goes on with the factory colour or thickness behind the page."""
    _register_controls(ctx)
    settings.opened(ctx, ADVANCED, fixture='app-profile')
    ctx.focus('settings', raise_window=True)
    # Tool order in AnnotationDefaults.h: step(0), arrow(1), line(2), rectangle(3), ...
    settings.choose(ctx, 'annotationTool', 3)
    with _window(
        ctx,
        'colorPicker',
        '^Custom color — put.gd$',
        {'name': 'Custom color \u2014 put.gd', 'visible': True, 'showing': True},
    ):
        live_click(ctx, 'annotationColor')
        ctx.wait(lambda: settings.visible(ctx, '^Custom color — put.gd$'), 'the custom color picker opens')
        ctx.click('class:QLineEdit', window='colorPicker')
        ctx.keys('Ctrl+A')
        ctx.type_text(ANNOTATION_COLOR)
        ctx.frame('annotation-color-picker', window='colorPicker')
        ctx.click('text:Use color', window='colorPicker')
        ctx.wait(lambda: not settings.visible(ctx, '^Custom color — put.gd$'), 'Use color closes the picker')
    _saved(ctx, 'preferences.annotationDefaults.photo.rectangle.color', ANNOTATION_COLOR, ADVANCED)
    settings.replace(ctx, 'annotationSize', str(ANNOTATION_SIZE))
    _saved(ctx, 'preferences.annotationDefaults.photo.rectangle.size', ANNOTATION_SIZE, ADVANCED)
    settings.frame(ctx, 'annotation-defaults-set', ADVANCED)
    history._close_window(ctx, 'settings')

    def place_rectangle(label):
        with editor._session(ctx) as op:
            editor._tool(ctx, op, 'rectangle')
            mark = editor._place(ctx, op, 'rectangle')
            rect = editor._shape(ctx, op, mark)['rect']
            saved = editor._saved(ctx, op)
            in_turn.picture(ctx, label, saved)
            x, y, _, h = rect
            # Measure stroke width across the left edge over the fixture background, as editor.py does.
            drawn = len(editor._changed(saved, [x - 20, y + h * 3 // 4, 40, 1]))
            colours = set(saved.getdata())
            return ANNOTATION_RGB in colours, ANNOTATION_DEFAULT_RGB in colours, drawn

    colour_shows = 'a new rectangle in a fresh editor is saved in the default colour set in Settings'
    width_shows = 'a new rectangle in a fresh editor is saved at the default line width set in Settings'

    def has_colour():
        has_new, has_old, drawn = place_rectangle('default-colour')
        in_turn.found(ctx, expected_colour=ANNOTATION_COLOR, has_new_colour=has_new, has_old_red=has_old, drawn_width_px=drawn)
        ctx.expect(has_new and not has_old, colour_shows)

    def has_width():
        has_new, has_old, drawn = place_rectangle('default-width')
        in_turn.found(ctx, expected_width_px=ANNOTATION_SIZE, drawn_width_px=drawn, has_new_colour=has_new)
        ctx.expect(ANNOTATION_SIZE - 2 <= drawn <= ANNOTATION_SIZE + 2, width_shows)

    try:
        wanted_rect = {'preferences': {'annotationDefaults': {'photo': {'rectangle': {'color': ANNOTATION_COLOR, 'size': ANNOTATION_SIZE}}}}}
        _setting(
            ctx,
            {'preferences': {'annotationDefaults': {'photo': {'rectangle': {'color': '#dc2626', 'size': ANNOTATION_SIZE}}}}},
            wanted_rect,
            has_colour,
            shows=colour_shows,
        )
        _setting(
            ctx,
            {'preferences': {'annotationDefaults': {'photo': {'rectangle': {'color': ANNOTATION_COLOR, 'size': 4}}}}},
            wanted_rect,
            has_width,
            shows=width_shows,
        )
    finally:
        settings.patch(ctx, {'preferences': {'annotationDefaults': {'photo': 'reset'}}})
    in_turn.end(ctx)


# --- 3. Preview storage (Advanced)

PREVIEW_INSPECT = '''import json, os, pathlib, sys
root = pathlib.Path(sys.argv[1])
item_id = sys.argv[2]
assert root.is_absolute() and root.resolve() != (pathlib.Path.home() / '.local' / 'share' / 'putgd' / 'previews').resolve()
thumb = root / (item_id + '.png')
detail = root / 'detail' / (item_id + '.png')
def info(p):
    if not p.is_file() or p.is_symlink():
        return {'exists': False, 'bytes': 0, 'png': False}
    data = p.read_bytes()
    return {'exists': True, 'bytes': len(data), 'png': data.startswith(b'\\x89PNG\\r\\n\\x1a\\n')}
print(json.dumps({'thumb': info(thumb), 'detail': info(detail)}))
'''


def _preview_files(ctx, previews_dir, item_id):
    reply = ctx.shell('python3 -c ' + ' '.join(map(shlex.quote, (PREVIEW_INSPECT, previews_dir, item_id))))
    ctx.expect(reply['returncode'] == 0, 'private preview directory can be inspected')
    return json.loads(reply['stdout'])


@recipe('advanced.preview-storage', needs=('diagnostics-upload',), timeout=480, red=in_turn.red)
@in_turn.check
def preview_storage(ctx):
    """Clear all previews deletes preview files on disk, Regenerate missing previews restores them
    from the local copy, and setting Rolling cache limit to Disabled stops new uploads from writing
    preview files. Red: checked before clearing/restoring, and with a 1 GB limit behind the page."""
    _register_controls(ctx)
    settings.opened(ctx, ADVANCED, fixture='diagnostics-upload')
    ctx._fixture_manager.scope.initialize()
    previews_dir = ctx.fixture('app-profile').data_dir + '/putgd/previews'
    original_budget = settings.get(ctx)['document']['retention'].get('previewCacheBytes', 1073741824)
    turn = iter(range(1, 20))

    def upload_image():
        n = next(turn)
        item = settings_effects._upload(
            ctx, settings_effects._files(ctx, 'prev%d' % n, **{'prev%d__png' % n: n})
        )['items'][0]
        return item['artifact']['id']

    first_id = upload_image()
    ctx.wait(lambda: _preview_files(ctx, previews_dir, first_id)['thumb']['png'], 'first upload writes a preview PNG on disk')

    cleared_shows = 'Clear all previews removes the preview files from disk'
    restored_shows = 'Regenerate missing previews restores the thumbnail PNG on disk'
    disabled_shows = 'with Rolling cache limit set to Disabled, a new upload writes no preview file on disk'

    def click_clear_all():
        ctx.focus('settings', raise_window=True)
        live_click(ctx, 'previewCleanup')
        pid = ctx.geometry('settings')['pid']
        ctx.wait(
            lambda: any(
                n.get('name') == 'Clear all previews\u2026'
                for n in ctx.accessible({'owned': True, 'pid': pid, 'visible': True, 'showing': True, 'role': 'menu item'})
            ),
            'Clear previews menu opens',
        )
        with _window(
            ctx,
            'previewConfirm',
            '^History preview storage — put.gd$',
            {'role': 'alert', 'visible': True, 'showing': True},
        ):
            ctx.click('text:Clear all previews\u2026', window='settingsMenu')
            ctx.wait(lambda: settings.visible(ctx, '^History preview storage — put.gd$'), 'Clear all previews asks to confirm')
            ctx.focus('previewConfirm')
            ctx.frame('clear-previews-confirm', window='previewConfirm')
            ctx.click('text:Clear all previews\u2026', window='previewConfirm')
            ctx.wait(lambda: not settings.visible(ctx, '^History preview storage — put.gd$'), 'confirmation closes')

    def previews_cleared():
        def gone():
            info = _preview_files(ctx, previews_dir, first_id)
            return not info['thumb']['exists'] and not info['detail']['exists']

        try:
            ctx.wait(gone, cleared_shows, timeout=3 if ctx.broken else 15)
        finally:
            in_turn.found(ctx, after_clear=_preview_files(ctx, previews_dir, first_id))

    def click_regenerate():
        ctx.focus('settings', raise_window=True)
        live_click(ctx, 'scanPreviews')
        pid = ctx.geometry('settings')['pid']
        ctx.wait(
            lambda: any(
                (n.get('objectName') == 'restorePreviews' or n.get('name') == 'Restore previews')
                and n.get('enabled') is not False
                for n in ctx.accessible({'owned': True, 'pid': pid, 'visible': True, 'showing': True})
            ),
            'scan finds the local copy and offers Restore previews',
            timeout=30,
        )
        live_click(ctx, 'restorePreviews')

    def previews_restored():
        try:
            ctx.wait(lambda: _preview_files(ctx, previews_dir, first_id)['thumb']['png'], restored_shows, timeout=3 if ctx.broken else 30)
        finally:
            in_turn.found(ctx, after_restore=_preview_files(ctx, previews_dir, first_id))

    def no_new_preview():
        second_id = upload_image()
        time.sleep(2)
        info = _preview_files(ctx, previews_dir, second_id)
        in_turn.found(ctx, disabled_budget_preview=info)
        ctx.expect(not info['thumb']['exists'] and not info['detail']['exists'], disabled_shows)

    try:
        in_turn.act(ctx, click_clear_all, previews_cleared, shows=cleared_shows)
        in_turn.act(ctx, click_regenerate, previews_restored, shows=restored_shows)
        ctx.focus('settings', raise_window=True)
        settings.choose(ctx, 'previewCacheChoice', 0)
        _saved(ctx, 'retention.previewCacheBytes', 0, ADVANCED)
        settings.frame(ctx, 'previews-disabled', ADVANCED)
        _setting(ctx, {'retention': {'previewCacheBytes': 1073741824}}, {'retention': {'previewCacheBytes': 0}}, no_new_preview, shows=disabled_shows)
    finally:
        settings.patch(ctx, {'retention': {'previewCacheBytes': original_budget}})
    in_turn.end(ctx)


# --- 4. Delay for hotkeys (Capture)

TERMINAL = ('completed', 'failed', 'partial', 'cancelled')


def _disk_wait_seconds(ctx, operation):
    """Seconds between operation creation and the saved file's mtime on disk."""
    created = datetime.fromisoformat(operation['created'].replace('Z', '+00:00')).timestamp()
    path = operation['items'][0]['local']['path']
    stat = ctx.shell('stat -c %.3Y ' + shlex.quote(path))
    ctx.expect(stat['returncode'] == 0, 'the captured file exists on disk')
    return round(float(stat['stdout'].strip()) - created, 2)


@recipe('capture.delay-hotkeys', desktop_drawn=True, timeout=420, red=in_turn.red)
@in_turn.check
def delay_hotkeys(ctx):
    """With a 3-second capture delay, a capture started by hotkey runs immediately while
    Also delay captures started by a hotkey is off, and waits ~3 seconds once switched on.
    Red: put.gd uses the opposite hotkey-delay setting behind the page."""
    _register_controls(ctx)
    with text.lane(ctx) as scope:
        text.bind(ctx, scope, 'monitor', text.CHORD)
        settings.opened(ctx, CAPTURE, fixture='app-profile')
        ctx.focus('settings', raise_window=True)
        settings.choose(ctx, 'captureDelaySeconds', 1)
        _saved(ctx, 'preferences.captureDelaySeconds', 3, CAPTURE, default=0)
        ctx.expect(
            not settings.get(ctx)['document']['preferences'].get('captureDelayShortcuts', False),
            'Also delay captures started by a hotkey is off at first',
        )
        settings.frame(ctx, 'delay-3s-hotkeys-off', CAPTURE)

        def trigger_hotkey(check_still_waiting=False):
            before = {o['id'] for o in settings.call(ctx, 'operation.recent')['operations']}
            started = time.monotonic()
            ctx.keys(text.CHORD)
            op = ctx.wait(
                lambda: next(
                    (o for o in settings.call(ctx, 'operation.recent')['operations'] if o['id'] not in before and o.get('action') == 'monitor'),
                    None,
                ),
                'the hotkey starts Capture monitor',
                timeout=15,
                interval=0.1,
            )
            still_waiting = None
            if check_still_waiting:
                time.sleep(1.2)
                still_waiting = settings.call(ctx, 'operation.inspect', {'id': op['id']})['state'] not in TERMINAL
            done = ctx.wait(
                lambda: s if (s := settings.call(ctx, 'operation.inspect', {'id': op['id']}))['state'] in TERMINAL else None,
                'the hotkey capture finishes',
                timeout=30,
                interval=0.1,
            )
            wall = round(time.monotonic() - started, 2)
            ctx.expect(done['state'] == 'completed' and len(done.get('items') or ()) == 1, 'one monitor screenshot was saved')
            disk = _disk_wait_seconds(ctx, done)
            return wall, disk, still_waiting

        immediate_shows = 'with hotkey delay off, the hotkey captures immediately without waiting 3 seconds'
        delayed_shows = 'with hotkey delay on, the hotkey waits for the 3-second delay before saving'

        def immediate():
            wall, disk, _ = trigger_hotkey(False)
            in_turn.found(ctx, hotkey_delay='off', wall_seconds=wall, disk_wait_seconds=disk)
            ctx.expect(disk < 2.2, immediate_shows)

        def delayed():
            wall, disk, still_waiting = trigger_hotkey(True)
            in_turn.found(ctx, hotkey_delay='on', still_waiting_at_1_2s=still_waiting, wall_seconds=wall, disk_wait_seconds=disk)
            ctx.expect(still_waiting is True and disk >= 2.5, delayed_shows)

        _setting(ctx, {'preferences': {'captureDelayShortcuts': True}}, {'preferences': {'captureDelayShortcuts': False}}, immediate, shows=immediate_shows)
        ctx.focus('settings', raise_window=True)
        live_click(ctx, 'captureDelayShortcuts')
        _saved(ctx, 'preferences.captureDelayShortcuts', True, CAPTURE, default=False)
        settings.frame(ctx, 'delay-3s-hotkeys-on', CAPTURE)
        _setting(ctx, {'preferences': {'captureDelayShortcuts': False}}, {'preferences': {'captureDelayShortcuts': True}}, delayed, shows=delayed_shows)
    in_turn.end(ctx)


# --- 5. Auto-scroll to the top first (Capture)

START_Y = 1640


@recipe('capture.scroll-from-top', needs=('scroll',), timeout=480, red=in_turn.red)
@in_turn.check
def scroll_from_top(ctx):
    """Switching Auto-scroll goes to the top first on in Settings makes auto-scroll started halfway
    down a page jump back to row 0 and capture the whole page; switching it off captures from the
    scrolled starting position. Red: put.gd uses the opposite setting behind the page."""
    _register_controls(ctx)
    s = ctx.fixture('scroll')
    s.open(rows=100)
    settings.opened(ctx, CAPTURE, fixture='app-profile')
    ctx.focus('settings', raise_window=True)
    ctx.expect(
        not settings.get(ctx)['document']['preferences'].get('scrollCaptureFromTop', False),
        'Auto-scroll goes to the top first is off at first',
    )
    live_click(ctx, 'scrollCaptureFromTop')
    _saved(ctx, 'preferences.scrollCaptureFromTop', True, CAPTURE, default=False)
    settings.frame(ctx, 'from-top-on', CAPTURE)
    history._close_window(ctx, 'settings')
    s.show(s.app)

    from_top_shows = 'with top-first on, auto-scroll from halfway down captures the whole page from row 0'
    from_here_shows = 'with top-first off, auto-scroll from halfway down starts below the top rows'

    def run_capture(label):
        s.again(START_Y)
        start_y = s.state()['y']
        s.begin('putgd')
        s.by_itself()
        if s.view['state'] not in ('done', 'failed', 'cancelled'):
            s.finish()
        picture = s.saved()
        in_turn.picture(ctx, label, picture)
        return picture, start_y

    def captures_from_top():
        picture, start_y = run_capture('scroll-from-top')
        result = s.read(picture)
        in_turn.found(
            ctx,
            from_top='on',
            started_at_y=start_y,
            height=picture.height,
            expected_whole=s.whole(),
            first_row=getattr(result, 'first', None),
            ok=result.ok,
            problems=getattr(result, 'problems', ()),
        )
        ctx.expect(result.ok and getattr(result, 'first', None) == 0, from_top_shows)
        s.over()

    def captures_from_here():
        picture, start_y = run_capture('scroll-from-midway')
        scale = s.state()['dpr']
        expected_height = s.whole() - round(start_y * scale)
        result = s.read(picture, start=start_y, height=expected_height)
        first_row = getattr(result, 'first', None)
        in_turn.found(
            ctx,
            from_top='off',
            started_at_y=start_y,
            height=picture.height,
            expected_midway_height=expected_height,
            first_row=first_row,
            ok=result.ok,
            problems=getattr(result, 'problems', ()),
        )
        ctx.expect(result.ok and first_row is not None and first_row > 5, from_here_shows)
        s.over()

    _setting(ctx, {'preferences': {'scrollCaptureFromTop': False}}, {'preferences': {'scrollCaptureFromTop': True}}, captures_from_top, shows=from_top_shows)

    settings.opened(ctx, CAPTURE, fixture='app-profile')
    ctx.focus('settings', raise_window=True)
    live_click(ctx, 'scrollCaptureFromTop')
    _saved(ctx, 'preferences.scrollCaptureFromTop', False, CAPTURE, default=False)
    settings.frame(ctx, 'from-top-off', CAPTURE)
    history._close_window(ctx, 'settings')
    s.show(s.app)

    _setting(ctx, {'preferences': {'scrollCaptureFromTop': True}}, {'preferences': {'scrollCaptureFromTop': False}}, captures_from_here, shows=from_here_shows)
    in_turn.end(ctx)


# --- 6. Command line tools (General, AppImage only)

SHIM_CHECK = '''import json, os, pathlib, stat, subprocess, sys
bin_dir = pathlib.Path(sys.argv[1])
assert bin_dir.is_absolute() and bin_dir.resolve() != (pathlib.Path.home() / '.local' / 'bin').resolve()
out = {}
for name in ('putgd', 'putgd-cli'):
    p = bin_dir / name
    if not p.exists() and not p.is_symlink():
        out[name] = {'exists': False}
        continue
    st = p.lstat()
    data = p.read_bytes() if stat.S_ISREG(st.st_mode) else b''
    out[name] = {
        'exists': True,
        'regular': stat.S_ISREG(st.st_mode),
        'executable': bool(st.st_mode & 0o111),
        'managed': b'# X-putgd-Managed=true' in data and (b'# X-putgd-CliShim=' + name.encode()) in data,
    }
cli = bin_dir / 'putgd-cli'
if out['putgd-cli'].get('executable'):
    proc = subprocess.run([str(cli), 'capabilities'], capture_output=True, text=True, timeout=20)
    try:
        parsed = json.loads(proc.stdout)
    except ValueError:
        parsed = {}
    out['cli_run'] = {'returncode': proc.returncode, 'ok': parsed.get('ok') is True}
print(json.dumps(out))
'''


@recipe('settings.command-line-tools', timeout=420, red=in_turn.red)
@in_turn.check
def command_line_tools(ctx):
    """In an AppImage session with a private HOME and PUTGD_CLI_PATH_ALLOW_ISOLATED=1, enabling
    Add putgd and putgd-cli to ~/.local/bin creates working managed shims in that private bin
    directory, and unchecking it removes both shims.
    Red: put.gd uses the opposite commandLineTools setting behind the page."""
    if ctx.package != 'appimage':
        ctx.blocked('Command line tools shims only apply to the AppImage package; native packages install /usr/bin/putgd directly')
    _register_controls(ctx)
    ctx.fixture('app-profile')
    scope = ctx._fixture_manager.scope
    scope.initialize()

    # Confirm the default isolated-session safety guard before switching to our private HOME.
    isolated_state = (settings.call(ctx, 'diagnostics').get('commandLineTools') or {}).get('state')
    ctx.note('default isolated session commandLineTools state: ' + str(isolated_state))

    fake_home = scope.root + '/home'
    fake_bin = fake_home + '/.local/bin'
    scope.python(f'from pathlib import Path\nPath({fake_home!r}).mkdir(mode=0o700, exist_ok=True)\n')
    current_path = ctx.shell('printf %s "$PATH"')['stdout']
    env = {
        'HOME': fake_home,
        'PUTGD_CLI_PATH_ALLOW_ISOLATED': '1',
        'PATH': fake_bin + ':' + current_path,
    }
    if ctx.profile.get('session') == 'x11':
        xauth = ctx.shell('printf %s "${XAUTHORITY:-$HOME/.Xauthority}"')['stdout']
        if xauth:
            env['XAUTHORITY'] = xauth
    scope.restart(env)

    cli = ctx.wait(
        lambda: c if (c := (settings.call(ctx, 'diagnostics').get('commandLineTools') or {})).get('state') not in (None, '', 'skipped_isolated') else None,
        'command line tools status settled',
        timeout=20,
    )
    if cli.get('state') == 'native_installed':
        ctx.blocked('a native put.gd package is also installed on this desktop, so the AppImage backs off from ~/.local/bin')

    def inspect_shims():
        reply = ctx.shell('python3 -c ' + ' '.join(map(shlex.quote, (SHIM_CHECK, fake_bin))))
        ctx.expect(reply['returncode'] == 0, 'private ~/.local/bin can be inspected')
        return json.loads(reply['stdout'])

    settings.opened(ctx, GENERAL, fixture='app-profile')
    ctx.focus('settings', raise_window=True)

    active_shows = 'managed putgd and putgd-cli shims exist in the private ~/.local/bin and putgd-cli runs'
    removed_shows = 'turning off Command line tools removes both managed shims from the private ~/.local/bin'

    def shims_active():
        def ready():
            info = inspect_shims()
            return (
                all(info[n].get('managed') and info[n].get('executable') for n in ('putgd', 'putgd-cli'))
                and (info.get('cli_run') or {}).get('ok') is True
            )

        try:
            ctx.wait(ready, active_shows, timeout=20)
        finally:
            in_turn.found(ctx, shims=inspect_shims(), status_line=_label_text(ctx, 'commandLineToolsStatus', '~/.local/bin'))

    def shims_removed():
        def gone():
            info = inspect_shims()
            return not info['putgd']['exists'] and not info['putgd-cli']['exists']

        try:
            ctx.wait(gone, removed_shows, timeout=20)
        finally:
            in_turn.found(ctx, shims=inspect_shims(), status_line=_label_text(ctx, 'commandLineToolsStatus', '~/.local/bin'))

    _setting(ctx, {'preferences': {'commandLineTools': False}}, {'preferences': {'commandLineTools': True}}, shims_active, shows=active_shows)
    settings.frame(ctx, 'cli-tools-on', GENERAL)

    live_click(ctx, 'commandLineTools')
    _saved(ctx, 'preferences.commandLineTools', False, GENERAL, default=True)
    settings.frame(ctx, 'cli-tools-off', GENERAL)
    _setting(ctx, {'preferences': {'commandLineTools': True}}, {'preferences': {'commandLineTools': False}}, shims_removed, shows=removed_shows)

    live_click(ctx, 'commandLineTools')
    _saved(ctx, 'preferences.commandLineTools', True, GENERAL, default=True)
    _setting(ctx, {'preferences': {'commandLineTools': False}}, {'preferences': {'commandLineTools': True}}, shims_active, shows=active_shows)
    in_turn.end(ctx)


command_line_tools.made_for = (
    lambda desktop, having: (having == 'appimage')
    if having is not None
    else desktop in ('aurora-kde-wayland', 'neon-kde-wayland', 'neon-unstable-kde-wayland', 'nixos-kde-wayland')
)


# --- 7. Version count (General -> Updates)

@recipe('settings.version-count', timeout=300, red=in_turn.red)
@in_turn.check
def version_count(ctx):
    """What the count sends reveals the exact anonymous fields, and Send an anonymous version count
    persists off and on in config.json and update.status()['versionCount']['setting'].
    Note: lab containers enforce PUTGD_VERSION_COUNT=0 so no live ping is sent to app.put.gd.
    Red: looked at before opening the disclosure, and with the opposite setting behind the page."""
    _register_controls(ctx)
    settings.opened(ctx, GENERAL, fixture='app-profile')
    ctx.focus('settings', raise_window=True)

    # Ensure starting state is on (the default) so unchecking and re-checking are both exercised.
    if not settings.get(ctx)['document']['preferences'].get('updates', {}).get('versionCount', True):
        settings.patch(ctx, {'preferences': {'updates': {'versionCount': True}}})
        _saved(ctx, 'preferences.updates.versionCount', True, GENERAL, default=True)

    ctx.expect(
        not _label_text(ctx, 'versionCountFields', 'Daily for app.put.gd/versions', require_showing=False),
        'What the count sends starts collapsed',
    )
    details_shows = 'What the count sends explains the exact anonymous fields'

    def details_visible():
        ctx.wait(
            lambda: 'No ID, settings, system, desktop or language details'
            in _label_text(ctx, 'versionCountFields', 'Daily for app.put.gd/versions', require_showing=False),
            details_shows,
        )

    in_turn.act(
        ctx,
        lambda: live_click(ctx, 'versionCountDetails'),
        details_visible,
        shows=details_shows,
        kept=in_turn.SCREEN,
    )
    settings.frame(ctx, 'version-count-details', GENERAL)

    def check_state(wanted, shows):
        def seen():
            status = settings.call(ctx, 'update.status').get('versionCount') or {}
            saved_val = _at_or_default(settings.persisted(ctx), 'preferences.updates.versionCount', True)
            in_turn.found(ctx, expected=wanted, status=status, persisted=saved_val)
            ctx.expect(
                status.get('setting') is wanted
                and saved_val is wanted
                and (wanted or status.get('enabled') is False),
                shows,
            )

        return seen

    off_shows = 'turning off Send an anonymous version count disables the setting in config.json and update.status'
    on_shows = 'turning Send an anonymous version count back on restores the setting in config.json and update.status'

    live_click(ctx, 'sendVersionCount')
    _saved(ctx, 'preferences.updates.versionCount', False, GENERAL, default=True)
    settings.frame(ctx, 'version-count-off', GENERAL)
    _setting(ctx, {'preferences': {'updates': {'versionCount': True}}}, {'preferences': {'updates': {'versionCount': False}}}, check_state(False, off_shows), shows=off_shows)

    live_click(ctx, 'sendVersionCount')
    _saved(ctx, 'preferences.updates.versionCount', True, GENERAL, default=True)
    settings.frame(ctx, 'version-count-on', GENERAL)
    _setting(ctx, {'preferences': {'updates': {'versionCount': False}}}, {'preferences': {'updates': {'versionCount': True}}}, check_state(True, on_shows), shows=on_shows)
    in_turn.end(ctx)


# --- 8. Recording names (Save & share -> Custom file-name pattern -> Recordings)

RECORDING_PATTERN = 'Clip-Check-{yyyy}-{MM}-{dd}.{ext}'
LIST_MP4 = '''import json, pathlib, sys
root = pathlib.Path(sys.argv[1]).resolve()
private_root = pathlib.Path(sys.argv[2]).resolve()
assert root.is_absolute() and root.is_relative_to(private_root) and root != pathlib.Path.home().resolve()
files = sorted(p.name for p in root.rglob('*.mp4') if not p.is_symlink() and p.is_file() and p.stat().st_size > 0)
print(json.dumps(files))
'''


@recipe('capture.recording-naming', needs=('counter-desktop',), timeout=600, red=in_turn.red)
@in_turn.check
def recording_names(ctx):
    """Typing a custom Recordings pattern in Settings > Save & share names the saved recording
    archive file on disk after that pattern. Red: put.gd goes on with the default recording template."""
    _register_controls(ctx)
    ctx.fixture('destination')
    settings.opened(ctx, SAVE_SHARE, fixture='app-profile')
    scope = ctx._fixture_manager.scope
    scope.initialize()
    default_template = settings.get(ctx)['document']['naming'].get(
        'recordingTemplate', 'Screen-Recording-{yyyy}-{MM}-{dd}-{HH}-{mm}-{ss}.{ext}'
    )
    archive_root = settings.get(ctx)['document']['archive']['root']

    # Collapse category folders so 'Recordings' uniquely identifies recordingTemplate on Mint X11.
    collapse(ctx, 'categoryFoldersToggle')
    live_click(ctx, 'customFileNamePatternToggle')
    _replace_field(ctx, 'recordingTemplate', RECORDING_PATTERN)
    _saved(ctx, 'naming.recordingTemplate', RECORDING_PATTERN, SAVE_SHARE)
    settings.frame(ctx, 'recording-template-set', SAVE_SHARE)
    history._close_window(ctx, 'settings')

    submit_btn = 'text:Keep in archive' if _missing_object_names(ctx) else 'upload'
    shows = 'the recording saved to disk follows the configured Recordings filename pattern'

    def archived_mp4s():
        reply = ctx.shell('python3 -c ' + ' '.join(map(shlex.quote, (LIST_MP4, archive_root, ctx.target.root))))
        ctx.expect(reply['returncode'] == 0, 'archive folder can be listed')
        return json.loads(reply['stdout'])

    def record_and_archive():
        before = set(archived_mp4s())
        clip = recordings.recording(scope, seconds=4.5)
        rid = clip.id
        try:
            ctx.view('recording.review', {'id': rid, 'action': 'inspect'})
            ctx.click(submit_btn, window='review')
            done = ctx.wait(
                lambda: s if (s := settings.call(ctx, 'operation.inspect', {'id': rid}))['state'] in TERMINAL else None,
                'the recording finishes archiving',
                timeout=120,
            )
            ctx.expect(done['state'] == 'completed', 'the recording archived cleanly')
        finally:
            if active := ctx.call('recording.capabilities', cleanup=True).get('active'):
                ctx.call('recording.cancel', {'id': active}, cleanup=True)
        day = ctx.shell('date +%Y-%m-%d')['stdout'].strip()
        expected_prefix = 'Clip-Check-' + day
        created = sorted(set(archived_mp4s()) - before)
        matches = [
            name for name in created
            if name.startswith(expected_prefix)
            and name.endswith('.mp4')
            and re.fullmatch(r'(?:[-_ (]*\d+\)?)?', name[len(expected_prefix):-len('.mp4')]) is not None
        ]
        in_turn.found(ctx, expected_prefix=expected_prefix, created_files=created, matching_files=matches)
        ctx.expect(bool(matches), shows)

    try:
        _setting(ctx, {'naming': {'recordingTemplate': default_template}}, {'naming': {'recordingTemplate': RECORDING_PATTERN}}, record_and_archive, shows=shows)
    finally:
        settings.patch(ctx, {'naming': {'recordingTemplate': default_template}})
    in_turn.end(ctx)
