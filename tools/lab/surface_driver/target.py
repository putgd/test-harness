"""Adapters over the existing lab and physical transports. Run on the QEMU host.

The controller never creates VMs. --run selects an owned lab.py run; --host-profile
selects physical.py's pinned transport, forwarded uinput socket and VNC listener.
"""
import io
import json
from contextlib import contextmanager
from functools import wraps
import os
from pathlib import Path
import re
import select
import shlex
import shutil
import selectors
import stat
import subprocess
import time
import uuid
from tools.lab import desktop_lock, lab, rfb
from tools.lab.physical_host import PhysicalHost
from .api import GuestUnreachable, RecipeBlocked, RecipeFailed
from .catalog import image_modules
from .critical import critical, entry

QT_KEYS = {'Ctrl':'ctrl','Control':'ctrl','Shift':'shift','Alt':'alt','AltGr':'alt_r','Meta':'meta_l','Super':'meta_l',
           'Return':'ret','Enter':'ret','Escape':'esc','Esc':'esc','Space':'spc','Backspace':'backspace',
           'Tab':'tab','Backtab':'tab','Delete':'delete','Insert':'insert','Home':'home','End':'end',
           'PageUp':'pgup','PageDown':'pgdn','Left':'left','Right':'right','Up':'up','Down':'down','Menu':'compose','KeypadEnter':'kp_enter'}
PUNCTUATION = dict(zip('-=[];\'`,./\\', ['minus','equal','bracket_left','bracket_right','semicolon','apostrophe','grave_accent','comma','dot','slash','backslash']))
SHIFTED = dict(zip('!@#$%^&*()_+{}:"~<>?|', '1234567890-=[];\'`,./\\'))


# Seconds for one release: owned-endpoint check, connect and reply. A release
# runs in a critical section, so this also bounds how long it holds a deferred
# recipe deadline or termination. Physical releases add the SSH lock heartbeat
# and the forwarded-endpoint proof.
RELEASE_TIMEOUT = 3.0
PHYSICAL_RELEASE_TIMEOUT = 10.0


@entry
def input_release(review=None, failed=None, label='an input release'):
    """Defer the recipe deadline and termination signals over a bounded step.

    Do not cancel/rearm the timer: a pending deadline must still fail the
    recipe once the step has completed (critical.py). QMP and RFB have socket
    timeouts independent of SIGALRM; releases also have RELEASE_TIMEOUT.
    """
    return critical(review=review, failed=failed, label=label)


PREFLIGHT = r'''
import ctypes.util, importlib, json, os, shutil
session = os.environ.get('XDG_SESSION_TYPE')
commands = ['python3', 'dbus-monitor', 'gdbus']
commands += ['xdotool', 'xprop', 'xwininfo', 'xclip', 'xrandr'] if session == 'x11' else ['wl-paste', 'wl-copy']
missing = [name for name in commands if not shutil.which(name)]
for module, package in [('pyatspi', 'python3-pyatspi'), ('dbus', 'python3-dbus'), ('PyQt6.QtGui', 'python3-pyqt6')]:
    try:
        importlib.import_module(module)
    except (ImportError, ValueError):
        missing.append(package)
if session == 'x11' and not ctypes.util.find_library('X11'):
    missing.append('libX11')
print(json.dumps({'session': session, 'missing': missing}))
'''


# Exact source fingerprint for recovering pre-#860 orphaned keepers only.
# New keepers use the event-driven, run-bound clipboard.py lease.
LEGACY_CLIPBOARD = r'''
import os, signal, sys
from pathlib import Path
from PyQt6.QtCore import QMimeData, QTimer
from PyQt6.QtGui import QGuiApplication
app = QGuiApplication([])
clipboard = app.clipboard()
saved = QMimeData()
source = clipboard.mimeData()
size = 0
if source:
    for mime in source.formats():
        data = source.data(mime)
        size += len(data)
        if size > 32 * 1024 * 1024:
            sys.exit(2)
        saved.setData(mime, data)
state = Path(sys.argv[1])
state.write_text('ready')
restore = False
restored = False
def request(*_):
    global restore
    restore = True
def tick():
    global restore, restored
    if restore and not restored:
        clipboard.setMimeData(saved)
        restored = True
        state.write_text('restored')
    elif restored and not clipboard.ownsClipboard():
        app.quit()
signal.signal(signal.SIGUSR1, request)
timer = QTimer()
timer.timeout.connect(tick)
timer.start(50)
app.exec()
'''


