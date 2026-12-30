"""Disposable loopback WebDAV folder and a small stand-in for Nextcloud. Synthetic files only.

/files/ is a plain WebDAV address: its folders exist only once somebody made them. /public/ gives the same files out to anybody, as a
web server beside it would. /cloud/ answers what put.gd asks of Nextcloud: sign-in in the browser, the account, files and share links.
It judges user names and passwords and tells only yes or no about them. The production worker makes every request; this is not a
Nextcloud, so it proves put.gd's own part: what is typed, clicked, sent and opened.

    dav_server.py ROOT      fake-input.json there holds the made-up user (accessKey) and password (secretKey); the port is written there
"""
import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import sys
import threading
from urllib.parse import parse_qs, quote, unquote, urlsplit
from xml.sax.saxutils import escape

ACCOUNT, NAME = 'mira', 'Mira Holt'
SPACE = '/cloud/remote.php/dav/files/' + ACCOUNT + '/'
OCS = '/cloud/ocs/v2.php/'


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, root):
        super().__init__(('127.0.0.1', 0), Handler)
        self.root, self.lock = Path(root), threading.RLock()
        self.folders, self.files = {'/files/', SPACE}, {}
        self.flows, self.passwords, self.shares, self.events = {}, set(), {}, []

    def control(self):
        return json.loads((self.root / 'control.json').read_text())


