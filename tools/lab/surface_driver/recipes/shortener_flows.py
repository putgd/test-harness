"""Shortener workflows against a local loopback shortener server on 127.0.0.1.

Covers the Settings -> Shorteners page (add, test, save, load key, edit, remove,
clipboard shortener choice), shortening a clipboard URL from the tray menu and
hotkey, enabling link shortening on a loopback S3 destination (including redirect
and byte-for-byte download proof and refusal fallback), and shortened links in
History (category filter, details, Copy link, Remove from History only, and
Delete from the shortener).

Synthetic URLs and per-run synthetic API keys only; never contacts a live site.
"""
from __future__ import annotations

from contextlib import contextmanager
import json
import shlex
import time

from tools.lab.surface_driver.api import DriverFailed, RecipeFailed, recipe
from tools.lab.surface_driver.profiles import allow_missing_object_names
from . import destinations, history, in_turn, settings, text, tray, tray_rows
from .breaks import write_clipboard
from .settings_effects import _digests, _files, _finished, _script, begin_upload
from .settings_input import click as live_click, enter_text, field_click

SHORT_ID = 'surface-shortener-1'
SECOND_ID = 'surface-shortener-2'
SHLINK_INDEX = 5   # is.gd, v.gd, Bitly, TinyURL, Short.io, Shlink, YOURLS, Kutt

# Mint Cinnamon X11 (Qt 6.4) omits objectName on AT-SPI and uses probe.live_controls.
SHORTENER_CONTROLS = {
    'savedShorteners': {'name': 'Saved shorteners', 'role': 'list'},
    'shortenerAdd': {'name': 'Add shortener', 'role': 'push button'},
    'shortenerService': {'name': '*', 'role': 'combo box', 'label': 'Service'},
    'shortenerLabel': {'name': 'Name', 'role': 'text'},
    'shortenerBase': {'name': 'Server address', 'role': 'text'},
    'shortenerToken': {'name': 'API key or token', 'role': 'password text'},
    'shortenerSave': {'name': 'Save', 'role': 'push button'},
    'shortenerTest': {'name': 'Test connection', 'role': 'push button'},
    'shortenerUnlock': {'name': 'Load key from keychain', 'role': 'push button'},
    'shortenerRemove': {'name': 'Remove', 'role': 'push button'},
    'shortenerCancel': {'name': 'Cancel', 'role': 'push button'},
    'clipboardShortener': {'name': '*', 'role': 'combo box', 'label': 'Clipboard links'},
    'destinationShortener': {'name': '*', 'role': 'combo box', 'label': 'Shorten links'},
}

SHORTENER_SERVER = '''#!/usr/bin/env python3
"""Local loopback Shlink + YOURLS test shortener with 302 redirects."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
import threading
import urllib.parse

TOKEN = Path(sys.argv[1]).read_text().strip()
PORT_FILE = Path(sys.argv[2])
LOCK = threading.RLock()
STATE = {
    'events': [],
    'links': {},
    'deleted': [],
    'control': {'failTest': False, 'failShorten': False, 'failDelete': False},
    'seq': 0,
}


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, *_):
        pass

    def origin(self):
        return 'http://127.0.0.1:%d' % self.server.server_address[1]

    def read_body(self):
        length = int(self.headers.get('Content-Length') or 0)
        return self.rfile.read(length) if length > 0 else b''

    def send_json(self, status, payload, headers=None):
        body = b'' if payload is None else json.dumps(payload).encode('utf-8')
        self.send_response(status)
        if payload is not None:
            self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_GET(self):
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path == '/__state':
            with LOCK:
                snap = {
                    'events': list(STATE['events']),
                    'links': dict(STATE['links']),
                    'deleted': list(STATE['deleted']),
                    'control': dict(STATE['control']),
                }
            return self.send_json(200, snap)
        if parsed.path == '/rest/v3/short-urls':
            auth_ok = self.headers.get('X-Api-Key', '') == TOKEN
            with LOCK:
                fail = bool(STATE['control'].get('failTest'))
                STATE['events'].append({'call': 'test', 'service': 'shlink', 'authOk': auth_ok, 'refused': fail or not auth_ok})
            if fail or not auth_ok:
                return self.send_json(401, {'error': 'unauthorized'})
            return self.send_json(200, {'shortUrls': {'data': []}})
        parts = parsed.path.strip('/').split('/')
        if len(parts) == 2 and parts[0] in ('s', 'y'):
            code = parts[1]
            with LOCK:
                target = STATE['links'].get(code)
                STATE['events'].append({'call': 'visit', 'code': code, 'found': target is not None})
            if target is None:
                return self.send_json(404, {'error': 'not found'})
            return self.send_json(302, {'redirect': target}, headers={'Location': target})
        return self.send_json(404, {'error': 'unknown path'})

    def do_POST(self):
        raw = self.read_body()
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path == '/__control':
            updates = json.loads(raw or b'{}')
            with LOCK:
                STATE['control'].update(updates)
                snap = dict(STATE['control'])
            return self.send_json(200, {'control': snap})
        if parsed.path == '/rest/v3/short-urls':
            auth_ok = self.headers.get('X-Api-Key', '') == TOKEN
            data = json.loads(raw or b'{}')
            target = data.get('longUrl', '')
            with LOCK:
                fail = bool(STATE['control'].get('failShorten'))
                if fail or not auth_ok:
                    STATE['events'].append({'call': 'shorten', 'service': 'shlink', 'target': target,
                                            'authOk': auth_ok, 'refused': True})
                    return self.send_json(401 if not auth_ok else 403, {'error': 'refused'})
                STATE['seq'] += 1
                code = 's%d' % STATE['seq']
                short_url = '%s/s/%s' % (self.origin(), code)
                STATE['links'][code] = target
                STATE['events'].append({
                    'call': 'shorten', 'service': 'shlink', 'target': target,
                    'code': code, 'shortUrl': short_url, 'findIfExists': data.get('findIfExists'),
                    'authOk': True, 'refused': False,
                })
            return self.send_json(201, {'shortUrl': short_url, 'shortCode': code})
        if parsed.path == '/yourls-api.php':
            form = urllib.parse.parse_qs(raw.decode('utf-8'), keep_blank_values=True)
            auth_ok = (form.get('signature') or [''])[0] == TOKEN
            action = (form.get('action') or [''])[0]
            if action == 'version':
                with LOCK:
                    fail = bool(STATE['control'].get('failTest'))
                    STATE['events'].append({'call': 'test', 'service': 'yourls', 'authOk': auth_ok, 'refused': fail or not auth_ok})
                if fail or not auth_ok:
                    return self.send_json(403, {'status': 'fail'})
                return self.send_json(200, {'version': '1.9.2'})
            if action == 'shorturl':
                target = (form.get('url') or [''])[0]
                with LOCK:
                    fail = bool(STATE['control'].get('failShorten'))
                    if fail or not auth_ok:
                        STATE['events'].append({'call': 'shorten', 'service': 'yourls', 'target': target,
                                                'authOk': auth_ok, 'refused': True})
                        return self.send_json(403, {'status': 'fail'})
                    STATE['seq'] += 1
                    code = 'y%d' % STATE['seq']
                    short_url = '%s/y/%s' % (self.origin(), code)
                    STATE['links'][code] = target
                    STATE['events'].append({
                        'call': 'shorten', 'service': 'yourls', 'target': target,
                        'code': code, 'shortUrl': short_url, 'authOk': True, 'refused': False,
                    })
                return self.send_json(200, {'shorturl': short_url, 'status': 'success'})
        return self.send_json(404, {'error': 'unknown path'})

    def do_DELETE(self):
        parsed = urllib.parse.urlsplit(self.path)
        prefix = '/rest/v3/short-urls/'
        if parsed.path.startswith(prefix):
            code = parsed.path[len(prefix):]
            auth_ok = self.headers.get('X-Api-Key', '') == TOKEN
            with LOCK:
                fail = bool(STATE['control'].get('failDelete'))
                present = code in STATE['links']
                removed = auth_ok and not fail and present
                if removed:
                    del STATE['links'][code]
                    STATE['deleted'].append(code)
                STATE['events'].append({'call': 'delete', 'service': 'shlink', 'code': code,
                                        'authOk': auth_ok, 'removed': removed})
            if not auth_ok:
                return self.send_json(401, {'error': 'unauthorized'})
            if fail:
                return self.send_json(403, {'error': 'refused'})
            if not present:
                return self.send_json(404, {'error': 'not found'})
            return self.send_json(204, None)
        return self.send_json(404, {'error': 'unknown path'})


def main():
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    server.daemon_threads = True
    tmp = PORT_FILE.with_suffix('.tmp')
    tmp.write_text(str(server.server_address[1]))
    os.replace(tmp, PORT_FILE)
    server.serve_forever()


if __name__ == '__main__':
    main()
'''

