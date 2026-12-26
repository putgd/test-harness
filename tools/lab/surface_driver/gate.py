"""Live-destination admission: who may produce evidence with real links.

DriverContext enforces this at construction for every non-local destination,
run_recipes refuses a live run whose context was not admitted, and run.main
checks it again before touching a target. A refusal names fixed blockers only.

    python3 -m tools.lab.surface_driver.gate check-catalog CATALOG
    python3 -m tools.lab.surface_driver.gate check-build-catalog CATALOG --repository APP --build COMMIT
    python3 -m tools.lab.surface_driver.gate write-pin CATALOG

check-catalog compares a local render with the checkout's pin. CI uses
check-build-catalog to apply the same exact-build checks as a live run.
write-pin regenerates the local pin after an intended UI change.

A live run never trusts the driver checkout's pin or classifier: it reads the
pin, redact.SECRET_FIELD and NOT_SECRET_CLASSES from the build commit itself
(committed policy data, or the original sources for older builds), compares the
catalog with that pin, and refuses when the loaded classifier or the
checkout's pin differ from the build's.
"""
import argparse
import ast
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

PIN = Path(__file__).with_name('secret-states.json')
ROOT = Path(__file__).resolve().parents[3]
PIN_PATH = 'tools/lab/surface_driver/secret-states.json'
REDACT_PATH = 'tools/lab/surface_driver/redact.py'
GATE_PATH = 'tools/lab/surface_driver/gate.py'
POLICY = 'tools/ci/catalog-policy.json'
CHECKER = 'tools/ci/catalog_policy.py'
RENDERER = 'tests/gui/ui_catalog.cpp'
DRIVER = 'tools/lab/surface_driver'
COMMIT = re.compile(r'[0-9a-f]{40}')
PREFIX = re.compile(r'[0-9a-f]{12,40}')
NOT_SECRET_CLASSES = ('QPushButton', 'QToolButton', 'QCheckBox', 'QRadioButton')


from .api import RecipeBlocked


class LiveEvidenceRefused(RecipeBlocked):
    """Raised before any live evidence exists; the message lists blockers only."""


class _Mismatch(ValueError):
    """A known disagreement, reported to the caller as a fixed blocker."""


def build_matches(expected, commit):
    """--build names one exact commit: 12-40 hex, a prefix of a full commit.

    Version strings and short prefixes are never accepted, for the catalog and
    for the resident's own reported build.
    """
    expected = expected.lower() if isinstance(expected, str) else ''
    commit = commit.lower() if isinstance(commit, str) else ''
    return bool(PREFIX.fullmatch(expected) and COMMIT.fullmatch(commit) and commit.startswith(expected))