PROBE_SERVER = r'''
import json, os, re, select, signal, socket, subprocess, sys
def stalled(stderr):
    # The fresh child's faulthandler dump (LIMITS['dump']): innermost frames first.
    if isinstance(stderr, bytes):
        stderr = stderr.decode('utf-8', 'replace')
    frames = re.findall(r'line (\d+) in (\w+)', stderr or '')
    if not frames:
        return ' before reporting where it stalled'
    return ' in ' + ' <- '.join(name + ':' + line for line, name in frames[:4])
namespace = {'__name__': 'surface_driver_probe'}
exec(compile(SOURCE, 'surface_driver_probe.py', 'exec'), namespace)
namespace['VERIFIED_HELPER_SHA256'] = HELPER_DIGESTS
namespace['WALK_SECONDS'] = LIMITS['walk']
functions = {'accessible':'accessible', 'geometry':'geometry', 'control':'control_geometry',
             'foreground':'foreground', 'windows':'windows', 'tray':'tray', 'layout':'layout',
             'notification_read':'notification_read', 'server_pid':'server_pid', 'resize':'resize_witness',
             'quickshell_card':'quickshell_card',
             'shell_state':'shell_state', 'compositor_windows':'compositor_windows_probe',
             'clear_screen':'clear_screen', 'live_controls':'live_controls',
             'raise_toplevel':'raise_toplevel'}
def reading_code(name, query):
    # The walk budget starts here, a stall leaves frames on stderr before the kill (12 s unless asked for more), and the
    # probe's own error reaches the caller verbatim instead of a bare non-zero exit (#805).
    return ("import faulthandler as _fh, json as _json, time as _time\n"
            "_fh.dump_traceback_later(" + repr(LIMITS['dump']) + ", exit=False)\n"
            "PROCESS_STARTED = _time.monotonic()\n"
            "try:\n    _reply = {'ok': True, 'result': " + functions[name] + '(' + repr(query) + ")}\n"
            "except Exception as _error:\n"
            "    _reply = {'ok': False, 'error': type(_error).__name__ + ': ' + str(_error),"
            " **getattr(_error, 'probe_reply', dict)()}\n"
            "print(_json.dumps(_reply), flush=True)\n")
def new_interpreter(name, query):
    # Source and query reach the child on stdin only (#726).
    child_source = ("__name__ = 'surface_driver_probe'\n" + SOURCE + "\nVERIFIED_HELPER_SHA256 = " + repr(HELPER_DIGESTS) +
                    "\nWALK_SECONDS = " + repr(LIMITS['walk']) + "\n" + reading_code(name, query))
    return subprocess.run([sys.executable, '-'], input=child_source, capture_output=True, text=True, timeout=LIMITS['kill'])
# The starter: a process that has loaded Python, the probe's source and the libraries it imports, which is most of a
# reading's time, and does nothing else. Every reading is a new process split off from it. The starter never reads the
# desktop, so there is no earlier answer, cache or connection a reading could inherit. nothing_open() checks before each
# split that it holds no connection and no thread. If it ever does, readings start an interpreter each, as they did before.
def nothing_open(channel):
    held = {}
    for fd in os.listdir('/proc/self/fd'):
        try:
            held[int(fd)] = os.path.basename(os.readlink('/proc/self/fd/' + fd))
        except OSError:
            pass    # the listing's own
    more = [name for fd, name in held.items() if fd not in (0, 1, 2, channel.fileno())]
    # ctypes may keep the file of its own library open (Ubuntu 26.04). That is no connection.
    return all(name.startswith('libffi.so') for name in more) and len(os.listdir('/proc/self/task')) == 1
def split_off(code, channel):
    said = [os.memfd_create(name) for name in ('stdout', 'stderr')]
    child = os.fork()
    if not child:
        status = 1
        try:
            os.dup2(said[0], 1)
            os.dup2(said[1], 2)
            for fd in (*said, channel.detach()):
                os.close(fd)
            exec(compile(code, '<reading>', 'exec'), namespace)
            status = 0
        except BaseException:
            sys.excepthook(*sys.exc_info())
        finally:
            os._exit(status)
    watched = os.pidfd_open(child)
    in_time = watched in select.select([watched, channel], [], [], LIMITS['kill'])[0]     # the channel only when the server is gone
    if not in_time:
        os.kill(child, signal.SIGKILL)
    status = os.waitstatus_to_exitcode(os.waitpid(child, 0)[1])
    os.close(watched)
    texts = []
    for fd in said:
        with open(fd, 'rb') as stream:
            stream.seek(0)
            texts.append(stream.read().decode('utf-8', 'replace'))
    return [in_time, status, *texts]
def be_the_starter(channel):
    with open(os.devnull, 'r+b', buffering=0) as nothing:
        os.dup2(nothing.fileno(), 0)    # the requests and the replies are the server's alone
        os.dup2(nothing.fileno(), 1)
    namespace.get('load_libraries', lambda: None)()
    for line in channel.makefile('rb'):
        channel.sendall(json.dumps(split_off(json.loads(line), channel) if nothing_open(channel) else None).encode() + b'\n')
def reading(name, query):
    global starter, answers
    if starter is not None:
        try:
            starter.sendall(json.dumps(reading_code(name, query)).encode() + b'\n')
            reply = json.loads(answers.readline())
        except (OSError, ValueError):
            starter = answers = None
            raise RuntimeError('fresh accessibility probe lost its starter') from None     # it may have run: never ask twice
        if reply is not None:
            in_time, status, stdout, stderr = reply
            if not in_time:
                raise subprocess.TimeoutExpired('reading', LIMITS['kill'], stderr=stderr)
            return subprocess.CompletedProcess('reading', status, stdout, stderr)
        starter = answers = None    # closed, so it ends
    return new_interpreter(name, query)
starter, its_end = socket.socketpair()
answers = starter.makefile('rb')
if not os.fork():
    try:
        answers.close()
        starter.close()
        be_the_starter(its_end)
    finally:
        os._exit(0)
its_end.close()
while True:
    line = sys.stdin.buffer.readline(1024 * 1024 + 1)
    if not line:
        break
    if len(line) > 1024 * 1024 or not line.endswith(b'\n'):
        break
    try:
        request = json.loads(line)
        # AT-SPI keeps client-side caches and a busy recording need not leave
        # its event queue idle. Use a new bounded process for each accessibility
        # observation, over this same SSH channel. X11 geometry/foreground
        # checks stay in-process, so typing and drag steps pay no startup cost.
        name, query = request['probe'], request['query']
        fresh = (name in ('accessible','control','live_controls') or bool(query.get('accessible')) or
                 (name == 'foreground' and (query.get('keyboard_grab') or
                  (bool(query.get('shell_cover')) and query.get('point') is not None))) or
                 (os.environ.get('XDG_SESSION_TYPE') == 'wayland' and
                  name in ('geometry','foreground','windows','layout','compositor_windows','quickshell_card')))
        if fresh:
            try:
                child = reading(name, query)
            except subprocess.TimeoutExpired as expired:
                raise RuntimeError('fresh accessibility probe timed out' + stalled(expired.stderr)) from None
            if child.returncode:
                raise RuntimeError('fresh accessibility probe exited unsuccessfully')
            response = json.loads(child.stdout)
        else:
            result = namespace[functions[name]](query)
            response = {'ok':True, 'result':result}
    except Exception as error:
        response = {'ok':False, 'error':type(error).__name__ + ': ' + str(error)}
    sys.stdout.write(json.dumps(response) + '\n')
    sys.stdout.flush()
'''


def probe_limits():
    """Seconds one accessibility request may take: its walk, the child's stall dump, the child's end, and the wait for the reply.

    A slow machine needs more than the usual 7.5 s for a large tree. Only the map suite asks for more, with
    PUTGD_PROBE_WALK_SECONDS in the driver's environment; every other run keeps 7.5, 11, 12 and 15 s.
    """
    walk = min(60, max(7.5, float(os.environ.get('PUTGD_PROBE_WALK_SECONDS') or 7.5)))
    return {'walk': walk, 'dump': walk + 3.5, 'kill': walk + 4.5, 'reply': walk + 7.5}


def installed_helper_digests(run):
    """Read helper identities from the controller's receipt, never a guest pathname."""
    path = Path(run)/'package.json'
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return {}
    except OSError:
        raise RecipeBlocked('installation receipt cannot provide trusted helper identities') from None
    try:
        with os.fdopen(fd) as stream:
            metadata = os.fstat(stream.fileno())
            if not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.getuid():
                raise ValueError('unowned receipt')
            data = stream.read(1024*1024+1)
        if len(data) > 1024*1024:
            raise ValueError('oversized receipt')
        receipt = json.loads(data)
        if not isinstance(receipt, dict) or not isinstance(receipt.get('installedBinarySha256'), dict):
            raise ValueError('missing installed identities')
        result = {}
        # putgd-kde-region is the helper's name in builds before the Wayland move.
        # On an X11 desktop with no helper for it, putgd itself draws the selector.
        for name in ('putgd-capture', 'putgd-region', 'putgd-kde-region', 'putgd-record', 'putgd-ui', 'putgd'):
            digest = receipt['installedBinarySha256'].get('/usr/bin/'+name)
            if digest is not None:
                if not isinstance(digest, str) or len(digest) != 64 or any(c not in '0123456789abcdef' for c in digest):
                    raise ValueError('invalid installed identity')
                result[name] = digest
        return result
    except (ValueError, OSError, UnicodeError):
        raise RecipeBlocked('installation receipt cannot provide trusted helper identities') from None


class ProbeDeadline(Exception):
    """A wait shortened by the caller's deadline ran out; the reply is still coming."""


def probe_mutates(name, query):
    """Probe requests that act on the desktop rather than only observing it."""
    return name == 'foreground' and bool(query.get('raise') or query.get('settle'))


def qcodes(chord):
    parts = chord[:-2].split('+')+['+'] if chord.endswith('++') else (chord.split('+') if chord != '+' else ['+'])
    result = []
    for part in parts:
        if part=='Backtab':
            result+=['shift','tab']
        elif part in QT_KEYS:
            result.append(QT_KEYS[part])
        elif len(part) == 1 and part in SHIFTED:
            result += ['shift', PUNCTUATION.get(SHIFTED[part], SHIFTED[part])]
        elif len(part) == 1 and (part.isascii() and part.isalnum() or part in PUNCTUATION):
            result.append(PUNCTUATION.get(part, part.lower()))
        elif part.lower() in {f'f{i}' for i in range(1, 13)}:
            result.append(part.lower())
        else:
            raise RecipeBlocked('QMP US keyboard cannot type portable key ' + repr(part))
    return list(dict.fromkeys(result))


def vnc_keysyms(codes):
    """RFB key names for one chord of qcodes.

    An RFB keysym names the character itself, not a key position. x11vnc's
    modifier tweak releases Shift to produce exactly the keysym it receives, so
    Shift plus the unshifted keysym typed "history copy.png" for "History copy.png"
    on Mint (m74). A shifted character is therefore sent as its own keysym; Shift
    stays pressed for servers that map keysyms to key positions.
    """
    aliases = {'meta_l': 'super', 'compose': 'menu', 'spc': ' ', 'pgup': 'pageup', 'pgdn': 'pagedown',
               **{v: k for k, v in PUNCTUATION.items()}}
    names = [aliases.get(c, c) for c in codes]
    if 'shift' in names:
        unshifted = {v: k for k, v in SHIFTED.items()}
        names = [(name.upper() if name.isalpha() else unshifted.get(name, name)) if len(name) == 1 else name
                 for name in names]
    return names


