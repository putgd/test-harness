"""More destinations set up and used against local 127.0.0.1 loopback servers:
Custom uploader (.sxcu import and manual), Google Cloud Storage, Catbox, Litterbox, Uguu, and Other uploads.

Every server listens on 127.0.0.1 only; no live external host is ever contacted.
Synthetic tokens and RSA keys are generated at runtime inside the private scope and never logged.
"""
from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
import json
import re
import shlex
import time
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

from tools.lab.surface_driver.api import RecipeBlocked, recipe
from tools.lab.surface_driver.profiles import allow_missing_object_names
from . import destinations as page, dialogs, history, in_turn, settings
from .destinations import _choose, _click, _edit, _frame, _saved
from .settings_effects import _digests, _files, _finished, _script
from .settings_input import enter_text

STATE = '''import json, sys, urllib.request
print(urllib.request.urlopen(sys.argv[1] + '/__state', timeout=5).read().decode())
'''

OPENED = '''import hashlib, json, sys, urllib.error, urllib.request
try:
    with urllib.request.urlopen(sys.argv[1], timeout=10) as response:
        body = response.read()
        print(json.dumps({'status': response.status, 'sha256': hashlib.sha256(body).hexdigest()}))
except urllib.error.HTTPError as error:
    print(json.dumps({'status': error.code, 'sha256': None}))
except Exception:
    print(json.dumps({'status': 0, 'sha256': None}))
'''

# Shared pure-stdlib multipart parser (Python 3.10–3.14+; no deprecated cgi module).
MULTIPART_HELPERS = r'''
def parse_multipart(content_type, body):
    """Parse multipart/form-data into (fields_dict, files_dict)."""
    fields, files = {}, {}
    boundary = None
    for part in content_type.split(';'):
        part = part.strip()
        if part.lower().startswith('boundary='):
            boundary = part.split('=', 1)[1].strip().strip('"').encode('latin-1')
            break
    if not boundary:
        return fields, files
    delim = b'--' + boundary
    for chunk in body.split(delim)[1:]:
        if chunk.startswith(b'--'):
            break
        if chunk.startswith(b'\r\n'):
            chunk = chunk[2:]
        if chunk.endswith(b'\r\n'):
            chunk = chunk[:-2]
        head, sep, data = chunk.partition(b'\r\n\r\n')
        if not sep:
            continue
        disp = ''
        for line in head.decode('latin-1').split('\r\n'):
            if line.lower().startswith('content-disposition:'):
                disp = line.split(':', 1)[1].strip()
                break
        name = filename = None
        for token in disp.split(';'):
            token = token.strip()
            if token.startswith('name='):
                name = token.split('=', 1)[1].strip().strip('"')
            elif token.startswith('filename='):
                filename = token.split('=', 1)[1].strip().strip('"')
        if name is None:
            continue
        if filename is not None:
            files[name] = {'filename': filename, 'data': data, 'sha256': hashlib.sha256(data).hexdigest(), 'size': len(data)}
        else:
            fields[name] = data.decode('utf-8', 'replace')
    return fields, files
'''

HTTP_SERVER = MULTIPART_HELPERS + r'''
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib, json, os, sys, threading
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

class Server(ThreadingHTTPServer):
    daemon_threads = True
    def __init__(self, root):
        super().__init__(('127.0.0.1', 0), Handler)
        self.root = Path(root)
        self.lock = threading.RLock()
        self.files = {}
        self.events = []
        self.seq = 0
    def control(self):
        return json.loads((self.root / 'control.json').read_text())
    def expected_token(self):
        path = self.root / 'expected-token.json'
        return json.loads(path.read_text()) if path.is_file() else {}

class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    timeout = 120
    def log_message(self, *args):
        pass
    def reply(self, status, body=b'', kind='application/json'):
        self.send_response(status)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)
    def do_GET(self):
        parsed = urlsplit(self.path)
        path = parsed.path
        with self.server.lock:
            if path == '/__state':
                summary = {
                    'events': self.server.events,
                    'files': sorted(self.server.files.keys()),
                }
                return self.reply(200, json.dumps(summary).encode())
            if path.startswith('/files/'):
                fid = path[len('/files/'):]
                stored = self.server.files.get(fid)
                self.server.events.append({'method': 'GET', 'path': path, 'found': stored is not None})
                if not stored:
                    return self.reply(404, b'not found', 'text/plain')
                data = b'corrupted-on-purpose' if self.server.control().get('corruptGet') else stored['data']
                return self.reply(200, data, stored['mime'])
            if path.startswith('/delete/'):
                fid = path[len('/delete/'):]
                removed = self.server.files.pop(fid, None) is not None
                self.server.events.append({'method': 'GET', 'path': path, 'deleted': removed})
                return self.reply(200 if removed else 404, b'deleted' if removed else b'missing', 'text/plain')
            return self.reply(404, b'not found', 'text/plain')
    do_HEAD = do_GET
    def do_POST(self):
        parsed = urlsplit(self.path)
        path = parsed.path
        query = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        length = int(self.headers.get('Content-Length', '0'))
        body = self.rfile.read(length) if length > 0 else b''
        fields, files = parse_multipart(self.headers.get('Content-Type', ''), body)
        with self.server.lock:
            expected = self.server.expected_token()
            header_name = expected.get('header')
            token_ok = True
            if header_name:
                token_ok = self.headers.get(header_name) == expected.get('token')
            field_checks = {}
            for k, v in expected.get('fields', {}).items():
                field_checks[k] = fields.get(k) == v
            self.server.seq += 1
            file_info = {name: {'filename': info['filename'], 'sha256': info['sha256'], 'size': info['size']} for name, info in files.items()}
            event = {
                'method': 'POST',
                'path': path,
                'query': query,
                'token_ok': token_ok,
                'fields': {k: v for k, v in fields.items() if k not in expected.get('fields', {})},
                'secret_fields_ok': field_checks,
                'files': file_info,
            }
            self.server.events.append(event)
            if not token_ok:
                return self.reply(401, json.dumps({'error': 'unauthorized'}).encode())
            if not files:
                return self.reply(400, json.dumps({'error': 'no file'}).encode())
            first = next(iter(files.values()))
            ext = first['filename'].rpartition('.')[2] if '.' in first['filename'] else 'bin'
            ext = ''.join(c for c in ext if c.isalnum())[:12] or 'bin'
            fid = 'f%04d.%s' % (self.server.seq, ext)
            mime = 'image/png' if ext == 'png' else 'text/plain' if ext == 'txt' else 'application/octet-stream'
            self.server.files[fid] = {'data': first['data'], 'mime': mime}
            base = 'http://127.0.0.1:%d' % self.server.server_port
            url = base + '/files/' + fid
            delete_url = base + '/delete/' + fid
            payload = {
                'url': url,
                'data': {'url': url, 'delete_url': delete_url},
                'result': {'link': url, 'delete': delete_url},
            }
            return self.reply(200, json.dumps(payload).encode())

server = Server(sys.argv[1])
_port_tmp = Path(sys.argv[1]) / 'port.tmp'
_port_tmp.write_text(str(server.server_port))
os.replace(_port_tmp, Path(sys.argv[1]) / 'port')
server.serve_forever()
'''

CATBOX_SERVER = MULTIPART_HELPERS + r'''
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib, json, os, sys, threading
from pathlib import Path
from urllib.parse import urlsplit

class Server(ThreadingHTTPServer):
    daemon_threads = True
    def __init__(self, root):
        super().__init__(('127.0.0.1', 0), Handler)
        self.root = Path(root)
        self.lock = threading.RLock()
        self.files = {}
        self.events = []
        self.seq = 0
    def expected_userhash(self):
        path = self.root / 'expected-userhash.json'
        return json.loads(path.read_text()).get('userhash') if path.is_file() else None

class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    timeout = 120
    def log_message(self, *args):
        pass
    def reply(self, status, body=b'', kind='text/plain'):
        self.send_response(status)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)
    def do_GET(self):
        path = urlsplit(self.path).path
        with self.server.lock:
            if path == '/__state':
                return self.reply(200, json.dumps({'events': self.server.events, 'files': sorted(self.server.files)}).encode(), 'application/json')
            if path == '/':
                self.server.events.append({'method': 'GET', 'path': '/'})
                return self.reply(200, b'ok')
            name = path.lstrip('/')
            stored = self.server.files.get(name)
            self.server.events.append({'method': 'GET', 'path': path, 'found': stored is not None})
            if not stored:
                return self.reply(404, b'not found')
            return self.reply(200, stored['data'], stored['mime'])
    do_HEAD = do_GET
    def do_POST(self):
        path = urlsplit(self.path).path
        length = int(self.headers.get('Content-Length', '0'))
        body = self.rfile.read(length) if length > 0 else b''
        fields, files = parse_multipart(self.headers.get('Content-Type', ''), body)
        with self.server.lock:
            reqtype = fields.get('reqtype', '')
            given_hash = fields.get('userhash')
            expected = self.server.expected_userhash()
            userhash_present = bool(given_hash)
            userhash_ok = bool(given_hash and expected and given_hash == expected)
            if reqtype == 'deletefiles':
                names = [n for n in fields.get('files', '').split() if n]
                removed = all(self.server.files.pop(n, None) is not None for n in names) if userhash_ok else False
                self.server.events.append({'method': 'POST', 'path': path, 'reqtype': reqtype,
                                           'userhash_present': userhash_present, 'userhash_ok': userhash_ok, 'removed': removed})
                if not userhash_ok:
                    return self.reply(403, b'bad userhash')
                return self.reply(200, b'Files successfully deleted.')
            file_part = files.get('fileToUpload')
            self.server.seq += 1
            event = {
                'method': 'POST',
                'path': path,
                'reqtype': reqtype,
                'time': fields.get('time'),
                'userhash_present': userhash_present,
                'userhash_ok': userhash_ok,
                'sha256': file_part['sha256'] if file_part else None,
                'size': file_part['size'] if file_part else 0,
            }
            self.server.events.append(event)
            if reqtype != 'fileupload' or not file_part:
                return self.reply(400, b'bad request')
            ext = file_part['filename'].rpartition('.')[2] if '.' in file_part['filename'] else 'png'
            ext = ''.join(c for c in ext if c.isalnum())[:12] or 'png'
            name = 'cb%04d.%s' % (self.server.seq, ext)
            mime = 'image/png' if ext == 'png' else 'application/octet-stream'
            self.server.files[name] = {'data': file_part['data'], 'mime': mime}
            url = 'http://127.0.0.1:%d/%s' % (self.server.server_port, name)
            return self.reply(200, url.encode())

server = Server(sys.argv[1])
_port_tmp = Path(sys.argv[1]) / 'port.tmp'
_port_tmp.write_text(str(server.server_port))
os.replace(_port_tmp, Path(sys.argv[1]) / 'port')
server.serve_forever()
'''

