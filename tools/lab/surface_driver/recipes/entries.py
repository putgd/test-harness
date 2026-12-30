"""The entries people use for files and albums, each pressed for real: a hotkey, a row of the tray menu, a button or its menu in the
main window. What an entry leads to has checks of its own; here the point is that this very entry leads there."""
from __future__ import annotations

from hashlib import sha256
import time

from tools.lab.surface_driver.api import DriverFailed, recipe
from . import albums, history, in_turn, outcomes, text, tray, tray_rows
from .notices import INSTEAD
from .settings_effects import _files, _script

FILES, ALBUM, IMAGES = 'Upload files…', 'Make an album', 'Album from images…'
IN_THE_WINDOW = 'Make an album from images…'      # the tray has less room for the same entry


def _tray(ctx, row):
    tray_rows._open_submenu(ctx, 'files-and-albums', row)
    ctx.frame('tray-files-and-albums')
    tray._press(ctx, row, 'menu item')


def _command(ctx, name):
    """A command at the top of put.gd's window. The details beside the list can have a button of the same name."""
    box = ctx.geometry('history')
    return {'name': name, 'within': [box['x'], box['y'], box['width'], 80]}


def _from_menu(ctx, name, entry):
    """Right-click a command at the top of put.gd's window and pick ENTRY."""
    _window(ctx)
    box, _, point = history._window_node(ctx, 'history', _command(ctx, name))
    ctx.focus('history', raise_window=False)
    ctx.click_at(*point, button='right', head=box.get('head', 0))
    ctx.wait(lambda: history._nodes(ctx, name=entry + '*'), 'the menu shows ' + entry)     # the name can end with the hotkey
    ctx.frame('menu-of-' + name.split()[0].lower())
    ctx.click('text:' + entry, window='historyRowMenu')


def _window(ctx):
    ctx.view('ui.show', {'view': 'history'})
    history._wait_window(ctx, 'history')


def _choose(ctx, scope, dialog, paths):
    """The file window that opens by itself, and PATHS typed into it."""
    def there():
        try:
            return ctx.call('ui.fileDialog', {'dialog': dialog, 'action': 'inspect'})['open']
        except DriverFailed as error:
            if not str(error).endswith('ui_view_closed'):
                raise
            return False        # put.gd's window is still on its way
    ctx.wait(there, 'the file window opens', timeout=20)
    albums.file_names(ctx, scope, ' '.join('"%s"' % path for path in paths))
    ctx.frame('file-window')
    ctx.keys('Return')


@recipe('shortcut.upload-files', 'tray.menu-upload-files', 'shell.upload-menu-files', needs=('file-dialog-fallback',), desktop_drawn=True,
        timeout=480, red=in_turn.red)
@in_turn.check
def upload_files(ctx):
    """Upload files… by its hotkey, from the tray and from the menu of Upload: the file chosen there is on the server, byte for byte.
    Red: something else is on the server."""
    with text.lane(ctx) as scope:
        tray._begin(ctx, show_ui=False)
        ctx.fixture('file-dialog-fallback')
        service = albums.server(ctx, scope)
        scope.patch({'captureDefaults': {'destination': 'upload', 'profileId': service.profile_id, 'publicationMode': 'default'}})
        text.bind(ctx, scope, 'uploadfiles', text.CHORD)

        def by_hotkey():
            _window(ctx)
            ctx.focus('history')
            ctx.keys(text.CHORD)

        ways = (('shortcut.upload-files', 'the hotkey', by_hotkey),
                ('tray.menu-upload-files', 'the tray', lambda: _tray(ctx, FILES)),
                ('shell.upload-menu-files', 'the menu of Upload', lambda: _from_menu(ctx, history.COMMAND_LABELS['clipboard'], FILES)))
        for number, (name, how, press) in enumerate(ways):
            path, = _files(ctx, 'chosen%d' % number, **{'f%d__txt' % number: number + 11})
            wanted = sha256(text.read_file(ctx, path)).hexdigest()
            before = {row.get('operationId') for row in ctx.call('history.list', {'limit': 50})['records']}
            press()
            _choose(ctx, scope, 'uploadFiles', [path])
            new = lambda: [row for row in ctx.call('history.list', {'limit': 50})['records'] if row.get('operationId') not in before]
            row = ctx.wait(lambda: next(iter(new()), None), 'the upload is in History', timeout=30)
            ctx.expect(history._settle(ctx, row['operationId'])['state'] == 'completed', 'the upload is completed')
            row = ctx.wait(lambda: next((r for r in new() if albums.link_of(r)), None), 'the upload has a link')
            shows = 'the file chosen after ' + how + ' is on the server, byte for byte'

            def served():
                got = sha256(albums.download(ctx, scope, albums.link_of(row))).hexdigest()
                in_turn.found(ctx, opened_from=how, uploads=len(new()), the_same_byte_for_byte=got == wanted)
                ctx.expect(len(new()) == 1 and got == wanted, shows)
            in_turn.look(ctx, lambda: _script(ctx, INSTEAD, albums.link_of(row), 'other'), served, shows=shows, names=[name])
            ctx.frame('uploaded-from-' + name.partition('.')[0])
    in_turn.end(ctx)


def _album_open(ctx):
    return bool(ctx.windows({'title': albums.WINDOWS['album']}))


def _album_closed(ctx):
    ctx.focus('album')
    ctx.keys('Esc')
    ctx.wait(lambda: not _album_open(ctx), 'the album window closes')


@recipe('shell.command-album', 'tray.menu-album', 'tray.menu-album-images', 'shell.album-menu-images', needs=('file-dialog-fallback',),
        desktop_drawn=True, timeout=540, red=in_turn.red)
