"""Private container observations. Neither a GL client nor an encoder inventory proves capture."""
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import threading
import time

from tools.lab import lab


# Run in a child, on the verified native display. No visible window, XWayland
# substitution, default EGL device or inference from a loaded library.
GL_CLIENT = """exec python3 - <<'SD_GL'
import ctypes, json
from PyQt6.QtGui import QGuiApplication, QOffscreenSurface, QOpenGLContext
app = QGuiApplication([])
context = QOpenGLContext()
if not context.create():
    raise SystemExit(1)
surface = QOffscreenSurface()
surface.setFormat(context.format())
surface.create()
if not surface.isValid() or not context.makeCurrent(surface):
    raise SystemExit(1)
try:
    address = context.getProcAddress(b'glGetString')
    if not address:
        raise SystemExit(1)
    get_string = ctypes.CFUNCTYPE(ctypes.c_char_p, ctypes.c_uint)(int(address))
    print(json.dumps([app.platformName(), get_string(0x1F01).decode('ascii')]))
finally:
    context.doneCurrent()
    surface.destroy()
SD_GL
"""


def renderer(target, protocol):
    """GL_RENDERER of a native Qt client, independent of the compositor and the clip."""
    result = dict(protocol=protocol, probe='Qt GL_RENDERER', mode='unknown', vendor=None, name=None)
    platform = {'wayland': 'wayland', 'x11': 'xcb'}.get(protocol)
    if not platform:
        return result
    try:
        reply = json.loads(target.session(GL_CLIENT, timeout=8))
    except (lab.LabError, OSError, ValueError, subprocess.SubprocessError):
        return result
    if (not isinstance(reply, list) or len(reply) != 2
            or reply[0] != platform
            or not isinstance(reply[1], str) or not re.fullmatch(r'[A-Za-z0-9 ().,+_:/-]{1,192}', reply[1])):
        return result
    name = reply[1]
    result['name'] = name
    if re.search('llvmpipe|softpipe|swrast|software rasterizer|swiftshader|lavapipe', name, re.I):
        result['mode'] = 'software'
    else:
        vendors = {vendor for vendor, pattern in [('intel', r'\bIntel\b'), ('amd', r'\b(?:AMD|Radeon|ATI)\b'),
                                                ('nvidia', r'\b(?:NVIDIA|GeForce|Quadro)\b')]
                   if re.search(pattern, name, re.I)}
        if len(vendors) == 1:
            result.update(mode='hardware', vendor=vendors.pop())
    return result


def render_device(fd, sys_char):
    """Look up the open character device by kernel number, even when mapped into a pod."""
    info = fd.stat()
    number = os.minor(info.st_rdev)
    if not stat.S_ISCHR(info.st_mode) or os.major(info.st_rdev) != 226 or not 128 <= number < 192:
        return None
    pci = (sys_char / ('226:%d' % number) / 'device/vendor').read_text(errors='replace').strip().lower()
    node = '/dev/dri/renderD%d' % number
    if re.fullmatch('0x[0-9a-f]{4}', pci) and str(fd.readlink()) == node:
        return node, pci
    return None


def writing(fd, path):
    """Review opens this same path read-only. Recheck the link in case the fd was reused."""
    info = (fd.parent.parent / 'fdinfo' / fd.name).read_text(errors='replace')
    flags = re.search(r'^flags:[ \t]+([0-7]+)$', info, re.M)
    return (flags is not None and (int(flags[1], 8) & os.O_ACCMODE) in (os.O_WRONLY, os.O_RDWR)
            and fd.readlink() == path)


def recorder_device(root, identity, proc=Path('/proc'), sys_char=Path('/sys/dev/char')):
    """Require a single helper writing this private clip with one identifiable DRM device."""
    found = []
    try:
        for process in proc.glob('[0-9]*'):
            try:
                if process.stat().st_uid != os.getuid() or (process / 'exe').readlink().name not in (
                        'putgd-record', '.putgd-record-wrapped'):
                    continue
                fds = list((process / 'fd').iterdir())
            except (FileNotFoundError, PermissionError):
                continue
            clips, nodes = [], []
            for fd in fds:
                try:
                    path = fd.readlink()
                except FileNotFoundError:
                    continue  # A pipe or socket can disappear between listing and readlink.
                if path.is_relative_to(root) and path.parts[-3:] == ('recording', identity, 'working.mkv'):
                    clips.append((fd, path))
                elif re.fullmatch(r'/dev/dri/renderD[0-9]+', str(path)):
                    nodes.append((fd, path))
            writer = next(((fd, path) for fd, path in clips if writing(fd, path)), None)
            if not writer:
                continue
            # Once matched, a lost or unreadable node invalidates the entire observation.
            devices = set()
            for fd, path in nodes:
                device = render_device(fd, sys_char)
                if not device or device[0] != str(path):
                    return None
                devices.add(device)
            if len(devices) != 1 or not writing(*writer):
                return None
            found.append(devices.pop())
    except OSError:
        return None
    return found[0] if len(found) == 1 else None