UGUU_SERVER = MULTIPART_HELPERS + r'''
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib, json, os, sys, threading
from pathlib import Path
from urllib.parse import urlsplit

class Server(ThreadingHTTPServer):
    daemon_threads = True
    def __init__(self, root):
        super().__init__(('127.0.0.1', 0), Handler)
        self.root = Path(root)
        self.lock = threading.RLock()
        self.files = {}
        self.events = []
        self.seq = 0
    def control(self):
        return json.loads((self.root / 'control.json').read_text())

class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    timeout = 120
    def log_message(self, *args):
        pass
    def reply(self, status, body=b'', kind='application/json'):
        self.send_response(status)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)
    def do_GET(self):
        path = urlsplit(self.path).path
        with self.server.lock:
            if path == '/__state':
                return self.reply(200, json.dumps({'events': self.server.events, 'files': sorted(self.server.files)}).encode())
            if path == '/upload.php':
                self.server.events.append({'method': 'GET', 'path': path})
                return self.reply(400, json.dumps({'success': False, 'errorcode': 400, 'description': 'No input file(s)'}).encode())
            name = path.lstrip('/')
            stored = self.server.files.get(name)
            self.server.events.append({'method': 'GET', 'path': path, 'found': stored is not None})
            if not stored:
                return self.reply(404, b'not found', 'text/plain')
            data = b'wrong-uguu-bytes' if self.server.control().get('corruptGet') else stored['data']
            return self.reply(200, data, stored['mime'])
    do_HEAD = do_GET
    def do_POST(self):
        path = urlsplit(self.path).path
        length = int(self.headers.get('Content-Length', '0'))
        body = self.rfile.read(length) if length > 0 else b''
        _, files = parse_multipart(self.headers.get('Content-Type', ''), body)
        with self.server.lock:
            file_part = files.get('files[]')
            self.server.seq += 1
            self.server.events.append({
                'method': 'POST',
                'path': path,
                'has_files_field': file_part is not None,
                'sha256': file_part['sha256'] if file_part else None,
                'size': file_part['size'] if file_part else 0,
            })
            if path != '/upload.php' or not file_part:
                return self.reply(400, json.dumps({'success': False, 'errorcode': 400, 'description': 'No input file(s)'}).encode())
            ext = file_part['filename'].rpartition('.')[2] if '.' in file_part['filename'] else 'png'
            ext = ''.join(c for c in ext if c.isalnum())[:12] or 'png'
            name = 'ug%04d.%s' % (self.server.seq, ext)
            mime = 'image/png' if ext == 'png' else 'application/octet-stream'
            self.server.files[name] = {'data': file_part['data'], 'mime': mime}
            url = 'http://127.0.0.1:%d/%s' % (self.server.server_port, name)
            return self.reply(200, json.dumps({'success': True, 'files': [{'name': file_part['filename'], 'url': url, 'size': file_part['size']}]}).encode())

server = Server(sys.argv[1])
_port_tmp = Path(sys.argv[1]) / 'port.tmp'
_port_tmp.write_text(str(server.server_port))
os.replace(_port_tmp, Path(sys.argv[1]) / 'port')
server.serve_forever()
'''