def _unique(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError('duplicate-json-key')
    return value


def catalog_states(directory):
    """{capture: sorted secret-control names} from the manifest-declared inventories.

    Raises ValueError for an incomplete catalog: a missing/foreign manifest,
    or a declared controls file that is absent or unreadable.
    """
    from .redact import SECRET_FIELD
    directory = Path(directory)
    manifest = json.loads((directory/'manifest.json').read_text(), object_pairs_hook=_unique)
    if manifest.get('kind') != 'synthetic-ui-catalog' or not manifest.get('captures'):
        raise ValueError('catalog-empty')
    states = {}
    for capture in manifest['captures']:
        name = capture.get('controls')
        if not name:
            continue  # native-only captures declare no inventory
        path = directory/name
        if Path(name).name != name or not path.is_file():
            raise ValueError('catalog-controls-missing')
        controls = json.loads(path.read_text(), object_pairs_hook=_unique).get('controls', [])
        secret = sorted({c['name'] for c in controls if isinstance(c, dict) and isinstance(c.get('name'), str)
                         and (SECRET_FIELD.search(c['name']) or c.get('sensitive')) and c.get('class') not in NOT_SECRET_CLASSES})
        if secret:
            states[name[:-len('.controls.json')] if name.endswith('.controls.json') else name] = secret
    return manifest, states


def expected_secret_states():
    """The driver checkout's pin (check-catalog, write-pin); live runs use build_classifier."""
    return json.loads(PIN.read_text())['states']


def checkout_pin():
    return json.loads(PIN.read_text(), object_pairs_hook=_unique)['states']


def _git(repository, *args):
    # Only local objects. Ignore caller-supplied Git paths, replace refs and
    # configuration. Never walk up from a Git-free export to an enclosing repo.
    root = Path(repository).resolve(strict=True)
    if not (root / '.git').exists():
        raise ValueError('build-source-unavailable')
    return subprocess.check_output(
        ['git', '--no-replace-objects', '-c', 'safe.directory=' + str(root), *args],
        cwd=root, stderr=subprocess.DEVNULL, timeout=20,
        env={'PATH': os.environ['PATH'], 'GIT_CONFIG_GLOBAL': os.devnull,
             'GIT_CONFIG_NOSYSTEM': '1', 'GIT_ALLOW_PROTOCOL': '', 'GIT_NO_LAZY_FETCH': '1'})


def _object(repository, kind, oid):
    if not COMMIT.fullmatch(oid):
        raise ValueError('build-source-unavailable')
    data = _git(repository, 'cat-file', kind, oid)
    # Git may peel a tag for cat-file commit. Require the named object itself.
    if hashlib.sha1(kind.encode() + b' %d\0' % len(data) + data).hexdigest() != oid:
        raise ValueError('build-source-unavailable')
    return data


def _entries(repository, tree, *paths):
    listing = _git(repository, 'ls-tree', '-z', tree, '--', *paths)
    result = {}
    for entry in listing.decode().split('\0'):
        if entry:
            meta, path = entry.split('\t', 1)
            mode, kind, oid = meta.split()
            if (mode, kind) != (('040000', 'tree') if path == DRIVER else ('100644', 'blob')):
                raise ValueError('build-source-unavailable')
            result[path] = oid
    return result


def _assigned(source, name):
    matches = [node.value for node in ast.parse(source).body if isinstance(node, ast.Assign)
               and any(isinstance(t, ast.Name) and t.id == name for t in node.targets)]
    if len(matches) != 1:
        raise ValueError('build-source-unavailable')
    return matches[0]


def _legacy(repository, tree):
    files = _entries(repository, tree, PIN_PATH, REDACT_PATH, GATE_PATH)

    def source(path):
        return _object(repository, 'blob', files[path]).decode()

    pin = json.loads(source(PIN_PATH), object_pairs_hook=_unique)['states']
    call = _assigned(source(REDACT_PATH), 'SECRET_FIELD')
    if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
            and isinstance(call.func.value, ast.Name) and call.func.value.id == 're' and call.func.attr == 'compile'
            and not call.keywords and 1 <= len(call.args) <= 2 and isinstance(call.args[0], ast.Constant)
            and isinstance(call.args[0].value, str)):
        raise ValueError('build-source-unavailable')
    flags = 0
    for argument in call.args[1:]:
        if not (isinstance(argument, ast.Attribute) and isinstance(argument.value, ast.Name)
                and argument.value.id == 're' and argument.attr in ('I', 'IGNORECASE')):
            raise ValueError('build-source-unavailable')
        flags |= re.I
    classes = ast.literal_eval(_assigned(source(GATE_PATH), 'NOT_SECRET_CLASSES'))
    return pin, call.args[0].value, re.compile(call.args[0].value, flags).flags, tuple(classes)


def _policy(data):
    policy = json.loads(data, object_pairs_hook=_unique)
    keys = {'schemaVersion', 'sha256', 'pattern', 'flags', 'excludedClasses', 'states'}
    if (not isinstance(policy, dict) or set(policy) != keys
            or type(policy['schemaVersion']) is not int or policy['schemaVersion'] != 1
            or not isinstance(policy['pattern'], str) or type(policy['flags']) is not int
            or not isinstance(policy['excludedClasses'], list)
            or not isinstance(policy['states'], dict) or not policy['states']):
        raise ValueError('build-source-unavailable')
    # Read the three actual harness files, never paths specified by the app.
    hashes = policy['sha256']
    inputs = (GATE_PATH, REDACT_PATH, PIN_PATH)
    if not isinstance(hashes, dict) or set(hashes) != {Path(name).name for name in inputs}:
        raise ValueError('build-source-unavailable')
    for name in inputs:
        path = ROOT / name
        if path.resolve(strict=True) != path or not path.is_file() or path.stat().st_mode & 0o111:
            raise ValueError('build-source-unavailable')
        if hashlib.sha256(path.read_bytes()).hexdigest() != hashes[path.name]:
            raise _Mismatch('driver-pin-differs-from-build' if name == PIN_PATH else 'driver-classifier-differs-from-build')
    return policy['states'], policy['pattern'], policy['flags'], tuple(policy['excludedClasses'])


