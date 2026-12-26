"""Declare a private, read-only key-state client for Debian's filtered KWin."""
from contextlib import ExitStack, closing, contextmanager
import os
from pathlib import Path
import select
import shutil
import subprocess
import sys
import tempfile
import time

if __name__ == '__main__':
    # The isolated interpreter ignores PYTHONPATH and the working directory.
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from tools.lab.surface_driver.api import RecipeBlocked
from tools.lab.surface_driver.kwin_keys import INTERFACE, MODIFIERS, Modifiers, display_path


def prepare(target, environment):
    """Run before recipes, outside the focus guard and the chord's one-second budget."""
    if (target.info.get('profile') != 'debian-kde-wayland' or not target._plasma_vnc()
            or (target.run / 'qmp.sock').exists()):
        return
    target._verify_endpoints()
    report = environment['kwin_modifiers'] = {}
    try:
        probe = Modifiers(display_path(), timeout=1)
        with closing(probe.sock):
            version = probe.discover()
    except (OSError, RuntimeError):
        report['discovery'] = 'unavailable'
        return
    report['direct_version'] = version
    if version:
        return  # An advertised v1-v4 is genuinely too old. Keep the normal refusal.
    report['confirmed_chords'] = 0
    observer = target._modifier_observer = Observer(report)
    try:
        observer.install()
    except (OSError, RuntimeError, subprocess.SubprocessError):
        # Leave pointer-only recipes available. Target.close owns even partial setup.
        report['registration'] = 'unavailable'
    else:
        report['registration'] = 'private desktop entry'


def refresh():
    # The lab test service runs beside Plasma and lacks its menu prefix.
    subprocess.run(['/usr/bin/kbuildsycoca6', '--noincremental'], timeout=5, check=True,
                   env=dict(os.environ, XDG_MENU_PREFIX='plasma-'),
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def remove_entry(path, identity, contents):
    if not os.path.samestat(path.lstat(), identity) or path.read_bytes() != contents:
        raise RecipeBlocked('KWin modifier observer entry changed')
    path.unlink()
    refresh()


class Observer:
    def __init__(self, report):
        self.report = report
        self.files = ExitStack()
        self.command = None

    def install(self):
        # KWin matches the canonical executable, not a script or symlink. Never
        # grant this interface to the system interpreter or a product binary.
        root = Path(self.files.enter_context(tempfile.TemporaryDirectory(dir='/tmp', prefix='kwkeys-')))
        executable = root / 'observer'
        shutil.copyfile('/usr/bin/python3', executable)
        executable.chmod(0o700)
        script = root / 'observe.py'
        script.symlink_to(Path(__file__).resolve())
        command = [str(executable), '-I', '-B', '-S', str(script)]
        apps = Path.home() / '.local/share/applications'
        apps.mkdir(mode=0o700, parents=True, exist_ok=True)
        if apps.resolve() != apps or apps.stat().st_uid != os.getuid():
            raise RecipeBlocked('expected the Plasma user applications directory')
        path = apps / (root.name + '.desktop')
        contents = ('[Desktop Entry]\nType=Application\nName=Lab modifier observer\nNoDisplay=true\n'
                    'Exec=' + ' '.join(command) + '\nX-KDE-Wayland-Interfaces=' + INTERFACE + '\n').encode()
        with path.open('xb') as stream:
            try:
                stream.write(contents)
                stream.flush()
            except OSError:
                path.unlink()
                raise
            self.files.callback(remove_entry, path, os.fstat(stream.fileno()), contents)
        refresh()
        self.command = command

    def close(self):
        self.files.close()
        self.report['cleaned'] = True

    @contextmanager
    def __call__(self, display):
        if not self.command:
            raise RecipeBlocked('KWin modifier observer registration unavailable')
        deadline = time.monotonic() + 1
        with subprocess.Popen(self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, bufsize=0, env={'WAYLAND_DISPLAY': display}) as child:
            def confirm(expected, step):
                remaining = deadline - time.monotonic()
                if (remaining <= 0 or not select.select([child.stdout], [], [], remaining)[0]
                        or child.stdout.read(1) != expected or time.monotonic() >= deadline):
                    raise RecipeBlocked('KWin observer did not confirm ' + step)

            def wait(held):
                mask = bytes([sum(1 << MODIFIERS[name] for name in held)])
                child.stdin.write(mask)
                confirm(mask, 'modifier press' if held else 'modifier release')

            try:
                confirm(b'\x05', 'v5 and neutral initial modifiers')
                self.report['observer_version'] = 5
                yield wait
                try:
                    status = child.wait(timeout=max(0, deadline - time.monotonic()))
                except subprocess.TimeoutExpired as error:
                    raise RecipeBlocked('KWin observer did not finish') from error
                if status:
                    raise RecipeBlocked('KWin observer failed')
                self.report['confirmed_chords'] += 1
            finally:
                if child.poll() is None:
                    child.kill()


def observe(channel_in, channel_out):
    # No payload keys, window data or Wayland descriptors cross the pipe.
    witness = Modifiers(display_path(), timeout=1)
    with closing(witness.sock):
        witness.start()
        channel_out.write(b'\x05')
        channel_out.flush()
        while request := channel_in.read(1):
            if request[0] & 7:
                raise RecipeBlocked('invalid modifier mask')
            held = [name for name, key in MODIFIERS.items() if request[0] & (1 << key)]
            witness.wait(held)
            channel_out.write(request)
            channel_out.flush()
            if not held:
                return


if __name__ == '__main__':
    observe(sys.stdin.buffer, sys.stdout.buffer)