# Loopback GCS JSON API v1 server with ephemeral RSA-2048 keypair, OAuth2 JWT verification,
# multipart/related upload, resumable init/abort, conditional DELETE, and V4 signed URL verification.
GCS_SERVER = r'''
import base64, hashlib, json, os, secrets, shutil, subprocess, sys, tempfile, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

CLIENT_EMAIL = 'synthetic-sa@example.invalid'

def _der_len(n):
    if n < 0x80:
        return bytes([n])
    b = n.to_bytes((n.bit_length() + 7) // 8, 'big')
    return bytes([0x80 | len(b)]) + b

def _der_tlv(tag, val):
    return bytes([tag]) + _der_len(len(val)) + val

def _der_int(n):
    b = n.to_bytes(max(1, (n.bit_length() + 7) // 8), 'big')
    if b[0] & 0x80:
        b = b'\x00' + b
    return _der_tlv(0x02, b)

def _is_prime(n):
    if n < 2 or n % 2 == 0:
        return n == 2
    for p in (3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37, 41, 43, 47, 53):
        if n % p == 0:
            return n == p
    d, r = n - 1, 0
    while d % 2 == 0:
        d //= 2
        r += 1
    for _ in range(16):
        a = secrets.randbelow(n - 3) + 2
        x = pow(a, d, n)
        if x == 1 or x == n - 1:
            continue
        for _ in range(r - 1):
            x = pow(x, 2, n)
            if x == n - 1:
                break
        else:
            return False
    return True

def _rand_prime(bits):
    while True:
        c = secrets.randbits(bits) | (1 << (bits - 1)) | (1 << (bits - 2)) | 1
        if _is_prime(c):
            return c

def generate_rsa(root, prefix):
    e = 65537
    while True:
        p, q = _rand_prime(1024), _rand_prime(1024)
        if p == q:
            continue
        phi = (p - 1) * (q - 1)
        if phi % e != 0:
            break
    n = p * q
    d = pow(e, -1, phi)
    pkcs1 = _der_tlv(0x30, b''.join(_der_int(v) for v in (0, n, e, d, p, q, d % (p - 1), d % (q - 1), pow(q, -1, p))))
    rsa_oid = b'\x30\x0d\x06\x09\x2a\x86\x48\x86\xf7\x0d\x01\x01\x01\x05\x00'
    pkcs8 = _der_tlv(0x30, _der_int(0) + rsa_oid + _der_tlv(0x04, pkcs1))
    b64 = base64.b64encode(pkcs8).decode('ascii')
    lines = [b64[i:i + 64] for i in range(0, len(b64), 64)]
    hdr = '-----BEGIN ' + 'PRIVATE KEY-----'
    ftr = '-----END ' + 'PRIVATE KEY-----'
    pem = '\n'.join([hdr, *lines, ftr, ''])
    return pem, (n, e)

SHA256_DER_PREFIX = bytes.fromhex('3031300d060960864801650304020105000420')

def verify_rs256(pub, message, signature):
    n, e = pub
    k = (n.bit_length() + 7) // 8
    if len(signature) != k:
        return False
    em = pow(int.from_bytes(signature, 'big'), e, n).to_bytes(k, 'big')
    t = SHA256_DER_PREFIX + hashlib.sha256(message).digest()
    ps_len = k - len(t) - 3
    return ps_len >= 8 and em == b'\x00\x01' + (b'\xff' * ps_len) + b'\x00' + t

def b64url_decode(segment):
    pad = '=' * (-len(segment) % 4)
    return base64.urlsafe_b64decode(segment + pad)

def parse_multipart_related(content_type, body):
    boundary = None
    for part in content_type.split(';'):
        part = part.strip()
        if part.lower().startswith('boundary='):
            boundary = part.split('=', 1)[1].strip().strip('"').encode('latin-1')
            break
    if not boundary:
        return None, None
    parts = []
    for chunk in body.split(b'--' + boundary)[1:]:
        if chunk.startswith(b'--'):
            break
        if chunk.startswith(b'\r\n'):
            chunk = chunk[2:]
        if chunk.endswith(b'\r\n'):
            chunk = chunk[:-2]
        _, sep, data = chunk.partition(b'\r\n\r\n')
        if sep:
            parts.append(data)
    if len(parts) < 2:
        return None, None
    return json.loads(parts[0].decode('utf-8')), parts[1]

class Server(ThreadingHTTPServer):
    daemon_threads = True
    def __init__(self, root):
        super().__init__(('127.0.0.1', 0), Handler)
        self.root = Path(root)
        self.lock = threading.RLock()
        self.objects = {}
        self.sessions = set()
        self.tokens = set()
        self.events = []
        self.gen = 100
        priv_pem, self.pub_path = generate_rsa(self.root, 'sa')
        _, self.other_pub_path = generate_rsa(self.root, 'other')
        sa = {
            'type': 'service_account',
            'project_id': 'synthetic-project',
            'private_key_id': 'synthetic-key-1',
            'private_key': priv_pem,
            'client_email': CLIENT_EMAIL,
            'client_id': '100000000000000000001',
            'token_uri': 'http://127.0.0.1:%d/oauth/token' % self.server_port,
        }
        sa_path = self.root / 'service-account.json'
        with os.fdopen(os.open(sa_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w') as f:
            json.dump(sa, f)
    def control(self):
        return json.loads((self.root / 'control.json').read_text())

class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    timeout = 120
    def log_message(self, *args):
        pass
    def reply(self, status, body=b'', kind='application/json', **headers):
        self.send_response(status)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(body)))
        for k, v in headers.items():
            self.send_header(k.replace('_', '-'), v)
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)
    def authorized(self):
        auth = self.headers.get('Authorization', '')
        return auth.startswith('Bearer ') and auth[7:] in self.server.tokens
    def obj_json(self, obj):
        return {
            'name': obj['name'],
            'bucket': obj['bucket'],
            'generation': obj['generation'],
            'metageneration': obj['metageneration'],
            'etag': obj['etag'],
            'size': str(len(obj['data'])),
            'md5Hash': base64.b64encode(hashlib.md5(obj['data']).digest()).decode('ascii'),
            'contentType': obj['contentType'],
            'storageClass': obj.get('storageClass', 'STANDARD'),
            'metadata': obj.get('metadata', {}),
        }
    def verify_v4(self, raw_path, raw_query):
        pairs = [item.partition('=')[::2] for item in raw_query.split('&') if '=' in item]
        params = dict(pairs)
        sig_hex = params.get('X-Goog-Signature', '')
        if not sig_hex or params.get('X-Goog-Algorithm') != 'GOOG4-RSA-SHA256':
            return False
        try:
            sig = bytes.fromhex(sig_hex)
        except ValueError:
            return False
        canonical_query = '&'.join(f'{k}={v}' for k, v in sorted(pairs) if k != 'X-Goog-Signature')
        host = self.headers.get('Host', '').lower()
        canonical_request = f'GET\n{raw_path}\n{canonical_query}\nhost:{host}\n\nhost\nUNSIGNED-PAYLOAD'
        cred = unquote(params.get('X-Goog-Credential', ''))
        if '/' not in cred:
            return False
        scope = cred.split('/', 1)[1]
        date = unquote(params.get('X-Goog-Date', ''))
        string_to_sign = f'GOOG4-RSA-SHA256\n{date}\n{scope}\n{hashlib.sha256(canonical_request.encode()).hexdigest()}'
        pub = self.server.other_pub_path if self.server.control().get('wrongSignKey') else self.server.pub_path
        return verify_rs256(pub, string_to_sign.encode('utf-8'), sig)
    def handle_all(self):
        raw_path, _, raw_query = self.path.partition('?')
        query = parse_qs(raw_query)
        length = int(self.headers.get('Content-Length', '0'))
        body = self.rfile.read(length) if length > 0 else b''
        with self.server.lock:
            if raw_path == '/__state' and self.command == 'GET':
                objects = {
                    f'{b}/{k}': {'bucket': b, 'name': k, 'sha256': hashlib.sha256(o['data']).hexdigest(),
                                 'size': len(o['data']), 'storageClass': o.get('storageClass', 'STANDARD')}
                    for (b, k), o in self.server.objects.items()
                }
                return self.reply(200, json.dumps({'events': self.server.events, 'objects': objects}).encode())
            if raw_path == '/oauth/token' and self.command == 'POST':
                form = parse_qs(body.decode('utf-8', 'replace'))
                assertion = (form.get('assertion') or [''])[0]
                parts = assertion.split('.')
                ok = False
                if len(parts) == 3:
                    try:
                        hdr = json.loads(b64url_decode(parts[0]).decode())
                        claims = json.loads(b64url_decode(parts[1]).decode())
                        sig = b64url_decode(parts[2])
                        ok = (hdr.get('alg') == 'RS256' and claims.get('iss') == CLIENT_EMAIL
                              and verify_rs256(self.server.pub_path, (parts[0] + '.' + parts[1]).encode('ascii'), sig))
                    except Exception:
                        ok = False
                self.server.events.append({'method': 'TOKEN', 'ok': ok})
                if not ok:
                    return self.reply(401, json.dumps({'error': 'invalid_grant'}).encode())
                token = secrets.token_hex(16)
                self.server.tokens.add(token)
                return self.reply(200, json.dumps({'access_token': token, 'token_type': 'Bearer', 'expires_in': 3600}).encode())
            # Object metadata & conditional delete: /storage/v1/b/<bucket>/o/<encoded_name>
            if raw_path.startswith('/storage/v1/b/'):
                if not self.authorized():
                    return self.reply(401, json.dumps({'error': {'code': 401, 'message': 'unauthorized'}}).encode())
                rest = raw_path[len('/storage/v1/b/'):]
                bucket_enc, sep, tail = rest.partition('/o/')
                if not sep:
                    return self.reply(404, json.dumps({'error': {'code': 404, 'message': 'not found'}}).encode())
                bucket, name = unquote(bucket_enc), unquote(tail)
                obj = self.server.objects.get((bucket, name))
                if self.command == 'GET':
                    gen = (query.get('generation') or [''])[0]
                    if not obj or (gen and obj['generation'] != gen):
                        return self.reply(404, json.dumps({'error': {'code': 404, 'message': 'No such object', 'errors': [{'reason': 'notFound'}]}}).encode())
                    return self.reply(200, json.dumps(self.obj_json(obj)).encode())
                if self.command == 'DELETE':
                    if not obj:
                        return self.reply(404, json.dumps({'error': {'code': 404, 'message': 'No such object'}}).encode())
                    if_gen = (query.get('ifGenerationMatch') or [''])[0]
                    if if_gen and obj['generation'] != if_gen:
                        return self.reply(412, json.dumps({'error': {'code': 412, 'message': 'conditionNotMet'}}).encode())
                    del self.server.objects[(bucket, name)]
                    self.server.events.append({'method': 'DELETE', 'bucket': bucket, 'name': name})
                    return self.reply(204, b'', 'text/plain')
                return self.reply(405)
            # Upload endpoint: /upload/storage/v1/b/<bucket>/o
            if raw_path.startswith('/upload/storage/v1/b/'):
                if not self.authorized():
                    return self.reply(401, json.dumps({'error': {'code': 401, 'message': 'unauthorized'}}).encode())
                rest = raw_path[len('/upload/storage/v1/b/'):]
                bucket_enc, sep, tail = rest.partition('/o')
                if not sep or tail:
                    return self.reply(404)
                bucket = unquote(bucket_enc)
                upload_type = (query.get('uploadType') or [''])[0]
                if self.command == 'DELETE' and upload_type == 'resumable':
                    uid = (query.get('upload_id') or [''])[0]
                    self.server.sessions.discard(uid)
                    self.server.events.append({'method': 'RESUMABLE_ABORT', 'bucket': bucket})
                    return self.reply(499, b'', 'text/plain')
                if self.command == 'POST' and upload_type == 'resumable':
                    uid = secrets.token_hex(8)
                    self.server.sessions.add(uid)
                    loc = 'http://127.0.0.1:%d/upload/storage/v1/b/%s/o?uploadType=resumable&upload_id=%s' % (
                        self.server.server_port, bucket_enc, uid)
                    self.server.events.append({'method': 'RESUMABLE_START', 'bucket': bucket})
                    return self.reply(200, b'', 'text/plain', Location=loc)
                if self.command == 'POST' and upload_type == 'multipart':
                    meta, data = parse_multipart_related(self.headers.get('Content-Type', ''), body)
                    if meta is None or data is None:
                        return self.reply(400, json.dumps({'error': {'code': 400, 'message': 'invalid multipart'}}).encode())
                    name = meta.get('name', '')
                    if (query.get('ifGenerationMatch') or [''])[0] == '0' and (bucket, name) in self.server.objects:
                        return self.reply(412, json.dumps({'error': {'code': 412, 'message': 'conditionNotMet'}}).encode())
                    self.server.gen += 1
                    obj = {
                        'bucket': bucket,
                        'name': name,
                        'data': data,
                        'generation': str(self.server.gen),
                        'metageneration': '1',
                        'etag': 'etag-%d' % self.server.gen,
                        'contentType': meta.get('contentType', 'application/octet-stream'),
                        'storageClass': meta.get('storageClass', 'STANDARD'),
                        'metadata': meta.get('metadata', {}),
                    }
                    self.server.objects[(bucket, name)] = obj
                    self.server.events.append({
                        'method': 'UPLOAD', 'bucket': bucket, 'name': name,
                        'sha256': hashlib.sha256(data).hexdigest(), 'size': len(data),
                        'storageClass': obj['storageClass'],
                    })
                    return self.reply(200, json.dumps(self.obj_json(obj)).encode())
                return self.reply(400)
            # Object download: /<bucket>/<object_path>
            if self.command in ('GET', 'HEAD'):
                trimmed = raw_path.lstrip('/')
                bucket_enc, sep, key_enc = trimmed.partition('/')
                if not sep:
                    return self.reply(404, b'not found', 'text/plain')
                bucket, name = unquote(bucket_enc), unquote(key_enc)
                obj = self.server.objects.get((bucket, name))
                signed = 'X-Goog-Signature' in raw_query
                v4_ok = self.verify_v4(raw_path, raw_query) if signed else False
                require_signed = bool(self.server.control().get('requireSigned'))
                self.server.events.append({'method': 'DOWNLOAD', 'bucket': bucket, 'name': name,
                                           'signed': signed, 'v4_ok': v4_ok, 'found': obj is not None})
                if signed and not v4_ok:
                    return self.reply(403, b'signature mismatch', 'text/plain')
                if not signed and require_signed:
                    return self.reply(403, b'signed url required', 'text/plain')
                if not obj:
                    return self.reply(404, b'not found', 'text/plain')
                return self.reply(200, obj['data'], obj['contentType'])
            return self.reply(405)
    do_GET = do_HEAD = do_POST = do_PUT = do_DELETE = handle_all

server = Server(sys.argv[1])
_port_tmp = Path(sys.argv[1]) / 'port.tmp'
_port_tmp.write_text(str(server.server_port))
os.replace(_port_tmp, Path(sys.argv[1]) / 'port')
server.serve_forever()
'''


@contextmanager
def _controls(ctx, **aliases):
    """Register AT-SPI control aliases on Qt 6.4 desktops (where objectName is omitted) without altering Wayland profiles."""
    has_fg = bool(ctx.profile.get('settings', {}).get('foreground_script'))
    if not has_fg and not allow_missing_object_names(ctx):
        yield
        return
    saved = []
    top = ctx.profile.setdefault('live_controls', {})
    saved.append((top, dict(top)))
    for key, spec in aliases.items():
        if 'label' in spec:
            accessible_name = spec.get('accessible_name') or spec['label']
            top[key] = {'name': accessible_name, 'role': spec['role']}
        else:
            top[key] = dict(spec)
    if has_fg:
        settings_live = ctx.profile.setdefault('settings', {}).setdefault('live_controls', {})
        saved.append((settings_live, dict(settings_live)))
        for key, spec in aliases.items():
            settings_live[key] = {k: v for k, v in spec.items() if k != 'accessible_name'}
    try:
        yield
    finally:
        for place, previous in saved:
            place.clear()
            place.update(previous)


@contextmanager
def _windows(ctx, **specs):
    """Temporarily add or override modal window descriptors for file or import dialogs."""
    windows = ctx.profile.setdefault('windows', {})
    titles = ctx.profile.setdefault('window_titles', {})
    old_windows, old_titles = dict(windows), dict(titles)
    try:
        for key, spec in specs.items():
            windows[key] = dict(spec)
            if 'title' in spec:
                titles[key] = spec['title']
        yield
    finally:
        windows.clear()
        windows.update(old_windows)
        titles.clear()
        titles.update(old_titles)