def build_classifier(commit, *, repository=ROOT, catalog_build=None):
    """Read only the specified commit, never execute code from the app."""
    raw = _object(repository, 'commit', commit)
    tree = raw.partition(b'\n')[0].decode().removeprefix('tree ')
    if not raw.startswith(b'tree ') or not COMMIT.fullmatch(tree):
        raise ValueError('build-source-unavailable')
    files = _entries(repository, tree, POLICY, CHECKER, DRIVER, RENDERER)
    modern = POLICY in files or CHECKER in files
    if catalog_build is not None:
        # Classifier self-inspection also runs on harness HEAD. A harness
        # checkout cannot supply an app catalog, even with matching controls.
        if RENDERER not in files or ((modern or 'gitTree' in catalog_build) and catalog_build.get('gitTree') != tree):
            raise _Mismatch('catalog-build-mismatch')
    if not modern:
        return _legacy(repository, tree)
    if CHECKER not in files or POLICY not in files:
        raise ValueError('build-source-unavailable')
    classifier = _policy(_object(repository, 'blob', files[POLICY]))
    # During migration the build still contains the in-tree driver. Neither
    # source of classification may silently override the other.
    if DRIVER in files:
        legacy = _legacy(repository, tree)
        if legacy[0] != classifier[0]:
            raise _Mismatch('driver-pin-differs-from-build')
        if legacy[1:] != classifier[1:]:
            raise _Mismatch('driver-classifier-differs-from-build')
    return classifier


def classifier_blockers(commit, *, repository=ROOT, catalog_build=None):
    """The build's pin, or a blocker when the driver would classify differently.

    The loaded SECRET_FIELD/NOT_SECRET_CLASSES and the checkout's pin must be
    the build commit's own; any edit (or runtime patch) is refused.
    """
    from . import redact
    try:
        pin, pattern, flags, classes = build_classifier(commit, repository=repository, catalog_build=catalog_build)
    except _Mismatch as error:
        return None, [str(error)]
    except (OSError, ValueError, KeyError, TypeError, SyntaxError, re.error, subprocess.SubprocessError):
        return None, ['catalog-pin-unavailable']
    blockers = []
    if (redact.SECRET_FIELD.pattern, redact.SECRET_FIELD.flags, NOT_SECRET_CLASSES) != (pattern, flags, classes):
        blockers.append('driver-classifier-differs-from-build')
    try:
        if checkout_pin() != pin:
            blockers.append('driver-pin-differs-from-build')
    except (OSError, ValueError, KeyError):
        blockers.append('driver-pin-differs-from-build')
    return pin, blockers


def catalog_blockers(catalog, build, *, repository=ROOT):
    """A complete ui-catalog of this exact clean build whose secret-control
    states equal the committed pin (every History and destination/credential
    state, each with its secret controls)."""
    if not catalog or not build:
        return ['catalog-missing']
    try:
        manifest, states = catalog_states(catalog)
    except (OSError, ValueError) as error:
        reason = str(error)
        return [reason if reason in ('catalog-empty', 'catalog-controls-missing') else 'catalog-missing']
    identity = manifest.get('build') if isinstance(manifest.get('build'), dict) else {}
    if not build_matches(build, identity.get('gitCommit')) or identity.get('dirty') is not False:
        # No exact clean commit: nothing trustworthy to read a pin from.
        return ['catalog-build-mismatch']
    expected, blockers = classifier_blockers(identity['gitCommit'].lower(), repository=repository, catalog_build=identity)
    if expected is None:
        return blockers
    if states != expected:
        blockers.append('catalog-secret-states-differ-from-pin')
    return blockers


