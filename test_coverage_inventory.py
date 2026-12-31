"""Unit tests for tools/lab/surface_map/coverage_inventory.py."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools.lab.surface_map import coverage_inventory as ci


class CoverageInventoryTests(unittest.TestCase):
    def test_summarize_pair_states(self):
        self.assertEqual(ci.summarize_pair([])['status'], 'never_run')

        cr = {'at': '2026-12-30T10:00:00Z', 'build': 'v26.1230.12563-nightly', 'result': 'couldnt-run',
              'issue': None, 'sentence': 'blocked', 'unexplained': False}
        self.assertEqual(ci.summarize_pair([cr])['status'], 'only_couldnt_run')

        ok = {'at': '2026-12-29T10:00:00Z', 'build': 'v26.1229.12315-nightly', 'result': 'passed',
              'issue': None, 'sentence': 'ok', 'unexplained': False}
        self.assertEqual(ci.summarize_pair([ok])['status'], 'passed')
        self.assertEqual(ci.summarize_pair([ok, cr])['status'], 'passed_then_couldnt_run')

        fail_known = {'at': '2026-12-30T11:00:00Z', 'build': 'v26.1230.12563-nightly', 'result': 'failed',
                      'issue': 2821, 'sentence': 'bug', 'unexplained': False}
        self.assertEqual(ci.summarize_pair([ok, fail_known])['status'], 'failed_confirmed')
        self.assertIn('#2821', ci.fmt_result(ci.summarize_pair([ok, fail_known])))

        fail_unex = {'at': '2026-12-30T12:00:00Z', 'build': 'v26.1230.12563-nightly', 'result': 'failed',
                     'issue': None, 'sentence': 'unexplained failure', 'unexplained': True}
        self.assertEqual(ci.summarize_pair([ok, fail_unex])['status'], 'failed_unexplained')

    def test_load_container_results_filters_ours_voided_duplicates_and_sorts_by_build(self):
        with tempfile.TemporaryDirectory() as tmp:
            ev = Path(tmp)
            (ev / 'source.json').write_text(json.dumps({
                'commit': 'a' * 40,
                'files': ['2026-12-30-k8s-001.json', '2026-12-31-k8s-001.json', 'bad.json'],
            }), encoding='utf-8')
            (ev / 'bad.json').write_text('not-json', encoding='utf-8')
            (ev / '2026-12-30-k8s-001.json').write_text(json.dumps({
                'schemaVersion': 2,
                'campaign': 'k8s',
                'checks': [
                    # Guest and red rows are ignored
                    {'recipe': 'a.one', 'desktop': 'mint-cinnamon-x11', 'placement': 'guest',
                     'result': 'passed', 'build': 'v26.1225.1-nightly', 'at': '2026-12-25T00:00:00Z'},
                    {'recipe': 'a.one', 'desktop': 'mint-cinnamon-x11', 'placement': 'container', 'red': True,
                     'result': 'failed', 'build': 'v26.1230.1-nightly', 'at': '2026-12-30T00:00:00Z'},
                    # Real pass on build 100
                    {'recipe': 'a.one', 'desktop': 'mint-cinnamon-x11', 'placement': 'container',
                     'result': 'passed', 'build': 'v26.1230.100-nightly', 'at': '2026-12-30T01:00:00Z'},
                    # Newer build 200 failed (confirmed)
                    {'recipe': 'a.bisect', 'desktop': 'mint-cinnamon-x11', 'placement': 'container',
                     'result': 'failed', 'issue': 999, 'build': 'v26.1230.200-nightly', 'at': '2026-12-30T02:00:00Z'},
                    # Voided pass must be dropped
                    {'recipe': 'a.voided', 'desktop': 'mint-cinnamon-x11', 'placement': 'container',
                     'result': 'passed', 'build': 'v26.1230.100-nightly', 'at': '2026-12-30T03:00:00Z'},
                    # Unexplained failure on build 100 at 02:00, ended by a later pass on build 100 at 03:00
                    {'recipe': 'a.recovered', 'desktop': 'mint-cinnamon-x11', 'placement': 'container',
                     'result': 'passed', 'build': 'v26.1230.100-nightly', 'at': '2026-12-30T03:00:00Z'},
                ],
                'unexplained': [
                    # Fact without a desktop is ignored
                    {'recipe': 'a.nodesk', 'placement': 'container',
                     'build': 'v26.1230.100-nightly', 'at': '2026-12-30T02:00:00Z'},
                    # Genuine unexplained failure
                    {'recipe': 'a.two', 'desktop': 'mint-cinnamon-x11', 'placement': 'container',
                     'build': 'v26.1230.100-nightly', 'at': '2026-12-30T02:00:00Z'},
                    {'recipe': 'a.recovered', 'desktop': 'mint-cinnamon-x11', 'placement': 'container',
                     'build': 'v26.1230.100-nightly', 'at': '2026-12-30T02:00:00Z'},
                    # Fact agreed as our harness fault (`ours`) must not override earlier pass
                    {'recipe': 'a.one', 'desktop': 'mint-cinnamon-x11', 'placement': 'container',
                     'build': 'v26.1230.150-nightly', 'at': '2026-12-30T04:00:00Z'},
                    # Duplicate unexplained fact matching confirmed failure at same timestamp/build
                    {'recipe': 'a.bisect', 'desktop': 'mint-cinnamon-x11', 'placement': 'container',
                     'build': 'v26.1230.200-nightly', 'at': '2026-12-30T02:00:00Z'},
                ],
            }), encoding='utf-8')
            # Later file has a bisect rerun of older build 100 that passed AFTER build 200 failed
            (ev / '2026-12-31-k8s-001.json').write_text(json.dumps({
                'schemaVersion': 2,
                'campaign': 'k8s',
                'checks': [
                    {'recipe': 'a.bisect', 'desktop': 'mint-cinnamon-x11', 'placement': 'container',
                     'result': 'passed', 'build': 'v26.1230.100-nightly', 'at': '2026-12-31T01:00:00Z'},
                ],
            }), encoding='utf-8')

            def fake_unexplained(fact, _agreements):
                return not (fact['recipe'] == 'a.one' and fact['build'] == 'v26.1230.150-nightly')

            def fake_void(row):
                return row['recipe'] == 'a.voided'

            with patch.object(ci.proven, 'unexplained', side_effect=fake_unexplained), \
                 patch.object(ci.proven, 'void', side_effect=fake_void):
                events = ci.load_container_results(ev)

            # a.one kept its pass and ignored the `ours` fact
            self.assertEqual(ci.summarize_pair(events[('a.one', 'mint-cinnamon-x11')])['status'], 'passed')
            # a.two kept unexplained=True
            two = events[('a.two', 'mint-cinnamon-x11')]
            self.assertEqual(len(two), 1)
            self.assertTrue(two[0]['unexplained'])
            self.assertEqual(ci.summarize_pair(two)['status'], 'failed_unexplained')
            # a.bisect kept newer build 200 confirmed failure over later older-build 100 pass, without duplicate fact
            bisect_summary = ci.summarize_pair(events[('a.bisect', 'mint-cinnamon-x11')])
            self.assertEqual(bisect_summary['status'], 'failed_confirmed')
            self.assertEqual(bisect_summary['last_real']['issue'], 999)
            # a.recovered: later pass on same build ends an unexplained failure
            self.assertEqual(ci.summarize_pair(events[('a.recovered', 'mint-cinnamon-x11')])['status'], 'passed')
            # voided pass dropped
            self.assertEqual(events.get(('a.voided', 'mint-cinnamon-x11'), []), [])

    def test_scan_unmodelled_source_checks_model_ids_and_boundaries(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = Path(tmp)
            (app / 'schemas').mkdir()
            (app / 'schemas/config.schema.json').write_text(json.dumps({
                'properties': {'actions': {'properties': {'region': {}, 'pickcolor': {}, 'regionencrypted': {}}}}
            }), encoding='utf-8')
            (app / 'src/ui').mkdir(parents=True)
            (app / 'src/ui/TrayMenu.cpp').write_text(
                '/* 1*/ {Kind::Command, "region", nullptr, 0, "region"},\n'
                '/*50*/ {Kind::Command, "region-encrypted", nullptr, 58, "trayRegionEncrypted"},\n'
                '/*65*/ {Kind::Command, "pickcolor", nullptr, 59, "pickcolor"},\n'
                '/*68*/ {Kind::Command, "close-pins", nullptr, 59, "close-pins"},\n',
                encoding='utf-8',
            )
            (app / 'src/ui/MainWindow.cpp').write_text('captureRegionEncrypted', encoding='utf-8')
            (app / 'src/ui/EditorInsert.cpp').write_text('insertImage', encoding='utf-8')
            (app / 'src/editor').mkdir(parents=True)
            (app / 'src/editor/EditorCanvas.h').write_text(
                'enum class Tool {Select,Style,Bubble,Magnifier};\n', encoding='utf-8'
            )
            (app / 'src/app').mkdir(parents=True)
            (app / 'src/app/LocalServer.cpp').write_text(
                'if (method == "diagnostics") {} if (method == "diagnostics.bundle") {} '
                'if (method == "beta.missing") {} if (method == "app.handover") {}\n',
                encoding='utf-8',
            )
            (app / 'tools/mcp/share_mcp').mkdir(parents=True)
            (app / 'tools/mcp/share_mcp/server.py').write_text(
                '@mcp.tool()\ndef covered_by_test(): pass\n'
                '@mcp.tool()\ndef covered_by_model(): pass\n'
                '@mcp.tool()\ndef inspect(): pass\n',
                encoding='utf-8',
            )
            (app / 'tests/integration').mkdir(parents=True)
            # "diagnostics.bundle" must NOT mark "diagnostics" covered; prose "inspect" must NOT mark MCP tool covered
            (app / 'tests/integration/test_mcp.py').write_text(
                '# inspect something\nassert covered_by_test() and "diagnostics.bundle"\n', encoding='utf-8'
            )

            model = {
                'interactions': [
                    {'id': 'shortcut.region', 'surface': 'shortcuts', 'action': 'region', 'label': 'Region'},
                    {'id': 'tray.menu-capture-region', 'surface': 'tray', 'label': 'Region'},
                    {'id': 'editor.tool-select', 'surface': 'editor', 'label': 'Select'},
                    {'id': 'editor.tool-style', 'surface': 'editor', 'label': 'Style'},
                    {'id': 'mcp.one', 'surface': 'mcp', 'label': 'covered_by_model: does a thing'},
                ]
            }
            found = ci.scan_unmodelled_source(app, model)
            user_ids = [f['id'] for f in found['user_features']]
            self.assertIn('action.pickcolor', user_ids)
            self.assertIn('action.regionencrypted', user_ids)
            self.assertNotIn('tray-row.pickcolor', user_ids)
            self.assertNotIn('tray-row.region-encrypted', user_ids)
            self.assertNotIn('source.shell-region-encrypted', user_ids)
            self.assertIn('tray-row.close-pins', user_ids)
            self.assertNotIn('editor-tool.style', user_ids)
            self.assertIn('editor-tool.bubble', user_ids)
            self.assertIn('editor-tool.magnifier', user_ids)
            self.assertIn('source.editor-insert-image', user_ids)
            # Boundary check: diagnostics.bundle does not mask diagnostics
            self.assertEqual([f['id'] for f in found['local_server_methods']], ['rpc.beta.missing', 'rpc.diagnostics'])
            # Prose "inspect" does not mask MCP tool inspect
            self.assertEqual([f['id'] for f in found['mcp_tools']], ['mcp-tool.inspect'])

            # Adding model entries automatically drops them out without editing coverage_inventory.py
            model['interactions'].extend([
                {'id': 'editor.tool-bubble', 'surface': 'editor', 'label': 'Bubble'},
                {'id': 'tray.menu-close-pins', 'surface': 'tray', 'label': 'Close pins'},
                {'id': 'editor.insert-image', 'surface': 'editor', 'label': 'Insert image'},
            ])
            found2 = ci.scan_unmodelled_source(app, model)
            user_ids2 = [f['id'] for f in found2['user_features']]
            self.assertNotIn('editor-tool.bubble', user_ids2)
            self.assertNotIn('tray-row.close-pins', user_ids2)
            self.assertNotIn('source.editor-insert-image', user_ids2)
            self.assertIn('editor-tool.magnifier', user_ids2)

    def test_build_inventory_and_render_markdown(self):
        with tempfile.TemporaryDirectory() as tmp:
            ev = Path(tmp)
            (ev / 'source.json').write_text(json.dumps({'commit': 'b' * 40, 'files': []}), encoding='utf-8')
            inv = ci.build_inventory(ev)
            self.assertGreater(inv['counts']['recipes_local'], 0)
            self.assertEqual(
                inv['counts']['local_pairs_total'],
                inv['counts']['local_pairs_by_status']['never_run'],
            )
            md = ci.render_markdown(inv)
            self.assertIn('# put.gd Coverage Inventory', md)
            self.assertIn('## Per-desktop breakdown', md)
            self.assertIn('## Unified table', md)
            # Single-recipe release check keys (capture.all-then-edit -> tray.capture_then_edit)
            # credit their `on` interactions as locally covered.
            missing_ids = {r['feature'] for r in inv['model_features_without_local_check']}
            self.assertNotIn('dialog.editor-save-copy', missing_ids)
            self.assertNotIn('dialog.portal', missing_ids)
            # Missing --lab path fails loudly instead of falling back silently.
            with self.assertRaises(FileNotFoundError):
                ci.load_desktops(Path(tmp) / 'does-not-exist.json')


if __name__ == '__main__':
    unittest.main()
