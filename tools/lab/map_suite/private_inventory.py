"""Bind one private comparison to the controller's inventory and native package."""
import argparse
import json
from pathlib import Path
import re

from tools.lab import desktop_lock
from tools.lab.surface_driver import inventory
from tools.lab.surface_driver.api import RecipeBlocked
from . import results
from .api import CouldntRun, FAILED, PASSED

SETTINGS = Path('/lab-test/settings.json')
BASE = Path('/home/lab/work/map-suite')
CATALOG = Path('/catalog')
MOUNTED = Path('/putgd')
INSTALLED = Path('/usr/share/putgd/build-info.json')


def source_argument(value):
    try:
        private = inventory.decode(value.encode())
        inventory.require(isinstance(private, dict))
        return private
    except (ValueError, RecursionError):
        raise argparse.ArgumentTypeError('invalid private source metadata') from None


class Once(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        if getattr(namespace, self.dest) is not None:
            parser.error(f'repeated {option_string}')
        setattr(namespace, self.dest, values)


def settings():
    # The Kubernetes ConfigMap projection uses symlinks. No caller-supplied path.
    try:
        path = SETTINGS.resolve(strict=True)
        inventory.require(path.is_relative_to(SETTINGS.parent))
        raw = inventory.read(path)
        value = json.loads(raw, object_pairs_hook=inventory.unique)
        inventory.require(isinstance(value, dict))
        return inventory.decode(raw) if 'inventory' in value else value
    except (OSError, ValueError, RuntimeError):
        raise CouldntRun('invalid private comparison settings') from None


def arguments(args):
    pin = getattr(args, 'private_inventory', None)
    if pin is None:
        if desktop_lock.in_container() and SETTINGS.exists() and 'inventory' in settings():
            raise CouldntRun('missing private inventory argument')
        return
    private = getattr(args, 'private_source', None)
    if (not isinstance(pin, str) or not re.fullmatch('[0-9a-f]{64}', pin) or pin == '0' * 64
            or not desktop_lock.in_container() or not isinstance(private, dict)
            or args.package not in ('deb', 'rpm') or private.get('kind') != 'worktree'
            or private.get('comparisonTheme') != 'dark'
            or not isinstance(args.recipes, str) or not re.fullmatch(r'[a-z0-9_]+\.[a-z0-9_]+', args.recipes)
            or args.red is not False
            or args.missing_since is not None or getattr(args, 'guest', False)
            or any(getattr(args, key, None) is not None for key in ('catalog', 'resume', 'minutes', 'most'))
            or getattr(args, 'list', False)):
        raise CouldntRun('invalid private inventory arguments')


def manifest(plan):
    """Check the request against the independently pinned proof and all mounted bytes."""
    job = settings()
    try:
        pin = plan['inventorySha256']
        proof = job['inventory']['proof']
        recipe, = plan['recipes']
        inventory.require(plan['catalog'] == str(CATALOG) and plan['mode'] == 'container'
                          and plan['host'] == 'container' and plan['red'] is False)
        inventory.require(re.fullmatch('[0-9a-f]{32}', job['resultsId']))
        inventory.exact(job, dict(profile=plan['desktop'], recipes=recipe['name'], privateSource=plan['privateSource'],
                                  red=False, resultsId=job['resultsId'], inventory=dict(proof=proof, sha256=pin)))
        raw = json.dumps(proof, sort_keys=True, separators=(',', ':')).encode()
        request = {key: plan[key] for key in ('host', 'desktop', 'tag', 'privateSource', 'package', 'asset', 'red')}
        request.update(mode='private-inventory-v1', side='after', destination='local', recipe=recipe['name'],
                       sha256=proof['request']['sha256'], synthetic=True, publish=False, release=False)
        # Require the current producer's tree. PrivateInventory checks its sorted
        # sha256sum index, the raw bytes, harness, installed build and native asset.
        inventory.require('inventoryTreeSha256' in proof)
        return inventory.PrivateInventory(request, raw, pin, directory=CATALOG, mounted=MOUNTED,
                                          installed=INSTALLED).manifest
    except (RecipeBlocked, KeyError, TypeError, ValueError, AttributeError, RecursionError):
        raise CouldntRun('private inventory does not match this run') from None


def verdict(out, name, commit, pin, status):
    """Even an observed failure must belong to the audited inventory attempt."""
    from tools.lab.surface_driver.collect import require_terminal
    try:
        terminal = results.read_summary(out / 'terminal.json')
        receipt = results.read_summary(out / 'receipt.json')
        inventory.require(terminal['inventorySha256'] == pin
                          and receipt['environment']['inventorySha256'] == pin
                          and terminal['exit_code'] == status)
        require_terminal(out)
        result, reason = results.verdict(out, name, commit)
        if result in (PASSED, FAILED):
            inventory.require(status == (1 if result == FAILED else 2 if receipt['environment'].get('cleanup_errors') else 0))
            inventory.require(all(row['recipe'] == name for row in receipt['interactions']))
            inventory.exact(receipt['environment']['observed_build'], inventory.decode(inventory.read(INSTALLED)))
        return result, reason
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        raise CouldntRun('missing or inconsistent private inventory audit') from None
