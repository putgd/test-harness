"""Destinations beside S3, set up by hand on their own cards: WebDAV, SFTP, Nextcloud, Cloudflare R2, and the setting Encrypted links.

WebDAV and Nextcloud are played by dav_server.py on this computer. For SFTP the lab starts a real OpenSSH server beside the desktop. Cloudflare is not asked for anything: that check is about its fields only.
"""
from __future__ import annotations

from contextlib import contextmanager
import json
import secrets
import time

from tools.lab.surface_driver.api import recipe
from tools.lab.surface_driver.browser import default_browser
from . import destinations as page, encrypt_buttons, in_turn, settings
from .destinations import _choose, _click, _edit, _frame, _saved
from .settings_effects import begin_upload, _digests, _files, _finished, _script

STATE = '''import json, sys, urllib.request
print(urllib.request.urlopen(sys.argv[1] + '/__state', timeout=5).read().decode())
'''
OPENED = '''import hashlib, sys, urllib.error, urllib.request
try:
    print(hashlib.sha256(urllib.request.urlopen(sys.argv[1], timeout=5).read()).hexdigest())
except urllib.error.HTTPError as error:
    print('refused with %d' % error.code)
'''
TIMEOUTS = {'connectTimeoutMs': 5000, 'requestTimeoutMs': 60000, 'lowSpeedBytesPerSecond': 1, 'lowSpeedTimeSeconds': 30}


def _card(ctx, provider, label, empty):
    """The Destinations page with one destination of the kind PROVIDER, in which nothing is filled in yet."""
    page._open(ctx)
    profile = {'id': 'surface-destination-1', 'label': label, 'provider': provider, 'credentials': {'mode': 'session', 'reference': None}, 'settings': empty}
    page._patch(ctx, {'profiles': [profile]})
    _saved(ctx, lambda doc: doc['profiles'] == [profile], 'one empty ' + label + ' destination')
    ctx.view('ui.show', {'view': 'destinations'})
    ctx.wait(lambda: [row['name'].split('\n')[0] for row in page._rows(ctx)] == [label], 'the list has only the ' + label + ' destination')
    page._selected(ctx, 0)
    ctx._fixture_manager.scope.initialize()
    ctx.uploads = 0
    return profile['id']


def _typed(ctx, control, key, text):
    _edit(ctx, control, text)
    _saved(ctx, lambda doc: doc['profiles'][0]['settings'][key] == text, key + ' is saved as typed')


def _state(ctx, server):
    """What is on the server now, and what it was asked for."""
    return json.loads(_script(ctx, STATE, server.endpoint))


def _sent(ctx, identity, state='completed'):
    """Upload a new file: its item in the answer, and the file."""
    ctx.uploads += 1
    path, = _files(ctx, 'up%d' % ctx.uploads, **{'upload%d__png' % ctx.uploads: ctx.uploads})
    return _finished(ctx, begin_upload(ctx, paths=[path], profileId=identity), state)['items'][0], path


def _by(ctx, right, seconds):
    """Wait for RIGHT, but not long where it is broken on purpose. Says whether it came."""
    until = time.monotonic() + (3 if ctx.broken else seconds)
    while not (there := right()) and time.monotonic() < until:
        time.sleep(.3)
    return bool(there)


def _connected(ctx, label):
    """Test upload and link by its button, until the list says Connected."""
    _click(ctx, 'testDestination')
    ctx.wait(lambda: len(ctx.accessible({'owned': True, 'role': 'list item', 'name': label + '\nConnected', 'visible': True, 'showing': True})) == 1,
             'the list says Connected', timeout=45)


