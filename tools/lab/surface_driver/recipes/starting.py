"""What a person clicks while put.gd still starts isn't lost.

For some seconds after each start put.gd reads its saved logins from the keyring. All other checks wait until that is over (context.py,
_app_started); these two click just then. The keyring service that keeps the made-up login is held still meanwhile, as on a very busy
computer: otherwise a check that takes a second longer would click too late and show nothing."""
from __future__ import annotations

import base64
import contextlib
from hashlib import sha256
import time

from tools.lab.surface_driver.api import RecipeBlocked, recipe
from tools.lab.surface_driver.fixtures import album_truth
from . import albums, entries, history, in_turn, text
from .notices import INSTEAD
from .settings_effects import _files, _script

# put.gd's question to the keyring ends unanswered after 25 seconds (GLib's limit), and it asks about three seconds after its start.
HELD, IN_TIME = 40, 22
FAILED = ('cancelled', 'failed', 'partial', 'interrupted')

# A program of its own holds the service and lets it go on, whatever happens to the check: when it is told to, or when its time is over.
# It says that it runs before it looks whether it was told to end; GOES_ON does the reverse. So one of the two always knows of the other.
HOLDER = '''import json,os,signal,sys,time
from pathlib import Path
pid,start,folder,seconds=int(sys.argv[1]),sys.argv[2],Path(sys.argv[3]),float(sys.argv[4])
def state():
 try:fields=Path('/proc/%d/stat'%pid).read_text().rsplit(') ',1)[1].split()
 except OSError:return None
 return fields[0] if fields[19]==start else None
signal.signal(signal.SIGTERM,lambda *_:sys.exit())
fd,until,held,stops=os.pidfd_open(pid),time.monotonic()+seconds,False,False
if state() is None:sys.exit('the keyring service has ended')
try:
 (folder/'launched').touch()
 if not (folder/'go').exists():
  stops=True
  signal.pidfd_send_signal(fd,signal.SIGSTOP)
 while not (folder/'go').exists() and time.monotonic()<until:
  if not held and state()=='T':
   held=True;(folder/'held').touch()
  time.sleep(.02)
 held=held and state()=='T' and time.monotonic()<until
finally:
 try:stops and signal.pidfd_send_signal(fd,signal.SIGCONT)
 except ProcessLookupError:pass
 (folder/'part').write_text(json.dumps(dict(held=held)));(folder/'part').rename(folder/'ended')
'''
# The service by the name that put.gd asks. Only a keyring service of this user, by the names that lab_keyring.py knows.
HOLD = '''import os,subprocess,sys,time
from pathlib import Path
from gi.repository import Gio,GLib
bus=Gio.bus_get_sync(Gio.BusType.SESSION,None)
ask=lambda method,name,kind:bus.call_sync('org.freedesktop.DBus','/org/freedesktop/DBus','org.freedesktop.DBus',method,
 GLib.Variant('(s)',(name,)),GLib.VariantType(kind),Gio.DBusCallFlags.NONE,5000,None).unpack()[0]
pid=ask('GetConnectionUnixProcessID',ask('GetNameOwner',NAME,'(s)'),'(u)')
proc,folder=Path('/proc/%d'%pid),Path(FOLDER)
start=(proc/'stat').read_text().rsplit(') ',1)[1].split()[19]
assert proc.stat().st_uid==os.getuid() and (proc/'comm').read_text().strip() in ('gnome-keyring-d','.gnome-keyring-','oo7-daemon')
subprocess.Popen([sys.executable,str(folder/'holder.py'),str(pid),start,FOLDER,SECONDS],start_new_session=True,
 stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
until=time.monotonic()+5
while not (folder/'held').exists():
 assert time.monotonic()<until,'the keyring service could not be held'
 time.sleep(.02)
'''
GOES_ON = '''import time
from pathlib import Path
folder=Path(FOLDER)
(folder/'go').touch()
if not (folder/'launched').exists():print('{"held": false}')
else:
 until=time.monotonic()+5
 while not (folder/'ended').exists():
  assert time.monotonic()<until,'the keyring service was not let go'
  time.sleep(.02)
 print((folder/'ended').read_text())
'''


class _Start:
    """One start of put.gd that lasts until let_go()."""

    def __init__(self, ctx, scope, service):
        self.ctx, self.scope, self.service = ctx, scope, service
        self.folder, self.begun, self.click, self.said, self.judged = scope.root + '/held', None, None, None, False

    def hold(self):
        self.scope.write(self.folder + '/holder.py', HOLDER.encode())
        self.begun = time.monotonic()       # from here on something may be held, also if this step is cut short
        self.scope.python(HOLD.replace('NAME', repr(self.service.keyring.bus_name)).replace('FOLDER', repr(self.folder)).replace('SECONDS', repr(str(HELD))))

    def goes_on(self):
        """The keyring service runs again. Asked again until it is known."""
        if self.begun is not None and self.said is None:
            self.said = self.scope.json(GOES_ON.replace('FOLDER', repr(self.folder)))
        return self.said

    def clicked(self):
        self.click = time.monotonic()

    def let_go(self, waits):
        """The keyring answers at last. The click was in time if the service was still held; and what WAITS needs an answer that put.gd still hears."""
        if self.judged:
            return
        held, now = self.goes_on()['held'], time.monotonic()
        took = (now if waits else self.click) - self.begun
        if not held or took > IN_TIME:
            self.ctx.blocked('put.gd may not have been starting any more: %.0f s after its start' % took)
        self.judged = True
        self.ctx.note('put.gd was held at reading its saved logins for %.1f s' % (now - self.begun))