def secret_safe_evidence_blockers(placement=None, catalog=None, build=None, physical=None, target=None, details=None):
    """Check the loaded persistence path, not a global live-upload switch.

    Live destinations also need a disposable placement (boat sandbox or owned
    guest) and an exact-build pinned catalog. Physical desktops are refused: clipboard
    managers and browser history keep working links outside the run (#828).

    With a target (DriverContext always passes one) the placement label is
    proven: an owned QEMU guest, or a boat sandbox's own head. run.main's
    check before any target exists cannot prove it; construction does.
    """
    from tools.lab.surface_driver import redact, receipts, context, run
    blockers = []
    if (receipts.Redactor is not redact.Redactor or getattr(receipts.Redactor, 'evidence_revision', None) != 2
            or not all(callable(getattr(receipts.Redactor, name, None)) for name in ('remember', 'text', 'safe', 'add_link_hosts'))):
        blockers.append('redaction-not-loaded')
    if (run.Evidence is not receipts.Evidence or context.Evidence is not run.Evidence or run.DriverContext is not context.DriverContext
            or receipts.save_frame is not redact.save_frame or not callable(receipts.save_frame)
            or getattr(receipts.save_frame, 'evidence_revision', None) != 2
            or getattr(getattr(run.Evidence, 'frame', None), 'prewrite_gate', None) is not receipts.save_frame
            or getattr(context.DriverContext, 'live_gate', None) is not secret_safe_evidence_blockers):
        blockers.append('prewrite-frame-gate-not-loaded')
    if (run.scan_run is not redact.scan_run or receipts.scan_run is not run.scan_run or not callable(run.scan_run)
            or getattr(run.scan_run, 'evidence_revision', None) != 2
            or getattr(getattr(run.Evidence, 'scan', None), 'run_audit', None) is not run.scan_run
            or not callable(run.finish_evidence)
            or getattr(run.run_recipes, 'final_audit', None) is not run.finish_evidence):
        blockers.append('end-run-scan-not-wired')
    if placement not in ('boat', 'guest'):
        blockers.append('placement-not-disposable')
    elif physical and placement != 'boat':
        blockers.append('physical-desktop-refused')
    elif target is not None:
        try:
            run.prove_disposable(target, placement, details)
        except RecipeBlocked:
            blockers.append('placement-unproven')
    blockers += catalog_blockers(catalog, build)
    return blockers


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('command', choices=('check-catalog', 'check-build-catalog', 'write-pin'))
    parser.add_argument('catalog', type=Path)
    parser.add_argument('--repository', type=Path)
    parser.add_argument('--build')
    args = parser.parse_args(argv)
    if args.command == 'check-build-catalog':
        if args.repository is None or not COMMIT.fullmatch(args.build or ''):
            parser.error('expected --repository and a full --build commit')
        blockers = catalog_blockers(args.catalog, args.build, repository=args.repository)
        if blockers:
            print(', '.join(blockers), file=sys.stderr)
            return 1
        return 0
    if args.repository is not None or args.build is not None:
        parser.error('build arguments require check-build-catalog')
    try:
        manifest, states = catalog_states(args.catalog)
    except (OSError, ValueError) as error:
        print('incomplete catalog: '+str(error), file=sys.stderr)
        return 2
    if args.command == 'write-pin':
        PIN.write_text(json.dumps({'schemaVersion': 1, 'source': 'putgd-ui-catalog offscreen render; CI (linux 26.04) checks every rendered catalog against this pin',
                                   'states': states}, indent=2, sort_keys=True)+'\n')
        print('pinned %d secret-control states' % len(states))
        return 0
    expected = expected_secret_states()
    if states == expected:
        print('secret-control states match the pin (%d states)' % len(states))
        return 0
    for name in sorted(set(states) | set(expected)):
        if states.get(name) != expected.get(name):
            print('%s: catalog %s, pin %s' % (name, states.get(name), expected.get(name)), file=sys.stderr)
    print('the catalog\'s secret-control states differ from %s; if the UI change is intended, run '
          '`python3 -m tools.lab.surface_driver.gate write-pin CATALOG` and commit it' % PIN.relative_to(PIN.parents[3]),
          file=sys.stderr)
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
