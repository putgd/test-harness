"""Private container observations. Neither a GL client nor an encoder inventory proves capture."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import threading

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
address = context.getProcAddress(b'glGetString')
if not address:
    raise SystemExit(1)
get_string = ctypes.CFUNCTYPE(ctypes.c_char_p, ctypes.c_uint)(int(address))
print(json.dumps([app.platformName(), get_string(0x1F01).decode('ascii')]))
SD_GL
"""


def renderer(target, protocol):
    """GL_RENDERER of a native Qt client, independent of the compositor and the clip."""
    result = dict(protocol=protocol, probe='Qt GL_RENDERER', mode='unknown', vendor=None, name=None)
    try:
        reply = json.loads(target.session(GL_CLIENT, timeout=8))
    except (lab.LabError, OSError, ValueError, subprocess.SubprocessError):
        return result
    if (not isinstance(reply, list) or len(reply) != 2
            or reply[0] != {'wayland': 'wayland', 'x11': 'xcb'}[protocol]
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


def recorder_device(root, identity, proc=Path('/proc'), sys_char=Path('/sys/dev/char')):
    """Require the same putgd-record to hold this private working clip and one DRM render device."""
    found = []
    try:
        for process in proc.glob('[0-9]*'):
            try:
                if process.stat().st_uid != os.getuid() or (process / 'exe').readlink().name != 'putgd-record':
                    continue
                paths = [(fd, fd.readlink()) for fd in (process / 'fd').iterdir()]
                if not any(path.is_relative_to(root) and path.parts[-3:] == ('recording', identity, 'working.mkv')
                           for _, path in paths):
                    continue
                devices = {render_device(fd, sys_char) for fd, path in paths
                           if re.fullmatch(r'/dev/dri/renderD[0-9]+', str(path))}
                if len(devices) != 1 or None in devices:
                    return None
                found.append(devices.pop())
            except (FileNotFoundError, PermissionError):
                continue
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
        if requested in ('intel', 'amd'):
            self.report['requestedVendor'] = requested
        self.devices = {}

    @contextmanager
    def timed(self, identity):
        """The timed fixture sends all four commands in one shell call. Sample
        while the clip is open without changing the start/pause/resume clock."""
        done = threading.Event()

        def watch():
            while not done.wait(1):
                device = recorder_device(self.root, identity)
                if device:
                    self.devices[identity] = device
                    return

        worker = threading.Thread(target=watch, daemon=True)
        worker.start()
        try:
            yield
        finally:
            done.set()
            worker.join(timeout=1)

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
        if ENCODERS[encoder] == 'vaapi' and state in ('recording', 'paused') and identity not in self.devices:
            device = recorder_device(self.root, identity)
            if device:
                self.devices[identity] = device
        if not frames:
            return
        rows = self.report['recordings']
        row = next((r for r in rows if (r['recordingId'], r['encoder']) == key), None)
        if row is None:
            row = dict(recordingId=identity, encoder=encoder, backend=ENCODERS[encoder], framesEncoded=0,
                       renderNode=None, vendorId=None, vendor=None)
            rows.append(row)
        row['framesEncoded'] = max(frames, row['framesEncoded'])
        if row['backend'] == 'vaapi' and identity in self.devices:
            node, pci = self.devices[identity]
            row.update(renderNode=node, vendorId=pci, vendor=PCI.get(pci))
