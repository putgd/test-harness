"""History copies a picture and deletes an upload: the release check, and Copy image by itself. Delete… moves a saved item to the trash."""
from __future__ import annotations

import glob
import json
import re
import shlex
import time

from tools.lab.surface_driver.api import recipe
from tools.lab.surface_driver.profiles import allow_missing_object_names
from . import history, in_turn, settings
from .breaks import other_clipboard, python, write_clipboard

SAME_PICTURE = '''import io, subprocess, sys
from PIL import Image, UnidentifiedImageError
reader = {'wayland': ['wl-paste', '--type', 'image/png'], 'x11': ['xclip', '-selection', 'clipboard', '-o', '-t', 'image/png']}[sys.argv[2]]
reply = subprocess.run(reader, capture_output=True, timeout=10)
if reply.returncode or not reply.stdout:
    raise SystemExit(print('no picture'))
try:
    copied = Image.open(io.BytesIO(reply.stdout)).convert('RGBA')
except UnidentifiedImageError:
    raise SystemExit(print('no picture'))   # xclip on Mint hands out the text it holds, whatever it is asked for
saved = Image.open(sys.argv[1]).convert('RGBA')
print('same' if copied.size == saved.size and copied.tobytes() == saved.tobytes() else 'different')
'''


def _copied(ctx, path):
    """What the desktop clipboard holds compared with a saved picture: 'same', 'different' or 'no picture'."""
    reply = ctx.shell('python3 - ' + shlex.quote(path) + ' ' + ctx.profile['session'] + " <<'PICTURE'\n" + SAME_PICTURE + 'PICTURE', timeout=20)
    if reply['returncode']:
        ctx.blocked('the desktop clipboard could not be compared with the saved picture')
    return reply['stdout'].strip()


def _copy_image(ctx, detail):
    write_clipboard(ctx, 'text from before')
    ctx.expect(_copied(ctx, detail['local']['path']) == 'no picture', 'no picture is on the clipboard yet')
    ctx.click('historyInspectorMore', window='history')
    history._wait_menu(ctx, 'Copy image')
    ctx.click('text:Copy image', window='historyInspectorMenu')
    ctx.wait(lambda: _copied(ctx, detail['local']['path']) == 'same', 'the clipboard holds the same pixels as the saved picture')


@recipe('history.inspector-more', needs=('history-row',), timeout=180, red=other_clipboard)
def copy_image(ctx):
    row = history._row(ctx)
    detail = history._result(ctx.call('history.detail', {'id': row['id']}))
    _copy_image(ctx, detail)
    ctx.break_here()
    ctx.expect(_copied(ctx, detail['local']['path']) == 'same', 'the picture stays on the clipboard')
    ctx.frame('copied', window='history')


def _delete(ctx, answer='Delete * file*'):
    """Delete from destination…, answered."""
    ctx.focus('history', raise_window=False)   # an earlier question may have been the window in use
    history._scroll_details_to_end(ctx, history.DELETE_BUTTON, (history.DELETE_BUTTON, history.RECEIPT_TOGGLE, history.PREVIEW))
    ctx.click('text:Delete from destination…', window='history')
    history._wait_window(ctx, 'historyConfirmAction')
    ctx.frame('question', window='historyConfirmAction')
    history._confirm_button(ctx, 'historyConfirmAction', answer)


def _opposite(ctx, path):
    """For a red run: a picture of the same size as this one, in the opposite colours."""
    other = ctx._fixture_manager.scope.root + '/other.png'
    ctx.expect(ctx.shell("python3 -c 'from PIL import Image; import sys; a = Image.open(sys.argv[1]).convert(\"RGB\"); a.point(lambda v: 255 - v).save(sys.argv[2])' "
                         + shlex.quote(path) + ' ' + shlex.quote(other))['returncode'] == 0, 'a picture in the opposite colours is made')
    return other


def _another_item(ctx, path):
    """For a red run: put.gd has a second item, whose picture has the opposite colours of this one. Its ID."""
    from ..fixtures.uploads import TERMINAL, track
    operation = history._result(ctx.call('editor.open', {'source': 'file', 'path': _opposite(ctx, path)}))['operationId']
    track(ctx._fixture_manager.scope, 'editor.cancel', operation)
    ctx.wait(lambda: ctx.call('editor.inspect', {'id': operation}), 'the editor has the other picture', timeout=30)
    ctx.call('editor.submit', {'id': operation})
    ctx.wait(lambda: history._result(ctx.call('operation.inspect', {'id': operation}))['state'] in TERMINAL, 'the other picture is saved', timeout=60)
    return next(record['id'] for record in history._result(ctx.call('history.list', {'limit': 100}))['records'] if record.get('operationId') == operation)


