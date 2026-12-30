"""Files that are uploaded from outside put.gd's windows: encrypted, by the command and by the entry in the file manager, and whole folders."""
from __future__ import annotations

import base64
from hashlib import sha256
import io
import json
import shlex
import zipfile

from tools.lab.surface_driver.api import recipe
from tools.lab.surface_driver.fixtures import album_truth
from . import albums, history, in_turn, notices, outcomes, settings, text
from .settings_effects import _data, _files, _script

ENTRY = 'Upload encrypted with put.gd'
SEALED = 'nobody can read the files on the server'


def _new_upload(ctx, start):
    """START begins an upload of files. Its rows in History, once it is completed."""
    before = {operation['id'] for operation in ctx.call('operation.recent')['operations']}
    start()
    operation = history._new_operation(ctx, before, 'files')['id']
    ctx.expect(history._settle(ctx, operation)['state'] == 'completed', 'the upload is completed')
    return [row for row in ctx.call('history.list', {'limit': 50})['records'] if row.get('operationId') == operation]


def _typed(ctx, *words):
    ran = ctx.shell('putgd --upload ' + shlex.join(words), timeout=60)
    ctx.expect(ran['returncode'] == 0, 'the command ends without an error' + ('' if ran['returncode'] == 0 else ': ' + (ran['stderr'] or '').strip()[-120:]))


def _hidden(ctx, scope, rows, wanted, shows=SEALED):
    served = [albums.download(ctx, scope, albums.link_of(row)) for row in rows]
    pages = sum(bool(album_truth.ELEMENT.search(page)) for page in served)
    readable = sum(notices._holds(page, data) for page in served for data in wanted)
    in_turn.found(ctx, files_uploaded=len(served), encrypted_pages_on_the_server=pages, of_them_readable_there=readable)
    ctx.expect(len(served) == pages == len(wanted) and not readable, shows)


@recipe('cli.launcher-upload-encrypt', 'cli.open', timeout=480, red=in_turn.red)
@in_turn.check
def command(ctx):
    """putgd --upload --encrypt with two files, and putgd-cli open with the links it made: nobody can read the files on the server, the command saves them byte for
    byte, and saves nothing from a page that was changed. Red: uploaded without --encrypt, and another file or none in the place of what was saved."""
    with text.lane(ctx) as scope:
        service = albums.server(ctx, scope)
        scope.patch({'captureDefaults': {'destination': 'upload', 'profileId': service.profile_id, 'publicationMode': 'default'}})
        albums.tested(ctx, service)
        paths = _files(ctx, 'secret', p__png=3, w__txt=4)
        wanted, now, out = [text.read_file(ctx, path) for path in paths], {}, scope.root + '/opened-'

        def upload(*how):
            now['rows'] = _new_upload(ctx, lambda: _typed(ctx, *how, '--', *paths))
        if not ctx.red:
            upload('--encrypt')
        in_turn.look(ctx, upload, lambda: _hidden(ctx, scope, now['rows'], wanted), lambda: upload('--encrypt'), shows=SEALED, names=['cli.launcher-upload-encrypt'])

        def saved(link, path):
            ran = ctx.shell('putgd-cli open ' + shlex.join([link, '-o', path]), timeout=60)
            try:
                return ran['returncode'], json.loads(ran['stdout'] or ran['stderr'])
            except ValueError:
                ctx.expect(False, 'the command prints an answer in JSON')
        links = [albums.copied_link(ctx, scope, row) for row in now['rows']]
        ended = [saved(link, out + str(number))[0] for number, link in enumerate(links)]
        opens = 'the command saves both files, byte for byte'

        def the_same():
            got = [sha256(text.read_file(ctx, out + str(number))).hexdigest() for number in range(len(links)) if ctx.shell('test -f ' + shlex.quote(out + str(number)))['returncode'] == 0]
            same = sorted(got) == sorted(sha256(data).hexdigest() for data in wanted)
            in_turn.found(ctx, commands_ended_with=ended, files_saved=len(got), the_same_byte_for_byte=same)
            ctx.expect(not any(ended) and same, opens)
        in_turn.look(ctx, lambda: _script(ctx, 'open(sys.argv[1], "ab").write(b"x")', out + '0'), the_same, shows=opens, names=['cli.open'])

        refuses = 'the command saves nothing from a page that was changed, and says so'

        def refused():
            code, answer = saved(links[0], out + 'changed')
            there = ctx.shell('test -e ' + shlex.quote(out + 'changed'))['returncode'] == 0
            in_turn.found(ctx, the_command_ended_with=code, error=(answer.get('error') or {}).get('code'), a_file_was_saved=there)
            ctx.expect(code != 0 and bool((answer.get('error') or {}).get('message')) and not there, refuses)
        change = lambda: _script(ctx, notices.INSTEAD, albums.link_of(now['rows'][0]), 'one byte')
        if ctx.red:     # the page as put.gd made it opens, and that must not count as refused
            in_turn.look(ctx, lambda: None, refused, lambda: (change(), _script(ctx, 'import os; os.unlink(sys.argv[1])', out + 'changed')), shows=refuses, names=['cli.open'])
        else:
            change()
            in_turn.look(ctx, lambda: None, refused, shows=refuses, names=['cli.open'])
    in_turn.end(ctx)