@recipe('destinations.webdav', destinations=('local',), timeout=420, red=in_turn.red)
@in_turn.check
@page._failure_frame
def webdav(ctx):
    """A WebDAV folder set up by hand: address, link address, user and password. Test finds no folder, Create folder makes it, and then the link of an
    upload opens the file. Red: looked at before the login is stored, before Create folder, and with no link address."""
    label = 'WebDAV here'
    identity = _card(ctx, 'webdav', label, {'address': '', 'linkBase': None, 'allowInsecureHttp': False})
    server = ctx.fixture('loopback-dav')
    folder, given_out = server.endpoint + '/files/captures/', server.endpoint + '/public/captures/'
    _typed(ctx, 'webdavAddress', 'address', folder)
    _typed(ctx, 'webdavLinkBase', 'linkBase', given_out)
    values = page._synthetic_credentials(ctx, server)
    with _login_fields(ctx, 'User', 'Password'):
        for control, key in (('credentialAccessKey', 'accessKey'), ('credentialSecretKey', 'secretKey')):
            _edit_secret(ctx, control, values[key])
    accepted = 'the server accepts the typed user name and password'

    def store():
        _click(ctx, 'storeCredentials')
        ctx.wait(lambda: page._hint(ctx, identity).get('available'), 'put.gd has the login')

    def let_in():
        before = len(_state(ctx, server)['events'])
        _sent(ctx, identity, state=None)
        asked = [event for event in _state(ctx, server)['events'][before:] if event['path'].startswith('/files/')]
        in_turn.found(ctx, requests_for_the_folder=len(asked), with_the_right_login=sum(event['right'] for event in asked))
        ctx.expect(asked and all(event['right'] for event in asked), accepted)
    in_turn.act(ctx, store, let_in, shows=accepted)

    made = 'after Create folder the folder is on the server'

    def there():
        found = _by(ctx, lambda: '/files/captures/' in _state(ctx, server)['folders'], 20)
        in_turn.found(ctx, the_folder_is_on_the_server=found)
        ctx.expect(found, made)
    _click(ctx, 'testDestination')
    ctx.wait(lambda: ctx.accessible({'owned': True, 'objectName': 'webdavCreateFolder', 'visible': True, 'enabled': True}), 'put.gd offers Create folder', timeout=45)
    _frame(ctx, 'no-folder-yet')
    in_turn.act(ctx, lambda: _click(ctx, 'webdavCreateFolder'), there, shows=made)
    _connected(ctx, label)

    opens = 'the link is below the typed link address and opens the uploaded file'

    def link():
        item, path = _sent(ctx, identity)
        got = _script(ctx, OPENED, item['link']).strip()
        same = got == _digests(ctx, [path])[0][path]
        in_turn.found(ctx, link_below_the_typed_address=item['link'].startswith(given_out), what_a_visitor_gets='the file' if same else got[:20])
        ctx.expect(item['link'].startswith(given_out) and same, opens)
    old = settings.get(ctx)['document']['profiles']
    in_turn.setting(ctx, {'profiles': [{**old[0], 'settings': {**old[0]['settings'], 'linkBase': None}}]}, link, shows=opens)
    _frame(ctx, 'after')
    in_turn.end(ctx)


WHOSE = '''import hashlib, json, os, sys
try:
    with open(sys.argv[1], 'rb') as file:
        print(json.dumps([hashlib.sha256(file.read()).hexdigest(), os.fstat(file.fileno()).st_uid]))
except FileNotFoundError:
    print('[null, null]')
'''
BY_KEY, BY_PASSWORD = 1001, 1002    # the server's two accounts, storage_servers/sftp-entrypoint.sh


def _over_test_upload(ctx, message):
    """Whether put.gd's MESSAGE about the last step, or the cross that closes it, lies over the button Test upload (putgd/put.gd-desktop#4342).
    One that has a place of its own beside the button covers nothing."""
    shown = {'owned': True, 'visible': True, 'showing': True}
    places = lambda **which: [row['rect'] for row in ctx.accessible({**shown, **which}) if row.get('rect')]
    messages, crosses = places(name=message), places(name='Dismiss notice', role='push button')
    buttons = places(name='Test upload*', role='push button')
    if not messages or not buttons:     # with the button out of sight, a message that floats would lie over it once it is scrolled to
        return bool(messages and crosses)
    return any(x < X + W and X < x + w and y < Y + H and Y < y + h for x, y, w, h in messages + crosses for X, Y, W, H in buttons)