def _shows_another(ctx, identity):
    """Red: History shows this item instead of the one it should."""
    history._open(ctx)
    ctx.view('ui.history', {'action': 'select', 'ids': [identity]})
    ctx.wait(lambda: history._state(ctx)['selectedIds'] == [identity] and history._state(ctx)['canExpandPreview'], 'History shows the other item')


def _shown_picture(ctx, path, what='History draws the uploaded picture itself', window='history', query=None, ready='canExpandPreview'):
    """History draws this picture: the drawn preview, or QUERY in WINDOW, has the colours of the file at 32 places."""
    reply = ctx.shell('python3 - ' + shlex.quote(path) + """ <<'POINTS'
import json, sys
from PIL import Image
im = Image.open(sys.argv[1]).convert('RGB')
print(json.dumps([im.size, [im.getpixel((int((c + .5) / 8 * im.width), int((r + .5) / 4 * im.height))) for r in range(4) for c in range(8)]]))
POINTS""")
    if reply['returncode']:
        ctx.blocked('the saved picture could not be read')
    size, wanted = json.loads(reply['stdout'])

    def drawn():
        if not history._state(ctx)[ready]:
            return False
        box, node, _ = history._window_node(ctx, window, query or history.PREVIEW)
        scale = box.get('scale', 1)
        x, y, w, h = ((node['rect'][0] - box.get('screen_x', 0)) * scale, (node['rect'][1] - box.get('screen_y', 0)) * scale,
                      node['rect'][2] * scale, node['rect'][3] * scale)
        fit = min(w / size[0], h / size[1])
        left, top = x + (w - size[0] * fit) / 2, y + (h - size[1] * fit) / 2
        screen = ctx.target.capture_image(box.get('head', 0)).convert('RGB')
        seen = [screen.getpixel((round(left + (c + .5) / 8 * size[0] * fit), round(top + (r + .5) / 4 * size[1] * fit)))
                for r in range(4) for c in range(8)]
        return all(abs(a - b) <= 24 for one, other in zip(seen, wanted) for a, b in zip(one, other))
    ctx.wait(drawn, what, timeout=20)


def _technical_details(ctx):
    """The technical details of the question are on the clipboard."""
    ctx.click('text:Show the full deletion preparation', window='historyConfirmAction')
    title = 'Deletion technical details — put.gd'
    history._wait_window(ctx, title)
    ctx.click('text:Copy technical details', window=title)
    ctx.frame('technical-details', window=title)
    copied = ctx.wait(lambda: (t if (t := settings.clipboard_text(ctx)).lstrip().startswith('{') else None), 'the technical details are copied')
    ctx.click('text:Close window', window=title)
    # Asked of the window manager on X11: Mint's Qt goes on telling screen readers that the closed window is showing.
    ctx.wait(lambda: not settings.visible(ctx, '^' + title + '$'), 'the technical details close')
    return copied


def _put(ctx, detail, data=None):
    """Red: the server holds DATA for this upload, or without it the saved file again."""
    reply = python(ctx, """
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
url, path, data = sys.argv[1:]
assert urlsplit(url).hostname == '127.0.0.1'
try:   # its metadata stays, or put.gd rightly refuses to delete what it didn't upload
    with urlopen(Request(url, method='HEAD'), timeout=10) as there:
        kept = {name: value for name, value in there.headers.items() if name.lower().startswith('x-amz-') or name.lower() == 'content-type'}
except HTTPError:
    kept = {}
urlopen(Request(url, data=data.encode() or open(path, 'rb').read(), headers=kept, method='PUT'), timeout=10).close()
""", detail['receipt']['directUrl'], detail['local']['path'], data or '')
    ctx.expect(reply['returncode'] == 0, 'the server holds other bytes' if data else 'the server holds the file again')


# Red: Copy image and Delete are looked at before they are used, as if they did nothing; Cancel is broken as if it had not kept the file.
@recipe('history.delete-remote', needs=('history_delete',), destinations=('local',),
        checks=('history.copy-delete',), timeout=540, red=in_turn.red)
