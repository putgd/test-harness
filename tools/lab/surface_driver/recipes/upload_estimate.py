"""Before the export the review window says above Upload that a video may be over its destination's limit, and Upload stays on.

put.gd estimates the size from the recording it holds, and Catbox takes up to 200 MB, so a noisy picture is recorded until that file is larger.
Catbox is a small server on this machine: what a click on Upload sends arrives there, or the exact limit speaks after the export.
"""
from __future__ import annotations

import json
import re
import shlex
import time
from contextlib import contextmanager

from tools.lab.surface_driver.api import DriverFailed, RecipeFailed, recipe
from tools.lab.surface_driver.fixtures.base import Fixture
from tools.lab.surface_driver.fixtures import checks_storage, shell_checks
from tools.lab.surface_driver.fixtures.recordings import started

from . import in_turn, review, selectors, tray, upload_limit
from .upload_limit import MB

NAME = 'review.upload-limit-estimate'
LIMIT = 200 * MB        # Catbox, for a video
ENOUGH = 212 * MB       # so much is recorded, a little more than the limit
PART = 8                # an eighth of the clip is far below it
MAY_BE = 'the window says above Upload about how large the clip may be and what the destination takes, and Upload is on'
NOTHING = 'above Upload stands nothing about a limit for a clip far below it, and Upload is on'
FAR_BELOW = 'far-below'
TITLE = re.compile(r'\bReview recording\b', re.I)
STATUS = re.compile(r'\bNot uploaded\b', re.I)
UPLOAD = re.compile(r'\bUpload\b')
WARNING = re.compile(r'This clip|may be about|accepts files', re.I)
ENDED = ('failed', 'partial', 'cancelled', 'interrupted')      # an upload that will not arrive any more
CLICKED = 'a click on Upload sends the clip, or the exact limit speaks'

# Catbox's answer to an upload, and how many bytes the file had. They are made up; nothing of them is kept, not even while they arrive.
SERVER = r"""
import hashlib, json, os, sys
from http.server import BaseHTTPRequestHandler, HTTPServer
root = sys.argv[1]
def put(name, value):
    with open(root + '/' + name + '.new', 'w') as file:
        json.dump(value, file)
    os.replace(root + '/' + name + '.new', root + '/' + name)
class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    def log_message(self, *args):
        pass
    def answer(self, text):
        self.send_response(200)
        self.send_header('Content-Length', str(len(text)))
        self.end_headers()
        self.wfile.write(text)
    def do_GET(self):
        self.answer(b'made up')
    def do_POST(self):
        left = int(self.headers['Content-Length'])
        boundary = self.headers.get_boundary()
        if self.path != '/user/api.php' or not boundary or not 0 < left <= (201 << 20):
            self.send_error(400)
            return
        suffix = b'\r\n--' + boundary.encode('ascii') + b'--\r\n'
        head = self.rfile.read(min(left, 65536))
        left -= len(head)
        marker = head.find(b'filename="')
        begin = head.find(b'\r\n\r\n', marker)
        if marker < 0 or begin < 0:
            self.send_error(400)
            return
        tail = head[begin + 4:]
        size = len(tail) + left - len(suffix)
        mp4 = tail[4:8] == b'ftyp'
        digest = hashlib.sha256()
        while left:
            piece = self.rfile.read(min(left, 1 << 20))
            if not piece:
                return
            left -= len(piece)
            tail += piece
            digest.update(tail[:-len(suffix)])
            tail = tail[-len(suffix):]
        if not tail.endswith(suffix):
            self.send_error(400)
            return
        digest.update(tail[:-len(suffix)])
        put('arrived.json', {'bytes': size, 'mp4': mp4, 'sha256': digest.hexdigest()})
        self.answer(b'http://127.0.0.1:%d/abc123.mp4' % self.server.server_port)
server = HTTPServer(('127.0.0.1', 0), Handler)
put('port.json', server.server_port)
server.serve_forever()
"""


