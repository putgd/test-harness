"""A single synthetic item in a fresh collection on the verified GNOME checks bus."""
import os
from pathlib import Path
import secrets

from ..api import RecipeBlocked
from .checks_keyring import (HOME, LOGIN, ROOT, SERVICE, SESSION,
                             TemporaryKeyring, check_seed, require)


class StartupRing(TemporaryKeyring):
    """No other collection may acquire items. Never answer or unlock the login keyring."""

    def __init__(self, scope):
        try:
            check_seed(HOME / '.local/share/keyrings')
        except OSError:
            raise RecipeBlocked('cannot verify the untouched checks image seed') from None
        super().__init__(scope)
        self.label = 'Copper Meadow ' + ''.join(secrets.choice('23456789') for _ in range(5))
        self.item = None
        self.prompt = None

    def owned(self):
        require(self.path.startswith(ROOT + '/collection/') and self.path not in (LOGIN, SESSION)
                and self.get(self.path, 'Label') == self.label, 'the temporary collection changed')
        items = self.get(self.path, 'Items')
        require(items == [] or (self.item and items == [self.item]), 'unexpected item in the temporary collection')
        return items

    def after_store(self):
        items = self.get(self.path, 'Items')
        require(self.item is None and len(items) == 1 and items[0].startswith(self.path + '/'),
                'expected one new item in the private collection')
        self.item = items[0]
        require(not self.locked(), 'the store did not leave the test collection open')

    def locked(self):
        self.owned()
        paths = set(self.get(ROOT, 'Collections'))
        require({LOGIN, self.path} <= paths <= {LOGIN, SESSION, self.path}
                and all(not self.get(p, 'Items') for p in paths - {self.path}) and self.default() == self.path,
                'the image collections or the default changed')
        locked = self.get(self.path, 'Locked')
        require(type(locked) is bool and (locked or not self.item or self.get(self.path, 'Items') == [self.item]),
                'the saved key disappeared')
        return locked

    def relock(self):
        require(self.item and not self.locked()
                and self.ask(ROOT, SERVICE, 'Lock', '(ao)', [self.path]) == ([self.path], '/')
                and self.locked(), 'the test key did not lock')

    def prompter(self):
        name = self.bus_query('GetNameOwner', 'org.gnome.keyring.SystemPrompter')
        pid = self.bus_query('GetConnectionUnixProcessID', name)
        proc = Path('/proc') / str(pid)
        try:
            require(proc.stat().st_uid == os.getuid() and (proc / 'exe').readlink() in
                    (Path('/usr/bin/gnome-shell'), Path('/usr/libexec/gcr-prompter'))
                    and all((proc / 'ns' / n).samefile(Path('/proc/self/ns') / n) for n in ('pid', 'mnt', 'user', 'net')),
                    'not the GNOME prompter in this pod')
        except OSError:
            raise RecipeBlocked('cannot verify the GNOME prompter in this pod') from None
        return name, pid

    def remove(self, scope):
        self.unlock()
        scope.patch({'preferences': {'unlockCredentialsAtStartup': False}, 'shorteners': []})
        # The resident queues deletion behind the startup read. Keep the exact
        # item for restore() if the job fails or outlives this wait.
        def deleted():
            require(self.get(self.path, 'Locked') is False, 'the temporary collection locked during deletion')
            return self.owned() == []
        scope.ctx.wait(deleted, 'the synthetic shortener key was removed', timeout=15)
        require(self.owned() == [], 'the synthetic key returned during cleanup')
        self.item = None
