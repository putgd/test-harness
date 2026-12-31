"""Stage public map results from finished map_suite/suite.py run directories.

Keep the original run folders private and immutable through export. The plain
builder supplies public titles and preserves failures. It does not itself
recheck the driver's terminal audit. No publishing or private ledger updates
belong here.
"""
from functools import cache
import hashlib
import json
from pathlib import Path
import re
import stat
import subprocess
import tempfile

from tools.lab.map_suite import guard, plain, results, source
from tools.lab.map_suite.api import COULDNT_RUN, PASSED, recipe_path
from tools.lab.surface_driver import collect, redact
from tools.lab.surface_driver.api import SCHEMA_VERSION
from tools.lab.surface_map import automated, evidence_results, proven


def _reject_inventory(value):
    """A private inventory marker anywhere in attempt metadata taints the batch."""
    if isinstance(value, dict):
        if 'inventorySha256' in value:
            raise automated.ResultError('private inventory cannot enter public evidence')
        for child in value.values():
            _reject_inventory(child)
    elif isinstance(value, list):
        for child in value:
            _reject_inventory(child)


def _metadata(path, *, optional=False):
    if optional:
        try:
            path.lstat()
        except FileNotFoundError:
            return None
    value = results.read_summary(path)
    _reject_inventory(value)
    return value


def _evidence_dir(run, name):
    if not name or Path(name).name != name or name in ('.', '..'):
        raise automated.ResultError('invalid recipe evidence directory')
    out = run / 'recipes' / name
    if out.resolve() != out:
        raise automated.ResultError('linked driver evidence')
    return out


def _check_evidence(run):
    # A driver may have finished before its row was recorded, or the suite
    # may have renamed an interrupted attempt. Guest attempts sit at the root.
    def check_folder(folder):
        for filename in ('result.json', 'terminal.json', 'receipt.json', 'coverage.json'):
            _metadata(folder / filename, optional=True)

    def check_children(parent):
        for path in parent.iterdir():
            mode = path.lstat().st_mode
            if stat.S_ISLNK(mode):
                raise automated.ResultError('linked driver evidence')
            if path == run / 'recipes':
                check_children(path)
            elif parent != run and path.name.endswith('-coverage.json'):
                _metadata(path)
            elif stat.S_ISDIR(mode):
                check_folder(path)

    check_folder(run)
    check_children(run)


def _audit(run, plan, done, oldest):
    """Bind one suite attempt to the driver's own verdict and audited bytes."""
    name = done['recipe']
    if done.get('evidence') != name:
        raise automated.ResultError('invalid recipe evidence directory')
    out = _evidence_dir(run, name)
    if any((out / f).is_symlink() for f in ('terminal.json', 'receipt.json', 'coverage.json')):
        raise automated.ResultError('linked driver evidence')
    if done['result'] == COULDNT_RUN and not (out / 'terminal.json').is_file():
        return False  # never got as far as an audited attempt
    terminal = collect.require_terminal(out)
    _reject_inventory(terminal)
    receipt = _metadata(out / 'receipt.json')
    env = receipt['environment']
    observed = env.get('observed_build', {})
    # These are the suite's own modes and their corresponding driver arguments.
    if plan['mode'] != 'container' or plan['host'] != 'container':
        raise automated.ResultError('expected a Kubernetes desktop')
    placement = 'native'
    identity = dict(desktop=plan['desktop'], package=plan['package'], host=plan['host'],
                    placement=placement, build=plan['commit'], destination='local')
    entries = receipt['interactions']
    coverage = _metadata(out / 'coverage.json')
    if (coverage['schemaVersion'] != SCHEMA_VERSION
            or coverage['entries'] != [e for e in entries if e.get('interaction')]):
        raise automated.ResultError('driver coverage disagrees with the receipt')
    if (receipt['schemaVersion'] != SCHEMA_VERSION or env.get('red_run') or env.get('unresolved_live_cleanup')
            or not entries or any(entry.get(k) != v for entry in [env, *entries] for k, v in identity.items())
            or any(entry['recipe'] != name for entry in entries)
            or [entry.get('interaction') for entry in entries] != (done['interactions'] or [None])):
        raise automated.ResultError('driver receipt disagrees with the run')
    verdict, _ = results.verdict(out, name, plan['commit'])
    # After a reset of the graphics chip the suite gives no verdict, whatever the driver saw. It can only take one away.
    taken = (done['result'] == COULDNT_RUN and done.get('graphicsReset') is True
             and str(done.get('reason')).startswith(guard.WAS_RESET))
    if (verdict != done['result'] and not taken) or done.get('issue') != results.known_issue(out, name):
        raise automated.ResultError('driver verdict disagrees with the result')
    if done['result'] == COULDNT_RUN:
        return True
    # A cleanup that failed takes the driver's zero away, not what the check saw; results.py tells both.
    if (terminal['exit_code'] != (1 if verdict != PASSED else 2 if env.get('cleanup_errors') else 0)
            or observed.get('gitCommit') != plan['commit'] or observed.get('dirty') is not False
            or any(entry['functional'] != verdict for entry in entries)):
        raise automated.ResultError('driver exit or observed build disagrees with the result')
    if verdict == PASSED:
        if any(entry['at'] < oldest for entry in entries):
            return False  # a fresh summary cannot renew an old receipt
        index = out / 'frame-masks.json'
        if index.is_symlink():
            raise automated.ResultError('linked frame index')
        masks = json.loads(index.read_bytes())['frames']
        paths = {frame['path'] for entry in entries for frame in entry.get('frames', [])}
        if not paths:
            raise automated.ResultError('missing local evidence frame')
        # Older drivers treated a path containing a word like "secret" as
        # sensitive and replaced its entire metadata row. Such a pass can
        # never be evidence. Still validate every other frame and attempt.
        withheld = False
        for name in paths:
            path = out / name
            if (not name.startswith('frames/') or not path.is_relative_to(out / 'frames')
                    or path.resolve() != path or path.suffix != '.png' or not path.is_file()
                    or not path.stat().st_size):
                raise automated.ResultError('invalid local evidence frame')
            info = masks[name]
            if (redact.SECRET_FIELD.search(name) and set(info) == {'redacted', 'present', 'length'}
                    and info['redacted'] is True and info['present'] is True
                    and type(info['length']) is int and info['length'] == 3):
                withheld = True
                continue
            if (info['visible_pixels'] is not True
                    or hashlib.sha256(path.read_bytes()).hexdigest() != info['sha256']):
                raise automated.ResultError('invalid local evidence frame')
        return not withheld
    return True