def checked_socket(path):
    if not path.startswith('/') or len(path.encode('utf-8')) > 107:
        raise RecipeBlocked('resolved Unix socket exceeds 107 UTF-8 bytes or is not absolute: ' + path)
    return path


def only_unreachable(error, stop=None):
    """Whether every blocked step behind ``error`` was the guest being unreachable.

    A later transport failure can replace an earlier refusal the guest answered (the clipboard keeper
    failed, then the exact stop lost SSH). The chain keeps both, and an answer keeps the guest from being
    retired as lost. ``stop`` is an exception already being handled when the step ran (a fixture setup
    failure): Python chains it, but it is not this step's, so the walk ends there.
    """
    seen = False
    while error is not None and error is not stop:
        if isinstance(error, RecipeBlocked):
            if not isinstance(error, GuestUnreachable):
                return False
            seen = True
        error = error.__context__ or error.__cause__
    return seen


def desktop_transport(function):
    @wraps(function)
    def invoke(*args, **kwargs):
        try:
            if verify := getattr(args[0], '_verify_endpoints', None):
                verify()
            args[0].heartbeat(force=True)
            return function(*args, **kwargs)
        except RecipeBlocked:
            raise
        except (OSError, RuntimeError) as error:
            raise RecipeBlocked(function.__name__.strip('_')+' desktop transport unavailable: '+type(error).__name__) from error
    return invoke