def _start_server(ctx, name, source, extra=None):
    """Launch a disposable local 127.0.0.1 HTTP server inside the fixture scope."""
    scope = ctx._fixture_manager.scope
    scope.initialize()
    root = scope.root + '/' + name
    scope.python(
        'import os\nfrom pathlib import Path\n'
        'Path(ROOT).mkdir(mode=0o700, parents=True, exist_ok=True)\n'
        'Path(ROOT, "control.json").write_text("{}")\n'.replace('ROOT', repr(root)))
    if extra:
        extra(scope, root)
    scope.write(root + '/server.py', source.encode('utf-8'))
    scope.launch(['sh', '-c', 'python3 -u ' + shlex.quote(root + '/server.py') + ' ' + shlex.quote(root)
                  + ' 2>' + shlex.quote(root + '/err.txt')], name=name)

    def read_port():
        reply = ctx.shell('cat ' + shlex.quote(root + '/port') + ' 2>/dev/null')
        return int(reply['stdout'].strip()) if reply['returncode'] == 0 and reply['stdout'].strip().isdigit() else None

    try:
        port = ctx.wait(read_port, 'local loopback server ' + name + ' listens', timeout=40)
    except Exception:
        err = ctx.shell('cat ' + shlex.quote(root + '/err.txt') + ' 2>/dev/null')['stdout'].strip()
        if err:
            ctx.note(name + ' stderr: ' + err[-500:])
        raise
    endpoint = 'http://127.0.0.1:%d' % port

    def set_control(**values):
        scope.python('''import json, os, tempfile
from pathlib import Path
p = Path(ROOT) / 'control.json'
fd, tmp = tempfile.mkstemp(dir=p.parent, prefix='.ctl-')
with os.fdopen(fd, 'w') as f:
    json.dump(VALUES, f)
os.replace(tmp, p)
'''.replace('ROOT', repr(root)).replace('VALUES', repr(values)))

    def get_state():
        return json.loads(_script(ctx, STATE, endpoint))

    return SimpleNamespace(root=root, port=port, endpoint=endpoint, control=set_control, state=get_state)


def _open_profiles(ctx, profiles, *, select=0):
    """Patch Destinations to PROFILES, show the Destinations view, and select one row."""
    page._patch(ctx, {'profiles': profiles})
    _saved(ctx, lambda doc: doc['profiles'] == profiles, 'loopback destination profiles saved')
    ctx.view('ui.show', {'view': 'destinations'})
    labels = [p['label'] for p in profiles]
    ctx.wait(lambda: [row['name'].split('\n')[0] for row in page._rows(ctx)] == labels, 'the list shows the loopback destinations')
    page._selected(ctx, select)
    ctx.uploads = 0


def _by(ctx, right, seconds):
    """Wait for RIGHT, failing quickly while a red run has broken it on purpose."""
    until = time.monotonic() + (3 if getattr(ctx, 'broken', False) else seconds)
    while not (there := right()) and time.monotonic() < until:
        time.sleep(.3)
    return bool(there)


def _test_ended(ctx):
    """Wait until put.gd's connection test is over: its button can be pressed again.

    Test upload and link sends two files, first a test file and then a page that shows whether encrypted links work here.
    The rail can say Connected, and the first file can be gone again, while the second one is still on the server."""
    known = ctx.profile.get('live_controls', {}).get('testDestination') or {}
    names = {known.get('name') or 'Test upload and link', 'Test upload and link', 'Test connection'}

    def ready():
        rows = [row for name in names for row in ctx.accessible({'owned': True, 'role': 'push button', 'name': name})]
        return bool(rows) and all(row['enabled'] for row in rows)
    ctx.wait(ready, 'the connection test ends', timeout=90)


def _click_beside_label(ctx, label, role, *, name=None, dy=40):
    """Scroll Destinations until the unique control with ROLE beside LABEL is inside the window, then click it."""
    for attempt in range(16):
        box = ctx.geometry('destinations')
        base = {'owned': True, 'visible': True, 'showing': True, 'pid': box['pid']}
        labels = [n for n in ctx.accessible({**base, 'role': 'label', 'name': label}) if n.get('rect') and min(n['rect'][2:]) > 0]
        query = {**base, 'role': role}
        if name is not None:
            query['name'] = name
        controls = [n for n in ctx.accessible(query) if n.get('rect') and min(n['rect'][2:]) > 0 and n.get('enabled') is not False]
        matches = []
        for lbl in labels:
            lx, ly, _, lh = lbl['rect']
            lcy = ly + lh / 2
            for ctl in controls:
                cx, cy, _, ch = ctl['rect']
                if cx >= lx and abs((cy + ch / 2) - lcy) <= dy and box['y'] + 48 <= cy and cy + ch <= box['y'] + box['height'] - 16:
                    matches.append(ctl)
        if len(matches) == 1:
            point = history._node_point(ctx, box, matches[0])
            ctx.focus('destinations', raise_window=False)
            ctx.click_at(*point, head=box.get('head', 0))
            return
        page._wheel(ctx, 40 if attempt == 0 else -4)
    ctx.blocked('Destination control beside %r remains outside its live viewport' % label)


def _click_test(ctx):
    if allow_missing_object_names(ctx):
        known = (ctx.profile.get('live_controls') or {}).get('testDestination') or {}
        _click_beside_label(ctx, 'Connection test', 'push button', name=known.get('name') or 'Test upload and link')
        return
    _click(ctx, 'testDestination')


def _choose_labeled(ctx, control, index, label):
    if allow_missing_object_names(ctx):
        _click_beside_label(ctx, label, 'combo box')
        ctx.keys('Esc', 'Alt+Down', 'Home', *(['Down'] * index), 'Return', 'Tab')
        return
    _choose(ctx, control, index)


def _connected(ctx, label):
    """Press Test connection / Test upload and link and wait until the test is over and the rail says Connected."""
    _click_test(ctx)
    time.sleep(1)       # the button goes grey as the test starts
    _test_ended(ctx)
    ctx.wait(lambda: len(ctx.accessible({'owned': True, 'role': 'list item', 'name': label + '\nConnected',
                                         'visible': True, 'showing': True})) == 1,
             'the list says Connected', timeout=45)


def _read_secret_field(ctx, path, key):
    """Read a synthetic secret generated on the target into memory only, marked sensitive so it never enters logs."""
    script = """import json, os, stat
from pathlib import Path
p = Path(PATH)
s = p.lstat()
assert p.resolve() == p and stat.S_ISREG(s.st_mode) and s.st_uid == os.getuid() and not s.st_mode & 0o077
print(json.dumps({'secret': json.loads(p.read_text())[KEY]}))
""".replace('PATH', repr(path)).replace('KEY', repr(key))
    reply = ctx.shell("python3 - <<'SD_SYNTHETIC_SECRET'\n" + script + "\nSD_SYNTHETIC_SECRET\n")
    ctx.expect(reply['returncode'] == 0, 'synthetic secret generated on target is readable')
    return ctx.sensitive(json.loads(reply['stdout'])['secret'])


def _edit_secret(ctx, control, value):
    """Type a synthetic secret into a password field without writing it to config or logs."""
    if ctx.profile.get('session') == 'wayland':
        from .settings_input import field_click
        field_click(ctx, control)
    else:
        _click(ctx, control)
        ctx.expect(page._state(ctx, control, 'focused') is True, 'the secret field has focus')
    ctx.keys('Ctrl+A')
    ctx.type_text(value)
    ctx.keys('Tab')


def _typed(ctx, control, key, text):
    _edit(ctx, control, text)
    _saved(ctx, lambda doc: doc['profiles'][0]['settings'][key] == text, key + ' is saved as typed')


def _try_upload(ctx, identity, path):
    """Upload PATH to IDENTITY, returning refusal details cleanly instead of aborting on refusal."""
    ctx.wait(lambda: settings.call(ctx, 'ui.snapshot').get('operationsReady'), 'put.gd is ready for uploads')
    payload = json.dumps({'paths': [path], 'profileId': identity})
    deadline = time.monotonic() + 15
    envelope = None
    while True:
        reply = ctx.cli('upload.files', payload)
        envelope = json.loads(reply['stdout'].strip().splitlines()[-1])
        if envelope.get('ok'):
            break
        code = (envelope.get('error') or {}).get('code')
        if code == 'initializing' and time.monotonic() < deadline:
            time.sleep(.3)
            continue
        return {'ok': False, 'refused': True, 'code': code, 'state': 'refused', 'item': None}
    done = _finished(ctx, envelope['result']['operationId'], state=None)
    item = (done.get('items') or [None])[0]
    return {'ok': done['state'] == 'completed', 'refused': False, 'code': None, 'state': done['state'], 'item': item}


def _new_file(ctx, ext='png'):
    """Create a fresh synthetic file on the target and return (path, sha256)."""
    ctx.uploads = getattr(ctx, 'uploads', 0) + 1
    key = 'up%d__%s' % (ctx.uploads, ext)
    path, = _files(ctx, 'up%d' % ctx.uploads, **{key: ctx.uploads + 7})
    digest = _digests(ctx, [path])[0][path]
    return path, digest


def _opened(ctx, url):
    """Fetch URL on the target and return {'status': int, 'sha256': str | None}."""
    return json.loads(_script(ctx, OPENED, url))


def _pick_fallback_file(ctx, path, title, inspect=None):
    """Choose PATH in put.gd's fallback Qt file dialog with real pointer and keyboard input."""
    pattern = '^' + re.escape(title) + '$'
    existing = deepcopy(ctx.profile.get('windows', {}).get('putgdFileDialog') or {
        'accessible': {'role': 'dialog', 'application': 'putgd*'},
    })
    existing['title'] = pattern
    with _windows(ctx, putgdFileDialog=existing):
        if inspect:
            dialogs._ready(ctx, inspect, 'fallback', 'open')
        else:
            def ready():
                try:
                    return ctx.geometry('putgdFileDialog')
                except RecipeBlocked:
                    return None
            ctx.wait(ready, 'fallback file dialog is open: ' + title, timeout=20)
        ctx.focus('putgdFileDialog', raise_window=False)
        history._click_window_node(ctx, 'putgdFileDialog', {'name': 'File name:', 'role': 'text'})
        ctx.keys('Ctrl+A')
        by_pixels = (ctx.profile.get('compositor') or {}).get('kind') == 'toplevel-pixels'
        enter_text(ctx, '"' + path + '"' if by_pixels else path)
        ctx.frame('file-dialog-entered')
        ctx.keys('Return')
        if inspect:
            ctx.wait(lambda: not inspect()['open'], 'fallback file dialog closes', timeout=20)
        else:
            ctx.wait(lambda: not ctx.windows({'title': pattern}), 'fallback file dialog closes', timeout=20)