ASK_SERVER = '''import json, sys, urllib.request
url, body = sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else ''
req = urllib.request.Request(url, data=body.encode('utf-8') if body else None,
                             headers={'Content-Type': 'application/json'} if body else {})
print(urllib.request.urlopen(req, timeout=10).read().decode('utf-8'))
'''

INSPECT_REDIRECT = '''import json, sys, urllib.error, urllib.request
class NoFollow(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None
opener = urllib.request.build_opener(NoFollow)
try:
    with opener.open(sys.argv[1], timeout=10) as resp:
        print(json.dumps({'status': resp.status, 'location': resp.headers.get('Location')}))
except urllib.error.HTTPError as err:
    print(json.dumps({'status': err.code, 'location': err.headers.get('Location')}))
'''

FOLLOW_AND_HASH = '''import hashlib, json, sys, urllib.error, urllib.request
class NoFollow(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None
first = {'status': None, 'location': None}
try:
    with urllib.request.build_opener(NoFollow).open(sys.argv[1], timeout=10) as resp:
        first = {'status': resp.status, 'location': resp.headers.get('Location')}
except urllib.error.HTTPError as err:
    first = {'status': err.code, 'location': err.headers.get('Location')}
try:
    with urllib.request.urlopen(sys.argv[1], timeout=15) as resp:
        data = resp.read()
        print(json.dumps({'first': first, 'finalStatus': resp.status, 'finalUrl': resp.geturl(),
                          'sha256': hashlib.sha256(data).hexdigest(), 'bytes': len(data)}))
except urllib.error.HTTPError as err:
    print(json.dumps({'first': first, 'finalStatus': err.code, 'finalUrl': err.geturl(), 'sha256': None, 'bytes': 0}))
'''

PUT_SHORTENER_KEY = '''import base64, hashlib, json, sys
from pathlib import Path
import gi
gi.require_version('Gio', '2.0')
from gi.repository import Gio, GLib

bus_name, collection, definition_json, token_file = sys.argv[1:5]
definition = json.loads(definition_json)
token = Path(token_file).read_text().strip()
binding = '%s/%s/%s' % (definition['id'], definition['service'], definition['baseUrl'])
reference = 'putgd/shorteners/' + hashlib.sha256(binding.encode('utf-8')).hexdigest()
bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
def call(path, iface, method, params, reply):
    return bus.call_sync(bus_name, path, iface, method, params, GLib.VariantType(reply),
                         Gio.DBusCallFlags.NONE, 20000, None).unpack()
service = '/org/freedesktop/secrets'
session = call(service, 'org.freedesktop.Secret.Service', 'OpenSession',
               GLib.Variant('(sv)', ('plain', GLib.Variant('s', ''))), '(vo)')[1]
attrs = {'xdg:schema': 'org.qt.keychain', 'user': reference, 'server': 'putgd', 'type': 'base64'}
secret = base64.b64encode(json.dumps({'values': {'token': token}}, separators=(',', ':')).encode('utf-8'))
label = 'putgd shortener ' + definition['id']
item, prompt = call(collection, 'org.freedesktop.Secret.Collection', 'CreateItem',
                    GLib.Variant('(a{sv}(oayays)b)', (
                        {'org.freedesktop.Secret.Item.Label': GLib.Variant('s', label),
                         'org.freedesktop.Secret.Item.Attributes': GLib.Variant('a{ss}', attrs)},
                        (session, b'', secret, 'text/plain'), True)), '(oo)')
assert prompt == '/' and item != '/'
print(json.dumps({'stored': True}))
'''

MAKE_TOKEN_FILE = '''import os, secrets, sys
from pathlib import Path
path = Path(sys.argv[1])
token = 'putgd-shortener-' + secrets.token_hex(12)
with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as fh:
    fh.write(token + '\\n')
print(token)
'''


