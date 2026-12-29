"""Made-up lab machines for a test file. The real addresses, account and key come from the environment."""
from pathlib import Path
import unittest
from unittest import mock

ADDRESSES = {'f44': '192.0.2.70', 'd69': '192.0.2.69', 'k72': '192.0.2.72', 'm74': '192.0.2.74', 'aurora-amd': '192.0.2.71',
             'nixos66': '192.0.2.66'}


def make_up(lock):
    """Call from setUpModule with the file's own desktop_lock module."""
    for patcher in (mock.patch.dict(lock.HOSTS, {host: (address, lock.HOSTS[host][1]) for host, address in ADDRESSES.items()}),
                    mock.patch.object(lock, 'USER', 'someone'), mock.patch.object(lock, 'IDENTITY', Path('/keys/id'))):
        patcher.start()
        unittest.addModuleCleanup(patcher.stop)
