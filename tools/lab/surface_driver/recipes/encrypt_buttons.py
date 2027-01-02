"""Encrypt, the button beside Upload in the image editor and in the review window of a recording.

What the server got is read without put.gd: the page by the published format (album_truth.py), and what the link opens is compared with the file History kept.
"""
from __future__ import annotations

import base64
from hashlib import sha256

from tools.lab.surface_driver.api import recipe
from tools.lab.surface_driver.profiles import allow_missing_object_names
from tools.lab.surface_driver.fixtures import album_truth
from tools.lab.surface_driver.fixtures.recordings import recording
from . import albums, editor, history, in_turn, notices, text
from .selectors import RECORDS

SEALED = 'nobody can read the encrypted file on the server'
OPENS = 'the copied link opens the file, byte for byte'


def _uploads(ctx, action, upload):
    """UPLOAD(press) uploads something new, after a click on Encrypt if PRESS, and returns its operation. Red: that click is left out, and one byte of
    the page on the server is changed."""
    with text.lane(ctx) as scope:
        service = albums.server(ctx, scope, action)
        albums.tested(ctx, service)
        now = {}

        def uploaded(press):
            operation = upload(press)
            ctx.expect(history._settle(ctx, operation)['state'] == 'completed', 'the upload is completed')
            row, = [row for row in ctx.call('history.list', {'limit': 50})['records'] if row.get('operationId') == operation]
            now.update(row=row, kept=text.read_file(ctx, ctx.call('history.detail', {'id': row['id']})['local']['path']))

        def hidden():
            served = albums.download(ctx, scope, albums.link_of(now['row']))
            page, readable = bool(album_truth.ELEMENT.search(served)), notices._holds(served, now['kept'])
            in_turn.found(ctx, on_the_server='a page with an encrypted file' if page else 'no such page', bytes=len(served), the_file_is_readable_there=readable)
            ctx.expect(page and not readable, SEALED)

        def opened():
            link, got = albums.copied_link(ctx, scope, now['row']), None
            try:
                form, sent = album_truth.ELEMENT.findall(albums.download(ctx, scope, link))[0]
                got = album_truth._counted(album_truth._stream(form.decode(), base64.b64decode(sent), album_truth.key_of(link)), 'file')[1]
            except (album_truth.NotAnAlbum, IndexError) as error:
                ctx.note('the encrypted file does not open: ' + str(error))
            in_turn.found(ctx, the_file=sha256(now['kept']).hexdigest()[:12], opened_with_the_link=got and sha256(got).hexdigest()[:12], bytes=got and len(got))
            ctx.expect(got == now['kept'], OPENS)

        if not ctx.red:
            uploaded(True)
        in_turn.look(ctx, lambda: uploaded(False), hidden, lambda: uploaded(True), shows=SEALED)
        in_turn.look(ctx, lambda: notices._script(ctx, notices.INSTEAD, albums.link_of(now['row']), 'one byte'), opened, shows=OPENS)


def _press_encrypt(ctx, control, window):
    """Some distribution Qt builds expose the spoken label but omit object names."""
    by_label = ctx.profile.get('at_spi', {}).get('object_names') is False or (window == 'review' and allow_missing_object_names(ctx))
    ctx.click('text:Encrypt' if by_label else control, window=window)


@recipe('review.encrypt', needs=RECORDS + ('loopback-s3',), timeout=600, red=in_turn.red)
@in_turn.check
def review(ctx):
    """A recording uploaded with Encrypt pressed: nobody can watch it on the server, and the link that History copies opens it."""
    def upload(press):
        clip = recording(ctx._fixture_manager.scope)
        ctx.view('recording.review', {'id': clip.id, 'action': 'inspect'})
        if press:
            _press_encrypt(ctx, 'reviewEncrypt', 'review')
        ctx.frame('before-upload', window='review')
        ctx.click('upload', window='review')
        return clip.id
    _uploads(ctx, 'record', upload)
    in_turn.end(ctx)


@recipe('editor.encrypt', needs=('image', 'loopback-s3'), timeout=300, red=in_turn.red)
@in_turn.check
def image(ctx):
    """A picture uploaded from the editor with Encrypt pressed: nobody can look at it on the server, and the link that History copies opens it."""
    def upload(press):
        with editor._session(ctx) as operation:
            if press:
                _press_encrypt(ctx, 'editorEncrypt', 'editor')
            ctx.frame('before-upload', window='editor')
            ctx.click('editorUpload', window='editor')
            editor._completed(ctx, operation)
            ctx.wait(lambda: editor._closed(ctx), "the editor's window is gone")
        return operation
    _uploads(ctx, 'edit', upload)
    in_turn.end(ctx)