CUSTOM_EMPTY = {
    'accepts': ['image', 'text', 'file'],
    'allowInsecureHttp': False,
    'arguments': [],
    'body': 'multipart',
    'connectTimeoutMs': 5000,
    'data': '',
    'dataSecret': False,
    'deletionUrl': '',
    'errorMessage': '',
    'fileFormName': 'file',
    'headers': [],
    'parameters': [],
    'requestMethod': 'POST',
    'requestTimeoutMs': 60000,
    'requestUrl': '',
    'responseUrl': '',
    'secrets': [],
    'thumbnailUrl': '',
}


@recipe('destinations.custom-sxcu', needs=('file-dialog-fallback',), destinations=('local',), timeout=420, red=in_turn.red)
@in_turn.check
@page._failure_frame
def custom_sxcu(ctx):
    """Import a synthetic .sxcu file pointing at a local loopback HTTP server through the real file chooser, store its secret token,
    verify Test upload and link cleans up, and upload a synthetic file checking exact headers, form fields, bytes and returned link."""
    dialogs._backend(ctx, 'fallback')
    page._open(ctx)
    server = _start_server(ctx, 'custom-sxcu', HTTP_SERVER)
    # Generate the synthetic token and write the .sxcu file strictly on the target (never logged).
    sxcu_path = server.root + '/loopback-uploader.sxcu'
    ctx._fixture_manager.scope.python('''import json, os, secrets
from pathlib import Path
root, endpoint, sxcu_path = Path(ROOT), ENDPOINT, Path(SXCU)
token = 'synth-sxcu-' + secrets.token_hex(12)
with os.fdopen(os.open(root / 'expected-token.json', os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w') as f:
    json.dump({'header': 'X-Upload-Token', 'token': token, 'fields': {'channel': 'surface-sxcu'}}, f)
sxcu = {
    'Version': '15.0.0',
    'Name': 'Synthetic Loopback Uploader',
    'DestinationType': 'ImageUploader, TextUploader, FileUploader',
    'RequestMethod': 'POST',
    'RequestURL': endpoint + '/upload',
    'Headers': {'X-Upload-Token': token},
    'Body': 'MultipartFormData',
    'Arguments': {'channel': 'surface-sxcu'},
    'FileFormName': 'asset',
    'URL': '{json:data.url}',
    'DeletionURL': '{json:data.delete_url}',
}
with os.fdopen(os.open(sxcu_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w') as f:
    json.dump(sxcu, f, indent=2)
'''.replace('ROOT', repr(server.root)).replace('ENDPOINT', repr(server.endpoint)).replace('SXCU', repr(sxcu_path)))

    label = 'Custom SXCU here'
    profile = {'id': 'surface-destination-1', 'label': label, 'provider': 'custom-http',
               'credentials': {'mode': 'session', 'reference': None}, 'settings': deepcopy(CUSTOM_EMPTY)}
    _open_profiles(ctx, [profile])
    identity = profile['id']
    aliases = {
        'importSxcu': {'name': 'Import .sxcu\u2026', 'role': 'push button'},
        'uploaderUrl': {'name': 'Request URL', 'role': 'text'},
        'uploaderFileFormName': {'name': 'File form name', 'role': 'text'},
        'uploaderResponseUrl': {'name': 'URL', 'role': 'text'},
        'uploaderDeletionUrl': {'name': 'Deletion URL', 'role': 'text'},
    }
    import_window = {
        'title': '^Import a ShareX custom uploader \u2014 put\\.gd$',
        'accessible': {'role': 'dialog', 'application': 'putgd*', 'name': 'Import a ShareX custom uploader \u2014 put.gd'},
    }

    with _controls(ctx, **aliases), _windows(ctx, importSxcuDialog=import_window):
        def do_import():
            _click(ctx, 'importSxcu')
            page._question(ctx, 'importSxcuDialog')
            ctx.frame('sxcu-dialog', window='importSxcuDialog')
            history._click_window_node(ctx, 'importSxcuDialog', {'name': 'Choose file\u2026', 'role': 'push button'})
            _pick_fallback_file(ctx, sxcu_path, 'Choose a ShareX custom uploader file \u2014 put.gd')
            ctx.focus('destinations')

        imported_shows = 'importing the .sxcu file fills Request URL, File form name, Response URL, Deletion URL and marks secrets without saving them to config'

        def check_imported():
            def matches():
                s = settings.get(ctx)['document']['profiles'][0]['settings']
                return (s.get('requestUrl') == server.endpoint + '/upload'
                        and s.get('fileFormName') == 'asset'
                        and s.get('responseUrl') == '{json:data.url}'
                        and s.get('deletionUrl') == '{json:data.delete_url}'
                        and s.get('headers') == [{'name': 'X-Upload-Token', 'secret': True}]
                        and s.get('arguments') == [{'name': 'channel', 'secret': True}])
            ok = _by(ctx, matches, 20)
            s = settings.get(ctx)['document']['profiles'][0]['settings']
            in_turn.found(ctx, request_url_matches=s.get('requestUrl') == server.endpoint + '/upload',
                          file_form_name=s.get('fileFormName'), response_url=s.get('responseUrl'),
                          deletion_url=s.get('deletionUrl'), secret_rows_only=all(
                              'value' not in r for r in s.get('headers', []) + s.get('arguments', [])))
            ctx.expect(ok, imported_shows)

        in_turn.act(ctx, do_import, check_imported, shows=imported_shows)
        _saved(ctx, lambda doc: doc['profiles'][0]['settings']['requestUrl'] == server.endpoint + '/upload',
               'imported .sxcu settings persisted to disk without secrets')
        _frame(ctx, 'imported')

        def store():
            _click(ctx, 'storeCredentials')
            ctx.wait(lambda: (h := page._hint(ctx, identity)).get('available') and not h.get('missingValues'),
                     'put.gd stored the imported secrets')

        uploaded_shows = 'after storing the imported secrets, the upload sends the exact token, form field and file bytes and its link opens the file'

        def check_upload():
            before = len(server.state()['events'])
            path, digest = _new_file(ctx, 'png')
            res = _try_upload(ctx, identity, path)
            posts = [e for e in server.state()['events'][before:] if e['method'] == 'POST']
            item = res['item'] or {}
            link = item.get('link') or ''
            fetched = _opened(ctx, link) if link else {'status': 0, 'sha256': None}
            asset = (posts[-1]['files'].get('asset') or {}) if posts else {}
            ok = (res['ok'] and len(posts) == 1 and posts[0]['token_ok']
                  and posts[0]['secret_fields_ok'] == {'channel': True}
                  and asset.get('sha256') == digest
                  and fetched['status'] == 200 and fetched['sha256'] == digest)
            in_turn.found(ctx, upload_ok=res['ok'], server_posts=len(posts),
                          token_ok=posts[-1]['token_ok'] if posts else False,
                          form_field_ok=(posts[-1]['secret_fields_ok'].get('channel') if posts else False),
                          file_bytes_match=asset.get('sha256') == digest,
                          link_opens_exact_file=fetched['status'] == 200 and fetched['sha256'] == digest)
            ctx.expect(ok, uploaded_shows)

        in_turn.act(ctx, store, check_upload, shows=uploaded_shows)

        before_test = len(server.state()['events'])
        _connected(ctx, label)
        test_events = server.state()['events'][before_test:]
        ctx.expect(any(e['method'] == 'POST' and e['token_ok'] for e in test_events)
                   and any(e['method'] == 'GET' and e['path'].startswith('/delete/') and e.get('deleted') for e in test_events),
                   'Test upload and link uploaded, fetched and deleted the synthetic test file')

        # Break responseUrl behind the page so no valid link is extracted.
        bad_profiles = deepcopy(settings.get(ctx)['document']['profiles'])
        bad_profiles[0]['settings']['responseUrl'] = '{json:missing.field}'
        in_turn.setting(ctx, {'profiles': bad_profiles}, check_upload, shows=uploaded_shows)
        _frame(ctx, 'after')
    in_turn.end(ctx)


