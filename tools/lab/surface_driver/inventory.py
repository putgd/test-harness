"""Read a controller-pinned private inventory. Full-render qualification is offline."""
from hashlib import sha256
import json
from pathlib import Path
import re
import stat

from tools.lab import desktop_lock
from tools.lab.map_suite import source
from tools.lab.map_suite.api import CouldntRun
from .api import RecipeBlocked
from .catalog import Catalog
from .gate import NOT_SECRET_CLASSES
from .profiles import load_profile
from .redact import SECRET_FIELD


# Match check_catalog_inventory.py. The controller's current file index binds
# *all* states, including those beyond the minimum identifiers checked here.
CHILDREN = {'widths': 'widths-captures.json', 'widths-large-text': 'widths-captures.json',
            'large-text': 'large-text-captures.json'}
TRAY = '00-tray-upload-status'  # writeInventory outside the captures array
MENUS = set("""
    00-tray-menu-idle 00-tray-other-captures-submenu 00-tray-edit-submenu
    00-tray-copy-submenu 00-tray-files-albums-submenu 00-tray-output-submenu
    00-tray-menu-uploading 00-tray-menu-proton-busy 84-capture-region-menu
    84b-capture-edit-menu 84c-copy-text-menu 84d-upload-clipboard-menu
    84e-album-menu 86-capture-delay-menu
""".split())  # catalogMenuRows writes controls only
# These writers currently append dimensions without calling writeInventory.
PIXELS_ONLY = set("""
    50b-history-failure-compact 50c-history-failure-compact-inspector history-remote-groups
    49-history-delete-details 57-history-management-menu 68-history-expanded-preview
    settings-uploader-import-dialog history-edit-sources-no-output main-mixed-outputs
    57-output-summary-full-text 58-diagnostics-package 28b-editor-save-path-popup
    29a-editor-saving 30n-editor-quick-redact-menu-list-off 30o-editor-quick-redact-menu
    69-history-qr-code 26l-editor-dark-content settings-proton-signed-out
    settings-proton-browser-retry settings-config-editor-failure
    large-text/70e-sensitive-prompt-large-text large-text/page-composer-large-text
""".split()) | {f'large-text/page-composer-items-{n}{suffix}-large-text'
                for n in (1, 6, 20) for suffix in ('', '-narrow')}
REQUIRED = set("""
    01-history-list 05-settings-advanced settings-b2-stepper-1060 history-pages
    20-editor-redact 46a-capture-countdown about settings-add-credentials-focus
    06c-settings-shortcuts-recording 46-region-entire-display 47-record-entire-display
""".split())
LIMIT = 16 * 1024**2


def require(condition):
    if not condition:
        raise ValueError


def unique(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs))
    return result


def invalid_number(value):
    raise ValueError


def decode(raw):
    # The pinned writer emits integers only. Reject booleans in numeric
    # positions separately, as Python considers False and 0 equal.
    return json.loads(raw.decode('utf-8'), object_pairs_hook=unique,
                      parse_constant=invalid_number, parse_float=invalid_number)


def exact(value, expected):
    require(json.dumps(value, sort_keys=True, allow_nan=False) ==
            json.dumps(expected, sort_keys=True, allow_nan=False))


def regular(path, limit=LIMIT):
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and 0 < info.st_size <= limit)
    return info.st_size


def read(path):
    size = regular(path)
    data = path.read_bytes()
    require(len(data) == size)
    return data