@contextlib.contextmanager
def _starts(ctx, scope, service):
    scope.patch({'preferences': {'unlockCredentialsAtStartup': True}})
    start = _Start(ctx, scope, service)
    scope.defer('the keyring goes on', start.goes_on, priority=1000)
    with ctx.while_starting():
        try:
            ctx._fixture_manager.scope.restart({}, before=start.hold)
            yield start
        finally:
            with contextlib.suppress(RecipeBlocked):      # tried again in the cleanup, which says so if it fails
                start.goes_on()


def _known(ctx):
    """Every upload that put.gd knows. History lists one only when there is something to show of it."""
    return {operation['id'] for operation in ctx.call('operation.recent')['operations']}


def _taken(ctx, before):
    """The upload that put.gd made of what was clicked, and what it does with it; or nothing if it forgot it."""
    new, now = None, {}
    until = time.monotonic() + 6
    while now.get('phase') != 'queued' and now.get('state') not in ('completed', *FAILED) and time.monotonic() < until:
        time.sleep(.2)
        new = next(iter(_known(ctx) - before), None)
        now = history._result(ctx.call('operation.inspect', {'id': new})) if new else {}
    return new, now


def _then_uploaded(ctx, start, click, same, alter, what):
    """CLICK while put.gd starts: that waits in put.gd at once and is uploaded when the logins are read; and the server has the SAME.
    A red run cancels it while it waits, clicks again, and then has the server ALTER it."""
    before = _known(ctx)
    click()
    start.clicked()
    operation, now = _taken(ctx, before)
    ctx.frame('still-starting')
    waits = now.get('phase') == 'queued'
    if operation and not waits and now['state'] not in FAILED:
        ctx.blocked('put.gd took the upload and did not wait with it (%s), so it was not starting any more' % now['phase'])
    arrives, right = what + ' while put.gd starts is uploaded once it has started', what + ' while put.gd starts is what the server then has'

    def link():
        return ctx.wait(lambda: next((albums.link_of(row) for row in ctx.call('history.list', {'limit': 50})['records']
                                      if row.get('operationId') == operation and albums.link_of(row)), None), 'the upload has a link')

    def arrived():
        start.let_go(waits)
        ended = history._settle(ctx, operation)['state'] if operation else None
        in_turn.found(ctx, taken_while_put_gd_started=bool(operation), and_waited=waits, the_upload=ended)
        ctx.expect(ended == 'completed', arrives)

    def cancelled():
        if not operation:
            ctx.blocked('put.gd forgot what was clicked, so nothing is left to cancel')
        ctx.call('operation.cancel', {'id': operation})

    def again():
        nonlocal operation
        known = _known(ctx)
        click()
        operation = _taken(ctx, known)[0]

    def compared():
        equal = same(link())
        in_turn.found(ctx, the_same_on_the_server=equal)
        ctx.expect(equal, right)
    in_turn.look(ctx, cancelled, arrived, again, shows=arrives)
    in_turn.look(ctx, lambda: alter(link()), compared, shows=right)
    ctx.frame('uploaded')


@recipe('shell.upload-menu-files', needs=('file-dialog-fallback',), desktop_drawn=True, timeout=420, red=in_turn.red)
@in_turn.check
def upload_files(ctx):
    """Upload files… while put.gd still starts: the file chosen waits in put.gd and is on the server once the saved logins are read, byte for byte.
    Red: the waiting upload is cancelled, and something else is on the server."""
    with text.lane(ctx) as scope:
        ctx.fixture('file-dialog-fallback')
        service = albums.server(ctx, scope)
        scope.patch({'captureDefaults': {'destination': 'upload', 'profileId': service.profile_id, 'publicationMode': 'default'}})
        path, = _files(ctx, 'chosen', early__txt=12)
        wanted = sha256(text.read_file(ctx, path)).hexdigest()

        def click():
            entries._from_menu(ctx, history.COMMAND_LABELS['clipboard'], entries.FILES)
            entries._choose(ctx, scope, 'uploadFiles', [path])
        with _starts(ctx, scope, service) as start:
            _then_uploaded(ctx, start, click, lambda link: sha256(albums.download(ctx, scope, link)).hexdigest() == wanted,
                           lambda link: _script(ctx, INSTEAD, link, 'other'), 'the file chosen')
    in_turn.end(ctx)


@recipe('page.share', timeout=420, red=in_turn.red)
@in_turn.check
def share_album(ctx):
    """Share album while put.gd still starts: the album waits in put.gd and is on the server once the saved logins are read, with its picture.
    Red: the waiting album is cancelled, and one byte of the picture changes on the server."""
    with text.lane(ctx) as scope:
        service = albums.server(ctx, scope, 'region')
        albums.tested(ctx, service)
        item, = albums.files(ctx, scope, 1)
        ctx.call('page.addToDraft', {'paths': [item['path']]})

        def click():
            albums.open_album(ctx)
            ctx.wait(lambda: albums.composer(ctx)['shareEnabled'], 'the album can be shared', timeout=10)
            ctx.click('text:Share album', window='album')

        def alter(link):
            text.on_target(ctx, scope, 'replace', url=link.partition('#')[0], timeout=60,
                           data=base64.b64encode(album_truth.flip(albums.download(ctx, scope, link))).decode())
        with _starts(ctx, scope, service) as start:
            _then_uploaded(ctx, start, click, lambda link: not album_truth.differences(albums.shared(ctx, scope, link), '', [item]),
                           alter, 'the album shared')
    in_turn.end(ctx)