class LoopbackShortener:
    """Owned loopback Shlink + YOURLS server inside the disposable target."""

    def __init__(self, ctx, scope):
        self.ctx = ctx
        self.scope = scope
        scope.initialize()
        self.root = scope.root + '/shortener'
        scope.python('import os\nos.mkdir(%r, 0o700)\n' % self.root)
        self.token_file = self.root + '/token'
        reply = ctx.shell('python3 -c ' + shlex.quote(MAKE_TOKEN_FILE) + ' ' + shlex.quote(self.token_file))
        ctx.expect(reply['returncode'] == 0, 'generated synthetic shortener token on target')
        self.token = ctx.sensitive(reply['stdout'].strip())
        server_path = self.root + '/server.py'
        port_path = self.root + '/port'
        scope.write(server_path, SHORTENER_SERVER.encode('utf-8'))
        scope.launch(['python3', server_path, self.token_file, port_path], name='shortener-server')

        def read_port():
            out = ctx.shell('cat ' + shlex.quote(port_path) + ' 2>/dev/null')
            return int(out['stdout'].strip()) if out['returncode'] == 0 and out['stdout'].strip().isdigit() else None

        self.port = ctx.wait(read_port, 'loopback shortener listener started', timeout=15)
        self.url = 'http://127.0.0.1:%d' % self.port

    def state(self):
        return json.loads(_script(self.ctx, ASK_SERVER, self.url + '/__state'))

    def control(self, **values):
        return json.loads(_script(self.ctx, ASK_SERVER, self.url + '/__control', json.dumps(values)))

    def events(self, call_name=None):
        rows = self.state()['events']
        return [row for row in rows if call_name is None or row.get('call') == call_name]

    def put_key(self, keyring, definition):
        """Store this server's synthetic token in the owned fake-keyring collection for DEFINITION."""
        out = json.loads(_script(self.ctx, PUT_SHORTENER_KEY, keyring.bus_name, keyring.collection,
                                 json.dumps(definition, separators=(',', ':')), self.token_file))
        self.ctx.expect(out == {'stored': True}, 'shortener key stored in private test keyring')


@contextmanager
def _shortener_controls(ctx):
    """Register Shorteners and Destination shortener queries on Qt 6.4 desktops without touching Wayland."""
    options = ctx.profile.get('settings', {})
    has_fg = bool(options.get('foreground_script'))
    if not has_fg and not allow_missing_object_names(ctx):
        yield
        return
    saved = []
    if has_fg:
        live = options.setdefault('live_controls', {})
        saved.append((live, dict(live)))
        live.update(SHORTENER_CONTROLS)
    top = ctx.profile.setdefault('live_controls', {})
    saved.append((top, dict(top)))
    for key, spec in SHORTENER_CONTROLS.items():
        if 'label' in spec:
            top[key] = {'name': spec['label'], 'role': spec['role']}
        else:
            top[key] = dict(spec)
    try:
        yield
    finally:
        for target, previous in saved:
            target.clear()
            target.update(previous)


def _unlock_shortener(ctx, shortener_id):
    """Load a pre-seeded shortener's synthetic key from the private fake-keyring."""
    revision = settings.get(ctx)['metadata']['observedRevision']
    job = settings.call(ctx, 'setup.unlockShortener', {'profileId': shortener_id, 'expectedRevision': revision})['setupId']
    done = ctx.wait(lambda: (s if (s := settings.call(ctx, 'setup.inspect', {'id': job}))['state'] != 'running' else None),
                    'shortener key unlock finished', timeout=30)
    ctx.expect(done['state'] == 'completed', 'shortener key unlocked: ' + str(done.get('error')))


def _seed_shortener(ctx, server, keyring, *, shortener_id=SHORT_ID, label='Loopback Shlink', service='shlink',
                    clipboard=False, extra_defs=()):
    """Save synthetic shortener definition(s), store key(s) in fake-keyring, and unlock."""
    definition = {'id': shortener_id, 'label': label, 'service': service, 'baseUrl': server.url}
    defs = [definition, *extra_defs]
    patch = {'shorteners': defs}
    if clipboard:
        patch['clipboardShortener'] = shortener_id
    settings.patch(ctx, patch)
    for item in defs:
        server.put_key(keyring, item)
        _unlock_shortener(ctx, item['id'])
    return definition


def _open_shorteners_page(ctx):
    """Open Settings and click the Shorteners rail entry by real pointer input."""
    settings.opened(ctx, 0, fixture='app-profile')
    history._click_window_node(ctx, 'settings', {'name': 'Shorteners', 'role': 'list item'})
    ctx.wait(lambda: settings.page(ctx) == 'Shorteners', 'Settings shows Shorteners')


def _settings_texts(ctx):
    """Visible accessible names and text values inside Settings."""
    nodes = ctx.accessible({'owned': True, 'visible': True, 'showing': True, 'pid': ctx.geometry('settings')['pid']})
    return {value for node in nodes for value in (node.get('name'), node.get('text'), node.get('description')) if value}


def _saved_shortener_rows(ctx):
    """Visible saved shortener list items (label -> description), excluding the left nav rail."""
    box = ctx.geometry('settings')
    nodes = ctx.accessible({'owned': True, 'visible': True, 'showing': True, 'pid': box['pid'], 'role': 'list item'})
    nav_names = set(settings.HEADINGS.values())
    return {node['name']: node.get('description') or '' for node in nodes
            if node.get('name') and node['name'] not in nav_names}


def _click_field(ctx, control):
    if ctx.profile.get('session') == 'wayland':
        field_click(ctx, control)
    else:
        live_click(ctx, control)


def _fill(ctx, control, value, *, secret=False):
    _click_field(ctx, control)
    ctx.keys('Ctrl+A')
    if secret:
        ctx.type_text(value)
    else:
        enter_text(ctx, value)
    ctx.keys('Tab')


def _clear_field(ctx, control):
    _click_field(ctx, control)
    ctx.keys('Ctrl+A', 'Backspace', 'Tab')


def _choose_settings(ctx, control, index):
    live_click(ctx, control)
    ctx.keys('Esc', 'Alt+Down', 'Home', *('Down',) * index, 'Return', 'Tab')


def _redirect(ctx, url):
    return json.loads(_script(ctx, INSPECT_REDIRECT, url))


def _follow(ctx, url):
    return json.loads(_script(ctx, FOLLOW_AND_HASH, url))


