"""Admission for one local after-side recipe in the private comparison pod."""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re

from tools.lab.map_suite import proof, suite
from tools.lab.map_suite.api import CouldntRun
from .api import Recipe, RecipeBlocked
from .inventory import PrivateInventory, decode, exact, read, require


SETTINGS = Path('/lab-test/settings.json')
BASE = Path('/home/lab/work/map-suite')


@dataclass(frozen=True)
class Trial:
    out: Path
    recipe: Recipe
    pin: str
    package: str


def check_output(args):
    """Do not let even the failure handler write to a shared campaign."""
    folder = args.out.parent.parent
    if (not re.fullmatch('[0-9a-f]{64}', args.private_inventory) or args.private_inventory == '0' * 64
            or not re.fullmatch(r'[a-z0-9_]+\.[a-z0-9_]+', args.recipes)
            or folder.parent != BASE / 'runs' or folder.resolve() != folder
            or args.out != folder / 'recipes' / args.recipes or args.out.resolve() != args.out
            or args.campaign != 'map-suite' or args.coverage != Path(str(args.out) + '-coverage.json')
            or os.path.lexists(args.coverage)):
        raise SystemExit('private inventory requires a proof digest and fresh private suite output')


def admit(args, recipes):
    """Bind the pin, immutable job selection, native asset and exact harness before startup."""
    try:
        require(args.host == 'container' and args.placement == 'native' and args.destination == 'local'
                and args.package in ('deb', 'rpm') and args.catalog == Path('/catalog')
                and args.comparison_theme == 'dark' and args.scroll_into_view and not args.red
                and all(value is None for value in (args.guest, args.run, args.boat_id, args.lock_session, args.profiles))
                and proof.OLDER not in os.environ)
        recipe, = recipes
        require(recipe.name == args.recipes and recipe.destinations == ('local',)
                and getattr(recipe.function, 'made_for', lambda *_: True)(args.desktop, args.package)
                and not suite.never_passes(recipe))
        # A Kubernetes ConfigMap projects settings.json through a symlink into
        # its versioned directory. Limit the resolved regular file to that mount.
        path = SETTINGS.resolve(strict=True)
        require(path.is_relative_to(SETTINGS.parent))
        job = decode(read(path))
        private, envelope = job['privateSource'], job['inventory']
        require(re.fullmatch('[0-9a-f]{32}', job['resultsId']))
        exact(job, dict(profile=args.desktop, recipes=args.recipes, red=False, resultsId=job['resultsId'],
                        privateSource=private, inventory=envelope))
        pin, record = args.private_inventory, envelope['proof']
        exact(envelope, dict(proof=record, sha256=pin))
        raw = json.dumps(record, sort_keys=True, separators=(',', ':')).encode()
        request = dict(mode='private-inventory-v1', side='after', host=args.host, destination=args.destination,
                       privateSource=private, tag='private-' + args.build, desktop=args.desktop, recipe=args.recipes,
                       package=args.package, asset=suite.asset_name(args.package), sha256=record['request']['sha256'],
                       synthetic=True, red=args.red, publish=False, release=False)
        binaries = BASE / 'builds' / request['tag'] / (request['asset'] + '.bin')
        require(private['commit'] == args.build and args.bin_dir == str(binaries))
        require(args.host_profile == args.out.parent.parent / 'host.json'
                and re.fullmatch(re.escape(str(BASE / 's')) + '/[0-9a-f]{8}', args.session_root))
        catalog = PrivateInventory(request, raw, pin)
        catalog.trial = Trial(args.out, recipe, pin, args.package)
        return catalog
    except (CouldntRun, OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        raise RecipeBlocked('private inventory comparison settings do not match the requested run') from None


def check_target(args, target):
    folder = args.out.parent.parent / 'host'
    if (not target.physical or target.run != folder or os.path.lexists(folder / 'qmp.sock')
            or target.physical.config != dict(name='container', run=str(folder), transport='local',
                                              user='lab', host='127.0.0.1', vnc_port=5900,
                                              profile=dict(name=args.desktop))):
        raise RecipeBlocked('private inventory requires the local suite desktop')


def check_run(context, recipes, environment, out, campaign, coverage):
    catalog = context.catalog
    if (not isinstance(catalog, PrivateInventory) or not catalog.trial
            or catalog.inventory_refused or len(recipes) != 1 or recipes[0] is not catalog.trial.recipe
            or out != catalog.trial.out or context.out != out or coverage != out / 'coverage.json'
            or campaign != 'map-suite' or environment is not context.environment
            or environment.get('inventorySha256') != catalog.trial.pin or context.package != catalog.trial.package
            or environment.get('build') != catalog.manifest['build']['gitCommit']
            or context.red or context.destination != 'local' or environment.get('destination') != 'local'
            or context.desktop != catalog.profile['desktop'] or context.host != 'container'
            or context.placement != 'native' or environment.get('comparison', {}).get('theme') != 'dark'):
        raise RecipeBlocked('private UI inventory is not admitted to this recipe run')
