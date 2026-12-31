"""What a person clicks while put.gd still starts isn't lost.

For some seconds after each start put.gd reads its saved logins from the keyring. All other checks wait until that is over (context.py,
_app_started); these two click just then. The keyring that keeps the made-up login is held still meanwhile, as on a very busy computer:
otherwise a check that takes a second longer would click too late and show nothing."""
from __future__ import annotations

import contextlib
from hashlib import sha256
import time

from tools.lab.surface_driver.api import recipe
from tools.lab.surface_driver.fixtures import album_truth
from . import albums, entries, history, in_turn, text, tray
from .settings_effects import _files

# put.gd's question to the keyring ends unanswered after 25 seconds (GLib's limit), and it asks about three seconds after its start.
HELD, IN_TIME = 40, 22

# The keyring service by the name that put.gd asks: only a gnome-keyring-daemon of this user, by its number and the time it started.
KEEPER = '''import json,os,select,signal,subprocess,sys
from pathlib import Path
from gi.repository import Gio,GLib
bus=Gio.bus_get_sync(Gio.BusType.SESSION,None)
ask=lambda method,name,kind:bus.call_sync('org.freedesktop.DBus','/org/freedesktop/DBus','org.freedesktop.DBus',method,
 GLib.Variant('(s)',(name,)),GLib.VariantType(kind),Gio.DBusCallFlags.NONE,5000,None).unpack()[0]
pid=ask('GetConnectionUnixProcessID',ask('GetNameOwner',NAME,'(s)'),'(u)')
fd,proc=os.pidfd_open(pid),Path('/proc/%d'%pid)
assert proc.stat().st_uid==os.getuid() and (proc/'comm').read_text().strip()=='gnome-keyring-d'
# It goes on by itself in any case, also when the whole check is stopped.
LATER="""import signal,sys,time
time.sleep(float(sys.argv[2]))
signal.pidfd_send_signal(int(sys.argv[1]),signal.SIGCONT)
"""
helper=subprocess.Popen([sys.executable,'-c',LATER,str(fd),str(HELD)],pass_fds=[fd],start_new_session=True,
 stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
signal.pidfd_send_signal(fd,signal.SIGSTOP)
print(json.dumps(dict(pid=pid,start=(proc/'stat').read_text().rsplit(') ',1)[1].split()[19])))
'''
GOES_ON = '''import json,os,signal
from pathlib import Path
pid,start=KEEPER
said=dict(there=False)
try:
 fd=os.pidfd_open(pid);state=Path('/proc/%d/stat'%pid).read_text().rsplit(') ',1)[1].split()
 if state[19]==start:
  said=dict(there=True,held=state[0]=='T')
  signal.pidfd_send_signal(fd,signal.SIGCONT)
except (ProcessLookupError,FileNotFoundError):pass
print(json.dumps(said))
'''


@contextlib.contextmanager
def _starts(ctx, scope, service):
    """put.gd starts, and as long as this lasts it is still reading its saved logins. LET_GO() is the keyring answering at last."""
    scope.patch({'preferences': {'unlockCredentialsAtStartup': True}})
    held, begun = [], []

    def hold():
        held.append(scope.json(KEEPER.replace('NAME', repr(service.keyring.bus_name)).replace('HELD', str(HELD))))
        begun.append(time.monotonic())

    def goes_on():
        if held:
            keeper = held.pop()
            return scope.json(GOES_ON.replace('KEEPER', repr((keeper['pid'], keeper['start']))))

    def let_go():
        said, took = goes_on(), time.monotonic() - begun[0]
        if not said['there'] or not said['held'] or took > IN_TIME:
            ctx.blocked('the click came too late to be sure that put.gd was still starting: %.0f s after its start' % took)
        ctx.note('put.gd was held at reading its saved logins for %.1f s' % took)
    scope.defer('the keyring goes on', goes_on, priority=1000)
    with ctx.while_starting():
        ctx._fixture_manager.scope.restart({}, before=hold)
        yield let_go


