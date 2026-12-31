"""Real-input checks for extra editor tools: speech bubble, magnifier, insert image, detected codes, and removing redaction suggestions."""
from __future__ import annotations

import json
import math
from pathlib import Path
import re

from tools.lab.surface_driver.api import recipe
from tools.lab.surface_driver.fixtures import clipboard, text_truth as truth
from tools.lab.surface_driver.profiles import allow_missing_object_names
from . import albums, editor, editor_text, history, in_turn, text

QR_LINK = 'https://example.com/i/Kx7Qm2Zp.png'
QR_FIXTURE = Path(__file__).resolve().parents[4] / 'tests/fixtures/qr/codes.json'
QR_SCALE = 6
QR_ORIGIN = (233, 73)

GREY = (210, 210, 210)
YELLOW = (240, 200, 20)
BLUE = (30, 80, 230)
MAGENTA = (200, 40, 210)
CYAN = (20, 210, 220)

FIRST_EMAIL = 'nora.vale@example.com'
SECOND_EMAIL = 'omar.reed@example.com'
TWO_SIZE = 20
TWO_EMAILS = [
    'First contact: ' + FIRST_EMAIL,
    'Second contact: ' + SECOND_EMAIL,
    'Notes for the morning standup.',
    'No other addresses on this page.',
]


def _no_object_names(ctx):
    return ctx.profile.get('at_spi', {}).get('object_names') is False or allow_missing_object_names(ctx)


def _click_editor(ctx, object_name, label):
    ctx.click('text:' + label if _no_object_names(ctx) else object_name, window='editor')


def _label_shown(ctx, pid, pattern):
    """Whether a visible QLabel in PID exposes PATTERN via AT-SPI name or text."""
    base = {'owned': True, 'pid': pid, 'visible': True}
    return bool(ctx.accessible({**base, 'name': pattern}) or ctx.accessible({**base, 'text': pattern}))


def _choose_tool(ctx, op, tool, label, key=None):
    if editor._inspect(ctx, op)['view']['tool'] == tool:
        editor._view(ctx, op, action='tool', tool='select')
    if key:
        ctx.keys(key)
    else:
        ctx.click('text:' + label, window='editor')
    ctx.wait(lambda: editor._inspect(ctx, op)['view']['tool'] == tool,
             f'{label} tool selected by real input', timeout=5)


def _export(ctx, op, label):
    """Export the edited picture through put.gd's own Save a copy path and decode the PNG pixels."""
    path = editor._exported(ctx, op)
    editor._view(ctx, op, action='dismissSavedCopy')
    image = text.pixels(text.read_file(ctx, path))
    in_turn.picture(ctx, label, image)
    return image


def _near(rgb, wanted, tol=22):
    return max(abs(a - b) for a, b in zip(rgb, wanted)) <= tol


def _outside_fixture_changed(image, box):
    """Count pixels outside BOX (x0, y0, x1, y1) that differ from the 4-quadrant fixture."""
    x0, y0, x1, y1 = box
    pixels = image.load()
    changed = 0
    for y in range(320):
        for x in range(640):
            if x0 <= x < x1 and y0 <= y < y1:
                continue
            if pixels[x, y] != editor._fixture_colour(x, y):
                changed += 1
    return changed


def _outside_image_changed(saved, original, box):
    """True when any pixel outside BOX (x0, y0, x1, y1) differs from ORIGINAL."""
    from PIL import ImageChops, ImageDraw
    diff = ImageChops.difference(saved, original)
    ImageDraw.Draw(diff).rectangle(box, fill=(0, 0, 0))
    return diff.getbbox() is not None


def _bullseye_image(scope):
    """A 640x320 synthetic target centered at (320, 160): 50x50 blue inside 110x110 yellow on grey."""
    path = scope.root + '/bullseye.png'
    scope.python(
        'from PIL import Image\n'
        f'im = Image.new("RGB", (640, 320), {GREY!r})\n'
        f'im.paste({YELLOW!r}, (265, 105, 375, 215))\n'
        f'im.paste({BLUE!r}, (295, 135, 345, 185))\n'
        f'im.save({path!r})\n'
    )
    return path


def _overlay_image(scope):
    """A 120x80 synthetic PNG (magenta with a centered 40x40 cyan square), distinct from the base fixture."""
    path = scope.root + '/insert-overlay.png'
    scope.python(
        'from PIL import Image\n'
        f'im = Image.new("RGB", (120, 80), {MAGENTA!r})\n'
        f'im.paste({CYAN!r}, (40, 20, 80, 60))\n'
        f'im.save({path!r})\n'
    )
    return path