def _run_path(run):
    if results.private_path(run):
        raise automated.ResultError('private trial cannot enter public evidence')
    return run.resolve()


def _harness(commit):
    """Reconstruct the bundle's source note from a controller pin outside the run."""
    if not isinstance(commit, str) or not re.fullmatch('[0-9a-f]{40}', commit):
        raise automated.ResultError('missing or invalid harness pin')
    try:
        if source.git(source.ROOT, 'cat-file', '-t', commit).strip() != 'commit':
            raise automated.ResultError('expected a harness commit')
        files = source.note(source.ROOT, commit)['files']
    except (OSError, subprocess.SubprocessError):
        raise automated.ResultError('pinned harness is unavailable') from None
    if source.NOTE in files:
        raise automated.ResultError('unexpected tracked harness manifest')
    return dict(commit=commit, files=source.files_digest(files), changed=[]), files


def _rows(run, harness):
    plan = _metadata(run / 'run.json')
    if 'privateSource' in plan or plan.get('tag', '').startswith('private-'):
        raise automated.ResultError('private builds cannot enter public evidence')
    _check_evidence(run)
    if not isinstance(plan['red'], bool):
        raise automated.ResultError('invalid suite plan or attempts')
    skipped = plan['red'] or 'break' in plan
    summary = _metadata(run / 'results.json', optional=skipped)
    if skipped:
        return []
    attempts = summary['results']
    planned = plan.get('recipes', [])
    if not isinstance(attempts, list) or not isinstance(planned, list):
        raise automated.ResultError('invalid suite plan or attempts')
    if results.private_trial(attempts, planned):
        return []
    admitted, oldest = {}, evidence_results.oldest()
    for done in attempts:
        if done.get('red'):
            continue
        if done.get('breaks') or done.get('older'):
            raise automated.ResultError('unexpected deliberate failure')
        if not _audit(run, plan, done, oldest):
            continue
        expected, files = harness(run)
        path = recipe_path(done['recipe'])
        mode, _, blob = files.get(path, '').partition(' ')
        code = path + '@' + blob
        if (mode not in ('100644', '100755') or done.get('code') != code
                or done.get('source') != expected):
            raise automated.ResultError('suite source disagrees with the pinned harness')
        admitted[done['recipe'], done['at'], done['result']] = (code, dict(expected, changed=False))
    rows = [row for row in results.rows(run, None)
            if not row.get('red') and (row['recipe'], row['at'], row['result']) in admitted]
    # results.rows rereads the summaries and converts changed to a public boolean.
    if any((row.get('code'), row.get('source')) != admitted[row['recipe'], row['at'], row['result']]
           for row in rows):
        raise automated.ResultError('suite source changed during export')
    if (results.private_path(run) or plan != results.read_summary(run / 'run.json')
            or summary != results.read_summary(run / 'results.json')):
        raise automated.ResultError('run changed during export')
    return rows