def _taken(ctx, before):
    """The upload that put.gd made of what was clicked and what it does with it; or nothing if it forgot it."""
    row = phase = None
    until = time.monotonic() + 6
    while phase != 'queued' and time.monotonic() < until:
        row = next((r for r in ctx.call('history.list', {'limit': 50})['records'] if r.get('operationId') not in before), None)
        phase = row and history._result(ctx.call('operation.inspect', {'id': row['operationId']})).get('phase')
        time.sleep(.2)
    return row and row['operationId'], phase


def _known(ctx):
    return {row.get('operationId') for row in ctx.call('history.list', {'limit': 50})['records']}


def _then_uploaded(ctx, before, let_go, same, shows):
    """What was clicked waits in put.gd at once, and is on the server when the logins are read."""
    operation, phase = _taken(ctx, before)
    ctx.frame('still-starting')
    if operation and phase != 'queued':
        ctx.blocked('put.gd took the upload and did not wait with it (%s), so it was not starting any more' % phase)

    def link():
        return next((albums.link_of(r) for r in ctx.call('history.list', {'limit': 50})['records'] if r.get('operationId') == operation), None)

    def seen():
        let_go()
        ended = history._settle(ctx, operation)['state'] if operation else None
        right = ended == 'completed' and same(ctx.wait(link, 'the upload has a link'))
        in_turn.found(ctx, taken_while_put_gd_started=bool(operation), and_waited=phase == 'queued', the_upload=ended, the_same_on_the_server=right)
        ctx.expect(right, shows)

    def cancelled():
        if not operation:
            ctx.blocked('put.gd forgot what was clicked, so nothing is left to cancel')
        ctx.call('operation.cancel', {'id': operation})
    in_turn.look(ctx, cancelled, seen, shows=shows)
    ctx.frame('uploaded')


@recipe('shell.upload-menu-files', needs=('file-dialog-fallback',), desktop_drawn=True, timeout=420, red=in_turn.red)
@in_turn.check
def upload_files(ctx):
    """Upload files… while put.gd still starts: the file chosen waits in put.gd and is on the server once the saved logins are read, byte for byte.
    Red: the waiting upload is cancelled."""
    with text.lane(ctx) as scope:
        tray._begin(ctx, show_ui=False)
        ctx.fixture('file-dialog-fallback')
        service = albums.server(ctx, scope)
        scope.patch({'captureDefaults': {'destination': 'upload', 'profileId': service.profile_id, 'publicationMode': 'default'}})
        path, = _files(ctx, 'chosen', early__txt=12)
        wanted, before = sha256(text.read_file(ctx, path)).hexdigest(), _known(ctx)
        with _starts(ctx, scope, service) as let_go:
            entries._from_menu(ctx, history.COMMAND_LABELS['clipboard'], entries.FILES)
            entries._choose(ctx, scope, 'uploadFiles', [path])
            _then_uploaded(ctx, before, let_go, lambda link: sha256(albums.download(ctx, scope, link)).hexdigest() == wanted,
                           'the file chosen while put.gd starts is uploaded once it has started, byte for byte')
    in_turn.end(ctx)


@recipe('page.share', timeout=420, red=in_turn.red)
@in_turn.check
def share_album(ctx):
    """Share album while put.gd still starts: the album waits in put.gd and is on the server once the saved logins are read, with its picture.
    Red: the waiting album is cancelled."""
    with text.lane(ctx) as scope:
        service = albums.server(ctx, scope, 'region')
        albums.tested(ctx, service)
        item, = albums.files(ctx, scope, 1)
        ctx.call('page.addToDraft', {'paths': [item['path']]})
        before = _known(ctx)
        with _starts(ctx, scope, service) as let_go:
            albums.open_album(ctx)
            ctx.wait(lambda: albums.composer(ctx)['shareEnabled'], 'the album can be shared', timeout=10)
            ctx.click('text:Share album', window='album')
            _then_uploaded(ctx, before, let_go, lambda link: not album_truth.differences(albums.shared(ctx, scope, link), '', [item]),
                           'the album shared while put.gd starts is uploaded once it has started, with its picture')
    in_turn.end(ctx)

