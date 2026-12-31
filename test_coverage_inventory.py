"""Unit tests for tools/lab/surface_map/coverage_inventory.py."""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from tools.lab.surface_map import coverage_inventory as inv, evidence_results, proven

COMMIT = 'a' * 40
TODAY = dt.datetime.now(dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
EARLIER = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=1)).strftime('%Y-%m-%dT%H:%M:%SZ')


def _row(recipe, desktop, result, build='v26.1230.12563-nightly', at=TODAY, **extra):
    return {'key': 'desktop.probe', 'recipe': recipe, 'interactions': ['dialog.portal'], 'desktop': desktop,
            'package': 'deb', 'placement': 'container', 'result': result, 'build': build,
            'commit': COMMIT[:7], 'at': at, 'sentence': 'ok',
            'source': {'commit': COMMIT, 'changed': False, 'files': 'c' * 64},
            'code': 'tools/lab/surface_driver/recipes/a.py@' + 'b' * 40, **extra}


def _fact(recipe, desktop, build='v26.1230.12563-nightly', at=TODAY):
    return {'recipe': recipe, 'desktop': desktop, 'package': 'deb', 'placement': 'container', 'build': build, 'at': at}


class CoverageInventoryTest(unittest.TestCase):
    def test_summarize_reuses_evidence_results_and_agreements(self):
        model = {'interactions': [{'id': 'dialog.portal'}], 'desktops': [{'id': 'kubuntu-kde-wayland'}]}
        agreements = [
            {'recipe': 'a.ours', 'desktop': 'kubuntu-kde-wayland', 'build': 'v26.1230.12563-nightly', 'at': TODAY, 'ours': 'harness', 'by': 't'},
            {'recipe': 'a.fault', 'fault': 4363, 'by': 't'},
            {'recipe': 'a.nothere', 'desktop': 'kubuntu-kde-wayland', 'notHere': 'no feature', 'by': 't'},
        ]
        checks = [
            _row('a.pass', 'kubuntu-kde-wayland', 'passed'),
            _row('a.pass', 'kubuntu-kde-wayland', 'couldnt-run', at=TODAY),
            _row('a.ours', 'kubuntu-kde-wayland', 'passed', at=EARLIER),
            _row('a.fault', 'kubuntu-kde-wayland', 'failed', issue=4363),
            _row('a.recovered', 'kubuntu-kde-wayland', 'passed', at=TODAY),
            _row('a.cr', 'kubuntu-kde-wayland', 'couldnt-run'),
            _row('a.nothere', 'kubuntu-kde-wayland', 'couldnt-run'),
            _row('a.guest', 'kubuntu-kde-wayland', 'passed', placement='guest'),
        ]
        unexplained = [_fact('a.ours', 'kubuntu-kde-wayland'), _fact('a.open', 'kubuntu-kde-wayland'),
                       _fact('a.recovered', 'kubuntu-kde-wayland', at=EARLIER)]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            doc = {'schemaVersion': 2, 'campaign': 'test', 'checks': checks, 'unexplained': unexplained}
            (root / '2026-12-30-map-results-aaaa111111_batch.json').write_text(json.dumps(doc), encoding='utf-8')
            (root / 'source.json').write_text(json.dumps({'commit': COMMIT, 'files': ['2026-12-30-map-results-aaaa111111_batch.json']}), encoding='utf-8')
            with mock.patch.object(proven, 'agreed', return_value=agreements), \
                    mock.patch.object(proven, 'void', return_value=None), \
                    mock.patch.object(evidence_results.automated, 'unknown', return_value=[]), \
                    mock.patch.object(evidence_results.automated, 'claims', return_value={r['recipe']: {'dialog.portal'} for r in checks}):
                _, real, attempts, not_here = inv.summarize_results(root, model)
        best = lambda name: max(real[(name, 'kubuntu-kde-wayland')], key=lambda i: (i[0], i[1], i[2]))[3]
        self.assertEqual([best(n) for n in ('a.pass', 'a.ours', 'a.fault', 'a.open', 'a.recovered')],
                         ['passed', 'passed', 'failed_confirmed', 'failed_unexplained', 'passed'])
        self.assertNotIn(('a.guest', 'kubuntu-kde-wayland'), real)
        self.assertIn(('a.cr', 'kubuntu-kde-wayland'), attempts)
        self.assertIn(('a.nothere', 'kubuntu-kde-wayland'), not_here)

    def test_load_desktops_filters_unpublished_and_rejects_missing_explicit_lab(self):
        with tempfile.TemporaryDirectory() as tmp:
            lab = Path(tmp) / 'lab.json'
            lab.write_text(json.dumps({'desktops': {
                'kubuntu': {'checks': 'kubuntu-kde-wayland'},
                'hml': {'checks': 'debian-kde-wayland', 'publishChecks': False},
            }}), encoding='utf-8')
            self.assertEqual(inv.load_desktops(lab), ['kubuntu-kde-wayland'])
            with self.assertRaises(FileNotFoundError):
                inv.load_desktops(Path(tmp) / 'missing.json')

    def test_build_inventory_and_render_markdown(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'source.json').write_text(json.dumps({'commit': COMMIT, 'files': []}), encoding='utf-8')
            lab = root / 'lab.json'
            lab.write_text(json.dumps({'desktops': {'kubuntu': {'checks': 'kubuntu-kde-wayland'}}}), encoding='utf-8')
            with mock.patch.object(proven, 'agreed', return_value=[]):
                report = inv.build_inventory(root, lab)
            self.assertEqual(report['counts']['never_run'], report['counts']['local_pairs'])
            self.assertGreater(report['counts']['local_checks'], 0)
            self.assertIn('| kubuntu-kde-wayland |', inv.render_markdown(report))
            self.assertNotIn('dialog.portal', report['model_features_without_local_check'])


if __name__ == '__main__':
    unittest.main()