@recipe('destinations.sftp', destinations=('local',), timeout=600, red=in_turn.red)
@in_turn.check
@page._failure_frame
def sftp(ctx):
    """SFTP set up by hand: server, user, SSH key and folder. put.gd shows the server's real fingerprint and signs in once Trust key is pressed, Create
    folder makes the folder, and an upload lands there. Then the same with a user and a password. Red: looked at before Trust key, Create folder and
    the password, and with another folder."""
    label, typed = 'SFTP here', '/upload/captures'
    identity = _card(ctx, 'sftp', label, {'server': '', 'user': '', 'folder': '', 'publicUrlBase': None, 'hostKeyFingerprint': None})
    server = ctx.fixture('sftp-server')
    _typed(ctx, 'sftpServer', 'server', server.server)
    _typed(ctx, 'sftpUser', 'user', server.key_user)
    _typed(ctx, 'sftpFolder', 'folder', typed)

    def looked_up(user, key):
        # About a second after such a field is left, put.gd looks up how it will connect and switches the sign-in fields off meanwhile. What is typed
        # into them then is lost: putgd/put.gd-desktop#4337. So nothing goes in before the line says the new way.
        said = lambda end: ctx.accessible({'owned': True, 'name': 'Connects to %s as %s %s' % (server.server, user, end), 'visible': True})
        ctx.wait(lambda: said('*') and bool(said('*id_ed25519')) == key, 'put.gd says how it will connect', timeout=20)
    looked_up(server.key_user, key=False)
    # Typed, not pasted: the program that fills the clipboard takes the keyboard for a moment, and then the lookup starts as well.
    _field(ctx, 'sftpKeyFile')
    ctx.keys('Ctrl+A')
    ctx.type_text(server.key_file)
    ctx.keys('Tab')
    now = lambda: settings.get(ctx)['document']['profiles'][0]['settings']
    ctx.wait(lambda: now().get('keyFile') == server.key_file, 'the key file is saved as typed')

    def offered(control, name):
        _click(ctx, 'testDestination')
        ctx.wait(lambda: ctx.accessible({'owned': True, 'name': name, 'visible': True, 'enabled': True}), 'put.gd offers ' + control, timeout=45)

    def uncovered(message):
        if _by(ctx, lambda: _over_test_upload(ctx, message), 3):
            ctx.note("put.gd's message lies over Test upload")
            ctx.wait(lambda: not _over_test_upload(ctx, message), "put.gd's message no longer covers Test upload", timeout=30)
    trusted = "Trust key keeps the server's real fingerprint"

    def known():
        kept = _by(ctx, lambda: now()['hostKeyFingerprint'], 30)
        in_turn.found(ctx, a_fingerprint_is_kept=kept, it_is_the_servers=kept and now()["hostKeyFingerprint"] == server.fingerprint)
        ctx.expect(kept and now()["hostKeyFingerprint"] == server.fingerprint, trusted)
    # The button is called after the fingerprint that the page shows: only the server's own will do.
    offered('Trust key for the real fingerprint', 'Trust the host key ' + server.fingerprint)
    _frame(ctx, 'unknown-server')
    in_turn.act(ctx, lambda: _click(ctx, 'sftpTrustKey'), known, shows=trusted)
    uncovered('Host key * trusted.*')

    made = 'after Create folder the folder is on the server'

    def there():
        found = _by(ctx, lambda: _script(ctx, 'import os, sys; print(os.path.isdir(sys.argv[1]))', server.files + typed).strip() == 'True', 20)
        in_turn.found(ctx, the_folder_is_on_the_server=found)
        ctx.expect(found, made)
    offered('Create folder', 'Create folder')
    in_turn.act(ctx, lambda: _click(ctx, 'sftpCreateFolder'), there, shows=made)
    uncovered('Folder * created.*')
    _connected(ctx, label)
    _frame(ctx, 'connected')

    def lands(folder, account, shows):
        _, path = _sent(ctx, identity, state=None)
        digest, owner = json.loads(_script(ctx, WHOSE, server.files + folder + '/' + path.rpartition('/')[2]))
        same = digest == _digests(ctx, [path])[0][path]
        in_turn.found(ctx, the_upload_is_in_the_typed_folder=digest is not None, with_the_same_bytes=same, sent_by_the_right_account=owner == account)
        ctx.expect(same and owner == account, shows)
    kept = 'an upload with the SSH key is in the typed folder on the server'
    old = settings.get(ctx)['document']['profiles']
    in_turn.setting(ctx, {'profiles': [{**old[0], 'settings': {**old[0]['settings'], 'folder': '/upload'}}]}, lambda: lands(typed, BY_KEY, kept), shows=kept)

    let_in = 'an upload with the typed user name and password is on the server'
    secret = page._synthetic_credentials(ctx, server)['secretKey']
    _typed(ctx, 'sftpUser', 'user', server.password_user)
    _typed(ctx, 'sftpFolder', 'folder', '/upload')      # the other folder belongs to the first account
    _emptied(ctx, 'sftpKeyFile')
    ctx.wait(lambda: not now().get('keyFile'), 'no key file is saved any more')
    looked_up(server.password_user, key=False)
    _edit_secret(ctx, 'sftpPassword', secret)

    def store():
        _click(ctx, 'storeCredentials')
        ctx.wait(lambda: page._hint(ctx, identity).get('available'), 'put.gd has the password')
    in_turn.act(ctx, store, lambda: lands('/upload', BY_PASSWORD, let_in), shows=let_in)
    _frame(ctx, 'after')
    in_turn.end(ctx)