def verify_request(request, proof, mounted, installed):
    private = request['privateSource']
    commit, tree, head, harness = (private[k] for k in ('commit', 'tree', 'head', 'harness'))
    require(all(re.fullmatch('[0-9a-f]{40}', v) and v != '0' * 40 for v in (commit, tree, head, harness)))
    target, kind = private['package'], request['package']
    require((kind == 'deb' and re.fullmatch(r'(?:ubuntu[0-9]{2}\.[0-9]{2}|debian[0-9]+)', target))
            or (kind == 'rpm' and re.fullmatch(r'fedora[0-9]+', target)))
    exact(private, dict(kind='worktree', commit=commit, tree=tree, head=head, dirty=head != commit,
                        harness=harness, package=target, comparisonTheme='dark'))
    desktop, recipe = request['desktop'], request['recipe']
    require(re.fullmatch('[a-z0-9-]+', desktop) and re.fullmatch(r'[a-z0-9_]+\.[a-z0-9_]+', recipe))
    digest = request['sha256']
    exact(request, dict(mode='private-inventory-v1', side='after', destination='local',
                        host='container', desktop=desktop, recipe=recipe,
                        tag='private-' + commit, privateSource=private, package=kind,
                        asset=f'{target}-x86_64.{kind}', sha256=digest,
                        synthetic=True, red=False, publish=False, release=False))
    require(desktop_lock.in_container())
    require(set(proof) == {'request', 'inventoryTreeSha256', 'build', 'harnessFiles', 'files'})
    exact(proof['request'], request)
    for value in (digest, proof['inventoryTreeSha256'], proof['harnessFiles']):
        require(re.fullmatch('[0-9a-f]{64}', value) and value != '0' * 64)
    exact(source.now(), dict(commit=harness, changed=[], files=proof['harnessFiles']))

    build = proof['build']
    count, base = build['commitCount'], build['baseVersion']
    require(type(count) is int and count > 0 and re.fullmatch(r'[2-9]\d\.[1-9]\d{2,3}\.' + str(count), base))
    suffix = 'dev+g' + commit[:12]
    exact(build, dict(schemaVersion=1, sourceProvenance='git', dirty=False, gitCommit=commit,
                      gitTree=tree, commitCount=count, baseVersion=base, version=base + '-' + suffix,
                      packageVersion=base + '~' + suffix))
    version = build['packageVersion']
    filename = (f'putgd_{version}_amd64.deb' if kind == 'deb'
                else f'putgd-{version}-1.fc{target.removeprefix("fedora")}.x86_64.rpm')
    require(mounted.resolve(strict=True) == mounted.absolute())
    require({p.name for p in mounted.iterdir()} == {filename, 'build-info.json', 'SHA256SUMS'})
    exact(decode(read(mounted / 'build-info.json')), build)
    exact(decode(read(installed)), build)
    require(read(mounted / 'SHA256SUMS') == f'{digest}  {filename}\n'.encode())
    package = mounted / filename
    regular(package, 2**31)
    actual = sha256()
    with package.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024**2), b''):
            actual.update(chunk)
    require(actual.hexdigest() == digest)


def snapshot(root, hashes, tree_sha256):
    """Read a quiescent, private mount once. Never open a path supplied by JSON."""
    require(root.resolve(strict=True) == root.absolute() and root.is_dir())
    require(isinstance(hashes, dict) and 0 < len(hashes) <= 10000)
    files = {}
    total = 0

    def visit(folder):
        nonlocal total
        for path in folder.iterdir():
            name = path.relative_to(root).as_posix()
            if name in CHILDREN:
                require(stat.S_ISDIR(path.lstat().st_mode))
                visit(path)
                continue
            require(name in hashes and name.endswith('.json'))
            total += regular(path)
            require(total <= 256 * 1024**2)
            raw = read(path)
            require(sha256(raw).hexdigest() == hashes[name])
            files[name] = raw

    visit(root)
    require(files.keys() == hashes.keys())
    # GNU sha256sum on C-sorted ./ paths. Every digest was checked against
    # the raw bytes above. Catalog names are ASCII and need no escaping.
    index = ''.join(f'{hashes[name]}  ./{name}\n' for name in sorted(files))
    require(sha256(index.encode('ascii')).hexdigest() == tree_sha256)
    return files


def dimensions(item):
    require(all(type(item[k]) is int and item[k] > 0 for k in ('width', 'height')))


def declarations(manifest, files, build):
    captures = manifest['captures']
    require(isinstance(captures, list) and re.fullmatch(r'6\.[0-9]+\.[0-9]+', manifest['qtVersion']))
    exact(manifest, dict(kind='synthetic-ui-inventory', build=build, qtVersion=manifest['qtVersion'],
                         desktopAcceptance=False, platform='offscreen', networkActions=0, sourceReads=0,
                         credentialFixture='synthetic session only', skippedCaptures=[], images=[],
                         scope=dict(review=True, recordOnly=False, editorOnly=False, handshake=False),
                         captures=captures))
    declared = {TRAY: None}
    seen = {TRAY}

    def declare(row, prefix=''):
        dimensions(row)
        require(re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_-]*\.png', row['file']))
        stem = prefix + row['file'][:-4]
        require(stem not in seen)
        seen.add(stem)
        fields = {'file', 'width', 'height'}
        if stem not in PIXELS_ONLY:
            fields.add('controls')
            require(row['controls'] == row['file'][:-4] + '.controls.json')
            declared[stem] = row
        require(row.keys() == fields)

    roots = [row for row in captures if '/' not in row['file']]
    for row in roots:
        declare(row)
    require(REQUIRED <= declared.keys())
    projected = list(roots)
    for folder, ledger in CHILDREN.items():
        rows = decode(files.pop(folder + '/' + ledger))
        require(isinstance(rows, list) and len(rows) == (19 if folder == 'large-text' else 52))
        if folder == 'widths':
            widths = [r['file'] for r in rows]
        elif folder == 'widths-large-text':
            require([r['file'] for r in rows] == widths)
        for row in rows:
            declare(row, folder + '/')
            projected.append(dict(file=folder + '/' + row['file'], width=row['width'], height=row['height']))
    exact(captures, projected)
    require(sum(stem.startswith('large-text/') for stem in declared) == 11)
    return declared


