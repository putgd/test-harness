"""Observe a real --background launch, on Cinnamon's bus or on an empty bus of its own."""
import inspect
from urllib.parse import quote

from ..api import RecipeBlocked
from ..critical import critical
from ..target import checked_socket
from .resident import identity


def private_bus(scope):
    scope.initialize()
    # No service directories or systemd activation. Only this resident and the
    # observer connect. Even a later client cannot acquire the watcher name.
    path = checked_socket(scope.root + '/bus')
    address = 'unix:path=' + quote(path, safe='/')
    config = scope.root + '/bus.conf'
    scope.write(config, f'''<busconfig>
  <type>session</type>
  <listen>{address}</listen>
  <auth>EXTERNAL</auth>
  <policy context="default">
    <allow user="*"/>
    <allow own="*"/>
    <deny own="org.kde.StatusNotifierWatcher"/>
    <allow send_destination="*"/>
    <allow receive_sender="*"/>
  </policy>
</busconfig>
'''.encode())
    # Keep the PID-pinned daemon until the fixture's resident restore (-500)
    # has quit its client, then stop it before removing the directory (-1000).
    with critical(scope.ctx.review, label='start private session bus'):
        scope.launch(['dbus-daemon', '--nofork', '--nopidfile', '--config-file=' + config],
                     name='background-bus', priority=-600)
    if not scope.json('''import json, pathlib, time
path = pathlib.Path(%r)
for _ in range(50):
    if path.is_socket():
        break
    time.sleep(.1)
print(json.dumps(path.is_socket()))
''' % path, timeout=8):
        raise RecipeBlocked('the disposable bus did not create its socket')
    return address


def _read(owner, address, helper):
    """Run under the driver's private XDG roots. Only typed observations leave the target."""
    import datetime
    import dbus
    import json
    import os
    from pathlib import Path
    import time

    watcher = 'org.kde.StatusNotifierWatcher'
    desktop = dbus.SessionBus()
    host = desktop.name_has_owner(watcher) and bool(dbus.Interface(
        desktop.get_object(watcher, '/StatusNotifierWatcher'), 'org.freedesktop.DBus.Properties'
    ).Get(watcher, 'IsStatusNotifierHostRegistered', timeout=3))
    pid = owner['pid']
    proc = Path('/proc') / str(pid)
    ticks = os.sysconf('SC_CLK_TCK')
    start = (proc / 'stat').read_text().rpartition(') ')[2].split()[19]
    if start != owner['start'] or (proc / 'exe').readlink().name != 'putgd':
        raise ValueError('resident process changed')
    background = (proc / 'cmdline').read_bytes().split(b'\0')[1:] == [b'--background', b'']
    isolated = False
    if address:
        bus = dbus.bus.BusConnection(address)
        daemon = dbus.Interface(bus.get_object('org.freedesktop.DBus', '/org/freedesktop/DBus'), 'org.freedesktop.DBus')
        # A dead or unreachable bus is never evidence of a missing tray. The
        # actual socket owner must have exported its own notifier on this bus.
        isolated = (not bus.name_has_owner(watcher) and watcher not in daemon.ListActivatableNames()
                    and any(daemon.GetConnectionUnixProcessID(name) == pid for name in bus.list_names()
                            if name.startswith('org.kde.StatusNotifierItem.')))

    # Use the log line immediately after startupRecovery.start(), as in the
    # guest check. /proc start times and CLOCK_BOOTTIME share the same origin.
    now = time.clock_gettime(time.CLOCK_BOOTTIME)
    offset = time.time() - now
    ready = []
    for log in (Path(os.environ['XDG_STATE_HOME']) / 'putgd/logs').glob('putgd-*.jsonl'):
        for line in log.read_text(errors='replace').splitlines():
            if '"Resident started"' in line and line.endswith('}'):
                row = json.loads(line)
                if row['pid'] == pid and row['message'] == 'Resident started':
                    ready.append(datetime.datetime.fromisoformat(row['time'].replace('Z', '+00:00')).timestamp() - offset)
    ui_start = None
    if helper:
        ui = Path('/proc') / str(helper)
        fields = (ui / 'stat').read_text().rpartition(') ')[2].split()
        if int(fields[1]) != pid or (ui / 'exe').readlink().name != 'putgd-ui':
            raise ValueError('UI process does not belong to the resident')
        ui_start = int(fields[19]) / ticks
    print(json.dumps(dict(host=host, isolated=isolated, background=background, offset=offset, now=now,
                          started=int(start) / ticks, ready=ready, ui_start=ui_start)))


def observe(scope, owner, address=None, helper=0):
    if identity(scope) != owner:
        raise RecipeBlocked('the private socket changed owners during observation')
    seen = scope.json(inspect.getsource(_read) + f'\n_read({owner!r}, {address!r}, {helper!r})', timeout=12)
    if not seen['host']:
        raise RecipeBlocked('Cinnamon has no registered tray host')
    if address and not seen['isolated']:
        raise RecipeBlocked('could not verify the resident on a separate bus without a tray watcher')
    if not seen['background']:
        raise RecipeBlocked('the private resident was not started with --background alone')
    if (len(seen['ready']) != 1 or not -.5 <= seen['ready'][0] - seen['started'] <= 10
            or seen['ready'][0] > seen['now'] + .5):
        raise RecipeBlocked('missing, ambiguous or implausible resident startup time')
    return seen