@in_turn.check
def album_entries(ctx):
    """Album in the main window and Make an album in the tray open the album. The entry for images in both puts the chosen picture into it,
    and the album that is shared then holds these very pictures. Red: looked at before each of the four is pressed."""
    with text.lane(ctx) as scope:
        tray._begin(ctx, show_ui=False)
        ctx.fixture('file-dialog-fallback')
        service = albums.server(ctx, scope, 'region')
        albums.tested(ctx, service)
        items = albums.files(ctx, scope, 2)

        def button():
            _window(ctx)
            history._click_window_node(ctx, 'history', _command(ctx, ALBUM))

        def opens(shows):
            def seen():
                until = time.monotonic() + (3 if ctx.broken else 15)
                while not (there := _album_open(ctx)) and time.monotonic() < until:
                    time.sleep(.3)
                in_turn.found(ctx, album_window_open=there)
                ctx.expect(there, shows)
            return seen
        for name, how, press in (('shell.command-album', 'Album in the window', button), ('tray.menu-album', 'the tray', lambda: _tray(ctx, ALBUM))):
            shows = 'the album window opens after ' + how
            in_turn.act(ctx, press, opens(shows), shows=shows, names=[name])
            albums.appears(ctx, 'album', 'the album window')
            ctx.frame('album-from-' + name.partition('.')[0])
            _album_closed(ctx)

        for count, (name, how, press) in enumerate((('tray.menu-album-images', 'the tray', lambda: _tray(ctx, IMAGES)),
                                                    ('shell.album-menu-images', 'the menu of Album', lambda: _from_menu(ctx, ALBUM, IN_THE_WINDOW))), 1):
            shows = 'the picture chosen after ' + how + ' is in the album'

            def chosen():
                press()
                _choose(ctx, scope, 'albumImages', [items[count - 1]['path']])

            def added():
                until = time.monotonic() + (3 if ctx.broken else 20)
                while len(got := albums.names(albums.draft_now(ctx))) < count and time.monotonic() < until:
                    time.sleep(.3)
                in_turn.found(ctx, opened_from=how, pictures_in_the_album=len(got), chosen_so_far=count)
                ctx.expect(got == [item['name'] for item in items[:count]], shows)
            in_turn.act(ctx, chosen, added, shows=shows, names=[name])
            albums.appears(ctx, 'album', 'the album window')
            ctx.frame('pictures-from-' + name.partition('.')[0])
            if count == 1:
                _album_closed(ctx)
        page = albums.shared(ctx, scope, albums.share(ctx, scope))
        ctx.expect([item['sha256'] for item in page['items']] == [item['sha256'] for item in items],
                   'the shared album holds the two chosen pictures, byte for byte')
    in_turn.end(ctx)


@recipe('shell.drop-album', desktop_drawn=True, timeout=480, red=in_turn.red)
@in_turn.check
def album_drop(ctx):
    """Two pictures dragged from the desktop's file manager onto Album in put.gd's window are in the album. Red: looked at before the drag."""
    from tools.lab.surface_driver.target import qcodes
    manager = ctx.profile.get('file_manager')
    if not manager:
        ctx.blocked('this check knows no file manager on this desktop')
    with text.lane(ctx) as scope:
        service = albums.server(ctx, scope, 'region')
        albums.tested(ctx, service)
        tiled = ctx.profile.get('compositor', {}).get('kind') == 'hyprctl'
        _window(ctx)
        ctx.focus('history')
        if not tiled:       # the two windows side by side, as a person puts them for a drag
            ctx.target.key(qcodes('Super+Right'))
            time.sleep(1.5)
        role, name, digests, _ = outcomes._file_manager_window(ctx, scope, manager, pictures=[albums.picture(1), albums.picture(2)])
        if not tiled:
            ctx.focus(role, raise_window=True)
            ctx.target.key(qcodes('Super+Left'))
            time.sleep(1.5)
        box, start = outcomes._right_click_file(ctx, role, name, manager, select_all=True, scope=scope)     # finds the file and selects all; no click
        window, node, end = history._window_node(ctx, 'history', _command(ctx, ALBUM))
        covers, (x, y, width, height) = ctx.geometry(role), node['rect']
        middle = x + width / 2, y + height / 2
        if covers['x'] <= middle[0] < covers['x'] + covers['width'] and covers['y'] <= middle[1] < covers['y'] + covers['height']:
            ctx.blocked("the file manager covers put.gd's Album button")
        ctx.frame('two-windows')
        head, shows = box.get('head', 0), 'the two dropped pictures are in the album'

        def drag():
            ctx.focus(role, raise_window=True)
            if ctx.profile['session'] == 'wayland':     # Hyprland and KWin give the keyboard to the window the files are held over.
                ctx.drag_drawn(start, end, head, lambda image: ctx._guard(point=ctx._global_point(*start, head))['ok'], steps=30)
            else:
                ctx.drag(start, end, steps=30, head=head)

        def added():
            until = time.monotonic() + (3 if ctx.broken else 30)
            while len(got := albums.names(albums.draft_now(ctx))) < 2 and time.monotonic() < until:
                time.sleep(.3)
            in_turn.found(ctx, pictures_in_the_album=len(got), files_dropped=2)
            ctx.expect(sorted(got) == sorted(digests), shows)
        in_turn.act(ctx, drag, added, shows=shows)
        albums.appears(ctx, 'album', 'the album window')
        ctx.frame('dropped')
        page = albums.shared(ctx, scope, albums.share(ctx, scope))
        ctx.expect(not albums.missing(page, digests.values()), 'the shared album holds both files, byte for byte')
    in_turn.end(ctx)
