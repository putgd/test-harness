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


@recipe('editor.quick-redact', needs=editor.IMAGE, timeout=300, red=in_turn.red)
@in_turn.check
def quick_redact(ctx):
    """Quick redact, then Email addresses in its menu: the address is black in the picture that another program gets, and nothing else changed.
    Red: looked at before the menu is used."""
    with text.lane(ctx) as scope:
        text.text_available(ctx)
        path = _page(ctx, scope)
        address = text.word_boxes(ctx, LINES, SIZE, [ADDRESS])
        original, copy = text.pixels(text.read_file(ctx, path)), scope.root + '/redacted.png'
        with editor._session(ctx, path=path) as operation:
            editor._tool(ctx, operation, 'redact')
            shows = 'the address is covered in the picture that another program gets, and nothing else'
            marks = lambda: editor._inspect(ctx, operation)['shapes']

            def choose():
                ctx.click('quickRedact', window='editor')
                ctx.profile.setdefault('windows', {})['quickRedactMenu'] = {'owner': 'editor', 'popup': True, 'title': '.*'}
                ctx.click('text:Email addresses', window='quickRedactMenu')
                ctx.wait(marks, 'Quick redact places a mark', timeout=40)

            def covered():
                text.sentinel(scope)
                ctx.click('editorCopyImage', window='editor')
                ctx.wait(lambda: ctx.shell(PICTURE[ctx.profile['session']] + ' > ' + shlex.quote(copy) + ' && test -s ' + shlex.quote(copy))['returncode'] == 0,
                         'another program gets the picture')
                saved = text.pixels(text.read_file(ctx, copy))
                in_turn.picture(ctx, 'the-copied-picture', saved)
                readable, changed = bool(truth.visible(saved, original, address)), truth.outside_changed(saved, original, marks())
                in_turn.found(ctx, marks=len(marks()), the_address_can_be_seen=readable, something_else_changed=changed)
                ctx.expect(not readable and not changed and not truth.blackened(saved, marks()), shows)
            in_turn.act(ctx, choose, covered, shows=shows)
            ctx.frame('redacted', window='editor')
    in_turn.end(ctx)
