"""Unit tests for tools/lab/surface_map/coverage_inventory.py."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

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

        fail_unex = {'at': '2026-12-30T12:00:00Z', 'build': 'v26.1230.12563-nightly', 'result': 'failed',
                     'issue': None, 'sentence': 'unexplained failure', 'unexplained': True}
        self.assertEqual(ci.summarize_pair([ok, fail_unex])['status'], 'failed_unexplained')

    def test_load_container_results_ignores_red_and_non_container(self):
        with tempfile.TemporaryDirectory() as tmp:
            ev = Path(tmp)
            (ev / 'source.json').write_text(json.dumps({
                'commit': 'a' * 40,
                'files': ['2026-12-30-k8s-001.json'],
            }), encoding='utf-8')
            (ev / '2026-12-30-k8s-001.json').write_text(json.dumps({
                'schemaVersion': 2,
                'campaign': 'k8s',
                'checks': [
                    {'recipe': 'a.one', 'desktop': 'mint-cinnamon-x11', 'placement': 'guest',
                     'result': 'passed', 'build': 'v26.1225.1-nightly', 'at': '2026-12-25T00:00:00Z'},
                    {'recipe': 'a.one', 'desktop': 'mint-cinnamon-x11', 'placement': 'container', 'red': True,
                     'result': 'failed', 'build': 'v26.1230.1-nightly', 'at': '2026-12-30T00:00:00Z'},
                    {'recipe': 'a.one', 'desktop': 'mint-cinnamon-x11', 'placement': 'container',
                     'result': 'passed', 'build': 'v26.1230.1-nightly', 'at': '2026-12-30T01:00:00Z'},
                ],
                'unexplained': [
                    {'recipe': 'a.two', 'desktop': 'mint-cinnamon-x11', 'placement': 'container',
                     'build': 'v26.1230.1-nightly', 'at': '2026-12-30T02:00:00Z'},
                ],
            }), encoding='utf-8')
            events = ci.load_container_results(ev)
            self.assertEqual(len(events[('a.one', 'mint-cinnamon-x11')]), 1)
            self.assertEqual(events[('a.one', 'mint-cinnamon-x11')][0]['result'], 'passed')
            self.assertEqual(len(events[('a.two', 'mint-cinnamon-x11')]), 1)
            self.assertEqual(events[('a.two', 'mint-cinnamon-x11')][0]['result'], 'failed')

    def test_scan_unmodelled_source_deduplicates_actions_and_respects_mcp_tests(self):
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
            (app / 'src/ui/MainWindow.cpp').write_text('region_encrypted', encoding='utf-8')
            (app / 'src/editor').mkdir(parents=True)
            (app / 'src/editor/EditorCanvas.h').write_text(
                'enum class Tool {Select,Bubble,Magnifier};\n', encoding='utf-8'
            )
            (app / 'src/app').mkdir(parents=True)
            (app / 'src/app/LocalServer.cpp').write_text(
                'if (method == "alpha.tested") {} if (method == "beta.missing") {} if (method == "app.handover") {}\n',
                encoding='utf-8',
            )
            (app / 'tools/mcp/share_mcp').mkdir(parents=True)
            (app / 'tools/mcp/share_mcp/server.py').write_text(
                '@mcp.tool()\ndef covered_by_test(): pass\n'
                '@mcp.tool()\ndef covered_by_model(): pass\n'
                '@mcp.tool()\ndef uncovered_tool(): pass\n',
                encoding='utf-8',
            )
            (app / 'tests/integration').mkdir(parents=True)
            (app / 'tests/integration/test_mcp.py').write_text(
                'assert covered_by_test() and "alpha.tested"\n', encoding='utf-8'
            )

            model = {
                'interactions': [
                    {'id': 'shortcut.region', 'surface': 'shortcuts', 'action': 'region', 'label': 'Region'},
                    {'id': 'mcp.one', 'surface': 'mcp', 'label': 'covered_by_model'},
                ]
            }
            found = ci.scan_unmodelled_source(app, model)
            user_ids = [f['id'] for f in found['user_features']]
            # pickcolor and regionencrypted counted once (not duplicated by tray-row or shell UI)
            self.assertIn('action.pickcolor', user_ids)
            self.assertIn('action.regionencrypted', user_ids)
            self.assertNotIn('tray-row.pickcolor', user_ids)
            self.assertNotIn('tray-row.region-encrypted', user_ids)
            self.assertNotIn('source.shell-region-encrypted', user_ids)
            # close-pins has no schema action, so it stays
            self.assertIn('tray-row.close-pins', user_ids)
            self.assertIn('editor-tool.bubble', user_ids)
            self.assertIn('editor-tool.magnifier', user_ids)
            # Only uncovered RPC and MCP tools remain
            self.assertEqual([f['id'] for f in found['local_server_methods']], ['rpc.beta.missing'])
            self.assertEqual([f['id'] for f in found['mcp_tools']], ['mcp-tool.uncovered_tool'])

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


if __name__ == '__main__':
    unittest.main()