def _field(ctx, control):
    if ctx.profile.get('session') == 'wayland':
        from .settings_input import field_click
        field_click(ctx, control)
    else:
        _click(ctx, control)


def _emptied(ctx, control):
    _field(ctx, control)
    ctx.keys('Ctrl+A', 'Delete', 'Tab')


@contextmanager
def _login_fields(ctx, user, password):
    """The two fields of a login are called something else for every kind of destination; the desktops' profiles have the names of S3's."""
    fields = {'credentialAccessKey': {'name': user, 'role': 'text'}, 'credentialSecretKey': {'name': password, 'role': 'password text'}}
    places = [ctx.profile.setdefault('live_controls', {})]
    if 'credentialAccessKey' in (heard := ctx.profile.get('settings', {}).get('live_controls', {})):    # Mint finds what it clicks by these
        places.append(heard)
    before = [dict(place) for place in places]
    try:
        for place in places:
            place.update(fields)
        yield
    finally:
        for place, known in zip(places, before):
            place.clear()
            place.update(known)


def _edit_secret(ctx, control, value):
    """Type a made-up login. Its field is masked in every picture."""
    if ctx.profile.get('session') == 'wayland':
        from .settings_input import field_click
        field_click(ctx, control)
    else:
        _click(ctx, control)
        ctx.expect(page._state(ctx, control, 'focused') is True, 'the field has the keyboard')
    ctx.keys('Ctrl+A')
    ctx.type_text(value)
    ctx.keys('Tab')


@recipe('destinations.nextcloud', destinations=('local',), timeout=480, red=in_turn.red)
@in_turn.check
@page._failure_frame
def nextcloud(ctx):
    """Nextcloud set up by hand: the server's address, Sign in in the browser, and a folder. An upload is in that folder and its share link opens it.
    Sign out takes put.gd's password back. Red: looked at before Sign in and Sign out, and with another folder."""
    label = 'Nextcloud here'
    identity = _card(ctx, 'nextcloud', label, {'server': '', 'folder': 'put.gd', 'allowInsecureHttp': False, 'accountName': ''})
    server = ctx.fixture('loopback-dav')
    _typed(ctx, 'nextcloudServer', 'server', server.endpoint + '/cloud')
    _typed(ctx, 'nextcloudFolder', 'folder', 'Pictures/captures')
    signed_in = 'put.gd is signed in as the account that the browser agreed for'

    def account():
        name = lambda: settings.get(ctx)['document']['profiles'][0]['settings']['accountName']
        _by(ctx, name, 60)
        in_turn.found(ctx, signed_in_as=name() or None, app_passwords_on_the_server=_state(ctx, server)['passwords'])
        ctx.expect(name() == server.account and _state(ctx, server)['passwords'] == 1, signed_in)
    with default_browser(ctx, 'firefox', restrict_to=server.endpoint):
        def sign_in():
            ctx.focus('destinations', raise_window=True)        # the browser is open already and lies over it
            _click(ctx, 'nextcloudSignIn')
        in_turn.act(ctx, sign_in, account, shows=signed_in)
    ctx.focus('destinations', raise_window=True)
    _frame(ctx, 'signed-in')
    _connected(ctx, label)

    kept = 'the upload is in the typed folder and its share link opens the file'

    def shared():
        item, path = _sent(ctx, identity)
        name, got = path.rpartition('/')[2], _script(ctx, OPENED, item['link'] + '/download').strip()
        files = [file for file in _state(ctx, server)['files'] if file.endswith(name)]
        same = got == _digests(ctx, [path])[0][path]
        in_turn.found(ctx, the_file_on_the_server=files, what_a_visitor_gets='the file' if same else got[:20])
        ctx.expect(files == [server.space + 'Pictures/captures/' + name] and same, kept)
    old = settings.get(ctx)['document']['profiles']
    in_turn.setting(ctx, {'profiles': [{**old[0], 'settings': {**old[0]['settings'], 'folder': 'put.gd'}}]}, shared, shows=kept)

    signed_out = "after Sign out the server has put.gd's password no longer"

    def out():
        gone = _by(ctx, lambda: not _state(ctx, server)['passwords'], 30)
        name = settings.get(ctx)['document']['profiles'][0]['settings']['accountName']
        in_turn.found(ctx, app_passwords_on_the_server=_state(ctx, server)['passwords'], signed_in_as=name or None)
        ctx.expect(gone, signed_out)
    in_turn.act(ctx, lambda: _click(ctx, 'nextcloudSignOut'), out, shows=signed_out)
    ctx.wait(lambda: not settings.get(ctx)['document']['profiles'][0]['settings']['accountName'], 'the card says Signed out', timeout=20)
    _frame(ctx, 'after')
    in_turn.end(ctx)


