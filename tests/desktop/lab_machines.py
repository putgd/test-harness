"""Made-up lab machines for tests. The real addresses, account and key come from the environment."""
import contextlib
from pathlib import Path
from unittest import mock

ADDRESSES = {'f44': '192.0.2.70', 'd69': '192.0.2.69', 'k72': '192.0.2.72', 'm74': '192.0.2.74', 'aurora-amd': '192.0.2.71',
             'nixos66': '192.0.2.66'}


@contextlib.contextmanager
def made_up(lock):
    """LOCK is the desktop_lock module that the test file uses."""
    hosts = {host: (address, lock.HOSTS[host][1]) for host, address in ADDRESSES.items()}
    with mock.patch.dict(lock.HOSTS, hosts), mock.patch.object(lock, 'USER', 'someone'), \
            mock.patch.object(lock, 'IDENTITY', Path('/keys/id')):
        yield
