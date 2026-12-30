"""Text in the image editor, by its buttons: Copy all text, and Quick redact with its menu. The recognition itself is judged in text.py."""
from __future__ import annotations

import shlex

from tools.lab.surface_driver.api import recipe
from tools.lab.surface_driver.fixtures import text_truth as truth
from . import editor, in_turn, text
from .shell_menus import PICTURE

SIZE, ADDRESS = 22, 'mira.holt@example.com'
LINES = ['Bright lemons grow in summer.', 'Write to ' + ADDRESS, 'before the kettle boils.', 'The hillside is green.']    # four lines are 640 x 320


def _page(ctx, scope):
    return text.ordinary_lines(ctx, scope, 'page', LINES, size=SIZE, width=640)


@recipe('editor.copy-all-text', needs=editor.IMAGE, timeout=300, red=in_turn.red)
@in_turn.check
def copy_all(ctx):
    """The tool Copy text and its button Copy all text: another program gets the four lines of the picture. Red: looked at before the click."""
    with text.lane(ctx) as scope:
        text.text_available(ctx)
        with editor._session(ctx, path=_page(ctx, scope)):
            ctx.click('text:Copy text', window='editor')
            pid = ctx.geometry('editor')['pid']
            ctx.wait(lambda: ctx.accessible({'owned': True, 'pid': pid, 'name': 'Copy all text', 'visible': True, 'showing': True, 'enabled': True}),
                     'put.gd has read the picture and offers Copy all text', timeout=40)
            text.sentinel(scope)
            shows = 'another program gets all the text of the picture'

            def pasted():
                got = []
                try:
                    # The lines are far apart, so put.gd may leave an empty line between them.
                    ctx.wait(lambda: got.append((text.clipboard(scope) or b'').decode('utf-8', 'replace')) or [line for line in got[-1].split('\n') if line] == LINES,
                             shows, timeout=8)
                finally:
                    in_turn.found(ctx, text_on_the_clipboard=got and got[-1])
            in_turn.act(ctx, lambda: ctx.click('editorCopyAllText', window='editor'), pasted, shows=shows)
            ctx.frame('copied', window='editor')
    in_turn.end(ctx)


def _other_text_lost(saved, original, item):
    """Whether letters outside the box of ITEM are no longer in SAVED as they were. Judged without put.gd's own word on where its marks are.

    The one letter before the item may go: put.gd covers the last letter of a short word there when it can't tell it from the item's first (#1849).
    On Fedora KDE that was the "o" of "to" (2026-12-30)."""
    from PIL import ImageChops
    x0, y0, x1, y1 = item['box']
    before = original.copy()
    before.paste((255, 255, 255), (x0 - SIZE, y0 - 2, x1 + 3, y1 + 3))     # a letter and the space after it are narrower than the letters are high
    letters = before.convert('L').point(lambda value: 255 * (value < 207))
    changed = ImageChops.difference(original, saved).convert('L').point(lambda value: 255 * (value > 16))
    return ImageChops.multiply(letters, changed).getbbox() is not None


@recipe('editor.quick-redact', needs=editor.IMAGE, timeout=300, red=in_turn.red)
@in_turn.check
def quick_redact(ctx):
    """Quick redact, then Email addresses in its menu: the address is black in the picture that another program gets, and all other words are still there.
    Red: looked at before the menu is used, and with the whole line covered."""
    with text.lane(ctx) as scope:
        text.text_available(ctx)
        path = _page(ctx, scope)
        address, = text.word_boxes(ctx, LINES, SIZE, [ADDRESS])
        original, copy = text.pixels(text.read_file(ctx, path)), scope.root + '/redacted.png'
        with editor._session(ctx, path=path) as operation:
            editor._tool(ctx, operation, 'redact')
            covers = 'the address is covered in the picture that another program gets'
            spares = 'all other words are still in the picture that another program gets'
            marks = lambda: editor._inspect(ctx, operation)['shapes']

            def choose():
                ctx.click('quickRedact', window='editor')
                ctx.profile.setdefault('windows', {})['quickRedactMenu'] = {'owner': 'editor', 'popup': True, 'title': '.*'}
                ctx.click('text:Email addresses', window='quickRedactMenu')
                ctx.wait(marks, 'Quick redact places a mark', timeout=40)

            def copied():
                text.sentinel(scope)
                ctx.click('editorCopyImage', window='editor')
                ctx.wait(lambda: ctx.shell(PICTURE[ctx.profile['session']] + ' > ' + shlex.quote(copy) + ' && test -s ' + shlex.quote(copy))['returncode'] == 0,
                         'another program gets the picture')
                saved = text.pixels(text.read_file(ctx, copy))
                in_turn.picture(ctx, 'the-copied-picture', saved)
                return saved

            def covered():
                saved = copied()
                readable = bool(truth.visible(saved, original, [address]))
                in_turn.found(ctx, marks=len(marks()), the_address_can_be_seen=readable)
                ctx.expect(not readable and not truth.blackened(saved, marks()), covers)

            def spared():
                saved = copied()
                lost, changed = _other_text_lost(saved, original, address), truth.outside_changed(saved, original, marks())
                in_turn.found(ctx, other_text_is_gone=lost, something_outside_the_marks_changed=changed)
                ctx.expect(not lost and not changed, spares)
            line = [30, address['box'][1] - 6, address['box'][2] - 24, address['box'][3] - address['box'][1] + 12]
            too_much = lambda: editor._result(ctx.call('editor.apply', {'id': operation, 'commands': [{'op': 'add', 'shape': {'kind': 'redact', 'rect': line}}]}))
            in_turn.act(ctx, choose, covered, shows=covers)
            in_turn.look(ctx, too_much, spared, lambda: editor._undone(ctx), shows=spares)
            ctx.frame('redacted', window='editor')
    in_turn.end(ctx)
