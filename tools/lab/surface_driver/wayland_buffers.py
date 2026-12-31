"""The private Qt client's own pixels on labwc 0.9, which has no toplevel capture.

Relay the private resident's Wayland connections unchanged to the real compositor.
Only observe putgd-ui and putgd-record. Keep their last committed xdg_toplevel
buffers in RAM, never the wire traffic or a file of pixels. The driver still
gets identities, focus and output pixels directly from the compositor.
"""
from collections import deque
import contextlib
import fcntl
import json
import mmap
import os
from pathlib import Path
import select
import socket
import stat
import struct
import threading

from tools.lab.wayland_toplevels import Client, Reader, split_messages


def configure(target, profile, environment):
    """A newer labwc keeps grim -T even on these profiles. Never switch on a capture error."""
    if (profile['desktop'] not in ('fedora44-budgie-wayland', 'ubuntu-budgie-wayland')
            or profile.get('compositor', {}).get('kind') != 'toplevel-pixels'):
        return
    from tools.lab.record_run import session_environment
    display = session_environment()[0]['WAYLAND_DISPLAY']
    if needs_buffers(display):
        target.buffer_witness = Witness(display, target.root + '/runtime')
        profile['compositor']['qt_buffers'] = True
        environment['window_pixels'] = 'putgd-ui and putgd-record wl_shm commits matched against the desktop'


def needs_buffers(display):
    client = Client(display)
    try:
        client.snapshot()
        return ('ext_foreign_toplevel_list_v1' in client.globals
                and 'ext_foreign_toplevel_image_capture_source_manager_v1' not in client.globals)
    finally:
        client.sock.close()