@recipe('destinations.r2-fields', destinations=('local',), timeout=240, red=in_turn.red)
@in_turn.check
@page._failure_frame
def r2_fields(ctx):
    """Account ID, jurisdiction and bucket of a Cloudflare R2 destination are saved as entered, and put.gd shows the address that Cloudflare gives such an
    account. Nothing is uploaded: that needs a real account. Red: another account behind the page."""
    empty = {'accountId': '', 'jurisdiction': 'default', 'bucket': '', 'objectPrefix': '', 'linkMode': 'presigned', 'linkValidityDays': 7, 'publicUrlBase': None, **TIMEOUTS}
    _card(ctx, 'cloudflare-r2', 'R2 here', {**empty, 'accountId': '0' * 32, 'bucket': 'another-bucket'})
    before = settings.get(ctx)['document']['profiles']
    account, bucket = secrets.token_hex(16), 'surface-pictures'     # made up; nobody has it
    _edit(ctx, 'r2AccountId', account)
    _choose(ctx, 'r2Jurisdiction', 1)
    _edit(ctx, 's3Bucket', bucket)
    entered = 'the account, the European Union as its place and the bucket are saved as entered'

    def saved():
        now = lambda: settings.get(ctx)['document']['profiles'][0]['settings']
        _by(ctx, lambda: now()['bucket'] == bucket, 15)
        got = now()
        in_turn.found(ctx, the_typed_account=got['accountId'] == account, jurisdiction=got['jurisdiction'], bucket=got['bucket'])
        ctx.expect((got['accountId'], got['jurisdiction'], got['bucket']) == (account, 'eu', bucket), entered)
    in_turn.setting(ctx, {'profiles': before}, saved, shows=entered)

    address = 'the page shows the address of this account in the European Union'

    def shown():
        wanted = 'https://' + account + '.eu.r2.cloudflarestorage.com'
        words = lambda: [' '.join(filter(None, (row.get('name'), row.get('text')))) for row in ctx.accessible({'owned': True, 'objectName': 's3EndpointValue'})]
        there = _by(ctx, lambda: any(wanted in text for text in words()), 10)
        in_turn.found(ctx, the_page_shows_the_right_address=there)
        ctx.expect(there, address)
    _click(ctx, 'advancedSettings')
    in_turn.setting(ctx, {'profiles': before}, shown, shows=address)
    _frame(ctx, 'after')
    in_turn.end(ctx)


@recipe('destinations.encrypted-links', needs=('loopback-s3',), destinations=('local',), timeout=420, red=in_turn.red)
@in_turn.check
def encrypted_links(ctx):
    """Encrypted links set to On for a destination: an ordinary upload there can't be read on the server, and the link that History copies opens it.
    Red: Off again, and one byte of the page on the server is changed."""
    def upload(press):
        ctx.view('ui.show', {'view': 'destinations'})
        _choose(ctx, 'encryptedLinksMode', int(press))
        _saved(ctx, lambda doc: (doc['profiles'][0].get('encrypt') or {'mode': 'off'})['mode'] == ('on' if press else 'off'), 'the choice is saved')
        ctx.frame('chosen', window='destinations')
        ctx.uploads = getattr(ctx, 'uploads', 0) + 1
        path, = _files(ctx, 'sealed%d' % ctx.uploads, **{'sealed%d__png' % ctx.uploads: ctx.uploads})
        return begin_upload(ctx, paths=[path], profileId=settings.get(ctx)['document']['profiles'][0]['id'])
    encrypt_buttons._uploads(ctx, 'region', upload)
    in_turn.end(ctx)