def _history_texts(ctx):
    nodes = ctx.accessible({'owned': True, 'visible': True, 'showing': True, 'pid': ctx.geometry('history')['pid']})
    return {value for node in nodes for value in (node.get('name'), node.get('text')) if value}


def _select_history_row(ctx, label_substring):
    """Click the first visible History list item whose accessible name contains LABEL_SUBSTRING."""
    history._settled(ctx, 'History query settles before selecting row')
    box = history._wait_window(ctx, 'history')

    def unique_row():
        lists = history._nodes(ctx, name='History items and upload activity')
        if len(lists) != 1 or not lists[0].get('rect'):
            return None
        rows = [node for node in history._nodes(ctx, role='list item', within=lists[0]['rect'])
                if label_substring in (node.get('name') or '') and node.get('rect')]
        rows = history._without_hidden_twin(rows, lists[0]['rect'])
        return rows[0] if len(rows) == 1 else None

    row = ctx.wait(unique_row, 'exactly one History row matches ' + label_substring, timeout=15)
    point = history._node_point(ctx, box, row)
    ctx.focus('history', raise_window=False)
    ctx.click_at(*point, head=box.get('head', 0))
    ctx.wait(lambda: len(history._state(ctx)['selectedIds']) == 1, 'History row is selected')


def _timeout(ctx, normal=20, broken=5):
    return broken if ctx.broken else normal


# ------------------------------------------------------------------ 1. Settings -> Shorteners: add, test, save, load key

@recipe('shorteners.add-test', timeout=360, red=in_turn.red)
@in_turn.check
def add_and_test(ctx):
    """Add a loopback Shlink shortener in Settings, test the typed key without creating a link, save it,
    load its key from the private keychain, and test the saved shortener."""
    ctx.fixture('app-profile')
    keyring = ctx.fixture('fake-keyring')
    server = LoopbackShortener(ctx, ctx._fixture_manager.scope)
    _open_shorteners_page(ctx)
    ctx.frame('before', window='settings')

    with _shortener_controls(ctx):
        live_click(ctx, 'shortenerAdd')
        _choose_settings(ctx, 'shortenerService', SHLINK_INDEX)
        _fill(ctx, 'shortenerLabel', 'Loopback Shlink')
        _fill(ctx, 'shortenerBase', server.url)
        _fill(ctx, 'shortenerToken', server.token, secret=True)

        tests_draft = 'Test connection reaches the loopback shortener with the typed key and creates no link'

        def draft_tested():
            before = len(server.events('test'))
            live_click(ctx, 'shortenerTest')
            ok_text = 'Connected. No link was created.'

            def passed():
                seen = server.events('test')[before:]
                return any(e.get('authOk') and not e.get('refused') for e in seen) and ok_text in _settings_texts(ctx)

            try:
                ctx.wait(passed, tests_draft, timeout=_timeout(ctx, 25, 6))
            finally:
                seen = server.events('test')[before:]
                in_turn.found(ctx, step='test-draft', test_requests=len(seen),
                              accepted=sum(1 for e in seen if e.get('authOk') and not e.get('refused')),
                              shorten_requests=len(server.events('shorten')),
                              connected_shown=ok_text in _settings_texts(ctx))
            ctx.expect(not server.events('shorten'), 'testing a shortener creates no link')

        in_turn.look(ctx, lambda: server.control(failTest=True), draft_tested,
                     lambda: server.control(failTest=False), shows=tests_draft)
        ctx.frame('draft-tested', window='settings')

        # Save the definition without writing to org.freedesktop.secrets, then load its key from fake-keyring.
        _clear_field(ctx, 'shortenerToken')
        saves_it = 'Save persists the loopback shortener in config.json and lists it in Saved shorteners'

        def saved_def():
            def present():
                defs = settings.persisted(ctx).get('shorteners') or []
                return (len(defs) == 1 and defs[0].get('label') == 'Loopback Shlink'
                        and defs[0].get('service') == 'shlink' and defs[0].get('baseUrl') == server.url
                        and 'Loopback Shlink' in _saved_shortener_rows(ctx))
            try:
                ctx.wait(present, saves_it, timeout=_timeout(ctx, 20, 4))
            finally:
                defs = settings.persisted(ctx).get('shorteners') or []
                in_turn.found(ctx, step='save', saved_count=len(defs),
                              saved_labels=[d.get('label') for d in defs],
                              listed_rows=sorted(_saved_shortener_rows(ctx)))

        in_turn.act(ctx, lambda: live_click(ctx, 'shortenerSave'), saved_def, shows=saves_it)
        saved_entry = settings.persisted(ctx)['shorteners'][0]
        server.put_key(keyring, saved_entry)
        ctx.wait(lambda: 'Load key from keychain' in _settings_texts(ctx),
                 'Load key from keychain button appears', timeout=15)

        unlocks_and_tests = 'Load key from keychain unlocks the saved shortener and Test connection marks it Connected'

        def unlocked_and_connected():
            before = len(server.events('test'))
            live_click(ctx, 'shortenerTest')
            ok_text = 'Connected. No link was created.'

            def ready():
                seen = server.events('test')[before:]
                rows = _saved_shortener_rows(ctx)
                return (any(e.get('authOk') and not e.get('refused') for e in seen)
                        and ok_text in _settings_texts(ctx)
                        and 'Connected' in rows.get('Loopback Shlink', ''))

            try:
                ctx.wait(ready, unlocks_and_tests, timeout=_timeout(ctx, 25, 6))
            finally:
                seen = server.events('test')[before:]
                in_turn.found(ctx, step='unlock-and-test', test_requests=len(seen),
                              accepted=sum(1 for e in seen if e.get('authOk') and not e.get('refused')),
                              row_status=_saved_shortener_rows(ctx).get('Loopback Shlink', ''),
                              connected_shown=ok_text in _settings_texts(ctx))

        def load_key():
            live_click(ctx, 'shortenerUnlock')
            ctx.wait(lambda: 'Key loaded from your keychain.' in _settings_texts(ctx),
                     'key loaded from keychain', timeout=20)

        in_turn.act(ctx, load_key, unlocked_and_connected, shows=unlocks_and_tests)
        ctx.frame('after', window='settings')
    in_turn.end(ctx)


# ------------------------------------------------------------------ 2. Settings -> Shorteners: clipboard choice, edit, remove