@in_turn.check
def copy_and_delete(ctx):
    """An uploaded picture shows in History, Copy image gives its pixels, and Delete removes the uploaded file, but only when confirmed."""
    row, copying = history._row(ctx, 'history_delete'), ['history.copy-delete']
    deleting = ['history.delete-remote', *copying]
    detail = lambda: history._result(ctx.call('history.detail', {'id': row['id']}))
    before = detail()
    on_server = lambda: history._object(ctx, before)
    ctx.expect(before['uploadStatus'] == 'uploaded' and on_server() == 'same', 'the server holds the uploaded picture')
    # Both are compared with the saved picture: 'same', 'different', or not there.
    told = lambda after: in_turn.found(ctx, after=after, picture_on_the_clipboard=_copied(ctx, before['local']['path']), file_on_the_server=on_server())
    saved_copy = lambda: ctx.shell('sha256sum < ' + shlex.quote(before['local']['path']))['stdout']     # the file itself, not put.gd's word
    whole_copy = saved_copy()
    # Red: History shows another upload.
    in_turn.look(ctx, lambda: _shows_another(ctx, _another_item(ctx, before['local']['path'])), lambda: _shown_picture(ctx, before['local']['path']),
                 lambda: history._row(ctx, 'history_delete'),
                 shows='History draws the uploaded picture itself', names=copying, kept=in_turn.SCREEN)
    ctx.frame('preview', window='history')
    ctx.expect(_copied(ctx, before['local']['path']) != 'same', 'the picture is not on the clipboard yet')
    in_turn.act(ctx, lambda: _copy_image(ctx, before),
                lambda: told('Copy image') or ctx.wait(lambda: _copied(ctx, before['local']['path']) == 'same', 'after Copy image the clipboard holds the same pixels'),
                shows='after Copy image the clipboard holds the same pixels', names=copying)
    history._scroll_details_to_end(ctx, history.DELETE_BUTTON, (history.DELETE_BUTTON, history.RECEIPT_TOGGLE, history.PREVIEW))
    ctx.click('text:Delete from destination…', window='history')
    history._wait_window(ctx, 'historyConfirmAction')
    details = _technical_details(ctx)

    def names_it():
        named = [target['historyId'] for target in json.loads(settings.clipboard_text(ctx))['targets']]
        in_turn.found(ctx, uploads_in_the_technical_details=len(named), this_one_is_among_them=row['id'] in named)
        ctx.expect(named == [row['id']], 'the technical details name this upload and no other')

    def one_more():
        more = json.loads(details)
        write_clipboard(ctx, json.dumps({**more, 'targets': [*more['targets'], {**more['targets'][0], 'historyId': 'another upload'}]}))
    # Red: the details that were copied name a second upload.
    in_turn.look(ctx, one_more, names_it, lambda: write_clipboard(ctx, details), shows='the technical details name this upload and no other', names=deleting)
    history._confirm_button(ctx, 'historyConfirmAction', 'Cancel')
    time.sleep(2)
    in_turn.look(ctx, lambda: _put(ctx, before, 'other bytes'),
                 lambda: told('Delete, answered with Cancel') or ctx.expect(detail()['remoteStatus'] == before['remoteStatus'] and on_server() == 'same', 'Cancel deletes nothing'),
                 lambda: _put(ctx, before), shows='Cancel deletes nothing', names=deleting)
    ctx.frame('cancelled', window='history')

    def gone():
        ctx.wait(lambda: detail()['remoteStatus'] == 'removed', 'History says the file was deleted', timeout=30)
        in_turn.stays(ctx, lambda: on_server() == 'gone', 'the file is gone from the server')
    in_turn.act(ctx, lambda: _delete(ctx), gone, shows='History says the file was deleted', names=deleting, kept=in_turn.SCREEN)

    def kept():
        in_turn.found(ctx, after='Delete, confirmed', the_file_on_this_computer='the same' if saved_copy() == whole_copy else 'another or gone')
        ctx.expect(detail()['local'] == before['local'] and saved_copy() == whole_copy, 'the copy on this computer is kept')
    # Red: the file on this computer is gone too.
    local = shlex.quote(before['local']['path'])
    moved = lambda *names: ctx.expect(ctx.shell('mv -n -- %s %s' % names)['returncode'] == 0, 'the file on this computer is moved')
    in_turn.look(ctx, lambda: moved(local, local + '.away'), kept, lambda: moved(local + '.away', local),
                 shows='the copy on this computer is kept', names=deleting)
    # Red once more: put.gd says deleted, but the server has the file.
    in_turn.look(ctx, lambda: _put(ctx, before), lambda: told('Delete, confirmed') or ctx.expect(on_server() == 'gone', 'after Delete the server has no such file'),
                 shows='after Delete the server has no such file', names=deleting)
    ctx.frame('deleted', window='history')
    in_turn.end(ctx)


