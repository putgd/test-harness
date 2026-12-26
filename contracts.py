"""Run all root and migrated Python contracts on a private snapshot of harness HEAD.

Use a disposable Linux container without credentials. This is not desktop acceptance.
"""
import argparse
from collections import Counter
from functools import partial
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile
import time

ROOT = Path(__file__).resolve().parent
# Only the socket-path helper runs. The other inputs are read as text. The window-placement
# contract also searches *every* C++ source and English catalog for new prompts.
FIXED = {
    '.github/workflows/map-redraw.yml', '.github/workflows/nightly.yml',
    'tools/ci/images/provision.sh', 'tools/diagnostics/check_socket_paths.py',
    'flake.nix', 'tools/lab/nixos66/nightly-image.nix', 'tools/lab/putgd-map-round.service',
}
REQUIRED = FIXED | {
    'src/app/RecordingService.cpp', 'src/record/ReviewWindow.cpp', 'src/ocr/main.cpp',
    'src/strings/en/core.toml', 'src/strings/en/editor.toml', 'src/strings/en/record.toml',
    'src/strings/en/tray.toml',
}


def suites(root):
    return sorted(path.relative_to(root).as_posix()
                  for folder in (root, root / 'tests/desktop')
                  for path in folder.glob('test_*.py') if path.is_file())


def git(repo, *args, data=None, private=False):
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    env.update(GIT_ALLOW_PROTOCOL='', GIT_NO_REPLACE_OBJECTS='1', GIT_NO_LAZY_FETCH='1',
               GIT_CEILING_DIRECTORIES=str(repo.resolve().parent))
    # The input repositories may need the caller's safe.directory entries.
    if private:
        env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1')
        args = ('-c', 'core.autocrlf=false', '-c', 'core.filemode=true', *args)
    return subprocess.check_output(['git', '-C', repo, *args], input=data, env=env)


def snapshot(root):
    """Give the bundle and classifier tests a real HEAD, without copying .git or credentials."""
    if git(ROOT, '--no-optional-locks', 'status', '--porcelain', '--untracked-files=no'):
        raise ValueError('commit tracked harness changes before running contracts')
    head = git(ROOT, 'rev-parse', '--verify', 'HEAD').decode().strip()
    data = git(ROOT, '-c', 'core.autocrlf=false', 'archive', '--format=tar', head)
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        archive.extractall(root, filter='data')
    local = partial(git, root, private=True)
    local('init', '-q', '--template=')
    local('add', '-f', '.')
    if local('write-tree') != git(ROOT, 'rev-parse', head + '^{tree}'):
        raise ValueError('harness archive differs from its Git tree')
    local('hash-object', '-w', '-t', 'commit', '--stdin', data=git(ROOT, 'cat-file', 'commit', head))
    local('update-ref', 'HEAD', head)
    return head


def fixtures(repo, commit, root):
    """Read only selected blobs at the given commit. Never import the product's tests or driver."""
    if not re.fullmatch('[0-9a-f]{40}', commit) or git(repo, 'cat-file', '-t', commit) != b'commit\n':
        raise ValueError('expected a full local desktop commit ID')
    selected = {}
    for line in git(repo, 'ls-tree', '-rz', commit, '--', 'src', *sorted(FIXED)).split(b'\0'):
        if not line:
            continue
        meta, name = line.decode().split('\t', 1)
        if name not in FIXED and not re.fullmatch(r'src/(?:.+\.cpp|strings/en/[^/]+\.toml)', name):
            continue
        mode, kind, oid = meta.split()
        if kind != 'blob' or mode not in ('100644', '100755') or '..' in Path(name).parts:
            raise ValueError('unsafe desktop fixture: ' + name)
        selected[name] = oid
    if missing := REQUIRED - selected.keys():
        raise ValueError('missing desktop fixtures: ' + ', '.join(sorted(missing)))
    request = ''.join(oid + '\n' for oid in selected.values()).encode()
    blobs = io.BytesIO(git(repo, 'cat-file', '--batch', data=request))
    for name, oid in selected.items():
        header = blobs.readline().decode().split()
        if header[:2] != [oid, 'blob']:
            raise ValueError('unavailable desktop blob: ' + name)
        data = blobs.read(int(header[2]))
        if blobs.read(1) != b'\n':
            raise ValueError('incomplete desktop blob: ' + name)
        path = root
        for part in Path(name).parts:
            path /= part
            if path.is_symlink():
                raise ValueError('symlink in harness fixture path: ' + name)
        if path.exists():
            if path.read_bytes() != data:
                raise ValueError('harness and desktop fixtures disagree: ' + name)
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        path.chmod(0o400)
    return selected


class Cases:
    """Record parameterized IDs once and preserve setup and teardown failures."""
    def __init__(self):
        self.results = {}

    def pytest_collection_finish(self, session):
        self.results = dict.fromkeys((item.nodeid for item in session.items), 'collected')

    def pytest_runtest_logreport(self, report):
        if report.failed or report.skipped or report.when == 'call':
            # A passing parent call can follow a skipped or failed subtest.
            if report.failed or self.results.get(report.nodeid) not in ('failed', 'skipped'):
                self.results[report.nodeid] = report.outcome