class Submissions:
    """One connection. Follow only wl_shm buffers attached to xdg toplevels."""

    def __init__(self, app_id='putgd-ui'):
        self.app_id = app_id  # executable of the socket peer, never taken from a request
        self.rest = b''
        self.files = deque()
        self.kinds = {1: 'wl_display'}
        self.pools, self.buffers, self.surfaces, self.roles = {}, {}, {}, {}

    def feed(self, data, fds):
        # Descriptors can precede their requests. Qt's raster buffers use one
        # sealed-against-shrink memfd named wayland-shm per pool. Never read
        # transfers (pipes), cursor themes or other clients' files.
        for fd in fds:
            info = os.fstat(fd)
            if stat.S_ISREG(info.st_mode):
                qt = os.readlink('/proc/self/fd/%d' % fd) == '/memfd:wayland-shm (deleted)'
                # Read-only mappings live as long as the pool or any of its
                # buffers. An unsealed file could be truncated under a reader.
                pixels = None
                if (qt and 0 < info.st_size <= 4096 * 4096 * 4
                        and fcntl.fcntl(fd, fcntl.F_GET_SEALS) & fcntl.F_SEAL_SHRINK):
                    pixels = mmap.mmap(fd, info.st_size, access=mmap.ACCESS_READ)
                self.files.append(pixels)
        messages, self.rest = split_messages(self.rest + data)
        if len(self.rest) > 65535 or len(self.files) > 253:
            raise ValueError('incomplete Wayland request')
        for obj, op, payload in messages:
            self.request(obj, op, Reader(payload))

    def request(self, obj, op, r):
        kind = self.kinds.get(obj)
        if kind == 'wl_display' and op == 1:
            self.kinds[r.uint()] = 'wl_registry'
        elif kind == 'wl_registry' and op == 0:
            r.uint()
            interface = r.string()
            r.uint()
            bound = r.uint()
            if interface in ('wl_compositor', 'wl_shm', 'xdg_wm_base'):
                self.kinds[bound] = interface
        elif kind == 'wl_shm' and op == 0:
            pool, size = r.uint(), r.uint()
            pixels = self.files.popleft()
            if pixels is not None and len(pixels) != size:
                raise ValueError('unmatched shm pool')
            self.kinds[pool] = 'wl_shm_pool'
            self.pools[pool] = pixels
        elif kind == 'wl_shm_pool' and op == 0:
            buf, offset, w, h, stride, fmt = struct.unpack('<6I', r.data)
            self.kinds[buf] = 'wl_buffer'
            # wl_shm ARGB8888 / XRGB8888, one untransformed image. Fedora 44's Qt fills each row up to 256 bytes
            # and the whole pool up to a memory page.
            pixels, used = self.pools[obj], stride * h
            if (pixels and offset == 0 and w * 4 <= stride < w * 4 + 256
                    and fmt in (0, 1) and len(pixels) in (used, -(-used // mmap.PAGESIZE) * mmap.PAGESIZE)):
                self.buffers[buf] = (pixels, w, h, stride)
        elif kind == 'wl_shm_pool' and op == 2 and self.pools[obj] is not None:
            raise ValueError('resized Qt pool')
        elif kind == 'wl_shm_pool' and op == 1:
            del self.kinds[obj], self.pools[obj]
        elif kind == 'wl_buffer' and op == 0:
            del self.kinds[obj]
            self.buffers.pop(obj, None)
        elif kind == 'wl_compositor' and op == 0:
            surface = r.uint()
            self.kinds[surface] = 'wl_surface'
            self.surfaces[surface] = {}
        elif kind == 'xdg_wm_base' and op == 2:
            xdg, surface = r.uint(), r.uint()
            self.kinds[xdg] = 'xdg_surface'
            self.roles[xdg] = self.surfaces[surface]
        elif kind == 'xdg_surface' and op == 1:
            top = r.uint()
            self.kinds[top] = 'xdg_toplevel'
            self.roles[top] = self.roles[obj]
        elif kind == 'xdg_toplevel' and op in (2, 3):
            surface = self.roles[obj]
            key, value = ('title' if op == 2 else 'app_id'), r.string()
            if surface.get(key) != value:
                # A new identity needs its own commit, even if it changes back.
                surface.pop('frame', None)
            surface[key] = value
        elif kind in ('xdg_surface', 'xdg_toplevel', 'wl_surface') and op == 0:
            (self.surfaces if kind == 'wl_surface' else self.roles).pop(obj).clear()
            del self.kinds[obj]
        elif kind == 'wl_surface':
            surface = self.surfaces[obj]
            if op == 1:  # attach, including detach and buffers we cannot identify
                buf, x, y = struct.unpack('<Iii', r.data)
                surface['pending'] = self.buffers.get(buf) if not (x or y) else None
            elif op in (7, 8):  # set_buffer_transform / set_buffer_scale
                surface['transform' if op == 7 else 'scale'] = r.uint()
            elif op == 6 and 'pending' in surface:
                # Copy before forwarding commit: after wl_buffer.release Qt
                # may immediately paint a different picture into this buffer.
                pending = surface.pop('pending')
                surface['frame'] = None
                if pending and surface.get('app_id') == self.app_id:
                    pixels, w, h, stride = pending
                    kept = pixels[:stride * h]
                    if stride != w * 4:
                        kept = b''.join(kept[row:row + w * 4] for row in range(0, stride * h, stride))
                    surface['frame'] = (w, h, kept)

    def frames(self, title):
        if self.files or self.rest:
            # A split request or an unmatched descriptor makes this
            # connection's current submission uncertain.
            yield None
            return
        for obj, surface in self.roles.items():
            if (self.kinds[obj] == 'xdg_toplevel' and surface.get('app_id') == self.app_id
                    and surface.get('title') == title):
                yield surface.get('frame') if not surface.get('transform') and surface.get('scale', 1) == 1 else None


def forward(source, destination, observe=None):
    data, fds, flags, _ = socket.recv_fds(source, 65536, 253, socket.MSG_CMSG_CLOEXEC)
    try:
        if flags & socket.MSG_CTRUNC:
            raise OSError('incomplete Wayland descriptors')
        if not data:
            return False
        if observe:
            observe(data, fds)
        sent = socket.send_fds(destination, [data], fds) if fds else 0
        destination.sendall(data[sent:])
        return True
    finally:
        for fd in fds:
            os.close(fd)


class Witness:
    """Two sockets inside this run's mode-0700 directory. No separate service."""

    def __init__(self, display, runtime):
        self.display = display
        self.path = runtime + '/wl'
        self.query = runtime + '/pixels'
        self.clients = {}
        self.lock = threading.Lock()
        self.stopped = threading.Event()
        self.listeners = []

    def start(self):
        for path, handler in ((self.path, self.relay), (self.query, self.picture)):
            listener = socket.socket(socket.AF_UNIX)
            self.listeners.append(listener)
            listener.bind(path)
            listener.listen()
            listener.settimeout(.2)
            threading.Thread(target=self.serve, args=(listener, handler), daemon=True).start()

    def close(self):
        self.stopped.set()
        for listener in self.listeners:
            listener.close()

    def serve(self, listener, handler):
        while not self.stopped.is_set():
            try:
                peer, _ = listener.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            threading.Thread(target=self.handle, args=(peer, handler), daemon=True).start()

    def handle(self, peer, handler):
        with peer, contextlib.suppress(OSError, ValueError, TypeError):
            peer.settimeout(3)
            pid, uid, _ = struct.unpack('3i', peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
            if uid == os.getuid():
                handler(peer, pid)

    def relay(self, peer, pid):
        app_id = None
        with contextlib.suppress(OSError):
            app_id = Path('/proc/%d/exe' % pid).readlink().name
        own = app_id in ('putgd-ui', 'putgd-record')
        with socket.socket(socket.AF_UNIX) as server:
            server.settimeout(3)
            server.connect(self.display)
            if own:
                with self.lock:
                    self.clients[peer] = (pid, Submissions(app_id))

            def observe(data, fds):
                with self.lock:
                    _, stream = self.clients[peer]
                    if stream:
                        try:
                            stream.feed(data, fds)
                        except (OSError, ValueError, KeyError, IndexError, struct.error):
                            # A protocol we don't understand disables the proof,
                            # never the client's connection to the desktop.
                            self.clients[peer] = (pid, None)
            try:
                while not self.stopped.is_set():
                    for source in select.select([peer, server], [], [], .2)[0]:
                        if source is peer:
                            if not forward(peer, server, observe if own else None):
                                return
                        elif not forward(server, peer):
                            return
            finally:
                with self.lock:
                    self.clients.pop(peer, None)

    def picture(self, peer, _):
        with peer.makefile('rb') as request:
            pid, app_id, title = json.loads(request.readline(4096))
        frames = []
        with self.lock:
            for owner, stream in self.clients.values():
                if owner == pid:
                    if stream is None or stream.app_id != app_id:
                        return
                    frames.extend(stream.frames(title))
        if len(frames) == 1 and frames[0]:
            w, h, raw = frames[0]
            rgb = bytearray(w * h * 3)
            rgb[0::3], rgb[1::3], rgb[2::3] = raw[2::4], raw[1::4], raw[0::4]
            peer.sendall(b'P6\n%d %d\n255\n' % (w, h))
            peer.sendall(rgb)