@recipe('shorteners.edit-remove', 'shorteners.clipboard-choice', timeout=360, red=in_turn.red)
@in_turn.check
def edit_and_remove(ctx):
    """Choose the clipboard shortener, rename a saved shortener (keeping its key), and remove it
    (clearing both clipboardShortener and any destination referencing it)."""
    bucket = ctx.fixture('loopback-s3')
    server = LoopbackShortener(ctx, ctx._fixture_manager.scope)
    second = {'id': SECOND_ID, 'label': 'Second YOURLS', 'service': 'yourls', 'baseUrl': server.url}
    first = _seed_shortener(ctx, server, bucket.keyring, shortener_id=SHORT_ID, label='First Shlink',
                            service='shlink', clipboard=False, extra_defs=(second,))
    settings.patch(ctx, {'profiles': [{**bucket.profile, 'shortener': first['id']}]})
    _open_shorteners_page(ctx)
    ctx.frame('before', window='settings')

    with _shortener_controls(ctx):
        # 1. Choose clipboard shortener: index 1 = First Shlink, index 2 = Second YOURLS, then back to 1.
        chooses_second = 'Clipboard links saves the chosen shortener in config.json'

        def clipboard_is(expected_id):
            def check():
                try:
                    ctx.wait(lambda: settings.persisted(ctx).get('clipboardShortener') == expected_id,
                             chooses_second, timeout=_timeout(ctx, 15, 4))
                finally:
                    in_turn.found(ctx, step='clipboard-choice', expected=expected_id,
                                  persisted=settings.persisted(ctx).get('clipboardShortener'))
            return check

        in_turn.act(ctx, lambda: _choose_settings(ctx, 'clipboardShortener', 2), clipboard_is(SECOND_ID),
                    shows=chooses_second, names=['shorteners.clipboard-choice'])
        _choose_settings(ctx, 'clipboardShortener', 1)
        ctx.wait(lambda: settings.persisted(ctx).get('clipboardShortener') == SHORT_ID,
                 'clipboardShortener switched to First Shlink', timeout=15)

        # 2. Click First Shlink in Saved shorteners, rename it, and Save (rename must keep its key).
        history._click_window_node(ctx, 'settings', {'name': 'First Shlink', 'role': 'list item'})
        ctx.wait(lambda: settings.call(ctx, 'ui.viewState').get('settings', {}).get('section') == 'Shorteners',
                 'Shorteners page stays open')
        _fill(ctx, 'shortenerLabel', 'Renamed Shlink')
        renames_it = 'Save updates the shortener name in config.json and keeps its loaded key'

        def renamed():
            def ok():
                defs = settings.persisted(ctx).get('shorteners') or []
                found = next((d for d in defs if d.get('id') == SHORT_ID), {})
                status = settings.get(ctx).get('shortenerStatus', {}).get(SHORT_ID)
                return (found.get('label') == 'Renamed Shlink'
                        and 'Renamed Shlink' in _saved_shortener_rows(ctx)
                        and status != 'locked')
            try:
                ctx.wait(ok, renames_it, timeout=_timeout(ctx, 15, 4))
            finally:
                defs = settings.persisted(ctx).get('shorteners') or []
                found = next((d for d in defs if d.get('id') == SHORT_ID), {})
                in_turn.found(ctx, step='rename', persisted_label=found.get('label'),
                              status=settings.get(ctx).get('shortenerStatus', {}).get(SHORT_ID),
                              listed=sorted(_saved_shortener_rows(ctx)))

        in_turn.act(ctx, lambda: live_click(ctx, 'shortenerSave'), renamed,
                    shows=renames_it, names=['shorteners.edit-remove'])
        ctx.frame('renamed', window='settings')

        # 3. Remove Renamed Shlink: disappears from config & list, clears clipboardShortener and destination shortener.
        removes_it = 'Remove deletes the shortener and clears its clipboard and destination references'

        def removed():
            notice = 'Shortener removed. Its destinations will use the original links.'

            def ok():
                doc = settings.persisted(ctx)
                ids = [d.get('id') for d in (doc.get('shorteners') or [])]
                profile_shortener = (doc.get('profiles') or [{}])[0].get('shortener')
                return (SHORT_ID not in ids and SECOND_ID in ids
                        and not doc.get('clipboardShortener')
                        and not profile_shortener
                        and 'Renamed Shlink' not in _saved_shortener_rows(ctx)
                        and notice in _settings_texts(ctx))
            try:
                ctx.wait(ok, removes_it, timeout=_timeout(ctx, 20, 4))
            finally:
                doc = settings.persisted(ctx)
                in_turn.found(ctx, step='remove',
                              remaining_ids=[d.get('id') for d in (doc.get('shorteners') or [])],
                              clipboard_shortener=doc.get('clipboardShortener'),
                              destination_shortener=(doc.get('profiles') or [{}])[0].get('shortener'),
                              notice_shown=notice in _settings_texts(ctx))

        in_turn.act(ctx, lambda: live_click(ctx, 'shortenerRemove'), removed,
                    shows=removes_it, names=['shorteners.edit-remove'])
        ctx.frame('after', window='settings')
    in_turn.end(ctx)


# ------------------------------------------------------------------ 3. Shorten clipboard link via tray menu

