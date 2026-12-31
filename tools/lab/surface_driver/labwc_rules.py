"""A known place for each of put.gd's dialogs on Budgie's labwc, which can't say where a window is."""
import json

# Budgie's compositor gives a dialog no place, so the checks need it at a known one (see the profile's own rules).
# Without a rule here a check never finds the dialog it has opened. These are all of put.gd's dialogs that belong to another window.
# A "*" stands for the name of a file.
DIALOGS = {
    'putgd-ui': ('Add destination', 'Backdrop color', 'Cancel all uploads', "Can't delete from Proton Drive", 'Choose a ShareX custom uploader file',
                 'Choose a backdrop picture', 'Choose output folder', 'Choose the SSH key file', 'Choose the browser program', 'Clear error log',
                 'Clear history records', 'Clear logs', 'Clear temporary files', 'Create diagnostics package', 'Custom color', 'Delete from this computer', 'Deletion technical details', 'Destination removed',
                 'Discard album', 'Discard edits', 'Download the original?', 'Edit an image file', 'Error', 'Forget key', 'Gradient end color', 'Help', 'History preview storage', 'Import Google OAuth Client JSON',
                 'Import Service Account JSON', 'Import a ShareX custom uploader', 'Insert image', 'Make an album from images', 'New Dropbox folder',
                 'New Google Drive folder', 'New Proton folder', 'Preview: *', 'QR code: *', 'Reload settings from file', 'Remove destination', 'Remove from History only', 'Remove item', 'Remove items',
                 'Reset limits to defaults', 'Save QR code', 'Save a copy', 'Save diagnostics packages to', 'Save original file as',
                 'Switch to an older version', "Upload didn't start", 'Upload encrypted files', 'Upload files',
                 'Use an untested destination'),
    'putgd-record': ('Discard recording', 'Export failed', 'Recording error', 'Save a copy')}
# "How capture actions work" is 991 px high: from 100 down its Close button lies behind the panel, and its end below the screen.
LABWC_RULES = [dict(app_id=app, title=topic + ' — put.gd', position=[120, 20 if topic == 'Help' else 100])
               for app, topics in DIALOGS.items() for topic in topics]


def with_dialogs(rules):
    """What a compositor profile needs beside its own RULES so a check can find every dialog."""
    return dict(window_rules=rules + LABWC_RULES, clear_banners_only=True, popups_in_captures=True)


def prepare(target, profile, environment):
    """Before put.gd starts in a lab container. Its own buffers (wayland_buffers) already show a dialog on an older labwc."""
    compositor = profile.get('compositor', {})
    if compositor.get('kind') != 'toplevel-pixels' or compositor.get('qt_buffers') or not compositor.get('window_rules'):
        return
    from tools.lab.nightly_desktop_guest import labwc_rules_script
    compositor.update(with_dialogs(compositor['window_rules']))
    report = json.loads(target.session(labwc_rules_script(compositor['window_rules']), timeout=90))
    environment['window_rules'] = dict(count=len(report['rules']), held=report['heldAfterBridgeWrite'])
