#!/usr/bin/env python3
"""Coverage inventory across test-harness checks, desktops and put.gd-evidence.

Reuses evidence_results.load(), proven.not_here(), automated.claims() and suite_plan.classify().
Container results are grouped by (check, desktop) across package and scale; expired (>14d), voided,
held or `ours`-dismissed results with no other current result count as never_run.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import datetime as dt
import json
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import suite_plan  # noqa: E402
from tools.lab.surface_map import automated, evidence_results, proven  # noqa: E402

STATUSES = ('passed', 'failed_confirmed', 'failed_unexplained', 'couldnt_run', 'never_run', 'not_here')


def load_desktops(lab_path=None):
    path = Path(lab_path) if lab_path is not None else suite_plan.LAB
    if lab_path is not None and not path.is_file():
        raise FileNotFoundError(f'lab config not found: {path}')
    if path.is_file():
        data = json.loads(path.read_text(encoding='utf-8'))
        return sorted({d['checks'] for d in data.get('desktops', {}).values()
                       if d.get('checks') and d.get('publishChecks', True) is not False})
    return sorted(suite_plan.desktops())


def summarize_results(results_dir, model):
    rows, source, open_ = evidence_results.load(results_dir, model)
    rows = [r for r in rows if r.get('placement') == 'container' and not r.get('red')]
    open_ = [f for f in open_ if f.get('placement') == 'container']
    not_here_entries, rows = proven.not_here(rows, open_)
    real, attempts = defaultdict(list), defaultdict(list)
    for row in rows:
        recipe, desktop = row.get('recipe'), row.get('desktop')
        if not (recipe and desktop):
            continue
        order = automated.order(row['build'])
        if row['result'] == 'passed':
            real[(recipe, desktop)].append((order, False, row['at'], 'passed', row))
        elif proven.failed(row):
            real[(recipe, desktop)].append((order, True, row['at'], 'failed_confirmed', row))
        elif row['result'] == 'couldnt-run':
            attempts[(recipe, desktop)].append((order, row['at'], row))
    for fact in open_:
        if fact.get('recipe') and fact.get('desktop'):
            real[(fact['recipe'], fact['desktop'])].append((automated.order(fact['build']), False, fact['at'], 'failed_unexplained', fact))
    not_here = {(e['recipe'], e['desktop']): e['notHere'] for e in not_here_entries if not e.get('package')}
    return source, real, attempts, not_here


def build_inventory(results_dir, lab_path=None):
    model = automated.read('model.json')
    desktops = load_desktops(lab_path)
    source, real, attempts, not_here = summarize_results(results_dir, model)
    claims = automated.claims()
    model_ids = {item['id'] for item in model.get('interactions', [])}
    local_features, by_desktop, totals, checks = set(), {d: Counter() for d in desktops}, Counter(), []
    for recipe in suite_plan._recipes():
        eligible = [d for d in desktops if suite_plan.classify(recipe, d)[0] == 'local']
        if not eligible:
            continue
        features = sorted((set(recipe.interactions) | claims.get(recipe.name, set())) & model_ids)
        local_features.update(features)
        per_desktop = {}
        for desktop in eligible:
            key = (recipe.name, desktop)
            if real.get(key):
                _, _, at, status, entry = max(real[key], key=lambda item: (item[0], item[1], item[2]))
                cell = {'status': status, 'build': entry.get('build'), 'at': at,
                        **({'issue': entry['issue']} if entry.get('issue') else {})}
            elif key in not_here:
                cell = {'status': 'not_here', 'reason': not_here[key]}
            elif attempts.get(key):
                _, at, entry = max(attempts[key], key=lambda item: (item[0], item[1]))
                cell = {'status': 'couldnt_run', 'build': entry.get('build'), 'at': at, 'reason': entry.get('sentence')}
            else:
                cell = {'status': 'never_run'}
            per_desktop[desktop] = cell
            by_desktop[desktop][cell['status']] += 1
            totals[cell['status']] += 1
        checks.append({'check': recipe.name, 'features': features, 'desktops': eligible, 'results': per_desktop})
    missing_features = sorted(model_ids - local_features)
    return {
        'generated_at_utc': dt.datetime.now(dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
        'evidence': source, 'desktops': desktops,
        'counts': {'local_checks': len(checks), 'local_pairs': sum(totals.values()),
                   'model_features_without_local_check': len(missing_features), **{s: totals[s] for s in STATUSES}},
        'by_desktop': {d: {'total': sum(c.values()), **{s: c[s] for s in STATUSES}} for d, c in by_desktop.items()},
        'model_features_without_local_check': missing_features, 'checks': checks,
    }


def render_markdown(inv, include_passed=False):
    c = inv['counts']
    commit = (inv.get('evidence') or {}).get('commit', 'unknown')[:12]
    lines = [
        f"# Coverage inventory (`put.gd-evidence@{commit}`, {inv['generated_at_utc']})", '',
        'Container results grouped by `(check, desktop)` across package and scale.', '',
        f"- Local checks: **{c['local_checks']}** across **{len(inv['desktops'])}** desktops (**{c['local_pairs']}** pairs)",
        f"- Passed: **{c['passed']}** | Confirmed fail: **{c['failed_confirmed']}** | Unexplained fail: **{c['failed_unexplained']}** | Couldn't run: **{c['couldnt_run']}** | Never run: **{c['never_run']}** | Not here: **{c['not_here']}**",
        f"- `model.json` features without a local check: **{c['model_features_without_local_check']}**", '',
        '| Desktop | Total | Passed | Confirmed fail | Unexplained fail | Couldn\'t run | Never run | Not here |',
        '|---|---:|---:|---:|---:|---:|---:|---:|',
    ]
    for d in inv['desktops']:
        r = inv['by_desktop'][d]
        lines.append(f"| {d} | {r['total']} | {r['passed']} | {r['failed_confirmed']} | {r['failed_unexplained']} | {r['couldnt_run']} | {r['never_run']} | {r['not_here']} |")
    lines += ['', '| Check | Features | Desktop | Status | Build / Date |', '|---|---|---|---|---|']
    for item in inv['checks']:
        feats = ', '.join(item['features']) or '—'
        for desktop, cell in item['results'].items():
            if not include_passed and cell['status'] in ('passed', 'not_here'):
                continue
            when = f"{cell.get('build', '')} ({(cell.get('at') or '')[:10]})".strip() if cell.get('build') else '—'
            lines.append(f"| `{item['check']}` | {feats} | {desktop} | {cell['status']} | {when} |")
    return '\n'.join(lines) + '\n'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--results', help='Directory produced by evidence_results.py fetch')
    parser.add_argument('--fetch', action='store_true', help='Fetch fresh put.gd-evidence records into a temp dir')
    parser.add_argument('--lab', help='Path to lab.json (defaults to ../lab/lab.json or suite_plan.desktops())')
    parser.add_argument('--out-md', help='Write Markdown report to this path')
    parser.add_argument('--out-json', help='Write JSON report to this path')
    parser.add_argument('--all', action='store_true', help='Include passed and not_here rows in Markdown')
    args = parser.parse_args(argv)
    if bool(args.results) == bool(args.fetch):
        parser.error('pass exactly one of --results or --fetch')
    if args.fetch:
        with tempfile.TemporaryDirectory(prefix='putgd-inventory-') as tmp:
            evidence_results.fetch(tmp)
            inv = build_inventory(tmp, args.lab)
    else:
        inv = build_inventory(args.results, args.lab)
    md = render_markdown(inv, include_passed=args.all)
    if args.out_json:
        Path(args.out_json).write_text(json.dumps(inv, indent=2) + '\n', encoding='utf-8')
    if args.out_md:
        Path(args.out_md).write_text(md, encoding='utf-8')
    if not args.out_md and not args.out_json:
        sys.stdout.write(md)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
