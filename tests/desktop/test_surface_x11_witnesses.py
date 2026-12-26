"""Ubuntu 24.04 GNOME X11. Exercise the selectors against synthetic AT-SPI rows."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from tests.desktop.offline import setUpModule, tearDownModule  # noqa: F401
from tools.lab.surface_driver import probe, profiles
from tools.lab.surface_driver.api import RecipeFailed
from tools.lab.surface_driver.recipes import history_copy_delete, review


def node(name, role, **fields):
    return dict({'name': name, 'role': role, 'pid': 7, 'owned': True, 'enabled': True,
                 'visible': True, 'showing': True, 'objectName': '', 'ancestors': []}, **fields)


class UbuntuX11(unittest.TestCase):
    def setUp(self):
        def wait(look, words):
            result = look()
            if not result:
                raise RecipeFailed(words)
            return result

        target = {'session_type': 'x11', 'os': {'ID': 'ubuntu', 'VERSION_ID': '24.04'}}
        self.ctx = SimpleNamespace(profile=profiles.load_profile('ubuntu-gnome-x11'), package='deb',
                                   environment={'target': target}, geometry=lambda window: {'pid': 7},
                                   accessible=lambda query: [n for n in self.nodes if probe.matches(n, query)],
                                   call=Mock(), note=Mock(), wait=wait)
        self.item = {'name': 'file[1]*.png', 'id': 'second'}
        self.button = node('Retry deletion of file[1]*.png', 'push button')
        self.deletion = {'historyId': 'second', 'canRetry': True, 'canCancel': True}
        self.toggle = node('Edits', 'check box')
        self.row = node('Redaction 1, 0 seconds to 6 seconds', 'filler', ancestors=[{'name': 'Edits panel'}])
        self.cover = {'kind': 'cover', 'id': 'one', 'name': 'Redaction 1'}

    def button_query(self, *nodes, action='Retry'):
        self.nodes = nodes
        self.ctx.call.return_value = {'deletion': self.deletion}
        return history_copy_delete._deletion_button(self.ctx, action, self.item)

    def panel_matches(self, *nodes, opened=True, reported=True, rows=None):
        self.nodes = nodes
        self.ctx.call.return_value = {'panel': {'overlayOpen': reported, 'rows': [self.cover] if rows is None else rows}}
        return review._panel_matches(self.ctx, 'recording', self.cover, opened)

    def test_retry_and_cancel_click_only_the_file_announced(self):
        for action in ('Retry', 'Cancel'):
            for identifier in ('', action.lower() + 'HistoryDeletion'):
                button = node(action + ' deletion of file[1]*.png', 'button', objectName=identifier)
                query = self.button_query(button, action=action)
                self.assertTrue(probe.matches(button, query))
                self.assertFalse(probe.matches(dict(button, name=action + ' deletion of file1other.png'), query))
                self.assertFalse(probe.matches(dict(button, objectName='another'), query))

    def test_a_button_for_another_item_or_an_ambiguous_offer_is_rejected(self):
        for change in ({'owned': False}, {'pid': 8}, {'visible': False}, {'showing': False}, {'enabled': False},
                       {'role': 'label'}, {'name': 'Retry deletion of other.png'}, {'objectName': 'another'}):
            with self.subTest(change=change):
                self.assertRaises(RecipeFailed, self.button_query, dict(self.button, **change))
        self.assertRaises(RecipeFailed, self.button_query, self.button, self.button)
        self.assertRaises(RecipeFailed, self.button_query, self.button, node('Other', 'button', objectName='other'))
        self.assertRaises(RecipeFailed, self.button_query, self.button, node('Other', 'label', objectName='retryHistoryDeletion'))
        self.deletion['canRetry'] = False
        self.assertRaises(RecipeFailed, self.button_query, self.button)
        self.deletion['historyId'] = 'first'
        self.assertRaises(RecipeFailed, self.button_query, node('Cancel deletion of file[1]*.png', 'button'), action='Cancel')

    def test_open_needs_exactly_one_live_matching_cover_under_the_panel(self):
        for identifier in ('', 'reviewPanelRow'):
            self.assertTrue(self.panel_matches(self.toggle, dict(self.row, objectName=identifier)))
        for change in ({'owned': False}, {'pid': 8}, {'visible': False}, {'showing': False}, {'role': 'label'},
                       {'ancestors': [{'name': 'Timeline'}]}, {'name': 'Trim, 0 seconds to 6 seconds'},
                       {'name': 'Redaction 1'}, {'objectName': 'another'}):
            with self.subTest(change=change):
                self.assertFalse(self.panel_matches(self.toggle, dict(self.row, **change)))
        self.assertFalse(self.panel_matches(self.toggle, self.row, self.row))
        self.assertFalse(self.panel_matches(self.toggle, self.row, dict(self.row, name='Cut, 1 second to 2 seconds')))
        self.assertFalse(self.panel_matches(dict(self.toggle, objectName='editsToggle'), self.row))
        self.assertFalse(self.panel_matches(self.toggle, self.row, reported=False))
        for rows in ([], [dict(self.cover, id='other')], [dict(self.cover, kind='cut')], [self.cover, self.cover]):
            self.assertFalse(self.panel_matches(self.toggle, self.row, rows=rows))

    def test_close_needs_a_live_review_and_no_visible_panel_or_stale_row(self):
        self.assertTrue(self.panel_matches(self.toggle, opened=False, reported=False))
        self.assertFalse(self.panel_matches(opened=False, reported=False))
        self.assertFalse(self.panel_matches(self.toggle, opened=False, reported=True))
        for stale in (self.row, node('Edits panel', 'filler'), node('Other', 'filler', objectName='reviewPanelRow')):
            self.assertFalse(self.panel_matches(self.toggle, stale, opened=False, reported=False))

    def test_other_targets_keep_the_object_name_checks(self):
        self.ctx.profile['at_spi']['object_names'] = True
        self.assertRaises(RecipeFailed, self.button_query, self.button)
        self.assertFalse(self.panel_matches(self.toggle, self.row))
        for desktop, package, version in (('ubuntu-gnome-x11', 'appimage', '24.04'),
                                          ('ubuntu-gnome-x11', 'deb', '26.04'),
                                          ('kubuntu-kde-x11', 'deb', '24.04')):
            with self.subTest(desktop=desktop, package=package, version=version):
                self.ctx.profile = profiles.load_profile(desktop)
                self.ctx.package = package
                self.ctx.environment['target']['os']['VERSION_ID'] = version
                self.assertRaises(RecipeFailed, self.button_query, self.button)
                self.assertFalse(self.panel_matches(self.toggle, self.row))
                self.assertTrue(self.panel_matches(dict(self.row, objectName='reviewPanelRow')))