class Handler(BaseHTTPRequestHandler):
    protocol_version, timeout = 'HTTP/1.1', 300

    def log_message(self, *args):
        pass

    def reply(self, status, body=b'', kind='text/plain', **headers):
        self.send_response(status)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(body)))
        for name, value in headers.items():
            self.send_header(name.replace('_', '-'), value)
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    def ocs(self, data, status=200):
        self.reply(status, json.dumps({'ocs': {'meta': {'status': 'ok', 'statuscode': status, 'message': 'OK'}, 'data': data}}).encode(),
                   'application/json')

    def login(self):
        """User and password of the request, or None. Never kept and never told."""
        kind, _, given = self.headers.get('Authorization', '').partition(' ')
        return tuple(base64.b64decode(given).decode().split(':', 1)) if kind == 'Basic' else None

    def allowed(self, path):
        login = self.login()
        if path.startswith('/cloud/'):
            return bool(login) and login[0] == ACCOUNT and login[1] in self.server.passwords
        known = json.loads((self.server.root / 'fake-input.json').read_text())
        return login == (known['accessKey'], known['secretKey'])

    def handle_any(self):
        parsed = urlsplit(self.path)
        path, query = unquote(parsed.path), parse_qs(parsed.query)
        body = self.rfile.read(int(self.headers.get('Content-Length', '0')))
        with self.server.lock:
            if path == '/__state':
                now = {'events': self.server.events, 'folders': sorted(self.server.folders), 'files': sorted(self.server.files), 'passwords': len(self.server.passwords)}
                return self.reply(200, json.dumps(now).encode(), 'application/json')
            # A share's address is its secret: only that one was opened.
            self.server.events.append({'method': self.command, 'path': '/cloud/s/…' if path.startswith('/cloud/s/') else path,
                                       'login': self.login() is not None, 'right': self.allowed(path)})
            self.answer(path, query, body)

    do_GET = do_HEAD = do_PUT = do_POST = do_DELETE = do_PROPFIND = do_MKCOL = handle_any

    def answer(self, path, query, body):
        server = self.server
        if path.startswith('/public/'):
            return self.give(server.files.get('/files/' + path[len('/public/'):]))
        if path.startswith('/cloud/index.php/login/v2'):
            return self.sign_in(path, body)
        if path.startswith('/cloud/s/'):
            share = next((s for s in server.shares.values() if path in ('/cloud/s/' + s['token'], '/cloud/s/' + s['token'] + '/download')), None)
            return self.give(share and server.files.get(SPACE + share['path'].lstrip('/')))
        if not path.startswith(('/files/', SPACE, OCS)):
            return self.reply(404)
        if not self.allowed(path):
            return self.reply(401, WWW_Authenticate='Basic realm="synthetic"')
        if path.startswith(OCS):
            return self.account(path[len(OCS):], query, body)
        return self.dav(path, body)

    def give(self, file):
        return self.reply(200, file['data'], 'application/octet-stream') if file else self.reply(404)

    def dav(self, path, body):
        server, file = self.server, self.server.files.get(path)
        parent = path.rstrip('/').rpartition('/')[0] + '/'
        if self.command == 'PROPFIND':
            if path.rstrip('/') + '/' in server.folders:
                what = '<d:resourcetype><d:collection/></d:resourcetype>'
            elif file:
                what = ('<d:resourcetype/><d:getetag>%s</d:getetag><d:getcontentlength>%d</d:getcontentlength><oc:fileid>%d</oc:fileid>'
                        % (escape(file['etag']), len(file['data']), file['id']))
            else:
                return self.reply(404)
            return self.reply(207, ('<?xml version="1.0"?><d:multistatus xmlns:d="DAV:" xmlns:oc="http://owncloud.org/ns"><d:response><d:href>%s</d:href>'
                                    '<d:propstat><d:prop>%s</d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response></d:multistatus>'
                                    % (escape(quote(path)), what)).encode(), 'application/xml')
        if self.command == 'MKCOL':
            folder = path.rstrip('/') + '/'
            if folder in server.folders:
                return self.reply(405)
            if parent not in server.folders:
                return self.reply(409)
            server.folders.add(folder)
            return self.reply(201)
        if self.command == 'PUT':
            if parent not in server.folders:
                return self.reply(409)
            if file and self.headers.get('If-None-Match') == '*':
                return self.reply(412)
            file = server.files[path] = {'data': body, 'etag': '"%s"' % secrets.token_hex(12), 'id': len(server.events)}
            return self.reply(201, ETag=file['etag'], OC_FileId='%08dsynthetic' % file['id'])
        if not file:
            return self.reply(404)
        if self.headers.get('If-Match', file['etag']) != file['etag']:
            return self.reply(412)
        if self.command == 'DELETE':
            del server.files[path]
            return self.reply(204)
        return self.give(file)

    def sign_in(self, path, body):
        """Login flow v2: put.gd asks for a page, the browser opens it, and put.gd asks until somebody has agreed there. Opening the page
        is taken for that, unless the control file says that nobody agrees."""
        server, base = self.server, 'http://%s:%d/cloud' % self.server.server_address
        if self.command == 'POST' and path.endswith('/login/v2'):
            page, token = secrets.token_hex(16), secrets.token_hex(16)
            server.flows[token] = {'page': page, 'opened': False}
            answer = {'login': base + '/index.php/login/v2/flow/' + page, 'poll': {'endpoint': base + '/index.php/login/v2/poll', 'token': token}}
            return self.reply(200, json.dumps(answer).encode(), 'application/json')
        if self.command == 'POST' and path.endswith('/poll'):
            flow = server.flows.get(parse_qs(body.decode()).get('token', [''])[0])
            if not flow or not flow['opened'] or server.control().get('nobodyAgrees'):
                return self.reply(404)
            password = secrets.token_urlsafe(24)
            server.passwords.add(password)
            return self.reply(200, json.dumps({'server': base, 'loginName': ACCOUNT, 'appPassword': password}).encode(), 'application/json')
        flow = next((f for f in server.flows.values() if path.endswith('/flow/' + f['page'])), None)
        if self.command != 'GET' or not flow:
            return self.reply(404)
        flow['opened'] = True
        return self.reply(200, b'<!doctype html><title>Synthetic cloud</title><h1>Account connected</h1><p>You can close this window.</p>', 'text/html')

    def account(self, what, query, body):
        server = self.server
        shares = 'apps/files_sharing/api/v1/shares'
        if what == 'cloud/user':
            return self.ocs({'id': ACCOUNT, 'display-name': NAME, 'quota': {'free': 10 ** 9, 'used': 0, 'total': 10 ** 9, 'quota': 10 ** 9}})
        if what == 'cloud/capabilities':
            public = {'enabled': not server.control().get('noLinks'), 'password': {'enforced': False}, 'expire_date': {'enforced': False}}
            return self.ocs({'capabilities': {'files_sharing': {'api_enabled': True, 'public': public}}})
        if what == 'core/apppassword' and self.command == 'DELETE':
            server.passwords.discard(self.login()[1])
            return self.ocs([])
        if what == shares and self.command == 'POST':
            form = {name: values[0] for name, values in parse_qs(body.decode()).items()}
            file = server.files.get(SPACE + form['path'].lstrip('/'))
            if not file:
                return self.ocs([], 404)
            number = len(server.events)
            server.shares[number] = {'id': str(number), 'share_type': int(form['shareType']), 'permissions': int(form['permissions']), 'path': form['path'],
                                     'label': form.get('label', ''), 'token': secrets.token_hex(8), 'item_source': file['id'], 'password': None,
                                     'expiration': form.get('expireDate')}
            return self.ocs(server.shares[number])
        if what == shares:
            return self.ocs([s for s in server.shares.values() if s['path'] == query.get('path', [''])[0]])
        number = what.rpartition('/')[2]
        if what.startswith(shares + '/') and number.isdigit() and int(number) in server.shares:
            if self.command == 'DELETE':
                del server.shares[int(number)]
                return self.ocs([])
            return self.ocs([server.shares[int(number)]])
        return self.ocs([], 404)


def main(root):
    server = Server(root)
    (Path(root) / 'port').write_text(str(server.server_address[1]))
    server.serve_forever()


if __name__ == '__main__':
    main(sys.argv[1])