def _deletion_button(ctx, action, item):
    """Wait for the offer and return the selector to check again at click time."""
    control = action.lower() + 'HistoryDeletion'
    offered = action + ' deletion is offered'
    if not allow_missing_object_names(ctx):
        ctx.wait(lambda: history._nodes(ctx, objectName=control), offered)
        return {'name': action + ' deletion*', 'role': 'push button'}

    # Qt can omit object names. The inspector announces the exact file in both
    # buttons, including Cancel while the first file in the pair is pending.
    name = action + ' deletion of ' + item['name']

    def ready():
        nodes = history._nodes(ctx)
        matches = [n for n in nodes if n['role'] in ('button', 'push button') and n['name'] == name]
        if len(matches) != 1 or not matches[0]['enabled']:
            return
        named = [n for n in nodes if n['objectName'] == control]
        if any(n['objectName'] for n in nodes) and named != matches:
            return
        deletion = history._state(ctx).get('deletion', {})
        if deletion.get('historyId') == item['id'] and deletion.get('can' + action) is True:
            return {'name': glob.escape(name), 'role': 'push button', 'objectName': matches[0]['objectName']}

    query = ctx.wait(ready, offered)
    ctx.note(action + ' deletion matched by file and ' + ('object name' if query['objectName'] else 'role without object names'))
    return query


@recipe('history.retry-deletion', needs=('history_delete',), destinations=('local',), timeout=480, red=in_turn.red)
@in_turn.check
def retry_deletion(ctx):
    """Retry deletion deletes a file that the server refused to delete before. Cancel deletion, while the first of two files is being
    deleted, leaves the second on the server."""
    from .agents import _fetch
    from .settings_effects import _files, _finished, begin_upload
    row = history._row(ctx, 'history_delete')
    server = ctx.fixture('loopback-s3')
    detail = lambda: history._result(ctx.call('history.detail', {'id': row['id']}))
    before = detail()
    server.control(failDeletes=True)
    _delete(ctx)
    ctx.wait(lambda: detail()['remoteStatus'] in ('failed', 'unknown'), 'History says the file was not deleted', timeout=60)
    retry = _deletion_button(ctx, 'Retry', before)
    ctx.expect(history._object(ctx, before) == 'same', 'the server still has the file')
    ctx.frame('refused', window='history')
    server.control()

    def retried():
        try:
            ctx.wait(lambda: history._object(ctx, before) == 'gone', 'after Retry deletion the server has no such file', timeout=20)
        finally:
            in_turn.found(ctx, after='Retry deletion', the_file_on_the_server=history._object(ctx, before), History_says=detail()['remoteStatus'])
        ctx.wait(lambda: detail()['remoteStatus'] in ('removed', 'already_missing'), 'History says the file is gone', timeout=30)
    in_turn.act(ctx, lambda: history._click_history_node(ctx, retry), retried,
                shows='after Retry deletion the server has no such file')
    ctx.frame('deleted', window='history')

    turn, press = iter(range(1, 20)), [True]

    def cancelled():
        """Two new files. The server keeps the first deletion waiting, and meanwhile the second one is cancelled in its details."""
        n = next(turn)
        operation = begin_upload(ctx, paths=_files(ctx, 'pair%d' % n, **{'first%d__txt' % n: n, 'second%d__txt' % n: n + 20}), profileId=server.profile_id)
        _finished(ctx, operation)
        rows = {'first' if item['name'].startswith('first') else 'second': item['id'] for item in history._result(ctx.call('history.list', {'limit': 50}))['records']
                if item.get('operationId') == operation}
        ctx.expect(set(rows) == {'first', 'second'}, 'History has both files')
        details = {name: history._result(ctx.call('history.detail', {'id': identity})) for name, identity in rows.items()}
        there = lambda: {name: _fetch(ctx, item['receipt']['directUrl'])['status'] == 200 for name, item in details.items()}
        ctx.expect(there() == {'first': True, 'second': True}, 'the server has both files')
        history._open(ctx)
        ctx.view('ui.history', {'action': 'select', 'ids': [rows['second']]})
        ids = [rows['first'], rows['second']]
        ready = history._result(ctx.call('delete.prepare', {'ids': ids}))
        server.control(stallDeletes=True)
        try:
            job = history._result(ctx.call('delete.confirm', {'ids': ids, 'acknowledgement': ready['acknowledgement']}))['deleteOperationId']
            cancel = _deletion_button(ctx, 'Cancel', details['second'])
            if press[0]:
                history._click_history_node(ctx, cancel)
                time.sleep(1)
            ctx.frame('two-deletions-%d' % n, window='history')
        finally:
            server.control()
        ctx.wait(lambda: history._result(ctx.call('delete.inspect', {'id': job}))['state'] not in ('running', 'accepted'), 'the deletion has ended', timeout=40)
        left = there()
        in_turn.found(ctx, Cancel_deletion_pressed=press[0], first_file_still_on_the_server=left['first'], second_file_still_on_the_server=left['second'])
        ctx.expect(left['second'], 'after Cancel deletion the server still has the second file')
    # Red: as if the button did nothing.
    in_turn.look(ctx, lambda: press.__setitem__(0, False), cancelled, lambda: press.__setitem__(0, True),
                 shows='after Cancel deletion the server still has the second file')
    in_turn.end(ctx)