@recipe('tray.menu-shorten-clipboard', desktop_drawn=True, timeout=360, red=in_turn.red)
@in_turn.check
def clipboard_tray(ctx):
    """Files & albums -> Shorten clipboard link sends the clipboard URL to the loopback shortener,
    replaces the desktop clipboard with the shortened link, and records both URLs in History."""
    ctx.fixture('app-profile')
    keyring = ctx.fixture('fake-keyring')
    server = LoopbackShortener(ctx, ctx._fixture_manager.scope)
    with tray._local(ctx, desktop_menu=True, notifications=False):
        _seed_shortener(ctx, server, keyring, clipboard=True)
        counter = iter(range(1, 20))
        shows = 'Shorten clipboard link shortens the clipboard URL, copies the short link, and records it in History'

        def run_tray_shorten():
            target = 'https://example.invalid/synthetic/tray-%d?item=alpha' % next(counter)
            known = len(server.events('shorten'))
            write_clipboard(ctx, target)
            ctx.wait(lambda: ctx.clipboard_matches(target), 'clipboard holds synthetic target URL', timeout=10)
            tray_rows._open_submenu(ctx, 'files-and-albums', tray.CONTROLS['trayShortenClipboard'])
            tray._menu_frame(ctx, 'menu')
            tray._press(ctx, 'trayShortenClipboard', 'menu item')

            def shortened():
                sent = [e for e in server.events('shorten')[known:] if not e.get('refused')]
                if not sent:
                    return None
                short_url = sent[-1]['shortUrl']
                return short_url if ctx.clipboard_matches(short_url) else None

            short_url = None
            try:
                short_url = ctx.wait(shortened, shows, timeout=_timeout(ctx, 25, 6))
                time.sleep(2)
                ctx.expect(ctx.clipboard_matches(short_url), shows)
                sent = [e for e in server.events('shorten')[known:] if not e.get('refused')]
                ctx.expect(len(sent) == 1 and sent[0]['target'] == target and sent[0].get('findIfExists') is False, shows)
                hop = _redirect(ctx, short_url)
                ctx.expect(hop == {'status': 302, 'location': target}, shows)
                entry = settings.call(ctx, 'history.list', {'category': 'links', 'limit': 1})['records'][0]
                ctx.expect(entry.get('originalUrl') == target and entry.get('link') == short_url, shows)
            finally:
                sent = server.events('shorten')[known:]
                in_turn.found(ctx, step='tray-shorten', requests=len(sent),
                              target_matched=bool(sent) and all(e.get('target') == target for e in sent),
                              refused=[e.get('refused') for e in sent],
                              clipboard_has_short=bool(short_url) and ctx.clipboard_matches(short_url))

        in_turn.look(ctx, lambda: server.control(failShorten=True), run_tray_shorten,
                     lambda: server.control(failShorten=False), shows=shows)
        tray._frame(ctx, 'after')
    in_turn.end(ctx)


# ------------------------------------------------------------------ 4. Shorten clipboard link via hotkey

@recipe('shortcut.shorten', desktop_drawn=True, timeout=300, red=in_turn.red)
@in_turn.check
def clipboard_hotkey(ctx):
    """Global hotkey for Shorten clipboard link shortens the URL on the clipboard via the loopback
    shortener, copies the short link, and records it in History."""
    ctx.fixture('app-profile')
    keyring = ctx.fixture('fake-keyring')
    server = LoopbackShortener(ctx, ctx._fixture_manager.scope)
    with text.lane(ctx) as scope:
        _seed_shortener(ctx, server, keyring, clipboard=True)
        text.bind(ctx, scope, 'shorten', text.CHORD)
        counter = iter(range(1, 20))
        shows = 'the shorten hotkey shortens the clipboard URL, copies the short link, and records it in History'

        def press_hotkey():
            target = 'https://example.invalid/synthetic/hotkey-%d?k=beta' % next(counter)
            known = len(server.events('shorten'))
            write_clipboard(ctx, target)
            ctx.wait(lambda: ctx.clipboard_matches(target), 'clipboard holds synthetic target URL', timeout=10)
            history._open(ctx)
            ctx.focus('history')
            ctx.keys(text.CHORD)

            def shortened():
                sent = [e for e in server.events('shorten')[known:] if not e.get('refused')]
                if not sent:
                    return None
                short_url = sent[-1]['shortUrl']
                return short_url if ctx.clipboard_matches(short_url) else None

            short_url = None
            try:
                short_url = ctx.wait(shortened, shows, timeout=_timeout(ctx, 25, 6))
                time.sleep(2)
                ctx.expect(ctx.clipboard_matches(short_url), shows)
                sent = [e for e in server.events('shorten')[known:] if not e.get('refused')]
                ctx.expect(len(sent) == 1 and sent[0]['target'] == target, shows)
                hop = _redirect(ctx, short_url)
                ctx.expect(hop == {'status': 302, 'location': target}, shows)
                entry = settings.call(ctx, 'history.list', {'category': 'links', 'limit': 1})['records'][0]
                ctx.expect(entry.get('originalUrl') == target and entry.get('link') == short_url, shows)
            finally:
                sent = server.events('shorten')[known:]
                in_turn.found(ctx, step='hotkey-shorten', requests=len(sent),
                              target_matched=bool(sent) and all(e.get('target') == target for e in sent),
                              refused=[e.get('refused') for e in sent],
                              clipboard_has_short=bool(short_url) and ctx.clipboard_matches(short_url))

        in_turn.look(ctx, lambda: server.control(failShorten=True), press_hotkey,
                     lambda: server.control(failShorten=False), shows=shows)
        ctx.frame('after')
    in_turn.end(ctx)


# ------------------------------------------------------------------ 5. Shorten links on a destination