@recipe('destinations.custom-manual', destinations=('local',), timeout=540, red=in_turn.red)
@in_turn.check
@page._failure_frame
def custom_manual(ctx):
    """Configure a Custom uploader by hand: Request URL, File form name, secret Header, URL parameter, Form field, Response URL and Deletion URL."""
    page._open(ctx)
    server = _start_server(ctx, 'custom-manual', HTTP_SERVER)
    token_file = server.root + '/expected-token.json'
    ctx._fixture_manager.scope.python('''import json, os, secrets
from pathlib import Path
token = 'synth-manual-' + secrets.token_hex(12)
with os.fdopen(os.open(Path(PATH), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w') as f:
    json.dump({'header': 'X-Custom-Auth', 'token': token, 'fields': {}}, f)
'''.replace('PATH', repr(token_file)))
    token = _read_secret_field(ctx, token_file, 'token')

    label = 'Custom manual here'
    profile = {'id': 'surface-destination-1', 'label': label, 'provider': 'custom-http',
               'credentials': {'mode': 'session', 'reference': None}, 'settings': deepcopy(CUSTOM_EMPTY)}
    _open_profiles(ctx, [profile])
    identity = profile['id']
    aliases = {
        'uploaderUrl': {'name': 'Request URL', 'role': 'text'},
        'uploaderFileFormName': {'name': 'File form name', 'role': 'text'},
        'uploaderAddHeader': {'name': 'Add header', 'role': 'push button'},
        'uploaderHeaderName0': {'name': 'Header name', 'role': 'text'},
        'uploaderHeaderValue0': {'name': 'Value of header X-Custom-Auth', 'role': 'password text'},
        'uploaderAddParameter': {'name': 'Add parameter', 'role': 'push button'},
        'uploaderParameterName0': {'name': 'Parameter name', 'role': 'text'},
        'uploaderParameterSecret0': {'name': 'Keep parameter source secret', 'role': 'check box'},
        'uploaderParameterValue0': {'name': 'Value of parameter source', 'role': 'text'},
        'uploaderAddField': {'name': 'Add field', 'role': 'push button'},
        'uploaderFieldName0': {'name': 'Field name', 'role': 'text'},
        'uploaderFieldSecret0': {'name': 'Keep field album_tag secret', 'role': 'check box'},
        'uploaderFieldValue0': {'name': 'Value of field album_tag', 'role': 'text'},
        'uploaderResponseUrl': {'name': 'URL', 'role': 'text'},
        'uploaderDeletionUrl': {'name': 'Deletion URL', 'role': 'text'},
    }

    with _controls(ctx, **aliases):
        _typed(ctx, 'uploaderUrl', 'requestUrl', server.endpoint + '/upload')
        _typed(ctx, 'uploaderFileFormName', 'fileFormName', 'media')

        _click(ctx, 'uploaderAddHeader')
        _edit(ctx, 'uploaderHeaderName0', 'X-Custom-Auth')
        _saved(ctx, lambda doc: doc['profiles'][0]['settings']['headers'] == [{'name': 'X-Custom-Auth', 'secret': True}],
               'custom header row is saved as secret')
        _edit_secret(ctx, 'uploaderHeaderValue0', token)

        _click(ctx, 'uploaderAddParameter')
        _edit(ctx, 'uploaderParameterName0', 'source')
        _click(ctx, 'uploaderParameterSecret0')
        _edit(ctx, 'uploaderParameterValue0', 'manual-ui')
        _saved(ctx, lambda doc: doc['profiles'][0]['settings']['parameters'] == [{'name': 'source', 'secret': False, 'value': 'manual-ui'}],
               'custom URL parameter is saved')

        _click(ctx, 'uploaderAddField')
        _edit(ctx, 'uploaderFieldName0', 'album_tag')
        _click(ctx, 'uploaderFieldSecret0')
        _edit(ctx, 'uploaderFieldValue0', 'surface-tag')
        _saved(ctx, lambda doc: doc['profiles'][0]['settings']['arguments'] == [{'name': 'album_tag', 'secret': False, 'value': 'surface-tag'}],
               'custom form field is saved')

        _typed(ctx, 'uploaderResponseUrl', 'responseUrl', '{json:result.link}')
        _typed(ctx, 'uploaderDeletionUrl', 'deletionUrl', '{json:result.delete}')
        _frame(ctx, 'configured')

        def store():
            _click(ctx, 'storeCredentials')
            ctx.wait(lambda: (h := page._hint(ctx, identity)).get('available') and not h.get('missingValues'),
                     'put.gd stored the custom header token')

        sends_all = 'the upload sends the secret header, URL parameter, form field and file bytes and its link opens the file'

        def check_upload():
            before = len(server.state()['events'])
            path, digest = _new_file(ctx, 'png')
            res = _try_upload(ctx, identity, path)
            posts = [e for e in server.state()['events'][before:] if e['method'] == 'POST']
            item = res['item'] or {}
            link = item.get('link') or ''
            fetched = _opened(ctx, link) if link else {'status': 0, 'sha256': None}
            media = (posts[-1]['files'].get('media') or {}) if posts else {}
            ok = (res['ok'] and len(posts) == 1 and posts[0]['token_ok']
                  and posts[0]['query'].get('source') == 'manual-ui'
                  and posts[0]['fields'].get('album_tag') == 'surface-tag'
                  and media.get('sha256') == digest
                  and fetched['status'] == 200 and fetched['sha256'] == digest)
            in_turn.found(ctx, upload_ok=res['ok'], token_ok=posts[-1]['token_ok'] if posts else False,
                          query_param_ok=(posts[-1]['query'].get('source') == 'manual-ui') if posts else False,
                          form_field_ok=(posts[-1]['fields'].get('album_tag') == 'surface-tag') if posts else False,
                          media_bytes_match=media.get('sha256') == digest,
                          link_opens_exact_file=fetched['status'] == 200 and fetched['sha256'] == digest)
            ctx.expect(ok, sends_all)

        in_turn.act(ctx, store, check_upload, shows=sends_all)

        # Break URL parameters, then form fields behind the page.
        for key in ('parameters', 'arguments'):
            broken = deepcopy(settings.get(ctx)['document']['profiles'])
            broken[0]['settings'][key] = []
            in_turn.setting(ctx, {'profiles': broken}, check_upload, shows=sends_all)

        # Verify Test upload and link exercises the Deletion URL and actually deletes the test upload.
        deletes_test = 'Test upload and link calls the Deletion URL and removes the test file on the server'

        def check_test_cleanup():
            before_files = set(server.state()['files'])
            before_events = len(server.state()['events'])
            _click_test(ctx)
            ctx.wait(lambda: any(e['method'] == 'POST' and e['token_ok'] for e in server.state()['events'][before_events:])
                     and any(e['method'] == 'GET' and e['path'].startswith('/files/') for e in server.state()['events'][before_events:]),
                     'Test upload and link uploads and fetches a synthetic test file', timeout=45)
            deleted = _by(ctx, lambda: any(e['method'] == 'GET' and e['path'].startswith('/delete/') and e.get('deleted')
                                           for e in server.state()['events'][before_events:]), 15)
            _test_ended(ctx)
            left = sorted(set(server.state()['files']) - before_files)
            sent = [e for e in server.state()['events'][before_events:] if e['method'] == 'POST']
            removed = [e for e in server.state()['events'][before_events:] if e['method'] == 'GET' and e.get('deleted')]
            in_turn.found(ctx, deletion_url_called=deleted, leftover_test_files=len(left), test_files_sent=len(sent), test_files_deleted=len(removed))
            ctx.expect(deleted and not left, deletes_test)

        no_delete = deepcopy(settings.get(ctx)['document']['profiles'])
        no_delete[0]['settings']['deletionUrl'] = ''
        in_turn.setting(ctx, {'profiles': no_delete}, check_test_cleanup, shows=deletes_test)
        _frame(ctx, 'after')
    in_turn.end(ctx)


@recipe('destinations.gcs', needs=('file-dialog-fallback',), destinations=('local',), timeout=480, red=in_turn.red)
@in_turn.check
@page._failure_frame
def gcs(ctx):
    """Google Cloud Storage against a local 127.0.0.1 JSON API v1 server: import a synthetic RSA service-account key file,
    type bucket and folder, verify Test upload and link, public uploads, and V4 signed expiring links."""
    dialogs._backend(ctx, 'fallback')
    page._open(ctx)
    server = _start_server(ctx, 'loopback-gcs', GCS_SERVER)
    key_path = server.root + '/service-account.json'

    label = 'GCS here'
    gcs_defaults = {
        'apiUrl': server.endpoint,
        'bucket': 'initial-gcs-bucket',
        'objectPrefix': '',
        'linkMode': 'public',
        'linkValidityDays': 7,
        'publicUrlBase': None,
        'storageClass': 'DEFAULT',
        'connectTimeoutMs': 5000,
        'requestTimeoutMs': 60000,
    }
    profile = {'id': 'surface-destination-1', 'label': label, 'provider': 'gcs',
               'credentials': {'mode': 'session', 'reference': None}, 'settings': gcs_defaults}
    _open_profiles(ctx, [profile])
    identity = profile['id']
    aliases = {
        'gcsImportKey': {'name': 'Import Google Cloud Service Account JSON key file', 'role': 'push button'},
        'gcsServiceAccountJson': {'name': 'Service account JSON', 'role': 'password text'},
        'b2LinkMode': {'name': '*', 'role': 'combo box', 'label': 'Who can open files'},
        'b2LinkDays': {'name': 'Links last', 'role': 'spin button'},
    }

    with _controls(ctx, **aliases):
        _typed(ctx, 's3Bucket', 'bucket', 'surface-gcs-bucket')
        _typed(ctx, 's3ObjectPrefix', 'objectPrefix', 'captures/sub')

        _click(ctx, 'gcsImportKey')
        inspect_key = lambda: settings.call(ctx, 'ui.fileDialog', {'dialog': 'gcsKey', 'action': 'inspect'})
        _pick_fallback_file(ctx, key_path, 'Import Service Account JSON \u2014 put.gd', inspect=inspect_key)
        ctx.focus('destinations')
        _frame(ctx, 'key-loaded')

        def store():
            _click(ctx, 'storeCredentials')
            ctx.wait(lambda: (h := page._hint(ctx, identity)).get('available') and not h.get('missingValues'),
                     'put.gd stored the GCS service account key')

        public_shows = 'the GCS upload signs an RS256 token, lands in the typed bucket and folder, and its public link opens the file'

        def check_public_upload():
            before = len(server.state()['events'])
            path, digest = _new_file(ctx, 'png')
            res = _try_upload(ctx, identity, path)
            state = server.state()
            new_events = state['events'][before:]
            uploads = [e for e in new_events if e['method'] == 'UPLOAD']
            item = res['item'] or {}
            link = item.get('link') or ''
            fetched = _opened(ctx, link) if link else {'status': 0, 'sha256': None}
            right_place = (len(uploads) == 1
                           and uploads[0]['bucket'] == 'surface-gcs-bucket'
                           and uploads[0]['name'].startswith('captures/sub/')
                           and uploads[0]['sha256'] == digest)
            ok = res['ok'] and right_place and fetched['status'] == 200 and fetched['sha256'] == digest
            in_turn.found(ctx, upload_ok=res['ok'], right_bucket_and_folder=right_place, uploads_seen=len(uploads),
                          link_opens_exact_file=fetched['status'] == 200 and fetched['sha256'] == digest)
            ctx.expect(ok, public_shows)

        in_turn.act(ctx, store, check_public_upload, shows=public_shows)
        _connected(ctx, label)

        # Break objectPrefix behind the page to prove the typed folder matters.
        wrong_prefix = deepcopy(settings.get(ctx)['document']['profiles'])
        wrong_prefix[0]['settings']['objectPrefix'] = 'elsewhere'
        in_turn.setting(ctx, {'profiles': wrong_prefix}, check_public_upload, shows=public_shows)

        # Switch to V4 signed URLs lasting 3 days, requiring signed access on the loopback server.
        _choose_labeled(ctx, 'b2LinkMode', 1, 'Who can open files')
        _saved(ctx, lambda doc: doc['profiles'][0]['settings']['linkMode'] == 'signed', 'GCS signed links saved')
        _edit(ctx, 'b2LinkDays', '3')
        _saved(ctx, lambda doc: doc['profiles'][0]['settings']['linkValidityDays'] == 3, 'GCS signed link validity 3 days saved')
        server.control(requireSigned=True)

        signed_shows = 'the GCS V4 signed link expires in 3 days, passes RS256 verification and opens the file while unsigned access is denied'

        def check_signed_upload():
            before = len(server.state()['events'])
            path, digest = _new_file(ctx, 'png')
            res = _try_upload(ctx, identity, path)
            item = res['item'] or {}
            link = item.get('link') or ''
            parts = parse_qs(urlsplit(link).query)
            base_url = link.split('?', 1)[0] if link else ''
            signed_get = _opened(ctx, link) if link else {'status': 0, 'sha256': None}
            unsigned_get = _opened(ctx, base_url) if base_url else {'status': 0, 'sha256': None}
            downloads = [e for e in server.state()['events'][before:] if e['method'] == 'DOWNLOAD' and e['signed']]
            v4_ok = bool(downloads) and downloads[-1]['v4_ok']
            ok = (res['ok']
                  and parts.get('X-Goog-Algorithm') == ['GOOG4-RSA-SHA256']
                  and parts.get('X-Goog-Expires') == [str(3 * 86400)]
                  and bool(parts.get('X-Goog-Signature'))
                  and v4_ok
                  and signed_get['status'] == 200 and signed_get['sha256'] == digest
                  and unsigned_get['status'] == 403)
            in_turn.found(ctx, upload_ok=res['ok'], algorithm_ok=parts.get('X-Goog-Algorithm') == ['GOOG4-RSA-SHA256'],
                          expires_3_days=parts.get('X-Goog-Expires') == [str(3 * 86400)],
                          v4_signature_verified=v4_ok,
                          signed_link_opens_file=signed_get['status'] == 200 and signed_get['sha256'] == digest,
                          unsigned_denied=unsigned_get['status'] == 403)
            ctx.expect(ok, signed_shows)

        as_public = deepcopy(settings.get(ctx)['document']['profiles'])
        as_public[0]['settings']['linkMode'] = 'public'
        in_turn.setting(ctx, {'profiles': as_public}, check_signed_upload, shows=signed_shows)

        wrong_days = deepcopy(settings.get(ctx)['document']['profiles'])
        wrong_days[0]['settings']['linkValidityDays'] = 7
        in_turn.setting(ctx, {'profiles': wrong_days}, check_signed_upload, shows=signed_shows)

        in_turn.look(ctx, lambda: server.control(requireSigned=True, wrongSignKey=True), check_signed_upload,
                     lambda: server.control(requireSigned=True), shows=signed_shows)
        _frame(ctx, 'after')
    in_turn.end(ctx)