# AGED moves an upload's day, but the list shows the date inside the item's own record.
SHOWN_DAY = '''
for item, created, data in db.execute('SELECT id, created, data FROM history').fetchall():
    data = json.loads(data)
    data['created'] = created
    db.execute('UPDATE history SET data=? WHERE id=?', (json.dumps(data, separators=(',', ':')).encode(), item))
db.commit()
'''


@recipe('history.day-sections', needs=('diagnostics-upload',), timeout=360, red=in_turn.red)
@in_turn.check
def day_sections(ctx):
    """Two uploads of today and one of yesterday: the list has a heading for each day with its number of items, as drawn on the screen."""
    from .settings_effects import AGED, _data, _files, _script, _upload
    from .tray import _ocr
    ctx.fixture('diagnostics-upload')
    ctx._fixture_manager.scope.initialize()
    old, *_ = [_upload(ctx, _files(ctx, 'day%d' % n, **{'day%d__txt' % n: n}))['id'] for n in (1, 2, 3)]
    words = 'the headings say Today with 2 items and Yesterday with 1 item'

    def yesterday(days):
        ctx._fixture_manager.scope.restart({}, before=lambda: _script(ctx, AGED + SHOWN_DAY, json.dumps({old: days}), _data(ctx)))
        ctx.view('ui.show', {'view': 'history'})

    def seen():
        lines = []

        def drawn():
            box = ctx.geometry('history')
            left, top = (round((box[k] - box.get('screen_' + k, 0)) * box.get('scale', 1)) for k in ('x', 'y'))
            image = ctx.target.capture_image(box.get('head', 0)).crop((left, top, left + 700, top + round(box['height'] * box.get('scale', 1))))
            lines[:] = [line['text'] for line in _ocr(ctx, image) if re.search(r'\b(Today|Yesterday)\b', line['text'])]
            return any(re.search(r'\bToday\b.*\b2\s*items\b', line) for line in lines) and any(re.search(r'\bYesterday\b.*[1Il|]\s*item\b', line) for line in lines)
        try:
            ctx.wait(drawn, words, timeout=20)
        finally:
            in_turn.found(ctx, headings_on_the_screen=lines)
    yesterday(1)
    in_turn.look(ctx, lambda: yesterday(0), seen, lambda: yesterday(1), shows=words)
    ctx.frame('days', window='history')
    in_turn.end(ctx)


# --- Delete…: an item that is only on this computer

LOCAL_QUESTION = 'delete-from-this-computer'
LOCAL_DELETE, LOCAL_CANCEL = 'Delete', 'Cancel'
TRASHED = '''import hashlib, json, sys, urllib.parse
from pathlib import Path
path, trash = Path(sys.argv[1]), Path(sys.argv[2])
def digest(file):
    try:
        return hashlib.sha256(file.read_bytes()).hexdigest()
    except (FileNotFoundError, IsADirectoryError):
        return None    # it may be on its way to the trash right now
held = {}
for info in sorted((trash / 'info').glob('*.trashinfo')) if trash.is_dir() else []:
    fields = dict(line.split('=', 1) for line in info.read_text().splitlines() if '=' in line)
    if 'Path' in fields:    # it is empty for a moment while it is written
        held[urllib.parse.unquote(fields['Path'])] = digest(trash / 'files' / info.name[:-len('.trashinfo')])
print(json.dumps({'here': digest(path), 'trash': held.get(str(path))}))
'''