def one():
    import tests  # noqa: F401  isolate before pytest or plugins can import a test
    import pytest
    cases = Cases()
    code = pytest.main(sys.argv[2:], plugins=[cases])
    Path(sys.argv[1]).write_text(json.dumps(cases.results))
    raise SystemExit(code)


def run(root, suite, output, collect):
    base = output / Path(suite).with_suffix('')
    base.parent.mkdir(parents=True, exist_ok=True)
    results = base.with_suffix('.json')
    results.unlink(missing_ok=True)
    # The broken-pipe contract redirects a file descriptor. Keep each suite
    # separate and let pytest capture Python streams instead of descriptors.
    command = [sys.executable, '-B', '-c', 'from contracts import one; one()', str(results),
               '-q', '-ra', '--capture=sys', '-p', 'no:cacheprovider', '--tb=short',
               '--junitxml=' + str(base.with_suffix('.xml')), suite]
    if collect:
        command.append('--collect-only')
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(('GIT_', 'PUTGD_'))
           and k not in ('PYTHONPATH', 'PYTHONSAFEPATH', 'PYTHONSTARTUP', 'PYTEST_ADDOPTS', 'PYTEST_PLUGINS')}
    env.update(PYTHONDONTWRITEBYTECODE='1', PYTEST_DISABLE_PLUGIN_AUTOLOAD='1')
    started = time.monotonic()
    with base.with_suffix('.log').open('w') as log:
        code = subprocess.run(command, cwd=root, env=env, stdout=log, stderr=subprocess.STDOUT).returncode
    cases = json.loads(results.read_text()) if results.exists() else {}
    counts = Counter(cases.values())
    expected = 'collected' if collect else 'passed'
    ok = code == 0 and bool(cases) and counts[expected] == len(cases)
    print('ok' if ok else 'FAIL', suite, dict(counts), 'exit', code, flush=True)
    return dict(suite=suite, exitCode=code, cases=len(cases), counts=counts, ok=ok,
                seconds=round(time.monotonic() - started, 2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--desktop', type=Path, help='local desktop Git repository')
    parser.add_argument('--desktop-commit', help='full desktop commit for source assertions')
    parser.add_argument('--lab-json', type=Path, help='local lab inventory file')
    parser.add_argument('--lab-sha256', help='expected SHA-256 of --lab-json')
    parser.add_argument('--output', type=Path, required=True, help='new private report directory')
    parser.add_argument('--collect-only', action='store_true')
    args = parser.parse_args()
    if bool(args.desktop) != bool(args.desktop_commit):
        parser.error('supply --desktop and --desktop-commit together')
    if (args.lab_json is None) != (args.lab_sha256 is None):
        parser.error('supply --lab-json and --lab-sha256 together')
    if args.lab_json is not None:
        if not args.lab_json.is_file():
            parser.error('missing lab inventory: ' + str(args.lab_json))
        data = args.lab_json.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        if digest != args.lab_sha256.lower():
            parser.error('lab inventory does not match --lab-sha256')
    output = args.output.resolve()
    output.mkdir(mode=0o700, parents=True)
    report = dict(collectOnly=args.collect_only, desktop=args.desktop_commit, gaps=[], suites=[])
    with tempfile.TemporaryDirectory(prefix='hc-') as folder:
        root = Path(folder) / 'h'
        report['harness'] = snapshot(root)
        found = suites(root)
        if found != suites(ROOT):
            raise ValueError('test files differ from harness HEAD')
        if args.desktop:
            report['fixtures'] = fixtures(args.desktop, args.desktop_commit, root)
        elif not args.collect_only:
            report['gaps'].append('no pinned desktop source for product assertions')
        if args.lab_json is not None:
            lab = root.parent / 'lab'
            lab.mkdir()
            inventory = lab / 'lab.json'
            inventory.write_bytes(data)
            inventory.chmod(0o400)
            report['labSha256'] = digest
        elif not args.collect_only:
            report['gaps'].append('no pinned lab inventory')
        for suite in found:
            report['suites'].append(run(root, suite, output, args.collect_only))
    # Floors at the migration, including the runner's own tests. Discovery is open-ended.
    for group, files, minimum in [('root', 7, 68), ('desktop', 108, 2850)]:
        rows = [row for row in report['suites'] if ('/' in row['suite']) == (group == 'desktop')]
        total = sum(row['cases'] for row in rows)
        print(group, len(rows), 'suites,', total, 'cases')
        if len(rows) < files:
            report['gaps'].append(f'{group} found {len(rows)} suites, expected at least {files}')
        if total < minimum:
            report['gaps'].append(f'{group} collected {total}, expected at least {minimum}')
    for gap in report['gaps']:
        print(gap, file=sys.stderr)
    (output / 'summary.json').write_text(json.dumps(report, indent=2) + '\n')
    return int(bool(report['gaps']) or any(not r['ok'] for r in report['suites']))


if __name__ == '__main__':
    raise SystemExit(main())