class Target:
    before_key = None       # what the driver has to wait for before a key, set by it
    _virtual_outputs = None
    _mouse_is_new = False     # connected, and not yet moved
    _in_gesture = False
    _kwin_buttons = False
    _kwin_mouse = None
    _modifiers_pending = False
    _modifier_observer = None
    CLEANUP_SECONDS = 20        # for put.gd's own processes to end and for the private folder to be at rest

    def __init__(self, *, run=None, host_profile=None, session_root=None, bin_dir=None, app_executable="putgd", placement=None):
        self.physical = PhysicalHost(json.loads(Path(host_profile).read_text())) if host_profile else None
        self.run = self.physical.run if self.physical else Path(run).resolve()
        if self.physical:
            self.info = {'id':self.physical.config['name'], 'profile': self.physical.config['profile']['name']}
        else:
            self.info = lab.state(self.run)
        self.root = session_root or '/tmp/sd-' + uuid.uuid4().hex[:8]
        self.socket = checked_socket(self.root + '/runtime/putgd/session.sock')
        checked_socket(str(self.run / 'qmp.sock'))
        self.started = False
        self.first_start = {}           # seconds: the font list, and put.gd's own first start (start)
        self.bin_dir = bin_dir
        self.app_executable = app_executable
        self.buffer_witness = None
        self.monitor_pid = None
        self._rfb = None
        self.before_picture = None      # what must happen before the display is read; it returns what must happen after (recordings.viewer_away)
        self._lock = None
        self._last_heartbeat = 0
        self._lock_valid_until = 0
        self._created_root = False
        self.clipboard_pid = None
        self.placement = placement or ('native' if self.physical else 'guest')
        self.clipboard_report = {}
        self._outputs = None
        self._probe_process = None
        self._probe_buffer = b''
        self._probe_source = None
        self._probe_failed = False
        self._probe_stale = 0
        self._probe_stale_since = None
        self._probe_failure = None
        self._io_deadline = None

    def io_timeout(self, default):
        """Seconds for one transport step: ``default``, clipped to an open release budget."""
        deadline = getattr(self, '_io_deadline', None)
        if deadline is None:
            return default
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError('input release budget exhausted')
        return remaining if default is None else min(default, remaining)

    @contextmanager
    def _release_budget(self):
        self._io_deadline = time.monotonic() + (PHYSICAL_RELEASE_TIMEOUT if self.physical else RELEASE_TIMEOUT)
        try:
            yield
        finally:
            self._io_deadline = None

    def require_lock(self, host, session):
        self._lock = (host, session)
        self.heartbeat(force=True)

    @contextmanager
    def one_gesture(self):
        """Confirm the desktop lock once for the clicks inside, not around each press and release.

        Each check starts a process. Four of them can stretch a double-click past the desktop's limit (400 ms).
        """
        self.heartbeat(force=True)
        self._in_gesture = True
        try:
            yield
        finally:
            self._in_gesture = False

    def heartbeat(self, force=False):
        if not self._lock:
            return
        force = force and not self._in_gesture
        # CLOCK_BOOTTIME includes suspend; a desktop lease keeps aging asleep.
        now=time.clock_gettime(time.CLOCK_BOOTTIME)
        if not force and now-self._last_heartbeat<60 and now<self._lock_valid_until:
            return
        from tools.lab import desktop_lock
        host,session=self._lock
        payload={'host':host,'session':session,'action':'heartbeat'}
        script="python3 - <<'SD_LOCK'\n"+desktop_lock.remote_script(payload)+'\nSD_LOCK\n'
        try:
            value=json.loads(self.physical.ssh(self.run,script,timeout=self.io_timeout(60)))
        except (lab.LabError,OSError,ValueError,subprocess.TimeoutExpired) as error:
            raise RecipeBlocked('physical desktop lock heartbeat unavailable') from error
        expiry=value.get('expiresInSeconds',0)
        if (not value.get('ok') or value.get('state')!='held' or type(expiry) not in (int,float)
                or not time.clock_gettime(time.CLOCK_BOOTTIME)-now+1 < expiry <= desktop_lock.MAX_MINUTES*60):
            raise RecipeBlocked('physical desktop lock is no longer held by this session')
        self._last_heartbeat=time.clock_gettime(time.CLOCK_BOOTTIME)
        self._lock_valid_until=now+max(0,expiry-1)

    def _on_this_machine(self):
        """Whether the driver runs on the desktop's own machine (physical_host.py, "transport": "local")."""
        return getattr(self.physical, 'endpoint', None) == 'local'

    def _own_session(self, timeout):
        """The desktop session's environment, read from its live shell again for every command and never kept."""
        from tools.lab.record_run import RunError, session_environment
        try:
            return session_environment(timeout)[0]
        except (RunError, OSError, subprocess.TimeoutExpired) as error:
            raise lab.LabError('no desktop session on this machine') from error

    def _command_here(self, command, given, timeout):
        """COMMAND in the private session on this machine, with GIVEN on its stdin and never in an argument.

        What the ssh route does with three more interpreters: one to read the session's environment there, one to
        bring the exit status and both outputs back apart, and for the CLI one to hand over its parameters.
        """
        self.heartbeat(force=True)
        try:
            result = subprocess.run([*self.physical.ssh_arguments, self.physical.endpoint, 'set -eu\n' + self.prefix() + 'exec ' + command],
                                    input=given, env={**os.environ, **self._own_session(timeout)}, text=True, capture_output=True, timeout=timeout)
        except (lab.LabError, OSError, subprocess.TimeoutExpired, ValueError) as error:
            # In the ssh route's words. Never GuestUnreachable: there is no machine in between that could be lost.
            raise RecipeBlocked('target session command unavailable: LabError exit 1') from error
        return {'returncode': result.returncode, 'stdout': result.stdout, 'stderr': result.stderr}

    def session(self, body, timeout=60):
        # lab.guest_session discovers the native bus and absolute Wayland socket
        # before the private runtime is substituted. Reuse exactly that path.
        if self._on_this_machine():
            exports = ''.join('export '+k+'='+shlex.quote(v)+'\n' for k,v in self._own_session(timeout).items())
            return self.physical.ssh(self.run, 'set -eu\n' + exports + body, timeout)
        if self.physical:
            profile = self.physical.config['profile']
            from tools.lab.record_run import session_environment
            # Send the existing helper to the desktop, never discover workstation DISPLAY.
            import inspect
            from tools.lab.record_run import SESSION_VARIABLES
            code = 'import os,subprocess,json\nfrom pathlib import Path\nclass RunError(RuntimeError):pass\n'
            code += 'SESSION_VARIABLES=' + repr(SESSION_VARIABLES) + '\n' + inspect.getsource(session_environment)
            code += '\ne,_=session_environment();print(json.dumps(e))\n'
            native = json.loads(self.physical.ssh(self.run, 'python3 - <<\'PY\'\n' + code + 'PY\n', timeout))
            prefix = 'set -eu\n' + ''.join('export '+k+'='+shlex.quote(v)+'\n' for k,v in native.items())
            return self.physical.ssh(self.run, prefix + body, timeout)
        return lab.guest_session(self.run, body, timeout=timeout)

    def prefix(self):
        root = shlex.quote(self.root)
        # The tray's calendar override (a lab preview of the seasonal glyphs, docs/design/appearance.md).
        season = os.environ.get('PUTGD_TRAY_CALENDAR_NOW', '')
        if season and not re.fullmatch(r'\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}(?::\d{2})?)?', season):
            raise RecipeBlocked('PUTGD_TRAY_CALENDAR_NOW must be a local ISO date or date and time')
        season = 'export PUTGD_TRAY_CALENDAR_NOW=' + season + '\n' if season else ''
        # session() (and the probe/clipboard native-session bootstrap) supplies
        # the real desktop runtime here. Preserve its PipeWire endpoint before
        # isolating the resident's session socket and other runtime files.
        return (season + 'umask 077\nexport QT_LINUX_ACCESSIBILITY_ALWAYS_ON=1\n'
                'export PIPEWIRE_RUNTIME_DIR="${XDG_RUNTIME_DIR:?native session runtime required}"\n') + ('export PATH='+shlex.quote(self.bin_dir)+':"$PATH"\n' if self.bin_dir else '') + ''.join('export '+key+'='+root+'/'+suffix+'\n' for key,suffix in (
            ('XDG_CONFIG_HOME','config'),('XDG_DATA_HOME','data'),('XDG_STATE_HOME','state'),
            ('XDG_CACHE_HOME','cache'),('XDG_RUNTIME_DIR','runtime')))

    def execute(self, script, timeout=60):
        if self._on_this_machine():
            return self._command_here('sh -s', script, timeout)
        # Shell commands include resident launch, raises and CLI mutations. Treat
        # every physical execute as mutating rather than infer safety from text.
        self.heartbeat(force=bool(self.physical))
        code = 'import subprocess,json\np=subprocess.run(["sh","-s"],input='+repr(script)+',text=True,capture_output=True,timeout='+repr(timeout)+')\nprint(json.dumps({"returncode":p.returncode,"stdout":p.stdout,"stderr":p.stderr}))\n'
        try:
            return json.loads(self.session(self.prefix() + "python3 - <<'SD_PY'\n" + code + 'SD_PY\n', timeout + 10))
        except (lab.LabError, subprocess.TimeoutExpired, ValueError) as error:
            # Only the fixed exit status crosses the evidence boundary: 255 is SSH itself.
            status = re.search(r'\(exit (\d+)\)', str(error))
            # Only ssh's own connection failure (exit 255) or a timeout the host detects means the guest was
            # not reached. Any other exit is the remote command's, so the guest answered.
            unreachable = isinstance(error, subprocess.TimeoutExpired) or bool(status and status[1] == '255')
            raise (GuestUnreachable if unreachable else RecipeBlocked)(
                'target session command unavailable: ' + type(error).__name__ + (' exit ' + status[1] if status else '')) from error

    def identity(self):
        code="""import json,os,platform
release=platform.freedesktop_os_release()
print(json.dumps({'hostname':platform.node(),'kernel':platform.release(),'machine':platform.machine(),
                  'os':{k:release.get(k) for k in ('ID','VERSION_ID','VARIANT_ID')},
                  'session_type':os.environ.get('XDG_SESSION_TYPE'),
                  'desktop':os.environ.get('XDG_CURRENT_DESKTOP'),
                  'qt_platform':os.environ.get('QT_QPA_PLATFORM')}))
"""
        result=self.execute("python3 - <<'SD_IDENTITY'\n"+code+'SD_IDENTITY\n')
        if result['returncode']:
            raise RecipeBlocked('native target identity unavailable')
        return json.loads(result['stdout'])

    def start(self, *, first_launch=False):
        self.preflight()
        available=self.execute('command -v '+shlex.quote(self.app_executable)+' >/dev/null && command -v putgd-cli >/dev/null')
        if available['returncode']:
            raise RecipeBlocked(self.app_executable+' and putgd-cli must be installed before the surface run')
        result = self.execute('test ! -e '+shlex.quote(self.root)+' && mkdir -m 700 '+shlex.quote(self.root)+' && mkdir -m 700 '+
                              ' '.join(shlex.quote(self.root+'/'+s) for s in ('runtime','config','data','cache','state','files')))
        if result['returncode']:
            raise RecipeBlocked('private session directory already exists or cannot be created')
        self._created_root = True
        # Hyprland's IPC sockets live under the session's runtime directory, and put.gd
        # finds them through XDG_RUNTIME_DIR. Point the private runtime at that one
        # directory only; the session socket and everything else stay private.
        linked = self.execute('[ -z "${HYPRLAND_INSTANCE_SIGNATURE:-}" ] || ln -s "$PIPEWIRE_RUNTIME_DIR/hypr" '
                              + shlex.quote(self.root + '/runtime/hypr'))
        if linked['returncode']:
            raise RecipeBlocked('cannot give the private runtime the Hyprland IPC directory')
        self.preserve_clipboard()
        if not first_launch:
            # Use the checked-in schema example as a baseline; discard every
            # provider and credential reference before sending it to the guest.
            document = json.loads((Path(__file__).resolve().parents[3] / 'config/development.example.json').read_text())
            document['profiles'] = []
            document['actions'] = {name: {'destination':'local', 'profileId':None, 'shortcut':''}
                                   for name in ('region','window','desktop','clipboard','edit')}
            document['actions']['record'] = {'shortcut':''}
            document['archive'].update(root=self.root+'/files', keepUploads=True)
            document['preferences']['launchAtLogin'] = False
            # No lab resident may add to the public version count.
            document['preferences']['updates'] = {'check':False, 'versionCount':False}
            code = 'import os,json\nfrom pathlib import Path\np=Path(os.environ["XDG_CONFIG_HOME"])/"putgd"\np.mkdir(mode=0o700)\nwith (p/"config.json").open("x") as f: json.dump('+repr(document)+',f)\n'
            seeded = self.execute("python3 - <<'SD_SEED'\n"+code+'SD_SEED\n')
            if seeded['returncode']:
                raise RecipeBlocked('cannot seed private local-only configuration before resident launch')
        # Only the resident and its children use this socket. Probes, grim
        # and the independent clipboard witness keep their direct connections.
        display = ''
        if self.buffer_witness:
            checked_socket(self.buffer_witness.query)
            checked_socket(self.buffer_witness.path)
            self.buffer_witness.start()
            display = 'WAYLAND_DISPLAY=' + shlex.quote(self.buffer_witness.path) + ' '
        self.build_font_list()
        launched = time.monotonic()
        result = self.execute('nohup env PUTGD_VERSION_COUNT=0 '+display+shlex.quote(self.app_executable)+' --background > '+shlex.quote(self.root+'/app.log')+' 2>&1 < /dev/null &')
        if result['returncode']:
            raise RecipeBlocked('could not start isolated resident')
        self.started = True
        self._owns_root = True
        deadline = time.monotonic() + 25
        while True:
            response = self.cli('capabilities')
            if response['returncode'] == 0:
                envelope = json.loads(response['stdout'])
                if envelope.get('ok'):
                    self.first_start['app'] = round(time.monotonic() - launched, 1)
                    from .appimage import prepare
                    prepare(self)
                    return envelope['result']
            if time.monotonic() > deadline:
                raise RecipeBlocked('isolated resident did not answer capabilities; private app.log retained')
            time.sleep(.25)

    def build_font_list(self):
        """Build the list of fonts that every desktop keeps, before put.gd starts here for the first time.

        The run's private cache is empty, so the first program that draws text builds it. That was the capture helper: with Aurora's
        large fonts it took 4 to 10 s, and put.gd gives up after 10 s (scroll_helper_failed, 2026-12-31). A person's desktop has the list
        already. How long this took and how long put.gd took by itself is noted at the first capture (DriverContext._first_capture)."""
        begun = time.monotonic()
        built = self.execute('command -v fc-list >/dev/null && timeout -k 5 45 fc-list >/dev/null 2>&1')
        self.first_start['fonts'] = None if built['returncode'] else round(time.monotonic() - begun, 1)

    def preflight(self):
        result = self.execute("python3 - <<'SD_PREFLIGHT'\n" + PREFLIGHT + '\nSD_PREFLIGHT\n')
        if result['returncode']:
            raise RecipeBlocked('surface preflight could not run python3 on target', issue=709)
        report = json.loads(result['stdout'])
        if report['session'] not in ('x11', 'wayland'):
            raise RecipeBlocked('surface preflight needs a native X11 or Wayland session', issue=709)
        if report['missing']:
            raise RecipeBlocked('surface preflight missing target tools: ' + ', '.join(report['missing']) +
                                '; provision distro packages before starting recipes', issue=709)
        return report

    def preserve_clipboard(self):
        from .clipboard import Lease
        self._clipboard_lease = Lease(self, LEGACY_CLIPBOARD)
        self.clipboard_report = self._clipboard_lease.report
        self._clipboard_lease.start()
        self.clipboard_pid = self._clipboard_lease.identity['pid']

    @entry
    def restore_clipboard(self):
        with critical(label='clipboard restoration'):
            lease = getattr(self, '_clipboard_lease', None)
            if lease is None:
                return
            lease.close()
            self.clipboard_pid = None

    def cli(self, *args, timeout=60):
        # JSON never becomes a process argument, including in the CLI child.
        if not args:
            raise RecipeBlocked('CLI method required')
        payload = args[1] if len(args) > 1 else '{}'
        if self._on_this_machine():
            return self._command_here(shlex.join(['putgd-cli','--socket',self.socket,'--params-stdin',args[0]]), payload, timeout)
        code = 'import subprocess,sys\np=subprocess.run('+repr(['putgd-cli','--socket',self.socket,'--params-stdin',args[0]])+',input='+repr(payload.encode())+',stdout=subprocess.PIPE,stderr=subprocess.PIPE)\nsys.stdout.buffer.write(p.stdout);sys.stderr.buffer.write(p.stderr);sys.exit(p.returncode)\n'
        return self.execute("python3 - <<'SD_CLI'\n"+code+'SD_CLI\n', timeout)

    def probe(self, name, query, source, timeout=15):
        """One owned SSH channel, with a fresh native witness for every request.

        Keeping the X11 interpreter alive removes SSH startup from each
        character and drag step. Each accessibility read is a new process on
        that channel, with connections of its own. No witness is cached; a lost channel blocks input.
        A request that can change the desktop (foreground raise: xdotool
        windowactivate/windowraise) forces the lock heartbeat, like real input.
        """
        started = time.monotonic()
        self.heartbeat(force=probe_mutates(name, query))
        if self._probe_failed:
            detail = getattr(self,'_probe_failure',None)
            raise RecipeBlocked('persistent desktop probe failed; '+(detail+'; ' if detail else '')+
                                'start a new run before further input')
        if self._probe_process is None:
            digests = installed_helper_digests(self.run)
            # Discover through the same native-session adapter as one-shot
            # probes. Only desktop connection variables cross this boundary.
            keys = ('DISPLAY','XAUTHORITY','DBUS_SESSION_BUS_ADDRESS','XDG_SESSION_TYPE',
                    'XDG_CURRENT_DESKTOP','WAYLAND_DISPLAY','QT_QPA_PLATFORM',
                    'XDG_RUNTIME_DIR','XDG_CONFIG_DIRS','XDG_DATA_DIRS','HYPRLAND_INSTANCE_SIGNATURE')
            script = "python3 - <<'SD_PROBE_ENV'\nimport os,json\nprint(json.dumps({k:os.environ[k] for k in " + repr(keys) + " if k in os.environ}))\nSD_PROBE_ENV\n"
            native = json.loads(self.session(script, timeout=timeout))
            command = 'set -eu\n' + ''.join('export '+k+'='+shlex.quote(v)+'\n' for k,v in native.items())
            # A static bootstrap reads the server source from stdin; source and
            # queries never enter either the SSH or guest process command line.
            bootstrap = "import json,sys;exec(compile(json.loads(sys.stdin.buffer.readline()),'surface_probe_server','exec'))"
            command += self.prefix() + 'exec python3 -u -c ' + shlex.quote(bootstrap)
            args = self.physical.ssh_arguments + [self.physical.endpoint] if self.physical else lab.ssh_args(self.run)
            self._probe_process = subprocess.Popen(args+[command], stdin=subprocess.PIPE,
                                                   stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
            self._probe_source = source
            self._probe_bootstrap = (json.dumps('SOURCE='+repr(source)+'\nHELPER_DIGESTS='+repr(digests)+'\nLIMITS='+repr(probe_limits())+'\n'+PROBE_SERVER)+'\n').encode()
        elif source != self._probe_source:
            self._probe_failed = True
            raise RecipeBlocked('desktop probe source changed during the run; start a new identified run')
        process = self._probe_process
        payload = (json.dumps({'probe':name,'query':query})+'\n').encode()
        if len(payload) > 1024 * 1024:
            raise RecipeBlocked('desktop probe request exceeded 1 MiB')
        # Session discovery/startup spends this same request budget. Do not
        # dispatch a request once it has expired or renew it after startup.
        deadline = started + timeout
        if time.monotonic() >= deadline:
            raise RecipeBlocked(name+' probe budget exhausted before dispatch; no request sent')
        sent_all = replied = False
        try:
            if getattr(self, '_probe_stale', 0):
                self._drain_stale(process, name, started, timeout, deadline)
            payload = getattr(self, '_probe_bootstrap', b'') + payload
            self._probe_bootstrap = b''
            remaining_payload = memoryview(payload)
            while remaining_payload:
                sent = process.stdin.write(remaining_payload)
                if not sent:
                    raise RecipeBlocked('persistent desktop probe request was not sent')
                remaining_payload = remaining_payload[sent:]
            sent_all = True
            sent_at = time.monotonic()
            line = self._read_probe_line(process, name, started, timeout, deadline)
            replied = True
            return json.loads(line)
        except ProbeDeadline as error:
            # The caller's deadline cut the wait short, not the channel (#834):
            # one reply stays outstanding and the next request drains it.
            if sent_all and not replied:
                self._probe_stale = getattr(self, '_probe_stale', 0) + 1
                self._probe_stale_since = getattr(self, '_probe_stale_since', None) or sent_at
            raise RecipeBlocked(str(error)) from None
        except RecipeBlocked as error:
            self._probe_failed = True
            self._probe_failure_note(name,started,timeout,error.reason)
            raise
        except (OSError, ValueError) as error:
            self._probe_failed = True
            self._probe_failure_note(name,started,timeout,type(error).__name__)
            raise RecipeBlocked('persistent desktop probe transport unavailable; '+self._probe_failure) from error
        except BaseException as error:
            # A recipe alarm after the whole request went out and before its
            # reply was read leaves exactly one reply outstanding: resync.
            # Anything else (partial request, drain interrupted) poisons.
            if sent_all and not replied and isinstance(error, Exception):
                self._probe_stale = getattr(self, '_probe_stale', 0) + 1
                self._probe_stale_since = getattr(self, '_probe_stale_since', None) or sent_at
            else:
                self._probe_failed = True
                self._probe_failure_note(name,started,timeout,'interrupted by '+type(error).__name__)
            raise

    def _drain_stale(self, process, name, started, timeout, deadline):
        """Read and discard replies a deadline abandoned, within this request's budget.

        The server answers every request within its fresh-child bound (probe_limits: 12 s).
        A reply still missing its 'reply' limit after it was sent means
        the channel is lost (poison). If this request's own budget ends
        first, nothing is dispatched and the reply stays outstanding.
        """
        while self._probe_stale:
            lost = self._probe_stale_since + probe_limits()['reply']
            if time.monotonic() >= lost:
                raise RecipeBlocked('an abandoned persistent desktop probe reply never arrived; further input withheld; '
                                    'start a new run')
            try:
                self._read_probe_line(process, name, started, timeout, min(deadline, lost))
            except ProbeDeadline:
                if time.monotonic() >= lost:
                    raise RecipeBlocked('an abandoned persistent desktop probe reply never arrived; further input withheld; '
                                        'start a new run') from None
                raise ProbeDeadline(name+' probe: an earlier reply outlived the recipe deadline and is still '
                                    'outstanding; no request sent; the next request resynchronizes') from None
            self._probe_stale -= 1
            self._probe_stale_since = time.monotonic() if self._probe_stale else None

    def _read_probe_line(self, process, name, started, timeout, deadline):
        with selectors.DefaultSelector() as ready:
            ready.register(process.stdout, selectors.EVENT_READ)
            while b'\n' not in self._probe_buffer:
                remaining = deadline-time.monotonic()
                if remaining <= 0 or not ready.select(remaining):
                    status = process.poll()
                    state = 'SSH process still running; reply outstanding' if status is None else 'SSH exit '+str(status)
                    detail = '%s; elapsed %.3fs, budget %.3fs; ' % (name, time.monotonic()-started, timeout) + state
                    if status is None and timeout < probe_limits()['reply']:
                        raise ProbeDeadline('persistent desktop probe reply outlived the recipe deadline: '+detail+
                                            '; the next request resynchronizes')
                    raise RecipeBlocked('persistent desktop probe timed out: '+detail+'; further input withheld; start a new run')
                data = os.read(process.stdout.fileno(),65536)
                if not data:
                    raise RecipeBlocked('persistent desktop probe closed during '+name+
                                        '; SSH exit '+str(process.poll())+'; further input withheld')
                self._probe_buffer += data
                if len(self._probe_buffer) > 16 * 1024 * 1024:
                    raise RecipeBlocked('desktop probe response exceeded 16 MiB')
        line, self._probe_buffer = self._probe_buffer.split(b'\n',1)
        return line

    def _probe_failure_note(self,name,started,timeout,reason):
        # Record transport state without request values or stderr. The failure
        # flag is set before this diagnostic, including on recipe alarms.
        try:
            status = self._probe_process.poll()
        except OSError:
            status = 'unknown'
        state = 'SSH process still running; reply outstanding' if status is None else 'SSH exit '+str(status)
        self._probe_failure = name+'; '+reason+'; elapsed %.3fs, budget %.3fs; '%(time.monotonic()-started,timeout)+state

    def _close_probe(self):
        process = getattr(self, '_probe_process', None)
        if process is None:
            return
        process.stdin.close()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.terminate()  # Only the SSH child this Target started.
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=2)
        process.stdout.close()
        self._probe_process = None

    def _kwin_eis_profile(self):
        if getattr(self, '_kwin_eis_flag', None) is None:
            from .profiles import load_profile
            name = self.info.get('profile')
            try:
                self._kwin_eis_flag = bool(name and load_profile(name).get('kwin_eis_mouse'))
            except (FileNotFoundError, ValueError, OSError):
                self._kwin_eis_flag = False
        return self._kwin_eis_flag

    def _kwin_input(self, action, *args):
        """One EIS connection for the recipe process. Never fall back to another transport after an input."""
        from tools.lab.desktop_input import NoInput, Plasma
        config = self.physical.config if self.physical else {}
        if not (desktop_lock.in_container() and getattr(self, '_verify_endpoints', None)
                and self.placement == 'native' and config.get('name') == 'container'
                and config.get('transport') == 'local' and config.get('host') in ('127.0.0.1', '::1')
                and self._kwin_eis_profile() and not (self.run / 'qmp.sock').exists()
                and os.environ.get('DBUS_SESSION_BUS_ADDRESS') == 'unix:path=/run/user/%d/bus' % os.getuid()):
            raise RecipeBlocked('KWin input requires a local container session with KWin EIS mouse enabled')
        if self._kwin_mouse is None:
            if action not in ('rel', 'move_to'):
                raise RecipeBlocked('KWin pointer was not positioned')
            try:
                from gi.repository import GLib
            except ImportError as error:
                raise RecipeBlocked('KWin input requires PyGObject') from error
            try:
                mouse = Plasma(absolute=True)
                mouse.prepare_pointer(absolute=True) if action == 'move_to' else mouse.prepare_pointer()
                self._kwin_mouse = mouse
            except (GLib.Error, NoInput, AttributeError) as error:
                raise RecipeBlocked('KWin input server unavailable: ' + type(error).__name__) from error
        try:
            self.io_timeout(10)  # refuse a release whose endpoint check spent its whole budget
            getattr(self._kwin_mouse, action)(*args)
        except NoInput as error:
            raise RecipeBlocked(str(error)) from error

    @desktop_transport
    def kwin_move(self, dx, dy):
        self._require_released_modifiers()
        self._kwin_input('rel', dx, dy)

    @desktop_transport
    def kwin_pointer(self, x, y):
        self._require_released_modifiers()
        self._kwin_input('move_to', x, y)

    @desktop_transport
    def kwin_wheel(self, clicks):
        self._require_released_modifiers()
        self._kwin_input('wheel', clicks)

    @contextmanager
    def kwin_buttons(self):
        """Use the positioned mouse for both halves of this gesture, including an interrupted hold."""
        previous = self._kwin_buttons
        self._kwin_buttons = True
        try:
            yield
        finally:
            self._kwin_buttons = previous

    def release_pointer(self, x, y, width, height, button='left', head=0):
        try:
            with self._release_budget():
                self._release_pointer(x,y,width,height,button,head)
        except RecipeBlocked as error:
            if not self.physical:
                raise
            host = self._lock[0] if self._lock else self.physical.config['name']
            raise RecipeBlocked('physical desktop '+host+': '+button+' button may still be pressed; '
                                'release withheld or unconfirmed; check the desktop ('+error.reason+')') from error

    def release_events(self, events, head=None):
        """Button-up events only, within the release budget."""
        with self._release_budget():
            self.events(events, head)

    def release_keys(self, codes):
        with self._release_budget():
            self.key_state(codes, False)

    @desktop_transport
    def _release_pointer(self, x, y, width, height, button='left', head=0):
        """Release at the current guest position, without another absolute move."""
        if self._virtual_outputs is not None:
            return self._virtual_outputs.release(button)
        if self._kwin_buttons:
            if button in ('wheel-up', 'wheel-down'):
                return None
            return self._kwin_input('button', button, False)
        if self.physical and not (self.run / 'qmp.sock').exists():
            # RFB requires coordinates in every pointer packet. Reuse the last
            # dispatched position, never the unvisited drag endpoint.
            connection = self.vnc()
            connection.sock.settimeout(self.io_timeout(10))
            try:
                connection.pointer_button(x,y,button,False)
            finally:
                connection.sock.settimeout(10)
        else:
            lab.input_events(self.run,[{'type':'btn','data':{'button':button,'down':False}}],
                             timeout=self.io_timeout(10))

    @desktop_transport
    def events(self, events, head=None):
        if getattr(self, '_io_deadline', None) is None:
            lab.input_events(self.run, events, head)
        else:
            lab.input_events(self.run, events, head, timeout=self.io_timeout(10))

    def _require_released_modifiers(self):
        if self._modifiers_pending:
            raise RecipeBlocked('modifier release was not confirmed; further input is withheld for this run')

    def _plasma_vnc(self):
        if not (getattr(self, '_verify_endpoints', None) and self.info.get('profile', '').endswith('-kde-wayland')
                and self.placement == 'native' and desktop_lock.in_container()):
            return False
        config = self.physical.config
        return (config.get('name') == 'container' and config.get('transport') == 'local'
                and config.get('host') in ('127.0.0.1', '::1') and config.get('vnc_port') == 5900)

    def key(self, codes):
        if self.before_key:
            self.before_key()       # it can take long, so the lock and the endpoints are proved after it, right before the key
        self._key(codes)

    @desktop_transport
    def _key(self, codes):
        self._require_released_modifiers()
        if self.physical and not (self.run / 'qmp.sock').exists():
            if 'alt_r' in codes:
                raise RecipeBlocked('AltGr requires QMP-compatible input; the VNC keysym backend does not support it')
            names = vnc_keysyms(codes)
            connection = self.vnc()
            from .kwin_keys import MODIFIERS, watch
            if (len(names) > 1 or any(name in MODIFIERS for name in names)) and self._plasma_vnc():
                self._modifiers_pending = True
                with watch(names, self._modifier_observer) as wait:
                    connection.key(*names, wait_modifiers=wait, final_modifier=names[-1] in MODIFIERS)
                self._modifiers_pending = False
            else:
                connection.key(*names)
        else:
            lab.key(self.run, codes)

    @desktop_transport
    def key_state(self, codes, down):
        if self.physical:
            raise RecipeBlocked('physical held keys require input-agent scoped cleanup across lock loss; guest QMP only')
        lab.input_events(self.run,[{'type':'key','data':{'down':down,'key':{'type':'qcode','data':code}}} for code in codes])

    @desktop_transport
    def pointer(self, x, y, width, height, down=None, button='left', head=0):
        if down is not False:
            self._require_released_modifiers()
        if self._virtual_outputs is not None:
            return self._virtual_outputs.pointer(head, x, y, width, height, button, down)
        if self._kwin_buttons:
            if down not in (True, False) or head:
                raise RecipeBlocked('unsupported KWin button press')
            if button in ('wheel-up', 'wheel-down'):
                return self._kwin_input('wheel', 1 if button == 'wheel-up' else -1) if down else None
            if button not in ('left', 'middle', 'right'):
                raise RecipeBlocked('unsupported KWin button press')
            return self._kwin_input('button', button, down)
        if self.physical and not (self.run / 'qmp.sock').exists():
            screen = self.vnc() if down is False else self._vnc_mouse(x, y)
            screen.pointer_button(x,y,button,down)
        elif self.info.get("heads"):
            import math
            # The unbound QMP tablet spans the combined framebuffer. Display-
            # bound tablets are for per-head VNC and depend on compositor input
            # transforms; using them for QMP silently distorts guest drags.
            if self._outputs is None:
                profile = lab.load_profile(self.info['profile'])
                self._outputs = lab.guest_outputs(self.run, lab.layout_backend(profile))['outputs']
                self._outputs = [o for o in self._outputs if o.get('enabled')]
            if not 0 <= head < len(self._outputs):
                raise RecipeBlocked('QMP input head has no enabled guest output')
            output = self._outputs[head]
            if (width, height) != (output['width'], output['height']):
                raise RecipeBlocked('QMP input dimensions differ from live output; refresh the layout')
            left, top = min(o['x'] for o in self._outputs), min(o['y'] for o in self._outputs)
            x, y = x + output['x'] - left, y + output['y'] - top
            width = max(o['x'] + o['width'] for o in self._outputs) - left
            height = max(o['y'] + o['height'] for o in self._outputs) - top
            events=[{'type':'abs','data':{'axis':a,'value':min(32767,max(0,math.ceil(v*32768/e)))}} for a,v,e in [('x',x,width),('y',y,height)]]
            if down is not None:
                events.append({'type':'btn','data':{'button':button,'down':down}})
            lab.input_events(self.run,events)
        else:
            lab.pointer(self.run,x,y,width,height,down,button)

    @desktop_transport
    def capture_image(self, head=0, patience=None):
        """Read pixels through shared VNC, with no raw QMP witness on disk.

        With PATIENCE there is one try, which ends when the display says nothing for so many seconds: for a picture that is only
        useful beside something else, which must not wait 20 s for it.
        """
        self.pictures_taken = getattr(self, 'pictures_taken', 0) + 1
        after = self.before_picture() if getattr(self, 'before_picture', None) else None
        try:
            return self._read_display(head, patience)
        finally:
            if after:
                after()

    def _read_display(self, head, patience):
        if self._virtual_outputs is not None:
            return self._virtual_outputs.image(head, patience)
        Image,_,_ = image_modules()
        container = self.physical and desktop_lock.in_container()
        if container and shutil.which('wayvnc'):
            from tools.lab.record_run import session_environment
            # It draws the pointer into its pictures, and stops answering when it is asked for it apart.
            try:
                shot = subprocess.run(['grim', '-t', 'ppm', '-'], capture_output=True, env=session_environment()[0],
                                      timeout=10 if patience is None else patience)
            except subprocess.TimeoutExpired as error:
                raise TimeoutError('grim timed out taking a picture of the screen') from error
            if shot.returncode:
                raise RuntimeError('grim could not take a picture of the screen')
            return Image.open(io.BytesIO(shot.stdout)).convert('RGB')
        port = self.physical.config['vnc_port'] if self.physical else 5900+self.info['vnc_display']+head
        if self.info.get('heads'):
            port = next(row['port'] for row in self.info['heads'] if row['head']==head)
        for attempt in range(2):
            client = None
            try:
                # A guest's pictures have no pointer in them. A container's have one only when they are asked for it.
                more = {'pointer': False} if container else {}
                client = rfb.RFB(port, **more) if patience is None else rfb.RFB(port, timeout=patience, **more)
                width, height, pixels = client.frame()
                return Image.frombytes('RGB', (width, height), pixels, 'raw', 'BGRX')
            except TimeoutError:
                if attempt or patience is not None:
                    raise
            finally:
                if client is not None:
                    client.close()

    @desktop_transport
    def display_image(self, head=0):
        """capture_image after the same endpoint and lease checks, or None when only the VNC read fails."""
        try:
            return Target.capture_image.__wrapped__(self, head)
        except RecipeBlocked:
            raise
        except (OSError, RuntimeError):  # tools/lab/rfb.py: connect, handshake and stream errors
            return None

    def screenshot(self, path, head=0):
        from .redact import save_frame
        return save_frame(self.capture_image(head), path)

    @desktop_transport
    def scroll_vnc(self, x, y, clicks):
        self._require_released_modifiers()
        button = 'wheel-up' if clicks>0 else 'wheel-down'
        for _ in range(abs(clicks)):
            try:
                self._vnc_mouse(x, y).pointer_button(x,y,button,True)
            finally:
                with input_release():
                    self.vnc().pointer_button(x,y,button,False)

    def vnc(self):
        if getattr(self, 'before_picture', None):
            self.before_picture()       # and never held again in this recording: this connection stays open
        if self._rfb is None:
            self._rfb = rfb.RFB(self.physical.config['vnc_port'])
            self._mouse_is_new = True
        return self._rfb

    def _vnc_mouse(self, x, y):
        """The connection, for a move, a press or the wheel at this point.

        The desktop has this mouse only from its first move. Hyprland then tells an open window that the pointer is at -1, -1, and
        where it really is only at the next move, so a selection that began at once began off the screen (Omarchy, 2027-01-01)."""
        screen = self.vnc()
        if self._mouse_is_new:
            screen.pointer_button(x - 1 if x else 1, y, 'left', None)
            time.sleep(.1)
            screen.pointer_button(x, y, 'left', None)
            self._mouse_is_new = False
        return screen

    def screen_resized(self):
        """A check has just given the screen another size. A server that hung up over it gets a new connection for the next input.

        TigerVNC does so with a client that can't be told a new size (Mint, 2026-12-24, #3673). A connection that is still
        open stays as it is, and one that breaks at any other time still ends the check."""
        if self._rfb is None:
            return
        line = select.poll()
        line.register(self._rfb.sock, select.POLLRDHUP)
        if line.poll(0):
            self._rfb.close()
            self._rfb = None

    def close(self):
        """Clean up; return the error messages. ``guest_local_cleanup`` lists those that only the guest holds.

        A step records a message there when its failure is the guest being unreachable (or the resident
        refusing to quit), because retiring the guest resolves it. Failures about anything else
        (the host-side probe, VNC, a refused cleanup the guest answered) are errors only.
        ``cleanup_doubts`` lists those that take a pass away as well: put.gd did not end, the folder is not as the run left it,
        or the look at both never came to its end.
        """
        errors=[]
        self.guest_local_cleanup=local=[]
        self.cleanup_doubts=doubts=[]
        def record(message, guest_local):
            errors.append(message)
            if guest_local:
                local.append(message)
        if self._modifier_observer is not None:
            try:
                self._modifier_observer.close()
            except (OSError, RuntimeError, subprocess.SubprocessError):
                errors.append('KWin modifier observer cleanup failed')
            self._modifier_observer = None
        try:
            self._close_probe()
        except (OSError, subprocess.TimeoutExpired):
            errors.append('persistent desktop probe cleanup unavailable')
        if self._kwin_mouse is not None:
            from tools.lab.desktop_input import NoInput
            try:
                self._kwin_mouse.close()
            except (OSError, RuntimeError, NoInput):
                errors.append('KWin EIS mouse cleanup failed')
            self._kwin_mouse = None
        if self._rfb is not None:
            try:
                self._rfb.close()
            except OSError:
                errors.append('VNC connection cleanup failed')
            self._rfb = None
        if self.monitor_pid:
            try:
                self.execute('kill '+str(self.monitor_pid)+' 2>/dev/null || true')
                self.monitor_pid=None
            except RecipeBlocked as error:
                record('notification monitor cleanup unavailable', only_unreachable(error))
        if self.started:
            try:
                result=self.cli('ui.quit')
                if result['returncode']:
                    # The resident lives in the guest, so retiring the guest ends it.
                    record('resident quit was rejected; private session retained', True)
                    doubts.append(errors[-1])
                else:
                    self.started=False
            except RecipeBlocked as error:
                record('resident quit transport unavailable; private session retained', only_unreachable(error))
                doubts.append(errors[-1])
        if getattr(self, 'clipboard_pid', None) or getattr(self, '_clipboard_lease', None):
            try:
                self.restore_clipboard()
            except RecipeBlocked as error:
                record('previous clipboard restoration unavailable; private session retained: '+str(error), only_unreachable(error))
        try:
            from .appimage import prepare
            prepare(self, cleanup=True)
        except RecipeBlocked as error:
            record('exact mirrored KWin entry cleanup refused; private session retained', only_unreachable(error))
        if getattr(self, '_created_root', False) and not self.started:
            # After an earlier error the folder stays. Whether put.gd ended is looked at all the same.
            keep=bool(errors)
            # Never remove another session or recurse through a retained mount.
            # Wait for the private process family, including fixture helpers, and for the folder to be at rest:
            # what is still being written there makes its removal fail, and is tried again until the time is up.
            code='''import json,os,shutil,stat,time
from pathlib import Path
root=Path(ROOT);until=time.monotonic()+SECONDS
mine,pid=set(),os.getpid()
while pid:
 mine.add(str(pid))
 try:pid=int(Path('/proc/%d/stat'%pid).read_text().rpartition(')')[2].split()[1])
 except OSError:break
def running(name=''):
 found=[]
 for proc in Path('/proc').glob('[0-9]*'):
  if proc.name in mine:continue
  try:
   env=(proc/'environ').read_bytes().split(b'\\0')
   comm=(proc/'comm').read_text().strip()
   if ('XDG_RUNTIME_DIR='+str(root/'runtime')).encode() in env and comm.startswith(name):
    found.append(comm)
  except OSError:pass
 return ', '.join(sorted(set(found)))
def refused(why,code=4):
 print(json.dumps(why));raise SystemExit(code)
def inside(name):
 # rmtree names a file by its whole path or by its last part alone. No other path is told.
 path=Path(name or root)
 return str(path.relative_to(root)) if path.is_absolute() and path.is_relative_to(root) else path.name
def held():
 for line in Path('/proc/self/mountinfo').read_text().splitlines():
  mount=Path(line.split()[4].replace(chr(92)+'040',' '))
  if mount==root or mount.is_relative_to(root):return 'mounted in it: '+str(mount.relative_to(root))
while (live:=running('putgd')):
 if time.monotonic()>until:refused('still running: '+live,5)
 time.sleep(.1)
info=root.lstat()
if not(root.resolve()==root and stat.S_ISDIR(info.st_mode) and info.st_uid==os.getuid() and stat.S_IMODE(info.st_mode)==0o700):refused('it is not the folder this run made',5)
if KEEP:raise SystemExit(0)
pending=sorted(p.name for p in root.glob('fx-*'))
if pending:
 print(json.dumps(pending));raise SystemExit(3)
while True:
 why=held()
 if not why:
  try:
   shutil.rmtree(root);break
  except OSError as error:
   why=type(error).__name__+' at '+inside(error.filename)+'; its processes: '+(running() or 'none')
 if time.monotonic()>until:refused(why)
 time.sleep(.2)
'''.replace('SECONDS',repr(self.CLEANUP_SECONDS)).replace('KEEP',repr(keep)).replace('ROOT',repr(self.root))
            try:
                result=self.execute("python3 - <<'SD_CLEANUP'\n"+code+'\nSD_CLEANUP\n',timeout=self.CLEANUP_SECONDS+10)
                if result['returncode']==3:
                    # Fixture directories are still there. When each belongs to a scope whose cleanup
                    # failed only because the guest was unreachable (fixtures/base.py), they hold guest
                    # state alone, and retiring the guest removes them with the root.
                    try:
                        pending=set(json.loads(result['stdout']))
                    except (TypeError,ValueError):
                        pending=set()
                    local_roots=getattr(self,'guest_local_roots',None)
                    record('private session root cleanup refused: %d folders of its fixtures are left' % len(pending),
                           bool(pending) and isinstance(local_roots,set) and pending<=local_roots)
                    doubts.append(errors[-1])
                elif result['returncode'] in (4,5):
                    errors.append('private session root cleanup refused: '+json.loads(result['stdout']))
                    if result['returncode']==5:
                        doubts.append(errors[-1])
                elif result['returncode']:
                    from .fixtures.base import kind_of_error
                    errors.append('private session root cleanup refused'+kind_of_error(result['stderr']))
                    doubts.append(errors[-1])       # it never got to see that put.gd ended and that the folder is ours
                elif not keep:
                    self._created_root=False
                    self._owns_root=False
                    self.private_cleanup = 'resident-log-and-state-root-removed'
            except RecipeBlocked as error:
                record('private session root cleanup unavailable', only_unreachable(error))
                doubts.append(errors[-1])
        # A fixture scope whose cleanup failed in a way retiring the guest would not resolve (a copy out of
        # the guest, say) keeps the guest even when the root was never checked because the guest was lost.
        if getattr(self, 'kept_fixture_roots', None) and getattr(self, '_created_root', False):
            errors.append('fixture cleanup incomplete; private session retained')
            doubts.append(errors[-1])
        return errors