@recipe('event.file-manager-upload-encrypted', desktop_drawn=True, timeout=480, red=in_turn.red)
@in_turn.check
def file_manager(ctx):
    """A right-click on a file in the desktop's file manager, then Upload encrypted with put.gd: nobody can read the file on the server, and its link opens it.
    Red: the plain entry beside it is chosen, and one byte of the page is changed."""
    manager = ctx.profile.get('file_manager')
    if not manager:
        ctx.blocked('this desktop declares no file manager')
    with text.lane(ctx) as scope:
        service, now = albums.server(ctx, scope), {}
        scope.patch({'captureDefaults': {'destination': 'upload', 'profileId': service.profile_id, 'publicationMode': 'default'}})
        albums.tested(ctx, service)
        # Whether the entry is offered stands in a file in put.gd's data folder. A person's file manager has the same one; this put.gd has a private one.
        role, name, _, window = outcomes._file_manager_window(ctx, scope, manager, environment={'XDG_DATA_HOME': _data(ctx)})
        data = text.read_file(ctx, scope.root + '/' + name.rpartition('.')[0] + '/' + name)

        def by_entry(entry):
            def press():
                ctx.focus(role, raise_window=False)
                clicked = outcomes._right_click_file(ctx, role, name, manager, scope=scope)
                outcomes._click_menu_entry(ctx, scope, role, manager, clicked, entry)
            now['rows'] = _new_upload(ctx, press)
        if not ctx.red:
            by_entry(ENTRY)
        in_turn.look(ctx, lambda: by_entry(outcomes.ENTRY), lambda: _hidden(ctx, scope, now['rows'], [data]), lambda: by_entry(ENTRY), shows=SEALED)
        opens = 'the copied link opens the file, byte for byte'

        def opened():
            link, got = albums.copied_link(ctx, scope, now['rows'][0]), None
            try:
                form, sent = album_truth.ELEMENT.findall(albums.download(ctx, scope, link))[0]
                got = album_truth._counted(album_truth._stream(form.decode(), base64.b64decode(sent), album_truth.key_of(link)), 'file')[1]
            except (album_truth.NotAnAlbum, IndexError) as error:
                ctx.note('the encrypted file does not open: ' + str(error))
            in_turn.found(ctx, opened_with_the_link=got is not None, the_same_byte_for_byte=got == data)
            ctx.expect(got == data, opens)
        in_turn.look(ctx, lambda: _script(ctx, notices.INSTEAD, albums.link_of(now['rows'][0]), 'one byte'), opened, shows=opens)
        scope.stop(window)
    in_turn.end(ctx)


@recipe('general.file-manager-folders', timeout=360, red=in_turn.red)
@in_turn.check
def folders(ctx):
    """Folders in Settings: with Upload each file, a folder given to putgd --upload, the command behind the entry in the file manager, arrives as its two files,
    and with Upload as a ZIP as one archive that holds them. Red: put.gd goes on with the other choice."""
    settings.opened(ctx, 0, fixture='app-profile')
    with text.lane(ctx) as scope:
        service = albums.server(ctx, scope)
        scope.patch({'captureDefaults': {'destination': 'upload', 'profileId': service.profile_id, 'publicationMode': 'default'}})
        paths = _files(ctx, 'folder', p__png=3, w__txt=4)
        folder, names = paths[0].rpartition('/')[0], sorted(path.rpartition('/')[2] for path in paths)
        wanted = {path.rpartition('/')[2]: text.read_file(ctx, path) for path in paths}

        def each():
            served = [albums.download(ctx, scope, albums.link_of(row)) for row in _new_upload(ctx, lambda: _typed(ctx, '--', folder))]
            in_turn.found(ctx, uploaded_with='Upload each file', files_on_the_server=len(served), the_same_byte_for_byte=sum(data in wanted.values() for data in served))
            ctx.expect(sorted(served) == sorted(wanted.values()), 'the two files of the folder are on the server, each by itself')

        def as_zip():
            served = [albums.download(ctx, scope, albums.link_of(row)) for row in _new_upload(ctx, lambda: _typed(ctx, '--', folder))]
            inside = {}
            if len(served) == 1 and zipfile.is_zipfile(io.BytesIO(served[0])):
                with zipfile.ZipFile(io.BytesIO(served[0])) as archive:
                    inside = {item.filename.rpartition('/')[2]: archive.read(item) for item in archive.infolist() if not item.is_dir()}
            in_turn.found(ctx, uploaded_with='Upload as a ZIP', files_on_the_server=len(served), names_in_the_archive=sorted(inside), wanted=names)
            ctx.expect(inside == wanted, 'one archive with the two files is on the server')
        for index, value, other, seen, shows in ((1, 'files', 'zip', each, 'the two files of the folder are on the server, each by itself'),
                                                 (0, 'zip', 'files', as_zip, 'one archive with the two files is on the server')):
            ctx.view('ui.show', {'view': 'settings'})
            ctx.focus('settings', raise_window=True)
            settings.choose(ctx, 'fileManagerFolders', index)
            settings.saved(ctx, 'preferences.fileManagerFolders', value, 0)
            settings.frame(ctx, 'chosen-' + value, 0)
            in_turn.setting(ctx, {'preferences': {'fileManagerFolders': other}}, seen, shows=shows)
    in_turn.end(ctx)