def _public(rows):
    try:
        rows, _ = plain.plain(rows)
    except automated.ResultError:
        # plain's diagnostics can themselves quote a refused private value.
        raise automated.ResultError('refused private failure details') from None
    if not rows:
        return [], []
    model = automated.read('model.json')
    rules = automated.read('release/checks.json')['checks']
    agreements = proven.agreed()
    if proven.left_out(rows, None, agreements):
        raise automated.ResultError('a later failure was left out of this batch')
    oldest = evidence_results.oldest()
    known = []
    for row in rows:
        if automated.malformed(row):
            raise automated.ResultError('malformed suite result')
        if automated.unknown(row, model, rules) or (row['result'] == PASSED and row['at'] < oldest):
            continue
        known.append(evidence_results.about_its_issue(row, agreements))
    allowed, held = proven.sift(known, None, agreements, rows)
    if evidence_results.not_in_this_code(allowed):
        raise automated.ResultError('the map no longer claims these actions')
    facts = [proven.fact(row) for row, _ in held if proven.failed(row) and proven.unexplained(row, agreements)]
    return [proven.public(row) for row in allowed], facts


def _documents(checks, facts):
    # Split only after judging the entire batch, never between proof gates.
    doc = dict(schemaVersion=2, campaign='k8s', checks=checks)
    if facts:
        doc['unexplained'] = facts
    count = len(checks) + len(facts)
    if count <= evidence_results.MAX_ROWS:
        data = (json.dumps(doc, indent=1, ensure_ascii=False) + '\n').encode()
        if len(data) <= evidence_results.MAX_BYTES:
            yield data, checks
            return
    if count == 1:
        raise automated.ResultError('one map result is too large')
    mid = count // 2
    split = max(0, mid - len(checks))
    yield from _documents(checks[:mid], facts[:split])
    yield from _documents(checks[mid:], facts[split:])


def export(runs: list[Path], output: Path, *, harness_commits: dict[Path, str] | None = None) -> Path | None:
    """Return a checked record under output, or None if nothing can go out.

    An inconsistent receipt aborts the batch, so dropping a failure cannot
    uncover a pass. An identical retry reuses the record without overwriting it.

    The scheduled controller runs from its pinned harness checkout. For replay
    pass independent controller pins keyed by resolved run directory. Never
    derive them from worker results. Each commit must be available locally.
    """
    manifest = cache(_harness)

    def harness(run):
        return manifest(head if harness_commits is None else harness_commits.get(run))

    try:
        head = source.head(source.ROOT) if harness_commits is None else None
        rows = [row for run in sorted({_run_path(p) for p in runs}) for row in _rows(run, harness)]
        checks, facts = _public(rows)
    except automated.ResultError:
        raise
    except (OSError, RuntimeError, ValueError, LookupError, TypeError, AttributeError) as error:
        raise automated.ResultError('map run or audit refused (%s)' % type(error).__name__) from None
    if not checks and not facts:
        return None

    day = max(row['at'] for row in checks + facts)[:10]
    files = {f'{day}-k8s-{index:03}.json': part
             for index, part in enumerate(_documents(checks, facts), 1)}
    # Match evidence_results.publish's content address.
    digest = hashlib.sha256()
    for name, (data, _) in sorted(files.items()):
        digest.update(hashlib.sha256(name.encode() + b'\0' + data).digest())
    record = output / (day + '-map-results-' + digest.hexdigest()[:10])
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output) as tmp:
        stage = Path(tmp) / record.name
        stage.mkdir()
        found = {}
        for name, (data, group) in files.items():
            found[name] = group
            (stage / name).write_bytes(data)
        readme = evidence_results.readme(found, day, len(facts))
        (stage / 'README.md').write_text(readme, encoding='utf-8')
        evidence_results.check_record(stage, record.name)
        if not record.exists() and not record.is_symlink():
            try:
                stage.rename(record)
                return record
            except OSError:
                if not record.exists():
                    raise
        if (record.is_symlink() or not record.is_dir()
                or set(p.name for p in record.iterdir()) != {*files, 'README.md'}
                or any(p.is_symlink() or not p.is_file() or p.read_bytes() != (stage / p.name).read_bytes()
                       for p in record.iterdir())):
            raise automated.ResultError('existing map record differs')
    return record