def _qr_image(scope):
    """A 640x320 white PNG carrying the verified short QR matrix from tests/fixtures/qr/codes.json."""
    rows = json.loads(QR_FIXTURE.read_text())['short']['rows']
    path = scope.root + '/qr-code.png'
    ox, oy = QR_ORIGIN
    side = len(rows) * QR_SCALE
    scope.python(
        'from PIL import Image\n'
        f'rows = {rows!r}\n'
        f'ox, oy, scale = {ox}, {oy}, {QR_SCALE}\n'
        'im = Image.new("RGB", (640, 320), (255, 255, 255))\n'
        'for r, row in enumerate(rows):\n'
        '    for c, bit in enumerate(row):\n'
        '        if bit == "1":\n'
        '            im.paste((0, 0, 0), (ox + c * scale, oy + r * scale, ox + (c + 1) * scale, oy + (r + 1) * scale))\n'
        f'im.save({path!r})\n'
    )
    return path, (ox, oy, ox + side, oy + side)


def _quick_redact_menu(ctx, entry):
    _click_editor(ctx, 'quickRedact', 'Quick redact')
    ctx.profile.setdefault('windows', {})['quickRedactMenu'] = {'owner': 'editor', 'popup': True, 'title': '.*'}
    ctx.click('text:' + entry, window='quickRedactMenu')


