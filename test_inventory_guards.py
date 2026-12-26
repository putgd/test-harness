"""Synthetic checks pod and projected settings. No desktop, keyring or input."""
from hashlib import sha256
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from tools.lab.map_suite import private_inventory
from tools.lab.surface_driver import editor_input, review_input
from tools.lab.surface_driver.api import RecipeBlocked
from tools.lab.surface_driver.fixtures import checks_keyring as checks, checks_links, shell_checks


class InventoryGuards(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.settings = root / 'settings.json'
        self.settings.symlink_to(root / 'projected')
        self.enterContext(patch.object(private_inventory, 'SETTINGS', self.settings))
        pod = 'checks-abcdef-1234-pod'
        self.files = {checks.MARK: pod, '/etc/resolv.conf': 'search runs.svc.cluster.local',
                      '/proc/self/mountinfo': 'checked separately'}
        env = dict(HOME='/home/lab', DBUS_SESSION_BUS_ADDRESS=checks.BUS,
                   DISPLAY=':0', XDG_CURRENT_DESKTOP='X-Cinnamon', XDG_SESSION_TYPE='x11')
        self.enterContext(patch.dict(os.environ, env, clear=True))
        self.enterContext(patch.object(checks.desktop_lock, 'in_container', return_value=True))
        self.enterContext(patch.object(checks, 'check_mounts'))
        self.enterContext(patch.object(os, 'getuid', return_value=1000))
        self.enterContext(patch.object(os, 'geteuid', return_value=1000))
        self.enterContext(patch.object(os, 'uname', return_value=NS(nodename=pod)))
        self.enterContext(patch.object(os.path, 'lexists', return_value=False))
        self.enterContext(patch.object(Path, 'read_text', lambda path: self.settings.read_bytes().decode()
                                       if str(path) == '/lab-test/settings.json' else self.files[str(path)]))
        config = dict(name='container', transport='local', host='127.0.0.1', user='lab', vnc_port=5900)
        self.target = NS(placement='native', physical=NS(config=config), _verify_endpoints=Mock(),
                         run=root, info={})
        self.run = NS(host='container', placement='native', destination='local', red=False)

    def select(self, name, desktop=editor_input.DESKTOP, package='deb'):
        # Model the already verified digest. Reader tests cover package and sidecar validation.
        self.target.info['profile'] = self.run.desktop = desktop
        self.run.package = package
        source = dict(kind='worktree', comparisonTheme='dark', dirty=True)
        request = dict(mode='private-inventory-v1', side='after', desktop=desktop, recipe=name,
                       privateSource=source, host='container', package=package, destination='local',
                       synthetic=True, publish=False, release=False, red=False)
        proof = dict(request=request, inventoryTreeSha256='b' * 64)
        self.run.inventory_sha256 = sha256(json.dumps(proof, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        self.job = dict(profile=desktop, recipes=name, red=False, resultsId='1' * 32,
                        privateSource=source, inventory=dict(proof=proof, sha256=self.run.inventory_sha256))
        self.write()

    def write(self, **changes):
        self.settings.write_text(json.dumps(dict(self.job, **changes)))

    def test_mint_startup_and_repeat_before_input(self):
        for name in editor_input.RECIPES:
            self.select(name)
            self.target._verify_endpoints.reset_mock()
            editor_input.guard(self.run, self.target, name)
            self.target._verify_endpoints.assert_called_once_with()
            self.write(privateSource=dict(self.job['privateSource'], dirty=1))
            self.assertRaises(RecipeBlocked, editor_input.guard, self.run, self.target, name)
            self.target._verify_endpoints.assert_called_once_with()

    def test_exact_history_only_before_seed(self):
        with patch.object(checks, 'check_seed') as seed:
            for desktop, package in [('debian-kde-wayland', 'deb'), ('fedora-gnome-wayland', 'rpm')]:
                self.select('history.categories', desktop, package)
                checks.guard(self.run, self.target, history=True)
                self.write(recipes='history.categories,settings.about_details')
                self.assertRaises(RecipeBlocked, checks.guard, self.run, self.target, history=True)
            self.select('history.categories')
            self.assertRaises(RecipeBlocked, checks.guard, self.run, self.target, history=True)
            self.assertEqual(seed.call_count, 2)

    def test_no_envelope_or_pin_substitution(self):
        self.select(editor_input.RECIPE)
        envelope = self.job['inventory']
        pin = self.run.inventory_sha256
        self.run.private_inventory = pin
        self.run.environment = dict(inventorySha256=pin)
        for wrong in (None, 'c' * 64):
            with patch.object(self.run, 'inventory_sha256', wrong), self.assertRaises(RecipeBlocked):
                editor_input.guard(self.run, self.target)
        with patch.object(self.run, 'package', 'rpm'), self.assertRaises(RecipeBlocked):
            editor_input.guard(self.run, self.target)
        self.write(recipes=editor_input.CURSOR)
        self.assertRaises(RecipeBlocked, editor_input.guard, self.run, self.target, editor_input.CURSOR)
        for change in (dict(inventory=None), dict(inventory=dict(envelope, extra=True)),
                       dict(inventory=dict(envelope, sha256='c' * 64)),
                       dict(inventory=dict(envelope, proof=dict(envelope['proof'], inventoryTreeSha256='a' * 64))),
                       dict(recipes=editor_input.CURSOR), dict(privateSource=None), dict(resultsId='bad'),
                       dict(gpu='intel'), dict(collectionSeconds=120), dict(provider=True), dict(red=True)):
            self.write(**change)
            with self.subTest(key=next(iter(change))), self.assertRaises(RecipeBlocked):
                editor_input.guard(self.run, self.target)
        self.settings.write_text('{"red":false,' + json.dumps(self.job)[1:])
        self.assertRaises(RecipeBlocked, editor_input.guard, self.run, self.target)
        del self.job['inventory']
        self.write()
        self.assertRaises(RecipeBlocked, editor_input.guard, self.run, self.target)
        self.target._verify_endpoints.assert_not_called()
        del self.run.inventory_sha256, self.run.private_inventory, self.run.environment
        editor_input.guard(self.run, self.target)

    def test_excluded_checks_do_not_inherit_inventory_access(self):
        for name in (checks.RECIPE, checks_links.ABOUT, review_input.RECIPE):
            self.select(name)
            self.assertRaises(RecipeBlocked, checks.guard_job, self.run, self.target, name)
        self.select(shell_checks.LAYOUT)
        recipe = NS(name=shell_checks.LAYOUT, needs=(), destinations=('local',))
        with patch.object(shell_checks, '_desktop') as desktop:
            self.assertRaises(RecipeBlocked, shell_checks._job, self.run, self.target, recipe)
            del self.job['inventory']
            self.write()
            self.assertRaises(RecipeBlocked, shell_checks._job, self.run, self.target, recipe)
            desktop.assert_not_called()