# RecordSession's live pipeline. The FFmpeg export, its hardware decoder
# and the separate --capabilities process can all use different devices.
ENCODERS = {'vah264enc': 'vaapi', 'vah264lpenc': 'vaapi', 'vaapih264enc': 'vaapi',
            'x264enc': 'software', 'openh264enc': 'software'}
PCI = {'0x8086': 'intel', '0x1002': 'amd', '0x10de': 'nvidia'}


class Graphics:
    def __init__(self, target, protocol):
        self.root = target.root
        self.report = dict(renderer=renderer(target, protocol), recordings=[])
        requested = os.environ.get('PUTGD_LAB_GPU')
        # The scheduler offers only these two. Observed hardware can be different.
        if requested in ('intel', 'amd'):
            self.report['requestedVendor'] = requested
        self.devices = {}
        self.pending = {}

    def sample(self, key, device):
        # Once observations disagree, a subsequent single node cannot resolve that ambiguity.
        if self.devices.setdefault(key, device) != device:
            self.devices[key] = None

    def before_stop(self, params):
        """Start can be the only live reply and precede the first frame. Check again
        while the helper is still writing, before Stop tears down the pipeline."""
        identity = params.get('id') if isinstance(params, dict) else None
        if isinstance(identity, str) and identity in self.pending:
            key = self.pending.pop(identity)
            self.sample(key, recorder_device(self.root, identity))

    def timed(self, identity, run):
        """The timed fixture sends all four commands in one shell call. Sample
        while the clip is open without changing the start/pause/resume clock."""
        done = threading.Event()
        samples = []

        def watch():
            while not done.wait(1):
                start = time.monotonic()
                device = recorder_device(self.root, identity)
                if not done.is_set():
                    samples.append((start, time.monotonic(), device))

        worker = threading.Thread(target=watch, daemon=True)
        worker.start()
        try:
            reply = run()
        finally:
            done.set()
            worker.join(timeout=1)
        # Only the driver touches self.devices. Discard the entire local batch on timeout.
        if not worker.is_alive() and not reply['returncode']:
            self.timed_samples(identity, reply['stdout'], samples)
        return reply

    def timed_samples(self, identity, output, samples):
        """The local container shares the fixture's monotonic clock. Use complete
        probes after Resume reports encoded frames and before the request to Stop."""
        try:
            value = json.loads(output)
            resumed, live = value['resumed'], value['live']
            ending = value['last'][0]
            encoder, frames = live['progress']['encoder'], live['progress']['framesEncoded']
            if (type(resumed) not in (int, float) or type(ending) not in (int, float)
                    or live['recordingId'] != identity or live['state'] != 'recording'
                    or ENCODERS.get(encoder) != 'vaapi' or type(frames) is not int or frames <= 0):
                return
        except (ValueError, KeyError, TypeError, IndexError):
            return  # A refused, incomplete or malformed command supplies no device evidence.
        for start, end, device in samples:
            if resumed <= start <= end < ending:
                self.sample((identity, encoder), device)

    def observe(self, method, params, result):
        """Use successful resident replies only. Start can precede the first encoded frame,
        and Stop closes the device before the review reports the accumulated count."""
        if method not in ('recording.start', 'recording.inspect', 'recording.pause', 'recording.resume', 'recording.stop'):
            return
        identity, state, progress = result.get('recordingId'), result.get('state'), result.get('progress')
        if (not isinstance(identity, str) or not re.fullmatch('[A-Za-z0-9_-]{1,128}', identity)
                or not isinstance(params, dict) or params.get('id') != identity
                or state not in ('recording', 'paused', 'stopping', 'reviewing') or not isinstance(progress, dict)):
            return
        encoder, frames = progress.get('encoder'), progress.get('framesEncoded')
        if not isinstance(encoder, str) or encoder not in ENCODERS or type(frames) is not int or frames < 0:
            return
        key = identity, encoder
        if state in ('recording', 'paused'):
            previous = self.pending.pop(identity, None)
            if previous and previous != key:
                self.devices.pop(previous, None)  # Relaunch before the first frame.
            if ENCODERS[encoder] == 'vaapi':
                device = recorder_device(self.root, identity)
                if frames or device:
                    self.sample(key, device)
                if not frames:
                    self.pending[identity] = key
        if not frames:
            return
        rows = self.report['recordings']
        row = next((r for r in rows if (r['recordingId'], r['encoder']) == key), None)
        if row is None:
            row = dict(recordingId=identity, encoder=encoder, backend=ENCODERS[encoder], framesEncoded=0,
                       renderNode=None, vendorId=None, vendor=None)
            rows.append(row)
        row['framesEncoded'] = max(frames, row['framesEncoded'])
        if row['backend'] == 'vaapi':
            device = self.devices.get(key) if self.pending.get(identity) != key else None
            node, pci = device or (None, None)
            row.update(renderNode=node, vendorId=pci, vendor=PCI.get(pci))