@recipe('destinations.shorten-links', timeout=420, red=in_turn.red)
@in_turn.check
def destination_shorten(ctx):
    """Enable Shorten links on a loopback S3 destination in the Destinations UI, upload a synthetic
    file, verify the loopback shortener received the uploaded URL and the copied short link redirects
    to and opens the exact uploaded bytes, and verify refusal falls back to the original link."""
    bucket = ctx.fixture('loopback-s3')
    server = LoopbackShortener(ctx, ctx._fixture_manager.scope)
    _seed_shortener(ctx, server, bucket.keyring, shortener_id=SHORT_ID, label='Loopback Shlink', clipboard=False)
    _, profiles = destinations._open(ctx, saved_credentials=True)
    profile_id = profiles[0]['id']
    upload_num = iter(range(1, 20))

    with _shortener_controls(ctx):
        # Index 1 selects 'Loopback Shlink' after index 0 ('None').
        if allow_missing_object_names(ctx):
            from . import destinations_more
            destinations_more._choose_labeled(ctx, 'destinationShortener', 1, 'Shorten links')
        else:
            destinations._choose(ctx, 'destinationShortener', 1)
        destinations._saved(ctx, lambda doc: doc['profiles'][0].get('shortener') == SHORT_ID,
                            'destination shortener persisted in config.json')
        destinations._frame(ctx, 'shortener-chosen')

    def upload_one():
        n = next(upload_num)
        path, = _files(ctx, 'short%d' % n, **{'short%d__png' % n: n})
        write_clipboard(ctx, 'text from before')
        item = _finished(ctx, begin_upload(ctx, paths=[path], profileId=profile_id), 'completed')['items'][0]
        return item, path, _digests(ctx, [path])[0][path]

    shortens_upload = 'the upload gets a short link on the clipboard that redirects to the uploaded file byte for byte'

    def check_shortened():
        known = len(server.events('shorten'))
        item, _, expected_sha = upload_one()
        direct = item['receipt']['directUrl']
        sent = [e for e in server.events('shorten')[known:] if not e.get('refused')]
        short_url = sent[-1]['shortUrl'] if sent else None
        copied = False
        fetched = None
        if short_url:
            try:
                ctx.wait(lambda: ctx.clipboard_matches(short_url), 'clipboard gets short link', timeout=_timeout(ctx, 15, 3))
                copied = True
            except RecipeFailed as error:
                if isinstance(error, DriverFailed):
                    raise
                copied = False
            fetched = _follow(ctx, short_url)
        matches = (len(sent) == 1 and sent[0]['target'] == direct
                   and item.get('link') == short_url and copied and fetched is not None
                   and fetched['first'] == {'status': 302, 'location': direct}
                   and fetched['finalStatus'] == 200 and fetched['sha256'] == expected_sha)
        in_turn.found(ctx, step='shortened-upload', server_received_direct=len(sent) == 1 and sent[0]['target'] == direct,
                      copied_short_link=copied, redirect_matches=bool(fetched and fetched['first'] == {'status': 302, 'location': direct}),
                      bytes_match=bool(fetched and fetched['sha256'] == expected_sha))
        ctx.expect(matches, shortens_upload)

    without_shortener = [{k: v for k, v in settings.get(ctx)['document']['profiles'][0].items() if k != 'shortener'}]
    in_turn.setting(ctx, {'profiles': without_shortener}, check_shortened, shows=shortens_upload)

    falls_back = 'when the shortener refuses, the upload still copies the original link and serves the exact file'

    def check_fallback():
        known = len(server.events('shorten'))
        item, _, expected_sha = upload_one()
        direct = item['receipt']['directUrl']
        sent = server.events('shorten')[known:]
        copied_original = False
        try:
            ctx.wait(lambda: ctx.clipboard_matches(direct), 'clipboard gets original link', timeout=_timeout(ctx, 15, 3))
            copied_original = True
        except RecipeFailed as error:
            if isinstance(error, DriverFailed):
                raise
            copied_original = False
        fetched = _follow(ctx, direct)
        ok = (len(sent) == 1 and sent[0]['target'] == direct
              and item.get('link') == direct and (item.get('shortening') or {}).get('status') == 'failed'
              and copied_original and fetched['finalStatus'] == 200 and fetched['sha256'] == expected_sha)
        in_turn.found(ctx, step='refusal-fallback', server_asked=len(sent) == 1,
                      shortening_status=(item.get('shortening') or {}).get('status'),
                      copied_original=copied_original, bytes_match=fetched['sha256'] == expected_sha)
        ctx.expect(ok, falls_back)

    server.control(failShorten=True)
    in_turn.look(ctx, lambda: server.control(failShorten=False), check_fallback,
                 lambda: server.control(failShorten=True), shows=falls_back)
    server.control(failShorten=False)
    in_turn.end(ctx)


# ------------------------------------------------------------------ 6. Shortened links in History: filter, details, Copy link

@recipe('history.shortened-details', timeout=360, red=in_turn.red)
@in_turn.check
def history_shortened(ctx):
    """Shortened links category filters to clipboard-shortened links; details show the shortened URL,
    shortener name, and original URL for both clipboard links and destination-shortened uploads; and
    Copy link copies the real shortened URL to the desktop clipboard."""
    bucket = ctx.fixture('loopback-s3')
    server = LoopbackShortener(ctx, ctx._fixture_manager.scope)
    _seed_shortener(ctx, server, bucket.keyring, shortener_id=SHORT_ID, label='Loopback Shlink', clipboard=True)
    settings.patch(ctx, {'profiles': [{**bucket.profile, 'shortener': SHORT_ID}],
                         'preferences': {'notifications': False}})

    # 1. Create a clipboard-shortened link.
    clip_target = 'https://example.invalid/history/clip-details-1'
    write_clipboard(ctx, clip_target)
    ctx.wait(lambda: ctx.clipboard_matches(clip_target), 'clipboard ready for shorten', timeout=10)
    settings.call(ctx, 'action.invoke', {'action': 'shorten'})
    clip_short = ctx.wait(lambda: (e[-1]['shortUrl'] if (e := server.events('shorten')) else None),
                          'clipboard link shortened', timeout=20)
    ctx.wait(lambda: ctx.clipboard_matches(clip_short), 'clipboard short link copied', timeout=15)

    # 2. Upload a synthetic file through the shortened loopback S3 destination.
    path, = _files(ctx, 'histshort', histshort__png=7)
    expected_sha = _digests(ctx, [path])[0][path]
    up_item = _finished(ctx, begin_upload(ctx, paths=[path], profileId=bucket.profile_id), 'completed')['items'][0]
    up_direct = up_item['receipt']['directUrl']
    up_short = up_item['link']
    ctx.expect(up_short.startswith(server.url + '/s/') and up_short != up_direct, 'uploaded file received a short link')

    history._open(ctx)
    history._frame(ctx, 'before')

    # Category filter: Shortened links lists only the clipboard-shortened link row.
    filters_links = 'Shortened links category lists only the shortened link item'

    def links_only():
        rows = []

        def right():
            rows[:] = history._listed_names(ctx)
            return len(rows) == 1 and clip_short in rows[0]

        try:
            in_turn.stays(ctx, right, filters_links) if not ctx.broken else ctx.wait(right, filters_links, timeout=4)
        finally:
            in_turn.found(ctx, step='category-links', listed_count=len(rows),
                          has_clip_short=any(clip_short in r for r in rows),
                          has_upload=any('histshort.png' in r for r in rows))

    history._choose_category(ctx, 'Shortened links')
    in_turn.look(ctx, lambda: history._choose_category(ctx, 'All items'), links_only,
                 lambda: history._choose_category(ctx, 'Shortened links'), shows=filters_links)
    history._frame(ctx, 'shortened-category')

    # Select the clipboard-shortened row -> details show short URL, shortener, and original URL; Copy link copies short URL.
    _select_history_row(ctx, clip_short)
    ctx.wait(lambda: {clip_short, 'Shortener: Loopback Shlink', 'Original link: ' + clip_target} <= _history_texts(ctx),
             'details show shortened URL, shortener label, and original URL', timeout=15)
    history._frame(ctx, 'clip-details')

    copies_clip = 'Copy link copies the clipboard-shortened URL to the desktop clipboard'
    write_clipboard(ctx, 'text from before')

    def clip_copied():
        try:
            ctx.wait(lambda: ctx.clipboard_matches(clip_short), copies_clip, timeout=_timeout(ctx, 15, 3))
        finally:
            in_turn.found(ctx, step='copy-clip-link', clipboard_matches_short=ctx.clipboard_matches(clip_short))

    in_turn.act(ctx, lambda: history._click_window_node(ctx, 'history', {'name': 'Copy link', 'role': 'push button'}),
                clip_copied, shows=copies_clip)

    # Switch to All items, select the destination-shortened upload -> details show both URLs, Copy link copies working short URL.
    history._choose_category(ctx, 'All items')
    history._search(ctx, 'histshort.png')
    ctx.wait(lambda: history._state(ctx)['rows'] == 1, 'upload row filtered by search', timeout=15)
    history._searched_row(ctx)
    ctx.wait(lambda: {up_short, 'Shortener: Loopback Shlink', 'Original link: ' + up_direct} <= _history_texts(ctx),
             'upload details show shortened URL, shortener label, and original URL', timeout=15)
    history._frame(ctx, 'upload-details')

    copies_upload = 'Copy link on a destination-shortened upload copies the short link that opens the file'
    write_clipboard(ctx, 'text from before')

    def upload_copied():
        got = None
        try:
            ctx.wait(lambda: ctx.clipboard_matches(up_short), copies_upload, timeout=_timeout(ctx, 15, 3))
            got = _follow(ctx, up_short)
            ctx.expect(got['first'] == {'status': 302, 'location': up_direct}
                       and got['finalStatus'] == 200 and got['sha256'] == expected_sha, copies_upload)
        finally:
            in_turn.found(ctx, step='copy-upload-link', clipboard_matches_short=ctx.clipboard_matches(up_short),
                          bytes_match=bool(got and got['sha256'] == expected_sha))

    in_turn.act(ctx, lambda: history._click_window_node(ctx, 'history', {'name': 'Copy link', 'role': 'push button'}),
                upload_copied, shows=copies_upload)
    in_turn.end(ctx)