def _bubble_bounds(shape):
    rx, ry, rw, rh = shape['rect']
    tx, ty = shape['tail']
    pad = max(6, int(shape.get('fontPixels', 28)) // 4)
    return (max(0, min(rx, tx) - pad), max(0, min(ry, ty) - pad),
            min(640, max(rx + rw, tx + 1) + pad), min(320, max(ry + rh, ty + 1) + pad))


@recipe('editor.tool-bubble', needs=editor.IMAGE, timeout=240, red=in_turn.red)
@in_turn.check
def bubble(ctx):
    """Speech bubble chosen by button and Q: clicking the canvas and typing draws a bubble with text and a tail;
    dragging the tail aims it elsewhere and restores the old tail area. Red: checked before drawing and before dragging the tail."""
    with editor._session(ctx) as op:
        _choose_tool(ctx, op, 'bubble', 'Speech bubble')
        _choose_tool(ctx, op, 'bubble', 'Speech bubble', key='Q')

        def draw_bubble():
            ctx.click_at(*editor._point(ctx, op, 380, 50))
            ctx.wait(lambda: editor._inspect(ctx, op)['view']['editingText'], 'speech bubble text entry opens', timeout=5)
            ctx.type_text('Note')
            ctx.keys('Return')
            ctx.wait(lambda: any(s['kind'] == 'bubble' and s.get('text') == 'Note' for s in editor._inspect(ctx, op)['shapes']),
                     'speech bubble is committed', timeout=5)

        shows_bubble = 'the saved picture shows the speech bubble fill, white text inside it, and nothing changed outside it'
        old_tail_pixels = []

        def has_bubble():
            saved = _export(ctx, op, 'bubble-drawn')
            shape = next((s for s in editor._inspect(ctx, op)['shapes'] if s['kind'] == 'bubble'), None)
            if not shape:
                in_turn.found(ctx, bubble_present=False)
                ctx.expect(False, shows_bubble)
            rx, ry, rw, rh = shape['rect']
            tx, ty = shape['tail']
            pixels = saved.load()
            fill_count = sum(1 for y in range(ry, ry + rh) for x in range(rx, rx + rw)
                             if pixels[x, y][0] > 180 and pixels[x, y][1] < 80 and pixels[x, y][2] < 80)
            # Sample text glyphs strictly inside the inset body, away from the white bubble outline.
            ink_count = sum(1 for y in range(ry + 6, max(ry + 7, ry + rh - 6))
                            for x in range(rx + 8, max(rx + 9, rx + rw - 8))
                            if min(pixels[x, y]) > 200)
            # Record non-fixture pixels of the default tail well left of the future diagonal tail.
            old_tail_pixels[:] = [
                (x, y)
                for y in range(ry + rh + 15, min(320, ty + 6))
                for x in range(max(0, tx - 20), min(640, min(tx + 12, rx + rw // 2 - 10)))
                if pixels[x, y] != editor._fixture_colour(x, y)
            ]
            outside = _outside_fixture_changed(saved, _bubble_bounds(shape))
            in_turn.found(ctx, bubble_rect=shape['rect'], bubble_tail=shape['tail'],
                          fill_pixels=fill_count, text_ink_pixels=ink_count,
                          old_tail_pixels=len(old_tail_pixels), outside_changed=outside)
            ctx.expect(fill_count >= 400 and ink_count >= 30 and len(old_tail_pixels) >= 20 and outside == 0,
                       shows_bubble)

        in_turn.act(ctx, draw_bubble, has_bubble, shows=shows_bubble)

        target_tail = (540, 240)

        def drag_tail():
            shape = next(s for s in editor._inspect(ctx, op)['shapes'] if s['kind'] == 'bubble')
            tx, ty = shape['tail']
            ctx.drag(editor._point(ctx, op, tx, ty), editor._point(ctx, op, *target_tail))
            ctx.wait(lambda: (lambda s: s and math.hypot(s['tail'][0] - target_tail[0], s['tail'][1] - target_tail[1]) <= 10)(
                next((s for s in editor._inspect(ctx, op)['shapes'] if s['kind'] == 'bubble'), None)),
                'speech bubble tail follows the drag', timeout=5)

        shows_tail = 'the saved picture shows the dragged speech bubble tail aimed at the new point, restores the old tail area, and changes nothing outside'

        def tail_moved():
            saved = _export(ctx, op, 'bubble-tail-moved')
            shape = next((s for s in editor._inspect(ctx, op)['shapes'] if s['kind'] == 'bubble'), None)
            rx, ry, rw, rh = shape['rect']
            cx, cy = rx + rw / 2, ry + rh / 2
            dx, dy = target_tail[0] - cx, target_tail[1] - cy
            length = math.hypot(dx, dy)
            # Sample 55 px back from the target tip toward the body, where the tail wedge has wide red fill over yellow.
            probe_x = round(target_tail[0] - dx / length * 55)
            probe_y = round(target_tail[1] - dy / length * 55)
            pixels = saved.load()
            tail_red = sum(1 for y in range(probe_y - 12, probe_y + 13) for x in range(probe_x - 12, probe_x + 13)
                           if 0 <= x < 640 and 0 <= y < 320
                           and pixels[x, y][0] > 180 and pixels[x, y][1] < 80 and pixels[x, y][2] < 80)
            old_tail_leftover = sum(1 for x, y in old_tail_pixels if pixels[x, y] != editor._fixture_colour(x, y))
            outside = _outside_fixture_changed(saved, _bubble_bounds(shape))
            in_turn.found(ctx, tail_at=shape['tail'], probe_point=[probe_x, probe_y],
                          tail_red_pixels=tail_red, old_tail_leftover=old_tail_leftover, outside_changed=outside)
            ctx.expect(tail_red >= 12 and old_tail_leftover == 0 and outside == 0, shows_tail)

        in_turn.act(ctx, drag_tail, tail_moved, shows=shows_tail)
        ctx.frame('bubble', window='editor')
    in_turn.end(ctx)


@recipe('editor.tool-magnifier', needs=editor.IMAGE, timeout=240, red=in_turn.red)
@in_turn.check
def magnifier(ctx):
    """Magnifier chosen by button and M: dragging over a centered target produces a 2x round lens in the saved picture
    and leaves pixels outside the lens untouched. Red: checked before dragging the magnifier."""
    with text.lane(ctx) as scope:
        path = _bullseye_image(scope)
        original = text.pixels(text.read_file(ctx, path))
        with editor._session(ctx, path=path) as op:
            _choose_tool(ctx, op, 'magnifier', 'Magnifier')
            _choose_tool(ctx, op, 'magnifier', 'Magnifier', key='M')

            def draw_lens():
                ctx.drag(editor._point(ctx, op, 240, 80), editor._point(ctx, op, 400, 240))
                ctx.wait(lambda: any(s['kind'] == 'magnifier' for s in editor._inspect(ctx, op)['shapes']),
                         'magnifier mark is drawn', timeout=5)

            shows = 'the saved picture shows the target magnified 2x inside the round lens and untouched outside it'

            def magnified():
                saved = _export(ctx, op, 'magnifier-2x')
                shape = next((s for s in editor._inspect(ctx, op)['shapes'] if s['kind'] == 'magnifier'), None)
                inner_pts = [(358, 160), (282, 160), (320, 198), (320, 122)]
                outer_pts = [(384, 160), (256, 160), (320, 224), (320, 96)]
                inner_rgb = [list(saved.getpixel(p)) for p in inner_pts]
                outer_rgb = [list(saved.getpixel(p)) for p in outer_pts]
                corner_rgb = list(saved.getpixel((250, 90)))
                outside = False
                if shape:
                    rx, ry, rw, rh = shape['rect']
                    outside = _outside_image_changed(saved, original, (max(0, rx - 8), max(0, ry - 8), min(639, rx + rw + 8), min(319, ry + rh + 10)))
                inner_blue = all(_near(c, BLUE) for c in inner_rgb)
                outer_yellow = all(_near(c, YELLOW) for c in outer_rgb)
                corner_grey = _near(corner_rgb, GREY)
                in_turn.found(ctx, magnifier_shape=shape, inner_38px=inner_rgb, outer_64px=outer_rgb,
                              round_corner=corner_rgb, outside_changed=outside)
                ctx.expect(shape is not None and inner_blue and outer_yellow and corner_grey and not outside, shows)

            in_turn.act(ctx, draw_lens, magnified, shows=shows)
            ctx.frame('magnifier', window='editor')
    in_turn.end(ctx)


@recipe('editor.magnifier-options', needs=editor.IMAGE, timeout=240, red=in_turn.red)
@in_turn.check
def magnifier_options(ctx):
    """Magnifier options in the panel: raising Magnification to 4x enlarges the center further, and switching Lens shape
    to Rectangle fills the corners of the lens box. Red: checked before changing zoom and before changing shape."""
    with text.lane(ctx) as scope:
        path = _bullseye_image(scope)
        with editor._session(ctx, path=path) as op:
            _choose_tool(ctx, op, 'magnifier', 'Magnifier', key='M')
            ctx.drag(editor._point(ctx, op, 240, 80), editor._point(ctx, op, 400, 240))
            ctx.wait(lambda: any(s['kind'] == 'magnifier' for s in editor._inspect(ctx, op)['shapes']),
                     'magnifier mark is drawn', timeout=5)

            def set_zoom_4x():
                ctx.click('class:QSpinBox' if _no_object_names(ctx) else 'lensZoom', window='editor')
                ctx.keys('Ctrl+A')
                ctx.type_text('4')
                ctx.keys('Return')
                ctx.wait(lambda: editor._inspect(ctx, op)['shapes'][0].get('zoom') == 4,
                         'magnification spinbox sets 4x', timeout=5)

            shows_zoom = 'at 4x magnification the saved picture enlarges the inner blue square out to 64 px from center'

            def zoomed_4x():
                saved = _export(ctx, op, 'magnifier-4x')
                pts = [(384, 160), (256, 160), (320, 224), (320, 96)]
                rgb = [list(saved.getpixel(p)) for p in pts]
                all_blue = all(_near(c, BLUE) for c in rgb)
                in_turn.found(ctx, zoom=editor._inspect(ctx, op)['shapes'][0].get('zoom'), at_64px=rgb)
                ctx.expect(all_blue, shows_zoom)

            in_turn.act(ctx, set_zoom_4x, zoomed_4x, shows=shows_zoom)

            def set_rectangle():
                if _no_object_names(ctx):
                    history._click_window_node(ctx, 'editor', {'role': 'combo box'})
                else:
                    ctx.click('lensShape', window='editor')
                ctx.keys('End', 'Return')
                ctx.wait(lambda: editor._inspect(ctx, op)['shapes'][0].get('style') == 'rectangle',
                         'lens shape choice sets Rectangle', timeout=5)

            shows_rect = 'with Rectangle shape the four inner corners of the magnifier show magnified blue instead of grey'

            def rectangular():
                saved = _export(ctx, op, 'magnifier-rect')
                shape = editor._inspect(ctx, op)['shapes'][0]
                rx, ry, rw, rh = shape['rect']
                corners = [(rx + 12, ry + 12), (rx + rw - 13, ry + 12),
                           (rx + 12, ry + rh - 13), (rx + rw - 13, ry + rh - 13)]
                rgb = [list(saved.getpixel(p)) for p in corners]
                all_blue = all(_near(c, BLUE) for c in rgb)
                in_turn.found(ctx, style=shape.get('style'), corner_pixels=rgb)
                ctx.expect(all_blue, shows_rect)

            in_turn.act(ctx, set_rectangle, rectangular, shows=shows_rect)
            ctx.frame('magnifier-options', window='editor')
    in_turn.end(ctx)


@recipe('editor.insert-image', needs=editor.IMAGE + ('file-dialog-fallback',), timeout=300, red=in_turn.red)
@in_turn.check
def insert_image_file(ctx):
    """Insert image -> Choose image file… picks a synthetic PNG via the real file dialog, places it on the canvas,
    and dragging moves it cleanly in the saved picture. Red: checked before inserting and before moving."""
    with text.lane(ctx) as scope:
        ctx.fixture('file-dialog-fallback')
        overlay_path = _overlay_image(scope)
        overlay = text.pixels(text.read_file(ctx, overlay_path))
        with editor._session(ctx) as op:
            def choose_file():
                _click_editor(ctx, 'editorInsertImage', 'Insert image')
                ctx.profile.setdefault('windows', {})['editorInsertMenu'] = {'owner': 'editor', 'popup': True, 'title': '.*'}
                ctx.click('text:Choose image file…', window='editorInsertMenu')
                inspect_dialog = lambda: editor._result(ctx.call('editor.fileDialog', {'id': op, 'action': 'inspect'}))
                state = ctx.wait(lambda: (s if s.get('open') and s.get('backend') == 'fallback' else None)
                                 if (s := inspect_dialog()) else None,
                                 'Insert image file dialog opens', timeout=12)
                file_dialog = ctx.profile.setdefault('windows', {}).setdefault('putgdFileDialog', {})
                had_title, prev_title = 'title' in file_dialog, file_dialog.get('title')
                file_dialog['title'] = '^' + re.escape(state['title']) + '$'
                try:
                    ctx.focus('putgdFileDialog', raise_window=False)
                    # On labwc (toplevel-pixels) quoting keeps QFileDialog's QCompleter popup from covering the dialog before Return.
                    by_pixels = (ctx.profile.get('compositor') or {}).get('kind') == 'toplevel-pixels'
                    albums.file_names(ctx, scope, '"' + overlay_path + '"' if by_pixels else overlay_path)
                    ctx.frame('insert-chooser')
                    ctx.keys('Return')
                    ctx.wait(lambda: not inspect_dialog()['open'], 'Insert image file dialog closes', timeout=12)
                finally:
                    if had_title:
                        file_dialog['title'] = prev_title
                    else:
                        file_dialog.pop('title', None)
                ctx.wait(lambda: any(s['kind'] == 'image' for s in editor._inspect(ctx, op)['shapes']),
                         'chosen PNG is added as an image layer', timeout=15)

            shows_inserted = 'the saved picture contains the exact inserted PNG centered on the canvas and nothing else changed'

            def inserted():
                saved = _export(ctx, op, 'inserted-file')
                at = truth.found_in(overlay, saved, (260, 120), reach=4)
                outside = _outside_fixture_changed(saved, (at[0], at[1], at[0] + overlay.width, at[1] + overlay.height)) if at else -1
                in_turn.found(ctx, overlay_found_at=list(at) if at else None, outside_changed=outside)
                ctx.expect(at is not None and outside == 0, shows_inserted)

            in_turn.act(ctx, choose_file, inserted, shows=shows_inserted)

            def move_layer():
                ctx.drag(editor._point(ctx, op, 320, 160), editor._point(ctx, op, 180, 100))
                ctx.wait(lambda: (lambda s: s and s['rect'][0] < 170 and s['rect'][1] < 90)(
                    next((s for s in editor._inspect(ctx, op)['shapes'] if s['kind'] == 'image'), None)),
                    'inserted image layer follows the drag', timeout=5)

            shows_moved = 'the saved picture shows the moved PNG in the top-left area and restores the center underneath'

            def moved():
                saved = _export(ctx, op, 'inserted-moved')
                shape = next((s for s in editor._inspect(ctx, op)['shapes'] if s['kind'] == 'image'), None)
                rx, ry = shape['rect'][:2]
                at = truth.found_in(overlay, saved, (rx, ry), reach=2)
                outside = _outside_fixture_changed(saved, (at[0], at[1], at[0] + overlay.width, at[1] + overlay.height)) if at else -1
                in_turn.found(ctx, moved_overlay_at=list(at) if at else None, outside_changed=outside)
                ctx.expect(at is not None and at[0] < 170 and at[1] < 90 and outside == 0, shows_moved)

            in_turn.act(ctx, move_layer, moved, shows=shows_moved)
            ctx.frame('inserted', window='editor')
    in_turn.end(ctx)


@recipe('editor.paste-image', needs=editor.IMAGE, timeout=240, red=in_turn.red)
@in_turn.check
def insert_image_paste(ctx):
    """Ctrl+V pastes a synthetic PNG from the real system clipboard into the editor. Red: checked before pressing Ctrl+V."""
    with text.lane(ctx) as scope:
        overlay_path = _overlay_image(scope)
        overlay = text.pixels(text.read_file(ctx, overlay_path))
        clipboard.owner(scope, overlay_path, 'image/png', name='editor-paste-image')
        with editor._session(ctx) as op:
            def paste():
                ctx.focus('editor', raise_window=False)
                ctx.keys('Ctrl+V')
                ctx.wait(lambda: any(s['kind'] == 'image' for s in editor._inspect(ctx, op)['shapes']),
                         'pasted PNG appears as an image layer', timeout=15)

            shows = 'the saved picture contains the exact pasted PNG from the clipboard and nothing else changed'

            def pasted():
                saved = _export(ctx, op, 'pasted-image')
                at = truth.found_in(overlay, saved, (260, 120), reach=4)
                outside = _outside_fixture_changed(saved, (at[0], at[1], at[0] + overlay.width, at[1] + overlay.height)) if at else -1
                in_turn.found(ctx, pasted_overlay_at=list(at) if at else None, outside_changed=outside)
                ctx.expect(at is not None and outside == 0, shows)

            in_turn.act(ctx, paste, pasted, shows=shows)
            ctx.frame('pasted', window='editor')
    in_turn.end(ctx)


@recipe('editor.codes-copy', needs=editor.IMAGE, timeout=300, red=in_turn.red)
@in_turn.check
def codes_copy(ctx):
    """Copy text detects a QR code in the image, displays its decoded link with Copy and Open link actions,
    and clicking Copy puts the exact code content on the real clipboard. Red: checked before clicking Copy."""
    with text.lane(ctx) as scope:
        text.text_available(ctx)
        qr_path, _ = _qr_image(scope)
        with editor._session(ctx, path=qr_path) as op:
            prev_scroll = ctx.profile.get('scroll_into_view')
            ctx.profile['scroll_into_view'] = True
            try:
                _choose_tool(ctx, op, 'copyText', 'Copy text')
                pid = ctx.geometry('editor')['pid']
                ctx.wait(lambda: (
                    _label_shown(ctx, pid, QR_LINK)
                    and ctx.accessible({'owned': True, 'pid': pid, 'name': 'Copy', 'visible': True, 'enabled': True})
                    and ctx.accessible({'owned': True, 'pid': pid, 'name': 'Open link', 'visible': True, 'enabled': True})
                ), 'Copy text surfaces the QR code link with enabled Copy and Open link buttons', timeout=40)
                text.sentinel(scope)
                shows = 'another program pastes the exact decoded QR code link after clicking Copy'

                def copied():
                    got = []
                    try:
                        ctx.wait(lambda: got.append((text.clipboard(scope) or b'').decode('utf-8', 'replace')) or got[-1] == QR_LINK,
                                 shows, timeout=8)
                    finally:
                        pasted = got[-1] if got else ''
                        in_turn.found(ctx, matched_qr_link=pasted == QR_LINK,
                                      clipboard_length=len(pasted), expected_length=len(QR_LINK))

                in_turn.act(ctx, lambda: _click_editor(ctx, 'editorCopyCode', 'Copy'), copied, shows=shows)
                ctx.frame('codes-copy', window='editor')
            finally:
                if prev_scroll is None:
                    ctx.profile.pop('scroll_into_view', None)
                else:
                    ctx.profile['scroll_into_view'] = prev_scroll
    in_turn.end(ctx)


@recipe('editor.codes-redact', needs=editor.IMAGE, timeout=300, red=in_turn.red)
@in_turn.check
def codes_redacted(ctx):
    """Covering a detected QR code with a Redact mark removes the code from Copy text and blacks out every module
    in the saved picture. Red: checked before drawing the redaction."""
    with text.lane(ctx) as scope:
        text.text_available(ctx)
        qr_path, qr_box = _qr_image(scope)
        original = text.pixels(text.read_file(ctx, qr_path))
        with editor._session(ctx, path=qr_path) as op:
            _choose_tool(ctx, op, 'copyText', 'Copy text', key='G')
            pid = ctx.geometry('editor')['pid']
            ctx.wait(lambda: _label_shown(ctx, pid, QR_LINK),
                     'Copy text detects the QR code before redaction', timeout=40)

            def redact_qr():
                _choose_tool(ctx, op, 'redact', 'Redact', key='X')
                ctx.drag(editor._point(ctx, op, qr_box[0] - 12, qr_box[1] - 12),
                         editor._point(ctx, op, qr_box[2] + 12, qr_box[3] + 12))
                ctx.wait(lambda: any(s['kind'] == 'redact' for s in editor._inspect(ctx, op)['shapes']),
                         'redaction mark covers the QR code', timeout=5)
                _choose_tool(ctx, op, 'copyText', 'Copy text', key='G')
                ctx.wait(lambda: editor._inspect(ctx, op)['text']['state'] == 'completed',
                         'Copy text re-reads the redacted image', timeout=40)

            shows = 'redacting the QR code removes it from the Codes list and turns its pixels solid black in the saved picture'

            def hidden():
                saved = _export(ctx, op, 'codes-redacted')
                qr_black = saved.crop(qr_box).getextrema() == ((0, 0),) * 3
                marks = editor._inspect(ctx, op)['shapes']
                outside = truth.outside_changed(saved, original, marks) if marks else False
                codes_left = len(editor._inspect(ctx, op)['text'].get('codes') or [])
                link_shown = _label_shown(ctx, pid, QR_LINK)
                in_turn.found(ctx, qr_solid_black=qr_black, outside_changed=outside,
                              codes_reported=codes_left, code_link_visible=link_shown)
                ctx.expect(qr_black and not outside and codes_left == 0 and not link_shown, shows)

            in_turn.act(ctx, redact_qr, hidden, shows=shows)
            ctx.frame('codes-redacted', window='editor')
    in_turn.end(ctx)


@recipe('editor.remove-suggestions', needs=editor.IMAGE, timeout=300, red=in_turn.red)
@in_turn.check
def remove_suggestions(ctx):
    """Quick redact -> Remove suggestions removes suggested redactions so the email is readable again in the saved picture,
    while keeping a hand-drawn redaction solid black. Red: checked before Remove suggestions, and with the hand-drawn mark removed."""
    from PIL import ImageChops
    with text.lane(ctx) as scope:
        text.text_available(ctx)
        path = editor_text._page(ctx, scope)
        address, = text.word_boxes(ctx, editor_text.LINES, editor_text.SIZE, [editor_text.ADDRESS])
        original = text.pixels(text.read_file(ctx, path))
        with editor._session(ctx, path=path) as op:
            _choose_tool(ctx, op, 'redact', 'Redact', key='X')
            _quick_redact_menu(ctx, 'Email addresses')
            ctx.wait(lambda: any(s.get('suggested') == 'email' for s in editor._inspect(ctx, op)['shapes']),
                     'Quick redact places a suggested email redaction', timeout=40)
            # Draw a hand-drawn redaction on the bottom line so we prove Remove suggestions spares it.
            ctx.drag(editor._point(ctx, op, 40, 215), editor._point(ctx, op, 240, 255))
            manual = ctx.wait(lambda: next((s for s in editor._inspect(ctx, op)['shapes']
                                            if s['kind'] == 'redact' and not s.get('suggested')), None),
                              'hand-drawn redaction is added alongside the suggestion', timeout=5)

            def clear_suggestions():
                _quick_redact_menu(ctx, 'Remove suggestions')
                ctx.wait(lambda: not any(s.get('suggested') for s in editor._inspect(ctx, op)['shapes']),
                         'Remove suggestions clears all suggested marks', timeout=10)

            shows_cleared = 'Remove suggestions leaves the email address readable again in the saved picture'

            def email_restored():
                saved = _export(ctx, op, 'suggestions-removed')
                x0, y0, x1, y1 = address['box']
                box = (x0, y0, x1 + 1, y1 + 1)
                unchanged = ImageChops.difference(original.crop(box), saved.crop(box)).getbbox() is None
                suggested_left = sum(1 for s in editor._inspect(ctx, op)['shapes'] if s.get('suggested'))
                in_turn.found(ctx, email_matches_original=unchanged, suggested_marks_left=suggested_left)
                ctx.expect(unchanged and suggested_left == 0, shows_cleared)

            in_turn.act(ctx, clear_suggestions, email_restored, shows=shows_cleared)

            shows_manual = 'the hand-drawn redaction stays solid black in the saved picture after Remove suggestions'

            def manual_kept():
                saved = _export(ctx, op, 'manual-kept')
                still_black = not truth.blackened(saved, [manual])
                in_turn.found(ctx, manual_mark_still_black=still_black)
                ctx.expect(still_black, shows_manual)

            drop_manual = lambda: editor._result(ctx.call('editor.apply', {'id': op, 'commands': [{'op': 'remove', 'shapeId': manual['id']}]}))
            in_turn.look(ctx, drop_manual, manual_kept, lambda: editor._undone(ctx), shows=shows_manual)
            ctx.frame('suggestions-removed', window='editor')
    in_turn.end(ctx)


@recipe('editor.dismiss-suggestion', needs=editor.IMAGE, timeout=300, red=in_turn.red)
@in_turn.check
def dismiss_suggestion(ctx):
    """Deleting one Quick redact suggestion with Delete leaves that email unredacted (and stays dismissed if Quick redact
    runs again) while keeping another suggested email redacted. Red: checked before deleting, and with the kept suggestion removed."""
    from PIL import ImageChops
    with text.lane(ctx) as scope:
        text.text_available(ctx)
        path = text.ordinary_lines(ctx, scope, 'two-emails', TWO_EMAILS, size=TWO_SIZE, width=640)
        first_box, second_box = text.word_boxes(ctx, TWO_EMAILS, TWO_SIZE, [FIRST_EMAIL, SECOND_EMAIL])
        original = text.pixels(text.read_file(ctx, path))
        with editor._session(ctx, path=path) as op:
            pid = ctx.geometry('editor')['pid']
            _choose_tool(ctx, op, 'redact', 'Redact', key='X')
            _quick_redact_menu(ctx, 'Email addresses')
            suggested = ctx.wait(
                lambda: (lambda marks: marks if len(marks) >= 2 else None)(
                    sorted([s for s in editor._inspect(ctx, op)['shapes'] if s.get('suggested') == 'email'],
                           key=lambda s: s['rect'][1])),
                'Quick redact suggests marks for both email addresses', timeout=40)
            first_mark, second_mark = suggested[0], suggested[-1]

            def dismiss_first():
                fx, fy, fw, fh = first_mark['rect']
                ctx.click_at(*editor._point(ctx, op, fx + fw // 2, fy + fh // 2))
                ctx.wait(lambda: editor._inspect(ctx, op)['view']['selectedShapeId'] == first_mark['id'],
                         'first suggested redaction is selected', timeout=5)
                ctx.keys('Delete')
                ctx.wait(lambda: all(s['id'] != first_mark['id'] for s in editor._inspect(ctx, op)['shapes']),
                         'Delete removes the first suggested redaction', timeout=5)
                # Running Quick redact again must respect the dismissal and not re-redact the first email.
                _quick_redact_menu(ctx, 'Email addresses')
                ctx.wait(lambda: (
                    editor._inspect(ctx, op)['text']['state'] == 'completed'
                    and _label_shown(ctx, pid, 'No matches found*')
                ), 'a second Quick redact leaves the dismissed email alone', timeout=40)

            shows_dismissed = 'the dismissed email address is completely readable in the saved picture even after running Quick redact again'

            def first_readable():
                saved = _export(ctx, op, 'first-dismissed')
                x0, y0, x1, y1 = first_box['box']
                box = (x0, y0, x1 + 1, y1 + 1)
                unchanged = ImageChops.difference(original.crop(box), saved.crop(box)).getbbox() is None
                in_turn.found(ctx, first_email_restored=unchanged, remaining_marks=len(editor._inspect(ctx, op)['shapes']))
                ctx.expect(unchanged, shows_dismissed)

            in_turn.act(ctx, dismiss_first, first_readable, shows=shows_dismissed)

            shows_kept = 'the second suggested email address remains covered in solid black in the saved picture'

            def second_covered():
                saved = _export(ctx, op, 'second-kept')
                readable = bool(truth.visible(saved, original, [second_box]))
                still_black = not truth.blackened(saved, [second_mark])
                in_turn.found(ctx, second_email_visible=readable, second_mark_black=still_black)
                ctx.expect(not readable and still_black, shows_kept)

            drop_second = lambda: editor._result(ctx.call('editor.apply', {'id': op, 'commands': [{'op': 'remove', 'shapeId': second_mark['id']}]}))
            in_turn.look(ctx, drop_second, second_covered, lambda: editor._undone(ctx), shows=shows_kept)
            ctx.frame('dismiss-suggestion', window='editor')
    in_turn.end(ctx)