def _here_and_trash(ctx, path):
    """What is at PATH, and what the trash would put back there."""
    scope = ctx._fixture_manager.scope
    return json.loads(scope.python('import sys\nsys.argv[1:] = ' + repr([path, scope.root + '/data/Trash']) + '\n' + TRASHED))


def _choose_saved(ctx, row):
    history._open(ctx)
    history._search(ctx, history._distinct_text(ctx, row))
    ctx.wait(lambda: history._state(ctx)['rows'] == 1, 'the item is the one row shown')
    history._searched_row(ctx)
    ctx.wait(lambda: history._state(ctx)['selectedIds'] == [row['id']], 'the item is selected with real input')


@recipe('history.delete-local', 'confirm.delete-local', needs=('history-row',), timeout=420, red=in_turn.red)
@in_turn.check
def delete_local(ctx):
    """Delete… in the menu of a saved item, and the Delete key on another one, name the file and ask. After Cancel all is as it was; after Delete the item is gone from History and the file is in the trash, whole. Red: the picture is moved away after Cancel, and Delete is looked at before it is pressed."""
    from ..fixtures.uploads import submit
    scope = ctx._fixture_manager.scope
    other = ctx.fixture('history-row').row
    ctx.profile['windows'] = {**ctx.profile.get('windows', {}), LOCAL_QUESTION: {'title': '^Delete from this computer \u2014 put\\.gd$'}}
    listed = lambda row: row['id'] in [item['id'] for item in history._result(ctx.call('history.list', {'limit': 50}))['records']]
    asks = lambda: bool(ctx.windows({'title': '^Delete from this computer'}))

    def by_menu():
        history._searched_row(ctx, button='right')
        history._wait_menu(ctx, 'Delete…')
        ctx.frame('menu', window='history')
        ctx.click('text:Delete…', window='historyRowMenu')

    def by_key():
        history._focus_items(ctx)
        ctx.keys('Delete')

    for way, ask in (('menu', by_menu), ('key', by_key)):
        item = submit(scope)
        row, whole = item.row, _here_and_trash(ctx, item.path)
        ctx.expect(whole['here'] and not whole['trash'], 'the saved picture is in its folder and not in the trash')
        shows = 'the item is gone from History and its picture is whole in the trash (' + way + ')'
        _choose_saved(ctx, row)
        ctx.frame('before-' + way, window='history')
        ask()
        history._wait_window(ctx, LOCAL_QUESTION)
        ctx.wait(lambda: ctx.accessible({'owned': True, 'visible': True, 'showing': True, 'name': '*' + row['name'] + '*from this computer*'}), 'the question names the file')
        ctx.frame('question-' + way, window=LOCAL_QUESTION)
        history._confirm_button(ctx, LOCAL_QUESTION, LOCAL_CANCEL)
        ctx.wait(lambda: not asks(), 'the question closes')
        time.sleep(2)    # whatever Cancel would wrongly delete is gone by then
        kept = 'after Cancel the item and its picture are as they were (' + way + ')'

        def untouched():
            in_turn.found(ctx, History_lists_it=listed(row), the_files=_here_and_trash(ctx, item.path))
            ctx.expect(listed(row) and _here_and_trash(ctx, item.path) == whole, kept)
        # Red: the picture is no longer in its folder.
        path = shlex.quote(item.path)
        moved = lambda *names: ctx.expect(ctx.shell('mv -n -- %s %s' % names)['returncode'] == 0, 'the picture is moved')
        in_turn.look(ctx, lambda: moved(path, path + '.away'), untouched, lambda: moved(path + '.away', path), shows=kept, names=['confirm.delete-local'])

        def delete():
            _choose_saved(ctx, row)
            ask()
            history._wait_window(ctx, LOCAL_QUESTION)
            history._confirm_button(ctx, LOCAL_QUESTION, LOCAL_DELETE)

        def deleted():
            now = {}

            def gone():
                window = history._state(ctx)
                now.update(History_lists_it=listed(row), the_files=_here_and_trash(ctx, item.path), rows_shown=window['rows'], the_question_is_open=asks())
                return not window['busy'] and list(now.values()) == [False, {'here': None, 'trash': whole['here']}, 0, False]
            try:
                ctx.wait(gone, shows, timeout=5 if ctx.red and ctx.broken else 20)
            finally:
                in_turn.found(ctx, **now)
            ctx.expect(listed(other), 'the item beside it is still in History')
        in_turn.act(ctx, delete, deleted, shows=shows, names=['history.delete-local'])
        ctx.frame('deleted-' + way, window='history')
    in_turn.end(ctx)