# ------------------------------------------------------------------ 7. Shortened links in History: Forget vs Delete from shortener

@recipe('history.shortened-remove', timeout=360, red=in_turn.red)
@in_turn.check
def history_remove(ctx):
    """Remove from History only drops the row while keeping the short link live on the loopback
    shortener; Delete from the shortener sends DELETE to the server so the short link returns 404."""
    ctx.fixture('app-profile')
    keyring = ctx.fixture('fake-keyring')
    server = LoopbackShortener(ctx, ctx._fixture_manager.scope)
    _seed_shortener(ctx, server, keyring, shortener_id=SHORT_ID, label='Loopback Shlink', clipboard=True)
    settings.patch(ctx, {'preferences': {'notifications': False}})

    created = []
    for suffix in ('keep-remote', 'delete-remote'):
        target = 'https://example.invalid/history/%s' % suffix
        before = len(server.events('shorten'))
        write_clipboard(ctx, target)
        ctx.wait(lambda: ctx.clipboard_matches(target), 'clipboard ready for ' + suffix, timeout=10)
        settings.call(ctx, 'action.invoke', {'action': 'shorten'})
        event = ctx.wait(lambda: (e[-1] if len(e := server.events('shorten')) > before else None),
                         'short link created for ' + suffix, timeout=20)
        ctx.wait(lambda: ctx.clipboard_matches(event['shortUrl']), 'short link copied for ' + suffix, timeout=15)
        created.append((target, event['code'], event['shortUrl']))

    (target_keep, code_keep, short_keep), (target_del, code_del, short_del) = created

    history._open(ctx)
    history._choose_category(ctx, 'Shortened links')
    ctx.wait(lambda: history._state(ctx)['total'] == 2, 'both shortened links appear in History', timeout=15)
    history._frame(ctx, 'before')

    # 1. Remove from History only: disappears from History, no DELETE sent, redirect still works.
    _select_history_row(ctx, short_keep)
    forgets = 'Remove from History only removes the row and keeps the short link redirecting'

    def forgotten():
        def gone():
            names = history._listed_names(ctx)
            return all(short_keep not in row for row in names) and any(short_del in row for row in names)
        hop = None
        try:
            ctx.wait(gone, forgets, timeout=_timeout(ctx, 15, 3))
            hop = _redirect(ctx, short_keep)
            ctx.expect(hop == {'status': 302, 'location': target_keep}
                       and not any(e.get('code') == code_keep for e in server.events('delete')), forgets)
        finally:
            in_turn.found(ctx, step='forget-short-link', remaining_rows=len(history._listed_names(ctx)),
                          still_redirects=hop == {'status': 302, 'location': target_keep},
                          delete_events=len(server.events('delete')))

    in_turn.act(ctx, lambda: history._click_window_node(ctx, 'history', {'name': 'Remove from History only', 'role': 'push button'}),
                forgotten, shows=forgets)
    history._frame(ctx, 'after-forget')

    # 2. Delete from the shortener: sends DELETE, link now 404s, and History marks it deleted.
    _select_history_row(ctx, short_del)
    deletes = 'Delete from the shortener deletes the link on the server and marks it deleted in History'

    def deleted():
        deleted_text = 'Link deleted from the shortener.'

        def done():
            return (any(e.get('code') == code_del and e.get('removed') for e in server.events('delete'))
                    and any(deleted_text in t for t in _history_texts(ctx)))
        hop = None
        try:
            ctx.wait(done, deletes, timeout=_timeout(ctx, 20, 4))
            hop = _redirect(ctx, short_del)
            ctx.expect(hop['status'] == 404, deletes)
        finally:
            in_turn.found(ctx, step='delete-short-link',
                          server_deleted=any(e.get('code') == code_del and e.get('removed') for e in server.events('delete')),
                          after_status=hop['status'] if hop else None,
                          history_marks_deleted=any(deleted_text in t for t in _history_texts(ctx)))

    in_turn.act(ctx, lambda: history._click_window_node(ctx, 'history', {'name': 'Delete from the shortener', 'role': 'push button'}),
                deleted, shows=deletes)
    history._frame(ctx, 'after-delete')
    in_turn.end(ctx)
