"""Tools for historical NixOS checks. The map still reads their declarations."""
import shutil
import subprocess

from tools.lab import lab
from tools.lab.map_suite.api import CouldntRun
from tools.lab.map_suite.suite import BASE, ROOT


def lend_tools(run):
    """Put the programs of nixos_tools.nix on the PATH of this running guest, before its system's. That stays the image's own.

    Only the store paths that the guest lacks are sent. A folder shared with it would keep QEMU from saving its state."""
    if not shutil.which('nix'):
        raise CouldntRun("this builder has no Nix to build the lab's programs with")
    # The link keeps them when somebody clears the store of what nothing uses.
    built = subprocess.run(['nix', 'build', '--impure', '--file', str(ROOT / 'tools/lab/map_suite/nixos_tools.nix'), '--out-link',
                            str(BASE / 'nixos-tools'), '--print-out-paths'], capture_output=True, text=True, timeout=900, check=False)
    if built.returncode:
        raise CouldntRun("the lab's programs for NixOS could not be built")
    tools = built.stdout.strip()
    needed = subprocess.check_output(['nix-store', '-qR', tools], text=True, timeout=60)
    missing = lab.ssh(run, "nix-store --check-validity --print-invalid $(cat <<'PATHS'\n%sPATHS\n)\n" % needed, timeout=120).split()
    if missing:
        with subprocess.Popen(['nix-store', '--export', *missing], stdout=subprocess.PIPE) as archive:
            subprocess.run([*map(str, lab.ssh_args(run)), 'sudo -n nix-store --import > /dev/null'], stdin=archive.stdout,
                           capture_output=True, check=True, timeout=600)
        if archive.returncode:
            raise CouldntRun("the lab's programs could not be read from this machine's Nix store")
    # `nix-env -i` would build a profile, and this image builds nothing.
    lab.ssh(run, 'sudo -n nix-env -p /nix/var/nix/profiles/default --set ' + tools, timeout=120)
    return len(missing)


def other_system(g, appimage):
    # Keep the import used by the original checks. Their file identity is
    # part of archived results, including each deliberate failure.
    raise CouldntRun('The NixOS guest image has been retired')


def system_now(g):
    return g.ssh('readlink -f /run/current-system').strip()