def controls(raw, capture):
    data = decode(raw)
    dimensions(data)
    require(isinstance(data['class'], str) and data['class'])
    require(capture is None or all(data[k] == capture[k] for k in ('width', 'height')))
    require(isinstance(data['controls'], list) and isinstance(data['keys'], list))
    for key in data['keys']:
        require(isinstance(key['keys'], list) and key['keys'] and all(isinstance(k, str) for k in key['keys']))
        require(type(key['enabled']) is bool and type(key['context']) is int
                and isinstance(key['name'], str) and isinstance(key['text'], str))
    for row in data['controls']:
        require(all(isinstance(row[k], str) for k in ('class', 'name', 'text', 'kind')))
        require(row['kind'] and row['class'] and type(row['enabled']) is bool)
        require(isinstance(row['rect'], list) and len(row['rect']) == 4 and all(type(n) is int for n in row['rect']))
        if 'sensitive' in row:
            require(row['sensitive'] is True and row['kind'] in ('field', 'text-area'))
        if row['kind'] == 'field':
            require(type(row['readOnly']) is bool and type(row['echo']) is int and row['echo'] in range(4))
            require(not row['echo'] or row.get('sensitive') is True)
        else:
            require('echo' not in row)
        if row['kind'] == 'menu-item':
            require(type(row['submenu']) is bool)
    return data


class PrivateInventory(Catalog):
    """Requires the trusted controller's independent digest of the current proof.

    Only the test fixture overrides the three fixed mount locations. No path
    lookup, archive fallback, result writer or automatic admission.
    """
    inventory_only = True

    def __init__(self, request, qualification, expected_sha256, *, directory=Path('/catalog'),
                 mounted=Path('/putgd'), installed=Path('/usr/share/putgd/build-info.json')):
        try:
            require(type(qualification) is bytes and 0 < len(qualification) <= LIMIT)
            require(sha256(qualification).hexdigest() == expected_sha256)
            proof = decode(qualification)
            verify_request(request, proof, mounted, installed)
            files = snapshot(directory, proof['files'], proof['inventoryTreeSha256'])
            self.manifest = decode(files.pop('manifest.json'))
            declared = declarations(self.manifest, files, proof['build'])
            self.inventories, self._texts, self._heard = {}, {}, {}
            self.sensitive_by_state = {}
            for stem in sorted(declared, key=lambda s: s + '.controls.json'):
                data = controls(files.pop(stem + '.controls.json'), declared[stem])
                if stem in MENUS:
                    require(data['class'] == 'QMenu' and data['controls'])
                else:
                    raw = files.pop(stem + '.text.json')
                    text = decode(raw)
                    require(text['class'] == data['class'] and isinstance(text['widgets'], list))
                    for widget in text['widgets']:
                        require(isinstance(widget['path'], str) and isinstance(widget['class'], str)
                                and type(widget['visible']) is bool and len(widget) > 3)
                        require(all(isinstance(widget.get(k, ''), str) for k in ('accessibleName', 'text')))
                    if '/' not in stem:
                        self._texts[stem] = raw
                # The full driver only indexes root sidecars, including the
                # extra tray pair. Never introduce extra matches from sweeps.
                if '/' not in stem:
                    self.inventories[stem] = data
                    self.sensitive_by_state[stem] = frozenset(
                        row['name'] for row in data['controls'] if row['class'] not in NOT_SECRET_CLASSES
                        and (SECRET_FIELD.search(row['name']) or row.get('sensitive')))
            require(not files)
            pill = self.inventories['46a-capture-countdown']
            require(any(c['name'] == 'captureCountdown' and c['kind'] == 'button' and c['enabled']
                        and c['rect'] == [0, 0, pill['width'], pill['height']] for c in pill['controls']))
            self.sensitive_union = frozenset().union(*self.sensitive_by_state.values())
            require(self.sensitive_union)
            self.profile = load_profile(request['desktop'])
            self._apply_aliases()
            self.inventory_refused = False
            self.trial = None
        except (CouldntRun, OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, RecursionError):
            raise RecipeBlocked('private UI inventory validation failed') from None

    def _text_sources(self, pictures):
        names = sorted(pictures) if pictures else sorted(self._texts, key=lambda s: s + '.text.json')
        for name in names:
            if name in self._texts:
                yield self._texts[name]

    def _matches(self, selector, window, capture=None):
        if capture is not None and capture != TRAY:
            self.require_state(capture)
        return super()._matches(selector, window, capture)

    def require_state(self, name):
        if not isinstance(name, str) or name == TRAY or name not in self.inventories:
            self.inventory_refused = True
            raise RecipeBlocked('private UI inventory has no such declared control state')

    def reference(self, name):
        self.inventory_refused = True
        raise RecipeBlocked('private UI inventory has no reference images')