def amount(size, unit=MB):
    """BYTES as put.gd writes them: 34.12 MB. It rounds a half up."""
    return ('%.2f' % ((size * 100 + unit // 2) // unit / 100)).rstrip('0').rstrip('.')


def _reads(number, right):
    """NUMBER, read off the picture, is RIGHT. A full stop that was not read changes nothing; one that was read has to stand in its place."""
    number = re.sub(r'\s', '', number).replace(',', '.')
    return number == right or number == right.replace('.', '')


def _this_size(said, size):
    """What was read (a number, MB or GB, and the limit) is this SIZE."""
    name, unit = ('GB', 1024 * MB) if size >= 1024 * MB else ('MB', MB)
    return bool(said) and said[2].upper() == name and _reads(said[1], amount(size, unit)) and _reads(said[3], str(LIMIT // MB))


def says_about(words, size):
    """WORDS, read off the picture, give about this SIZE and the limit."""
    return _this_size(re.search(r'This clip may be about ([\d., ]+?) ?([MG]B)\b.*?Catbox accepts files up to ([\d., ]+?) ?MB\b', words, re.I), size)


def says_exactly(words, size):
    """The same after the export: it is this SIZE."""
    return _this_size(re.search(r'This clip is ([\d., ]+?) ?([MG]B)\b.*?Catbox accepts files up to ([\d., ]+?) ?MB\b', words, re.I), size)


def nothing_said(lines):
    """The last two reads are the status and Upload. Neither can supply the window title."""
    words = ' '.join(line['text'] for line in lines[:-1])
    read = (any(TITLE.search(line['text']) for line in lines[:-2])
            and len(STATUS.findall(lines[-2]['text'])) == 1
            and len(UPLOAD.findall(lines[-1]['text'])) == 1)
    return read and not WARNING.search(words), words


def _settle(ctx, right, what, timeout):
    """Wait until RIGHT, but judge nothing: what follows reads the window in any case and decides."""
    try:
        ctx.wait(right, what, timeout=3 if ctx.broken else timeout)
    except RecipeFailed as error:
        if not getattr(error, 'expected', False):
            raise


def _bytes(ctx, path):
    listed = ctx.shell('stat -c %s ' + shlex.quote(path))['stdout'].strip()
    return int(listed) if listed.isdigit() else 0


@contextmanager
def _noisy(ctx):
    """Stop only our own helper, even if its PID was reused."""
    scope = ctx._fixture_manager.scope
    program = upload_limit.NOISE.replace('timeout_add(66,', 'timeout_add(33,')
    process = scope.launch(['python3', '-c', program], name='estimate-picture')
    try:
        time.sleep(2)
        status = scope.python("from pathlib import Path\nprint(Path('/proc/%d/stat').read_text().rsplit(') ', 1)[1])"
                              % process['pid']).split()
        if status[0] == 'Z' or status[19] != process['start']:
            ctx.blocked('the noisy picture did not open')
        ctx.frame('noisy-picture')
        yield
    finally:
        scope.stop(process)


def actual_working(scope, rid):
    """Only the active recording under the verified media volume."""
    if not re.fullmatch('[0-9a-f-]{36}', rid):
        scope.ctx.blocked('unexpected recording ID')
    data = checks_storage.MEDIA / 'data'
    if (scope._environment.get('XDG_DATA_HOME') != str(data)
            or scope.ctx.call('diagnostics')['locations']['data']['path'] != str(data / 'putgd')):
        scope.ctx.blocked('the recording left its private media volume')
    return str(data / 'putgd' / 'recording' / rid / 'working.mkv')


def _recorded(ctx, scope):
    """A recording in review that is larger than Catbox takes, and the size of put.gd's own file of it."""
    scene = ctx.fixture('selector-desktop')
    target = {'kind': 'region', 'rect': [int(value) for value in selectors._screen(ctx)]}
    with _noisy(ctx):
        rid = started(scope, Fixture(dict(scene, command=lambda _: None, prepare=dict(scene.prepare, target=target, fps=60))))
        path, began = actual_working(scope, rid), time.monotonic()
        while _bytes(ctx, path) < ENOUGH:
            if (now := review._inspect(ctx, rid))['state'] != 'recording':
                ctx.blocked('the recording ended by itself at %s MB: %s, %s' % (amount(_bytes(ctx, path)), now['state'], now.get('stopReason')))
            if time.monotonic() - began > 420:
                ctx.blocked('after seven minutes the recording has only %s MB' % amount(_bytes(ctx, path)))
            time.sleep(.5)
        ctx.call('recording.stop', {'id': rid})
    ctx.wait(lambda: review._inspect(ctx, rid)['state'] == 'reviewing', 'the recording is in review', timeout=60)
    ctx._ids['review'] = rid
    ctx.view('recording.review', {'id': rid, 'action': 'inspect'})
    ctx.wait(lambda: review._state(ctx, rid)['visible'], 'the review window is open')
    size = _bytes(ctx, path)
    # media() disabled the redundant working copy before capture.
    ctx.note('%d seconds of recording have %d bytes' % (time.monotonic() - began, size))
    if not LIMIT < size <= 256 * MB:
        ctx.blocked('the working clip is outside the bounded estimate range: %s MB' % amount(size))
    return rid, size


def _keep(ctx, rid, part):
    """The first 1/PART of the clip is kept."""
    end = review._inspect(ctx, rid)['durationUs'] // part
    review._drive(ctx, rid, 'setTrim', start=0, end=end)
    # put.gd moves a cut to the nearest picture.
    ctx.wait(lambda: abs(review._state(ctx, rid)['outputDurationUs'] - end) < 100_000, 'the clip is trimmed')


def _footer(ctx, grey, button, window):
    """Read the left of the Upload row and the warning strip immediately above it in this same frame."""
    x, y, w, h = button['rect']
    if not (0 < w and 0 < h and max(2 * h, grey.width // 2) < x <= grey.width - w
            and 2 * h <= y and 0 <= grey.height - y - h <= h):
        ctx.blocked('Upload is outside the bottom action row')
    if len(UPLOAD.findall(button['text'])) != 1:
        ctx.blocked('could not read one Upload button')
    if sum(len(TITLE.findall(line['text'])) for line in window if line['rect'][1] < 2 * h) != 1:
        ctx.blocked('could not read the Review recording title at the top of the window')

    def read(box, layout):
        return tray._ocr(ctx, tray._dark_on_light(grey.crop(box)), layout)

    row = (0, y, min(x, 12 * h), y + h)
    strip = (0, y - 2 * h, grey.width, y - h // 2)
    status = read(row, 7)
    above = ' '.join(line['text'] for line in read(strip, 6))
    ctx.note('Upload %s, footer %s %s, warning area %s %s' % (button, row, [line['text'] for line in status], strip, above))
    if len(status) != 1 or len(STATUS.findall(status[0]['text'])) != 1:
        ctx.blocked('could not read one Not uploaded status beside Upload')

    # An empty OCR result alone cannot rule out a warning. Across the middle of
    # its text there should only be plain background when the strip is absent.
    if not WARNING.search(' '.join(line['text'] for line in window) + ' ' + above):
        low, high = grey.crop((2 * h, y - 3 * h // 2, x, y - h // 2)).getextrema()
        if high - low > 40:
            ctx.blocked('unreadable marks above Upload')
    return [{'text': above, 'rect': [0, strip[1], grey.width, strip[3] - strip[1]]},
            {'text': status[0]['text'], 'rect': [0, y, row[2], h]}]


def _read(ctx, rid, label):
    """The lines that a person reads in the review window. The last one is the button Upload, on or off, read by itself."""
    from PIL import Image, ImageOps
    frame = ctx.frame(label, window='review', reference='43-review-upload-limit')
    with Image.open(ctx.out / frame.path) as picture:
        grey = picture.convert('L')
    if sum(grey.histogram()[:128]) > grey.width * grey.height / 2:
        grey = ImageOps.invert(grey)
    button = upload_limit._button(ctx, grey)
    if 'Upload' not in button['text']:      # light words on a dark button, as it is while Upload is on
        button = upload_limit._button(ctx, ImageOps.invert(grey))
    window = tray._ocr(ctx, grey, 11)
    if label == FAR_BELOW:
        window.extend(_footer(ctx, grey, button, window))
    return [*window, button]


def _estimated(now, size, wanted, duration, kept):
    """Tie both the warning and its absence to the selected destination's actual rule."""
    active = [choice for choice in now.get('choices', []) if choice.get('active') is True]
    value = now.get('bytes')
    if not (now.get('profileId') == 'catbox' and now.get('checked') is True and len(active) == 1
            and active[0].get('profileId') == 'catbox' and active[0].get('maximumBytes') == LIMIT
            and type(value) is int and now.get('estimated') is True
            and now.get('blocked') is False and now.get('uploadEnabled') is True):
        return False
    if not (duration > 0 and 0 < kept <= duration and value == int(float(size) * kept / duration)):
        return False
    if wanted:
        return (kept == duration and value > LIMIT and now.get('code') == 'destination_object_too_large'
                and says_about(now.get('warning') or '', value))
    return (abs(kept - duration // PART) < 100_000 and 0 < value < LIMIT
            and not now.get('warning') and now.get('code') is None)


def _above(ctx, rid, wanted, right, words, label, size):
    """RIGHT accepts the lines read in the window, put.gd says the same (WANTED: a warning is there), and Upload can be clicked."""
    state = lambda: review._state(ctx, rid)['upload']
    ctx.hover(*review._video(ctx, rid))
    _settle(ctx, lambda: bool(state().get('warning')) == wanted, 'put.gd has looked at the size again', 15)
    said, read = right(_read(ctx, rid, label))
    window, info = review._state(ctx, rid), review._inspect(ctx, rid)
    now = window['upload']
    in_turn.found(ctx, read_in_the_window=read, working_bytes=size, retained_us=info['retainedUs'],
                  put_gd_says={k: now.get(k) for k in ('warning', 'code', 'blocked', 'uploadEnabled', 'bytes', 'estimated')})
    ctx.expect(said and info['state'] == 'reviewing' and info['exports'] == 0 and not info['lastExport']
               and info['outputSize'] == info['canvas'] and window['outputDurationUs'] == info['retainedUs']
               and _estimated(now, size, wanted, info['durationUs'], info['retainedUs']), words)


def _above_button(lines, accepts):
    # Only the independently located button can establish the warning's position.
    button = lines[-1]
    words = ' '.join(line['text'] for line in lines[:-1] if line['rect'][1] < button['rect'][1])
    return 'Upload' in button['text'] and accepts(words), words


def _clicked(ctx, scope, rid):
    """The clip has arrived at the server, or put.gd has exported it and says in the window how large it is."""
    def answer():
        reply = ctx.shell('cat ' + shlex.quote(scope.root + '/arrived.json') + ' 2>/dev/null; true')['stdout'].strip()
        if reply:
            return {'arrived': json.loads(reply)}
        try:
            failed = review._inspect(ctx, rid).get('lastExport') or {}
        except DriverFailed as error:
            if not str(error).endswith('recording_unavailable'):
                raise
            # The clip fits and is on its way: from here on it is an upload like any other.
            upload = ctx.call('operation.inspect', {'id': rid})
            return {'ended': upload['state']} if upload['state'] in ENDED else None
        return {'refused': (failed.get('error') or {}).get('code')} if failed.get('status') == 'failed' else None
    seen = ctx.wait(answer, CLICKED, timeout=3 if ctx.broken else 900)
    if 'refused' not in seen:
        arrived = seen.get('arrived') or {}
        in_turn.found(ctx, received_bytes=arrived.get('bytes'), recorded_mp4=arrived.get('mp4'))
        ctx.expect(arrived.get('mp4') is True and 0 < arrived['bytes'] <= LIMIT, CLICKED)

        def terminal():
            op = ctx.call('operation.inspect', {'id': rid})
            return op if op['state'] in (*ENDED, 'completed') else None
        op = ctx.wait(terminal, CLICKED, timeout=30)
        items = op.get('items', [])
        ctx.expect(op.get('id') == rid and op.get('action') == 'record' and op['state'] == 'completed'
                   and len(items) == 1 and items[0].get('uploadStatus') == 'uploaded'
                   and items[0]['artifact'].get('bytes') == arrived['bytes']
                   and re.fullmatch('[0-9a-f]{64}', arrived.get('sha256', ''))
                   and items[0]['artifact'].get('sha256') == arrived['sha256'], CLICKED)
        return
    if seen['refused'] != 'destination_object_too_large':
        # Any other failed export leaves no file behind, and is put.gd's own fault.
        in_turn.found(ctx, put_gd_says=seen['refused'])
        ctx.expect(False, CLICKED)
    folder = actual_working(scope, rid).rsplit('/', 1)[0]
    listed = ctx.shell('find ' + shlex.quote(folder) + " -maxdepth 1 -type f -name 'export-*.mp4' -printf '%s\\n'")['stdout'].split()
    if len(listed) != 1:
        ctx.blocked('%d exported videos are there and not one' % len(listed))
    size = int(listed[0])

    def exact():
        # The estimate is back for a moment before put.gd has the size of the exported file.
        now = review._state(ctx, rid)['upload']
        return (now.get('profileId') == 'catbox' and now.get('code') == 'destination_object_too_large'
                and now.get('bytes') == size and says_exactly(now.get('warning') or '', size)
                and now.get('estimated') is False and now.get('blocked') is True and now.get('uploadEnabled') is False)
    _settle(ctx, exact, 'put.gd has the exact size', 15)
    ctx.hover(*review._video(ctx, rid))
    said, read = _above_button(_read(ctx, rid, 'the-exact-limit'), lambda words: says_exactly(words, size))
    in_turn.found(ctx, read_in_the_window=read, exported_bytes=size, put_gd_says=seen['refused'])
    ctx.expect(said and exact() and size > LIMIT, CLICKED)


@recipe(NAME, needs=('selector-desktop',), timeout=1800, red=in_turn.red)
@in_turn.check
def upload_estimate(ctx):
    """A clip that may be over 200 MB is said above Upload, an eighth of it is not, and Upload can be clicked all the same."""
    checks_storage.authorized(ctx, shell_checks.ESTIMATE)
    scope = ctx._fixture_manager.scope
    scene = ctx.fixture('selector-desktop')
    if scene.synthetic is not True:
        ctx.blocked('record only the synthetic desktop')
    checks_storage.media(scope)
    scope.write(scope.root + '/catbox.py', SERVER.encode())
    scope.launch(['python3', scope.root + '/catbox.py', scope.root], name='catbox')
    port = int(ctx.wait(lambda: ctx.shell('cat ' + shlex.quote(scope.root + '/port.json') + ' 2>/dev/null; true')['stdout'].strip(), 'the small server is there'))
    catbox = upload_limit._profile('Catbox', 'catbox', {'apiUrl': 'http://127.0.0.1:%d/user/api.php' % port, 'useUserhash': False,
                                                        'connectTimeoutMs': 5000, 'requestTimeoutMs': 120000})
    scope.patch({'archive': {'keepUploads': False}, 'profiles': [catbox], 'limits': {'maxFileBytes': 312 * MB},
                 'actions': {'record': {'destination': 'upload', 'profileId': catbox['id']}}})
    doc = ctx.call('settings.get')['document']
    action = doc['actions']['record']
    if (doc['profiles'] != [catbox] or action['destination'] != 'upload' or action['profileId'] != 'catbox'
            or doc['limits']['maxFileBytes'] != 312 * MB or doc['archive']['keepUploads'] is not False):
        ctx.blocked('the private recorder did not accept the bounded loopback profile')
    rid, size = _recorded(ctx, scope)
    # A real, full-length solid cover keeps the quality-based MP4 export small.
    # It does not change the size, canvas or retained duration of the working clip.
    info = review._inspect(ctx, rid)
    rect = [0, 0, *info['canvas']]
    review._drive(ctx, rid, 'addMask', kind='solid', rect=rect)
    edit = review._changed(ctx, rid, info['edit']['revision'])['edit']
    if not (len(edit['masks']) == 1 and edit['masks'][0]['kind'] == 'solid'
            and edit['masks'][0]['rect'] == rect and edit['masks'][0]['start'] == 0
            and edit['masks'][0]['end'] == info['durationUs']):
        ctx.blocked('the solid cover does not span the whole clip')

    def may_be(lines):
        return _above_button(lines, lambda words: says_about(words, size))

    whole, eighth = (lambda: _keep(ctx, rid, 1)), (lambda: _keep(ctx, rid, PART))
    in_turn.look(ctx, eighth, lambda: _above(ctx, rid, True, may_be, MAY_BE, 'may-be-over', size), whole,
                 shows=MAY_BE, kept='may-be-over')
    eighth()
    in_turn.look(ctx, whole, lambda: _above(ctx, rid, False, nothing_said, NOTHING, FAR_BELOW, size), eighth,
                 shows=NOTHING, kept=FAR_BELOW)
    whole()
    _above(ctx, rid, True, may_be, MAY_BE, 'before-upload', size)
    current = review._inspect(ctx, rid)
    ctx.expect(current['state'] == 'reviewing' and current['exports'] == 0 and not current['lastExport']
               and current['retainedUs'] == info['durationUs']
               and not ctx.shell('test ! -e ' + shlex.quote(scope.root + '/arrived.json'))['returncode'],
               'the whole clip is still private and has never been exported')
    in_turn.act(ctx, lambda: ctx.click('upload', window='review'), lambda: _clicked(ctx, scope, rid), shows=CLICKED)
    in_turn.end(ctx)