@recipe('destinations.catbox', destinations=('local',), timeout=420, red=in_turn.red)
@in_turn.check
@page._failure_frame
def catbox(ctx):
    """Catbox against a local 127.0.0.1 loopback server: anonymous upload, switch to userhash mode, store userhash, upload with userhash, and Clear."""
    page._open(ctx)
    server = _start_server(ctx, 'loopback-catbox', CATBOX_SERVER)
    hash_file = server.root + '/expected-userhash.json'
    ctx._fixture_manager.scope.python('''import json, os, secrets
from pathlib import Path
with os.fdopen(os.open(Path(PATH), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w') as f:
    json.dump({'userhash': secrets.token_hex(12)}, f)
'''.replace('PATH', repr(hash_file)))
    userhash = _read_secret_field(ctx, hash_file, 'userhash')

    label = 'Catbox here'
    profile = {
        'id': 'surface-destination-1', 'label': label, 'provider': 'catbox',
        'credentials': {'mode': 'session', 'reference': None},
        'settings': {'apiUrl': server.endpoint + '/user/api.php', 'useUserhash': False,
                     'connectTimeoutMs': 5000, 'requestTimeoutMs': 60000},
    }
    _open_profiles(ctx, [profile])
    identity = profile['id']
    aliases = {
        'catboxAnonymous': {'name': 'Anonymous', 'role': 'radio button'},
        'catboxUseUserhash': {'name': 'With your Catbox userhash', 'role': 'radio button'},
        'catboxUserhash': {'name': 'Catbox userhash', 'role': 'password text'},
        'catboxClearUserhash': {'name': 'Clear stored userhash', 'role': 'push button'},
        'testDestination': {'name': 'Test connection', 'role': 'push button'},
    }

    with _controls(ctx, **aliases):
        _connected(ctx, label)

        anon_shows = 'anonymous Catbox upload sends no userhash, sends exact file bytes and its link opens the file'

        def check_anon():
            before = len(server.state()['events'])
            path, digest = _new_file(ctx, 'png')
            res = _try_upload(ctx, identity, path)
            posts = [e for e in server.state()['events'][before:] if e['method'] == 'POST']
            item = res['item'] or {}
            link = item.get('link') or ''
            fetched = _opened(ctx, link) if link else {'status': 0, 'sha256': None}
            ok = (res['ok'] and len(posts) == 1 and posts[0]['reqtype'] == 'fileupload'
                  and not posts[0]['userhash_present'] and posts[0]['sha256'] == digest
                  and fetched['status'] == 200 and fetched['sha256'] == digest)
            in_turn.found(ctx, upload_ok=res['ok'], userhash_sent=posts[-1]['userhash_present'] if posts else None,
                          file_bytes_match=(posts[-1]['sha256'] == digest) if posts else False,
                          link_opens_exact_file=fetched['status'] == 200 and fetched['sha256'] == digest)
            ctx.expect(ok, anon_shows)

        with_hash_mode = deepcopy(settings.get(ctx)['document']['profiles'])
        with_hash_mode[0]['settings']['useUserhash'] = True
        in_turn.setting(ctx, {'profiles': with_hash_mode}, check_anon, shows=anon_shows)

        _click(ctx, 'catboxUseUserhash')
        _saved(ctx, lambda doc: doc['profiles'][0]['settings']['useUserhash'] is True, 'userhash mode saved')
        _edit_secret(ctx, 'catboxUserhash', userhash)
        _frame(ctx, 'userhash-entered')

        def store():
            _click(ctx, 'storeCredentials')
            ctx.wait(lambda: 'userhash' in (page._hint(ctx, identity).get('storedValues') or ()),
                     'put.gd stored the Catbox userhash')

        hash_shows = 'with userhash stored, Catbox upload sends the exact typed userhash and file bytes and its link opens the file'

        def check_with_hash():
            before = len(server.state()['events'])
            path, digest = _new_file(ctx, 'png')
            res = _try_upload(ctx, identity, path)
            posts = [e for e in server.state()['events'][before:] if e['method'] == 'POST']
            item = res['item'] or {}
            link = item.get('link') or ''
            fetched = _opened(ctx, link) if link else {'status': 0, 'sha256': None}
            ok = (res['ok'] and len(posts) == 1 and posts[0]['reqtype'] == 'fileupload'
                  and posts[0]['userhash_ok'] and posts[0]['sha256'] == digest
                  and fetched['status'] == 200 and fetched['sha256'] == digest)
            in_turn.found(ctx, upload_ok=res['ok'], userhash_ok=posts[-1]['userhash_ok'] if posts else False,
                          file_bytes_match=(posts[-1]['sha256'] == digest) if posts else False,
                          link_opens_exact_file=fetched['status'] == 200 and fetched['sha256'] == digest)
            ctx.expect(ok, hash_shows)

        in_turn.act(ctx, store, check_with_hash, shows=hash_shows)
        _connected(ctx, label)

        as_anon = deepcopy(settings.get(ctx)['document']['profiles'])
        as_anon[0]['settings']['useUserhash'] = False
        in_turn.setting(ctx, {'profiles': as_anon}, check_with_hash, shows=hash_shows)

        cleared_shows = 'after Clear, the stored Catbox userhash is gone and uploads fail until a new one is stored'

        def clear_hash():
            _click(ctx, 'catboxClearUserhash')
            ctx.wait(lambda: 'userhash' not in (page._hint(ctx, identity).get('storedValues') or ()),
                     'stored userhash cleared')

        def check_cleared():
            path, _ = _new_file(ctx, 'png')
            res = _try_upload(ctx, identity, path)
            in_turn.found(ctx, upload_ok=res['ok'], state=res['state'])
            ctx.expect(not res['ok'], cleared_shows)

        in_turn.act(ctx, clear_hash, check_cleared, shows=cleared_shows)
        _frame(ctx, 'after')
    in_turn.end(ctx)


@recipe('destinations.litterbox', destinations=('local',), timeout=360, red=in_turn.red)
@in_turn.check
@page._failure_frame
def litterbox(ctx):
    """Litterbox against a local 127.0.0.1 loopback server: Test connection and choose Delete after (12 hours, 72 hours),
    verifying the exact time field and file bytes received by the server and the opened link."""
    page._open(ctx)
    server = _start_server(ctx, 'loopback-litterbox', CATBOX_SERVER)
    label = 'Litterbox here'
    profile = {
        'id': 'surface-destination-1', 'label': label, 'provider': 'litterbox',
        'credentials': {'mode': 'session', 'reference': None},
        'settings': {'apiUrl': server.endpoint + '/resources/internals/api.php', 'expiry': '24h',
                     'connectTimeoutMs': 5000, 'requestTimeoutMs': 60000},
    }
    _open_profiles(ctx, [profile])
    identity = profile['id']
    aliases = {
        'litterboxExpiry': {'name': '*', 'role': 'combo box', 'label': 'Delete after'},
        'testDestination': {'name': 'Test connection', 'role': 'push button'},
    }

    with _controls(ctx, **aliases):
        _connected(ctx, label)
        for index, expiry, other in ((1, '12h', '24h'), (3, '72h', '12h')):
            _choose_labeled(ctx, 'litterboxExpiry', index, 'Delete after')
            _saved(ctx, lambda doc, want=expiry: doc['profiles'][0]['settings']['expiry'] == want,
                   'Litterbox expiry saved as ' + expiry)
            shows = 'Litterbox upload sends time=' + expiry + ' with the exact file bytes and its link opens the file'

            def check_expiry(want=expiry, msg=shows):
                before = len(server.state()['events'])
                path, digest = _new_file(ctx, 'png')
                res = _try_upload(ctx, identity, path)
                posts = [e for e in server.state()['events'][before:] if e['method'] == 'POST']
                item = res['item'] or {}
                link = item.get('link') or ''
                fetched = _opened(ctx, link) if link else {'status': 0, 'sha256': None}
                ok = (res['ok'] and len(posts) == 1 and posts[0]['reqtype'] == 'fileupload'
                      and posts[0]['time'] == want and posts[0]['sha256'] == digest
                      and fetched['status'] == 200 and fetched['sha256'] == digest)
                in_turn.found(ctx, chosen_expiry=want, server_got_time=posts[-1]['time'] if posts else None,
                              file_bytes_match=(posts[-1]['sha256'] == digest) if posts else False,
                              link_opens_exact_file=fetched['status'] == 200 and fetched['sha256'] == digest)
                ctx.expect(ok, msg)

            wrong = deepcopy(settings.get(ctx)['document']['profiles'])
            wrong[0]['settings']['expiry'] = other
            in_turn.setting(ctx, {'profiles': wrong}, check_expiry, shows=shows)
            _frame(ctx, 'expiry-' + expiry)
    in_turn.end(ctx)


@recipe('destinations.uguu', destinations=('local',), timeout=360, red=in_turn.red)
@in_turn.check
@page._failure_frame
def uguu(ctx):
    """Uguu set up by hand against a local 127.0.0.1 loopback Uguu server: type Server address, click Test connection,
    upload a synthetic file, and verify files[] bytes on the server and opened link bytes."""
    page._open(ctx)
    server = _start_server(ctx, 'loopback-uguu', UGUU_SERVER)
    label = 'Uguu here'
    profile = {
        'id': 'surface-destination-1', 'label': label, 'provider': 'uguu',
        'credentials': {'mode': 'session', 'reference': None},
        'settings': {'server': '', 'allowInsecureHttp': False, 'connectTimeoutMs': 5000, 'requestTimeoutMs': 60000},
    }
    _open_profiles(ctx, [profile])
    identity = profile['id']
    aliases = {
        'uguuServer': {'name': 'Server address', 'role': 'text'},
        'testDestination': {'name': 'Test connection', 'role': 'push button'},
    }

    with _controls(ctx, **aliases):
        _typed(ctx, 'uguuServer', 'server', server.endpoint)
        _frame(ctx, 'entered')

        tested_shows = 'Test connection probes /upload.php on the typed Uguu server and marks it Connected'

        def check_tested():
            probed = _by(ctx, lambda: any(e['method'] == 'GET' and e['path'] == '/upload.php'
                                          for e in server.state()['events']), 10)
            listed = len(ctx.accessible({'owned': True, 'role': 'list item', 'name': label + '\nConnected',
                                         'visible': True, 'showing': True})) == 1
            in_turn.found(ctx, server_probed=probed, list_says_connected=listed)
            ctx.expect(probed and listed, tested_shows)

        in_turn.act(ctx, lambda: _connected(ctx, label), check_tested, shows=tested_shows)

        uploaded_shows = 'Uguu upload sends files[] with the exact file bytes and its link opens the same file'

        def check_upload():
            before = len(server.state()['events'])
            path, digest = _new_file(ctx, 'png')
            res = _try_upload(ctx, identity, path)
            posts = [e for e in server.state()['events'][before:] if e['method'] == 'POST']
            item = res['item'] or {}
            link = item.get('link') or ''
            fetched = _opened(ctx, link) if link else {'status': 0, 'sha256': None}
            ok = (res['ok'] and len(posts) == 1 and posts[0]['has_files_field']
                  and posts[0]['sha256'] == digest
                  and fetched['status'] == 200 and fetched['sha256'] == digest)
            in_turn.found(ctx, upload_ok=res['ok'], files_field_sent=posts[-1]['has_files_field'] if posts else False,
                          file_bytes_match=(posts[-1]['sha256'] == digest) if posts else False,
                          link_opens_exact_file=fetched['status'] == 200 and fetched['sha256'] == digest)
            ctx.expect(ok, uploaded_shows)

        empty_server = deepcopy(settings.get(ctx)['document']['profiles'])
        empty_server[0]['settings']['server'] = ''
        in_turn.setting(ctx, {'profiles': empty_server}, check_upload, shows=uploaded_shows)
        in_turn.look(ctx, lambda: server.control(corruptGet=True), check_upload,
                     lambda: server.control(), shows=uploaded_shows)
        _frame(ctx, 'after')
    in_turn.end(ctx)


@recipe('destinations.other-uploads', destinations=('local',), timeout=420, red=in_turn.red)
@in_turn.check
@page._failure_frame
def other_uploads(ctx):
    """Other uploads card on an image-only Custom uploader: images still go to the image-only host, while non-image files
    route to the chosen Other uploads destination; choosing None refuses non-image uploads again."""
    page._open(ctx)
    server = _start_server(ctx, 'other-uploads', HTTP_SERVER)
    images_only = {
        'id': 'surface-images-only', 'label': 'Images uploader', 'provider': 'custom-http',
        'credentials': {'mode': 'session', 'reference': None},
        'settings': {**deepcopy(CUSTOM_EMPTY), 'accepts': ['image'],
                     'requestUrl': server.endpoint + '/images/upload', 'responseUrl': '{json:url}'},
    }
    other_files = {
        'id': 'surface-other-files', 'label': 'Other files uploader', 'provider': 'custom-http',
        'credentials': {'mode': 'session', 'reference': None},
        'settings': {**deepcopy(CUSTOM_EMPTY), 'accepts': ['image', 'text', 'file'],
                     'requestUrl': server.endpoint + '/other/upload', 'responseUrl': '{json:url}'},
    }
    _open_profiles(ctx, [images_only, other_files], select=0)
    aliases = {
        'otherUploads': {'name': '*', 'role': 'combo box', 'label': 'Go to', 'accessible_name': 'Other uploads go to'},
    }

    with _controls(ctx, **aliases):
        _choose_labeled(ctx, 'otherUploads', 1, 'Go to')
        _saved(ctx, lambda doc: doc['profiles'][0].get('otherUploads') == 'surface-other-files',
               'Other uploads destination saved')
        _frame(ctx, 'linked')

        # Image upload stays on the image-only destination.
        before = len(server.state()['events'])
        img_path, img_digest = _new_file(ctx, 'png')
        img_res = _try_upload(ctx, 'surface-images-only', img_path)
        img_posts = [e for e in server.state()['events'][before:] if e['method'] == 'POST']
        img_link = (img_res['item'] or {}).get('link') or ''
        img_fetched = _opened(ctx, img_link) if img_link else {'status': 0, 'sha256': None}
        ctx.expect(img_res['ok'] and len(img_posts) == 1 and img_posts[0]['path'] == '/images/upload'
                   and (img_posts[0]['files'].get('file') or {}).get('sha256') == img_digest
                   and img_fetched['status'] == 200 and img_fetched['sha256'] == img_digest,
                   'an image upload still goes to the image-only destination')

        routed_shows = 'a non-image upload goes to the linked Other uploads destination and its link opens the file'

        def check_routed():
            before_ev = len(server.state()['events'])
            txt_path, txt_digest = _new_file(ctx, 'txt')
            res = _try_upload(ctx, 'surface-images-only', txt_path)
            posts = [e for e in server.state()['events'][before_ev:] if e['method'] == 'POST']
            item = res['item'] or {}
            link = item.get('link') or ''
            fetched = _opened(ctx, link) if link else {'status': 0, 'sha256': None}
            file_part = (posts[-1]['files'].get('file') or {}) if posts else {}
            ok = (res['ok'] and len(posts) == 1 and posts[0]['path'] == '/other/upload'
                  and file_part.get('sha256') == txt_digest
                  and fetched['status'] == 200 and fetched['sha256'] == txt_digest)
            in_turn.found(ctx, upload_ok=res['ok'], target_path=posts[-1]['path'] if posts else None,
                          file_bytes_match=file_part.get('sha256') == txt_digest,
                          link_opens_exact_file=fetched['status'] == 200 and fetched['sha256'] == txt_digest)
            ctx.expect(ok, routed_shows)

        unlinked = deepcopy(settings.get(ctx)['document']['profiles'])
        unlinked[0].pop('otherUploads', None)
        in_turn.setting(ctx, {'profiles': unlinked}, check_routed, shows=routed_shows)

        # Choosing None removes otherUploads and refuses non-image files again.
        _choose_labeled(ctx, 'otherUploads', 0, 'Go to')
        _saved(ctx, lambda doc: 'otherUploads' not in doc['profiles'][0], 'Other uploads cleared to None')
        refused_shows = 'with Other uploads set to None, a non-image upload is refused and sent to neither server'

        def check_refused():
            before_ev = len(server.state()['events'])
            txt_path, _ = _new_file(ctx, 'txt')
            res = _try_upload(ctx, 'surface-images-only', txt_path)
            posts = [e for e in server.state()['events'][before_ev:] if e['method'] == 'POST']
            ok = (not res['ok']) and len(posts) == 0
            in_turn.found(ctx, upload_ok=res['ok'], refusal_code=res['code'], server_posts=len(posts))
            ctx.expect(ok, refused_shows)

        still_linked = deepcopy(settings.get(ctx)['document']['profiles'])
        still_linked[0]['otherUploads'] = 'surface-other-files'
        in_turn.setting(ctx, {'profiles': still_linked}, check_refused, shows=refused_shows)
        _frame(ctx, 'after')
    in_turn.end(ctx)
