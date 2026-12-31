#!/usr/bin/env python3
"""Repeatable coverage inventory across put.gd source, map.put.gd data and test-harness checks.

    python3 -B tools/lab/surface_map/coverage_inventory.py \
        --results /path/to/evidence-results \
        --app /path/to/put.gd-desktop \
        --out-md /path/to/inventory.md \
        --out-json /path/to/inventory.json

Reads only local files (or fetches public put.gd-evidence records with --fetch).
Starts no desktop, driver or build. Counts only container results (never retired
physical or guest results) when computing last real results per desktop, grouped
by (check, desktop) across package and scale.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import datetime as dt
import fnmatch
import json
from pathlib import Path
import re
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import suite_plan  # noqa: E402
from tools.lab.surface_map import automated, evidence_results, proven, surface_map  # noqa: E402

# Active TrayMenu.cpp command actions -> their model.json interaction IDs.
# Coverage is only granted when the mapped ID actually exists in model.json.
TRAY_ACTION_TO_MODEL = {
    'region': 'tray.menu-capture-region',
    'window': 'tray.menu-capture-window',
    'desktop': 'tray.menu-capture-desktop',
    'clipboard': 'tray.menu-upload-clipboard',
    'edit': 'tray.menu-capture-region-edit',
    'settings': 'tray.menu-settings',
    'history': 'tray.menu-history',
    'quit': 'tray.menu-quit',
    'edit-clipboard': 'tray.menu-edit-clipboard',
    'edit-file': 'tray.menu-edit-file',
    'record': 'tray.menu-record',
    'update': 'tray.menu-update-available',
    'cancel-upload': 'tray.menu-cancel-upload',
    'failed-uploads': 'tray.menu-failed-uploads',
    'capture-settings': 'tray.menu-change-output',
    'monitor': 'tray.menu-capture-monitor',
    'repeat': 'tray.menu-repeat',
    'scroll': 'tray.menu-capture-scroll',
    'text': 'tray.menu-copy-text',
    'show-recording': 'tray.menu-recording-status',
    'copyimage': 'tray.menu-copy-image',
    'scrolledit': 'tray.menu-scroll-edit',
    'upload-files': 'tray.menu-upload-files',
    'album': 'tray.menu-album',
    'album-images': 'tray.menu-album-images',
}

# EditorCanvas.h Tool enum names -> their model.json interaction IDs.
# Coverage is only granted when the mapped ID actually exists in model.json.
EDITOR_TOOL_TO_MODEL = {
    'Select': 'editor.tool-select',
    'Redact': 'editor.tool-redact',
    'Blur': 'editor.tool-blur',
    'Crop': 'editor.tool-crop',
    'Arrow': 'editor.tool-arrow',
    'Rectangle': 'editor.tool-rectangle',
    'Highlight': 'editor.tool-highlight',
    'Text': 'editor.tool-text',
    'Step': 'editor.tool-step',
    'Pen': 'editor.tool-pen',
    'Ellipse': 'editor.tool-ellipse',
    'Line': 'editor.tool-line',
    'CopyText': 'editor.copy-all-text',
    'Style': 'editor.tool-style',
}

# Source-verified user-facing features outside schema actions, tray rows, editor tools,
# LocalServer methods and MCP tools.
# Tuple: (id, surface, label, source_file, source_symbol, model_patterns, container_feasible, reason_if_not)
# Whenever any interaction ID in model.json matches any pattern in model_patterns, the
# feature automatically drops out of the unmodelled list.
SOURCE_UI_FEATURES = [
    # Brand-new features added after the #2982 audit
    ('source.editor-insert-image', 'editor', 'Editor: paste or insert an image file as a movable layer',
     'src/ui/EditorInsert.cpp', 'insertImage', ('editor.insert-image*', 'editor.paste-image*'), True, None),
    ('source.pin-window', 'pin-window', 'Pin to screen: floating pinned region window (move, resize, opacity, copy, close)',
     'src/ui/PinWindow.cpp', 'runPin', ('pin.*', 'pin-window.*'), True, None),
    ('source.settings-recording-naming', 'settings-save-share', 'Settings: recording filename template, animation limits and log retention',
     'schemas/config.schema.json', 'recordingTemplate', ('settings.recording-naming*', 'capture.recording-naming*', 'save-share.recording-naming*'), True, None),
    ('source.history-details-closed-persist', 'history', 'History: remember details pane closed across restarts',
     'src/ui/HistoryWindow.cpp', 'startWithDetails', ('history.details-closed*', 'history.remember-details*'), True, None),
    ('source.bar-drag-wayland', 'bar', 'Recording control bar: drag by background on Wayland',
     'src/record/Overlays.cpp', 'startSystemMove', ('bar.drag-wayland*',), True, None),
    # Remaining UI features not yet in model.json
    ('source.shell-region-encrypted', 'shell', 'Main window: Capture region (encrypted) menu entry',
     'src/ui/MainWindow.cpp', 'captureRegionEncrypted', ('shell.region-encrypted*',), True, None),
    ('source.shell-upload-encrypted', 'shell', 'Main window: Upload encrypted files menu entry',
     'src/ui/MainWindow.cpp', 'uploadEncryptedFiles', ('shell.upload-encrypted*', 'shell.upload-menu-encrypted*'), True, None),
    ('source.shell-command-failed-notice', 'shell', 'Main window: notice when a command fails',
     'src/ui/MainWindow.cpp', 'showActionFailure', ('shell.action-failure*', 'shell.command-failed*'), True, None),
    ('source.shortcut-album', 'shortcuts', 'Hotkey: Make an album / Make an album from images',
     'src/core/Settings.cpp', 'albumImagesActionName', ('shortcut.album*',), True, None),
    ('source.shortcut-restore-previous', 'settings-shortcuts', 'Hotkeys page: restore previous hotkey after desktop changed it',
     'src/ui/ShortcutEditor.cpp', 'restore_', ('shortcuts-page.restore*',), True, None),
    ('source.history-shortened-links', 'history', 'History: Shortened links details and deleting a shortened link',
     'src/ui/HistoryWindow.cpp', 'deleteShortLink', ('history.shortened-link*',), True, None),
    ('source.history-failed-button', 'history', 'History: Failed uploads filter button beside search',
     'src/ui/HistoryWindow.cpp', 'failedShortcut_', ('history.failed-filter*', 'history.failed-button*'), True, None),
    ('source.history-forget-key-menu', 'history', 'History: Forget key entry in menus',
     'src/ui/HistoryWindow.cpp', 'forgetKey', ('history.forget-key-menu*',), True, None),
    ('source.history-choose-what-happens', 'history', 'History: Choose what happens link to Other uploads',
     'src/ui/HistoryWindow.cpp', 'otherUploads', ('history.choose-what-happens*',), True, None),
    ('source.history-error-notice', 'history', 'History: error notice with Open error log',
     'src/ui/HistoryWindow.cpp', 'openErrorLog', ('history.error-notice*',), True, None),
    ('source.general-local-bin', 'settings-general', 'Settings General: Add putgd and putgd-cli to ~/.local/bin',
     'src/ui/SettingsWindow.cpp', 'commandLineTools_', ('general.command-line-tools*', 'settings.command-line-tools*'), True, None),
    ('source.general-version-count', 'settings-general', 'Settings General: anonymous version count toggle and explanation',
     'src/ui/SettingsWindow.cpp', 'sendVersionCount_', ('general.version-count*', 'settings.version-count*'), True, None),
    ('source.capture-delay-hotkeys', 'settings-capture', 'Settings Capture: Also delay captures started by a hotkey',
     'src/ui/SettingsWindow.cpp', 'captureDelayShortcuts_', ('capture.delay-hotkeys*', 'capture.delay-shortcuts*'), True, None),
    ('source.capture-preview-quality', 'settings-capture', 'Settings Capture: History previews quality, keep thumbnails and Manage preview storage',
     'src/ui/SettingsWindow.cpp', 'historyPreviewQuality', ('capture.preview-quality*', 'capture.history-previews*'), True, None),
    ('source.capture-scroll-top-first', 'settings-capture', 'Settings Capture: Auto-scroll goes to the top first',
     'src/ui/SettingsWindow.cpp', 'scrollCaptureFromTop', ('capture.scroll-from-top*', 'capture.scroll-top-first*'), True, None),
    ('source.text-redaction-list', 'settings-text-redaction', 'Settings Text & redaction: My redaction list (words/phrases and regular expressions)',
     'src/ui/SettingsWindow.cpp', 'quickRedactTerms_', ('settings.redaction-list*', 'text-redaction.list*'), True, None),
    ('source.shorteners-page', 'settings-shorteners', 'Settings Shorteners: saved shorteners, Add/Edit/Test and clipboard shortener choice',
     'src/ui/SettingsWindow.cpp', 'ShortenersPanel', ('shorteners.*', 'settings.shorteners*'), True, None),
    ('source.advanced-annotation-defaults', 'settings-advanced', 'Settings Advanced: annotation defaults for photos and videos (Mirror and Reset)',
     'src/ui/SettingsWindow.cpp', 'AnnotationPreferences', ('advanced.annotation-defaults*',), True, None),
    ('source.advanced-preview-storage', 'settings-advanced', 'Settings Advanced: preview cache limit, No storage limit, regenerate/download/clear previews',
     'src/ui/SettingsWindow.cpp', 'previewCacheBytes', ('advanced.preview-storage*',), True, None),
    ('source.advanced-unhinged-mode', 'settings-advanced', 'Settings Advanced: Unhinged mode',
     'src/ui/SettingsWindow.cpp', 'unhingedMode', ('advanced.unhinged*',), True, None),
    ('source.error-log-pages-details', 'settings-error-log', 'Settings Error log: Newer/Older pages, Technical details and Copy details',
     'src/ui/ErrorLogPage.cpp', 'errorLogNewer', ('error-log.paging*', 'error-log.technical-details*'), True, None),
    ('source.dest-catbox-litterbox', 'destinations', 'Destinations: Catbox and Litterbox card (userhash, Delete after)',
     'src/ui/CatboxPanel.cpp', 'CatboxPanel', ('destinations.catbox*', 'destinations.litterbox*'), True, None),
    ('source.dest-uguu', 'destinations', 'Destinations: Uguu card (Server address)',
     'src/ui/UguuPanel.cpp', 'UguuPanel', ('destinations.uguu*',), True, None),
    ('source.dest-gcs', 'destinations', 'Destinations: Google Cloud Storage card (service account key, Import key file)',
     'src/ui/GcsPanel.cpp', 'GcsPanel', ('destinations.gcs*',), True, None),
    ('source.dest-custom-uploader', 'destinations', 'Destinations: Custom uploader form and importing a .sxcu file',
     'src/ui/CustomUploaderPanel.cpp', 'CustomUploaderPanel', ('destinations.custom-uploader*',), True, None),
    ('source.dest-shorten-links', 'destinations', 'Destinations: Shorten links toggle for public links',
     'src/ui/SettingsWindow.cpp', 'destinationShortenerHint', ('destinations.shorten-links*',), True, None),
    ('source.dest-other-uploads', 'destinations', 'Destinations: Other uploads go to card',
     'src/ui/OtherUploadsCard.cpp', 'OtherUploadsCard', ('destinations.other-uploads*',), True, None),
    ('source.dest-gdrive-live', 'destinations', 'Destinations: Google Drive sign in, sign out and live upload',
     'src/ui/GDrivePanel.cpp', 'GDrivePanel', ('destinations.gdrive*',), False, 'Needs a live Google Drive account; excluded from local container tests.'),
    ('source.dest-dropbox-live', 'destinations', 'Destinations: Dropbox sign in, sign out and live upload',
     'src/ui/DropboxPanel.cpp', 'DropboxPanel', ('destinations.dropbox*',), False, 'Needs a live Dropbox account; excluded from local container tests.'),
    ('source.dest-imgur-signed-in', 'destinations', 'Destinations: Imgur signed-in account upload',
     'src/ui/ImgurPanel.cpp', 'ImgurPanel', ('destinations.imgur-signed-in*',), False, 'Needs a live Imgur account; excluded from local container tests.'),
    ('source.editor-codes-found', 'editor', 'Image editor: Codes found in the image (Copy, Open link)',
     'src/ui/EditorWindow.cpp', 'editorCodesTitle', ('editor.codes-found*', 'editor.qr-codes*'), True, None),
    ('source.editor-remove-suggestions', 'editor', 'Image editor: Remove suggestions button',
     'src/ui/EditorWindow.cpp', 'removeSuggested', ('editor.remove-suggestions*',), True, None),
    ('source.editor-upload-instead', 'editor', 'Image editor: Upload to <destination> instead',
     'src/ui/EditorWindow.cpp', 'uploadInstead', ('editor.upload-instead*', 'editor.destination-switch*'), True, None),
    ('source.notif-file-manager-restart', 'notifications', 'Notifications: File manager menu notice with restart buttons',
     'src/ui/TrayController.cpp', 'file_manager_menu', ('notification.file-manager-menu*',), True, None),
    ('source.notif-scroll-incomplete', 'notifications', 'Notifications: Scrolling capture incomplete / stopped / may have gaps',
     'src/ui/TrayController.cpp', 'scrollnotice::forWarning', ('notification.scroll-incomplete*',), True, None),
    ('source.notif-shortener', 'notifications', 'Notifications: Link shortener results',
     'src/ui/TrayController.cpp', 'strings::tray::shorteners::', ('notification.shortener*',), True, None),
    ('source.notif-history-not-saved', 'notifications', 'Notifications: History not saved',
     'src/ui/TrayController.cpp', 'history_not_saved', ('notification.history-not-saved*',), True, None),
    ('source.cli-remove-gnome-extension', 'cli', 'CLI: putgd --remove-gnome-extension',
     'src/main.cpp', 'remove-gnome-extension', ('cli.remove-gnome-extension*',), True, None),
    ('source.cli-check-update', 'cli', 'CLI: putgd-cli --check-update CHANNEL',
     'src/cli/UpdateCheck.cpp', 'check-update', ('cli.check-update*',), True, None),
]


def load_desktops(lab_path: Path | None) -> tuple[list[str], dict[str, dict]]:
    """Return sorted check profile IDs and any unpublished lab desktop aliases.

    If --lab is given, require it to exist and use its desktop list; otherwise read
    ../lab/lab.json when present or fall back to suite_plan.desktops().
    """
    if lab_path is not None:
        if not lab_path.is_file():
            raise FileNotFoundError(f'lab.json not found: {lab_path}')
        path: Path | None = lab_path
    else:
        path = suite_plan.LAB if suite_plan.LAB.is_file() else None
    if path is not None:
        lab = json.loads(path.read_text(encoding='utf-8'))
        profiles = {}
        aliases = {}
        for name, d in lab['desktops'].items():
            cid = d.get('checks')
            if not cid:
                continue
            if d.get('publishChecks') is False:
                aliases[name] = {'profile': cid, 'package': d.get('package'), 'publishChecks': False}
            else:
                profiles[cid] = {'desktop': name, 'package': d.get('package')}
        return sorted(profiles), aliases
    return sorted(suite_plan.desktops()), {}


def load_container_results(results_dir: Path) -> dict[tuple[str, str], list[dict]]:
    """Load non-red, non-voided container events per (recipe, desktop) from fetched put.gd-evidence files.

    Skips malformed files/rows with a warning, drops passes marked voided, skips unexplained facts
    that agreed.json attributes to our own harness (`ours`) or that match a confirmed failure, and
    orders events by (build version, confirmed-failure-last, timestamp) so an older build rerun
    never hides a newer build's failure, a confirmed failure outweighs a pass on the same build,
    and a later pass on the same build ends an unexplained failure.
    """
    fetched = json.loads((results_dir / 'source.json').read_text(encoding='utf-8'))
    agreements = proven.agreed()
    raw_checks: list[dict] = []
    raw_facts: list[dict] = []

    for fn in fetched.get('files', []):
        path = results_dir / fn
        try:
            doc = json.loads(path.read_text(encoding='utf-8'))
            if not isinstance(doc, dict) or not isinstance(doc.get('checks'), list):
                raise ValueError('expected schema 2 results object')
        except (OSError, ValueError) as error:
            evidence_results.warn(f'coverage_inventory skipped {fn}: {error}')
            continue
        for r in doc.get('checks', []):
            if not isinstance(r, dict) or r.get('red') or r.get('placement') != 'container':
                continue
            if not all(isinstance(r.get(k), str) and r[k] for k in ('recipe', 'desktop', 'at', 'build', 'result')):
                continue
            if r['result'] == 'passed' and proven.void(r):
                continue
            raw_checks.append(r)
        for u in doc.get('unexplained', []):
            if not isinstance(u, dict) or u.get('placement') != 'container':
                continue
            if not all(isinstance(u.get(k), str) and u[k] for k in ('recipe', 'desktop', 'at', 'build')):
                continue
            # Facts agreed as harness faults (`ours`) bring earlier passes back and are not real failures.
            if not proven.unexplained(u, agreements):
                continue
            raw_facts.append(u)

    confirmed_keys = {
        (r['recipe'], r['desktop'], r['build'], r['at'])
        for r in raw_checks if r['result'] == 'failed'
    }

    events: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for r in raw_checks:
        events[(r['recipe'], r['desktop'])].append({
            'at': r['at'],
            'build': r['build'],
            'result': r['result'],
            'issue': r.get('issue'),
            'sentence': r.get('sentence', ''),
            'unexplained': False,
        })
    for u in raw_facts:
        if (u['recipe'], u['desktop'], u['build'], u['at']) in confirmed_keys:
            continue
        events[(u['recipe'], u['desktop'])].append({
            'at': u['at'],
            'build': u['build'],
            'result': 'failed',
            'issue': None,
            'sentence': 'unexplained failure',
            'unexplained': True,
        })
    for key in events:
        # Newer build wins; on the same build a confirmed failure outweighs a pass, while a later
        # pass on the same build ends an unexplained failure (matching evidence_results.open_failures).
        events[key].sort(key=lambda e: (automated.order(e['build']), e['result'] == 'failed' and not e['unexplained'], e['at']))
    return events


def summarize_pair(evs: list[dict]) -> dict:
    """Summarize the container history for one (recipe, desktop) pair."""
    if not evs:
        return {'status': 'never_run', 'last_real': None, 'latest': None}
    latest = max(evs, key=lambda e: (automated.order(e['build']), e['at']))
    real = [e for e in evs if e['result'] != 'couldnt-run']
    if not real:
        return {'status': 'only_couldnt_run', 'last_real': None, 'latest': latest}
    last_real = real[-1]
    if last_real['result'] == 'passed':
        status = 'passed_then_couldnt_run' if latest['result'] == 'couldnt-run' else 'passed'
    else:
        status = 'failed_unexplained' if last_real['unexplained'] else 'failed_confirmed'
    return {'status': status, 'last_real': last_real, 'latest': latest}


def _model_has_any(model_ids: set[str], patterns: tuple[str, ...]) -> bool:
    return any(fnmatch.fnmatchcase(mid, pat) for mid in model_ids for pat in patterns)


def _mcp_tool_names_in_model(model: dict) -> set[str]:
    """Extract tool identifiers declared in model.json's mcp surface labels (before ':' descriptions)."""
    names: set[str] = set()
    for item in model['interactions']:
        if item.get('surface') != 'mcp':
            continue
        head = item.get('label', '').split(':', 1)[0]
        # Strip parenthetical notes like "(open, inspect, cancel)" except "(s)" plural marker.
        head = re.sub(r'\(s\)', ' __PLURAL__', head)
        head = re.sub(r'\([^)]*\)', ' ', head)
        for token in re.findall(r'\b[a-z][a-z0-9_]+\b', head):
            names.add(token)
        if '__PLURAL__' in head:
            for m in re.finditer(r'\b([a-z][a-z0-9_]+)\s+__PLURAL__', head):
                names.add(m.group(1) + 's')
    return names


def scan_unmodelled_source(app_dir: Path, model: dict, recipes_dir: Path | None = None) -> dict:
    """Detect features in put.gd-desktop source not yet covered by model.json or product tests.

    Each user-facing feature is counted once (an action that also has a tray row or main-window
    menu entry is not double-counted). Mapped tray rows, editor tools and UI features only count
    as modelled when their model.json ID actually exists in `model`, so newly added model entries
    drop out automatically. MCP tools and LocalServer RPC methods covered by put.gd-desktop's own
    daily test_mcp.py / tests/ suite or by test-harness recipes are excluded.
    """
    out = {'user_features': [], 'local_server_methods': [], 'mcp_tools': []}
    if not app_dir or not app_dir.is_dir():
        return out

    model_ids = {i['id'] for i in model['interactions']}
    seen_actions: set[str] = set()
    recipes_txt = ''
    if recipes_dir and recipes_dir.is_dir():
        recipes_txt = '\n'.join(
            p.read_text(encoding='utf-8', errors='ignore') for p in sorted(recipes_dir.rglob('*.py'))
        )

    # 1. Config schema actions missing from model.json (counted once even if they also have a tray row)
    schema_path = app_dir / 'schemas/config.schema.json'
    if schema_path.is_file():
        missing_actions = surface_map.unknown_actions(model, schema_path) or []
        for a in missing_actions:
            seen_actions.add(a)
            out['user_features'].append({
                'id': f'action.{a}', 'surface': 'shortcuts', 'label': f'Action / hotkey & menu: {a}',
                'source': 'schemas/config.schema.json', 'container_feasible': True, 'reason': None,
            })

    # 2. TrayMenu.cpp active command rows missing from model.json
    tray_action_aliases = {
        'region-encrypted': 'regionencrypted',
        'upload-files-encrypted': 'uploadencrypted',
    }
    tray_path = app_dir / 'src/ui/TrayMenu.cpp'
    if tray_path.is_file():
        txt = tray_path.read_text(encoding='utf-8', errors='ignore')
        rows = re.findall(r'/\*\s*(\d+)\*/\s*\{Kind::(\w+),\s*"([^"]*)",\s*[^,]+,\s*(-?\w+),\s*"([^"]*)"\}', txt)
        for rid, kind, action, parent, name in rows:
            if parent == 'retired' or kind != 'Command' or not action:
                continue
            canonical = tray_action_aliases.get(action, action)
            mapped = TRAY_ACTION_TO_MODEL.get(action)
            if (mapped and mapped in model_ids) or f'tray.menu-{action}' in model_ids or canonical in seen_actions:
                continue
            out['user_features'].append({
                'id': f'tray-row.{action}', 'surface': 'tray',
                'label': f'Tray menu row #{rid}: {action} ({name})',
                'source': 'src/ui/TrayMenu.cpp', 'container_feasible': True, 'reason': None,
            })

    # 3. EditorCanvas.h tools missing from model.json
    canvas_path = app_dir / 'src/editor/EditorCanvas.h'
    if canvas_path.is_file():
        m = re.search(r'enum class Tool\s*\{([^}]+)\}', canvas_path.read_text(encoding='utf-8', errors='ignore'))
        if m:
            for tool in [t.strip() for t in m.group(1).split(',') if t.strip()]:
                mapped = EDITOR_TOOL_TO_MODEL.get(tool)
                if (mapped and mapped in model_ids) or f'editor.tool-{tool.lower()}' in model_ids:
                    continue
                out['user_features'].append({
                    'id': f'editor-tool.{tool.lower()}', 'surface': 'editor',
                    'label': f'Image editor tool: {tool}',
                    'source': 'src/editor/EditorCanvas.h', 'container_feasible': True, 'reason': None,
                })

    # 4. Verified source-anchored UI features (dropped automatically when modelled in model.json)
    skip_ui_if_action = {
        'source.shell-region-encrypted': 'regionencrypted',
        'source.shell-upload-encrypted': 'uploadencrypted',
    }
    for fid, surf, label, relpath, symbol, patterns, feasible, reason in SOURCE_UI_FEATURES:
        if skip_ui_if_action.get(fid) in seen_actions or _model_has_any(model_ids, patterns):
            continue
        p = app_dir / relpath
        if p.is_file() and symbol in p.read_text(encoding='utf-8', errors='ignore'):
            out['user_features'].append({
                'id': fid, 'surface': surf, 'label': label,
                'source': relpath, 'container_feasible': feasible, 'reason': reason,
            })

    # 5. LocalServer.cpp RPC methods covered by neither put.gd-desktop/tests/ nor test-harness recipes
    ls_path = app_dir / 'src/app/LocalServer.cpp'
    if ls_path.is_file():
        ls_methods = sorted(set(re.findall(r'method\s*==\s*"([a-zA-Z0-9_.]+)"', ls_path.read_text(encoding='utf-8', errors='ignore'))))
        tests_dir = app_dir / 'tests'
        all_app_tests = '\n'.join(
            p.read_text(encoding='utf-8', errors='ignore') for p in tests_dir.rglob('*') if p.is_file()
        ) if tests_dir.is_dir() else ''
        for mname in ls_methods:
            if mname == 'app.handover':
                continue
            pat = re.compile(r'(?<![A-Za-z0-9_.])' + re.escape(mname) + r'(?![A-Za-z0-9_.])')
            if not pat.search(all_app_tests) and not pat.search(recipes_txt):
                out['local_server_methods'].append({
                    'id': f'rpc.{mname}', 'surface': 'cli',
                    'label': f'Session method (uncovered by app tests and harness): {mname}',
                    'source': 'src/app/LocalServer.cpp', 'container_feasible': True, 'reason': None,
                })

    # 6. MCP tools in tools/mcp/share_mcp/server.py covered by neither test_mcp.py nor model/harness recipes
    mcp_path = app_dir / 'tools/mcp/share_mcp/server.py'
    if mcp_path.is_file():
        mcp_src = mcp_path.read_text(encoding='utf-8', errors='ignore')
        mcp_tools = re.findall(r'@\w+\.tool\b[^\n]*\n\s*(?:async\s+)?def\s+([a-zA-Z0-9_]+)', mcp_src)
        test_mcp_path = app_dir / 'tests/integration/test_mcp.py'
        test_mcp = test_mcp_path.read_text(encoding='utf-8', errors='ignore') if test_mcp_path.is_file() else ''
        mcp_named = _mcp_tool_names_in_model(model)
        for t in mcp_tools:
            if t in mcp_named:
                continue
            # Require call or quoted tool-name usage so common English words never false-match.
            quoted_or_call = re.compile(r'["\']' + re.escape(t) + r'["\']|\b' + re.escape(t) + r'\s*\(')
            if quoted_or_call.search(test_mcp) or quoted_or_call.search(recipes_txt):
                continue
            out['mcp_tools'].append({
                'id': f'mcp-tool.{t}', 'surface': 'mcp',
                'label': f'MCP tool (uncovered by test_mcp.py and harness): {t}',
                'source': 'tools/mcp/share_mcp/server.py', 'container_feasible': True, 'reason': None,
            })
    return out


def primary_nonlocal_bucket(reasons: set[str]) -> str:
    if any('at most 600 seconds' in r for r in reasons):
        return 'timeout_over_600s'
    if any('live provider' in r for r in reasons):
        return 'live_provider'
    if any('multi-output' in r for r in reasons):
        return 'multi_monitor_physical'
    if any('release, browser, update' in r or 'browser, external site' in r for r in reasons):
        return 'browser_or_update_service'
    if any('separate isolation' in r for r in reasons):
        return 'session_or_fault_isolation'
    if any('fresh checks pod' in r for r in reasons):
        return 'dedicated_pod_only'
    if any('declares a blocker' in r for r in reasons):
        return 'declared_blocker'
    if any('stand-in chooser' in r for r in reasons):
        return 'chooser_refuses_container'
    return 'no_container_policy_other'


def build_inventory(results_dir: Path, app_dir: Path | None = None, lab_path: Path | None = None,
                    nightly_path: Path | None = None) -> dict:
    model = automated.read('model.json')
    auto_json = automated.read('automation.json')
    claims = automated.claims()
    desktop_ids, aliases = load_desktops(lab_path)
    recipes = suite_plan._recipes()
    recipes_by_name = {r.name: r for r in recipes}
    events = load_container_results(results_dir)
    fetched = json.loads((results_dir / 'source.json').read_text(encoding='utf-8'))

    # Classify every recipe on every desktop directly via suite_plan.classify so --lab works
    # even when ../lab/lab.json is absent or on a different revision.
    recipe_local_desktops: dict[str, list[str]] = defaultdict(list)
    recipe_nonlocal: dict[str, dict[str, tuple[str, str]]] = defaultdict(dict)
    for d in desktop_ids:
        suite_plan.profiles.load_profile(d)
        for r in recipes:
            kind, reason = suite_plan.classify(r, d)
            if kind == 'local':
                recipe_local_desktops[r.name].append(d)
            else:
                recipe_nonlocal[r.name][d] = (kind, reason)

    # Evaluate every local (recipe, desktop) pair
    pair_summaries: dict[tuple[str, str], dict] = {}
    pair_counts = Counter()
    per_desktop = defaultdict(Counter)
    never_run_recipes = set()
    failed_recipes = set()
    couldnt_run_recipes = set()
    nonpass_recipes = set()
    local_recipes = sorted(recipe_local_desktops)

    for rec in local_recipes:
        for d in recipe_local_desktops[rec]:
            s = summarize_pair(events.get((rec, d), []))
            pair_summaries[(rec, d)] = s
            st = s['status']
            pair_counts[st] += 1
            per_desktop[d][st] += 1
            if st == 'never_run':
                never_run_recipes.add(rec)
            elif st in ('failed_confirmed', 'failed_unexplained'):
                failed_recipes.add(rec)
                nonpass_recipes.add(rec)
            elif st == 'only_couldnt_run':
                couldnt_run_recipes.add(rec)
                nonpass_recipes.add(rec)

    never_run_anywhere = [
        rec for rec in local_recipes
        if all(pair_summaries[(rec, d)]['status'] == 'never_run' for d in recipe_local_desktops[rec])
    ]

    # Map model.json interactions -> checks (using automated.claims() so single-recipe release
    # check keys like capture.all-then-edit expand to their declared `on` interactions).
    model_ids = {i['id'] for i in model['interactions']}
    by_action_local: dict[str, list[str]] = defaultdict(list)
    by_action_nonlocal: dict[str, list[tuple[str, str, str]]] = defaultdict(list)
    for r in recipes:
        loc_d = recipe_local_desktops.get(r.name, [])
        claimed_iids = sorted((set(r.interactions) | claims.get(r.name, set())) & model_ids)
        for iid in claimed_iids:
            if loc_d:
                by_action_local[iid].append(r.name)
            else:
                for kind, reason in sorted(set(recipe_nonlocal[r.name].values())):
                    by_action_nonlocal[iid].append((r.name, kind, reason))

    external_claims: dict[str, list[str]] = defaultdict(list)
    for rname, cset in claims.items():
        if rname not in recipes_by_name:
            for iid in cset:
                external_claims[iid].append(rname)

    model_features_status = Counter()
    nonlocal_feature_buckets = Counter()
    model_rows = []
    for item in model['interactions']:
        iid = item['id']
        if by_action_local[iid]:
            model_features_status['has_local_check'] += 1
            checks = sorted(by_action_local[iid])
            reason = None
        elif by_action_nonlocal[iid]:
            model_features_status['only_nonlocal_check'] += 1
            checks = sorted({n for n, _, _ in by_action_nonlocal[iid]})
            reasons = {rs for _, _, rs in by_action_nonlocal[iid]}
            bucket = primary_nonlocal_bucket(reasons)
            nonlocal_feature_buckets[bucket] += 1
            reason = f'{bucket}: {sorted(reasons)[0]}'
        elif external_claims[iid]:
            model_features_status['only_legacy_or_external_claim'] += 1
            checks = sorted(external_claims[iid])
            reason = 'Legacy guest or external feed claim only; no container recipe.'
        else:
            model_features_status['no_check_at_all'] += 1
            checks = []
            note = auto_json['interactions'].get(iid, {})
            reason = note.get('why', 'No check declares this feature.')
        model_rows.append({
            'feature': iid,
            'surface': item['surface'],
            'label': item['label'],
            'checks': checks,
            'has_local': bool(by_action_local[iid]),
            'reason': reason,
        })

    # Unmodelled features from put.gd-desktop source (scan all surface_driver Python modules)
    driver_dir = ROOT / 'tools/lab/surface_driver'
    unmodelled = scan_unmodelled_source(app_dir, model, driver_dir) if app_dir else {}
    unmodelled_counts = {k: len(v) for k, v in unmodelled.items()}
    unmodelled_feasible = sum(1 for grp in unmodelled.values() for f in grp if f['container_feasible'])
    unmodelled_infeasible = sum(1 for grp in unmodelled.values() for f in grp if not f['container_feasible'])

    # Check-centric table rows (every local recipe, with its mapped features and per-desktop status)
    check_rows = []
    for rec in local_recipes:
        r = recipes_by_name[rec]
        feats = sorted(r.interactions) or sorted(r.checks) or ['(no declared feature id)']
        applies = recipe_local_desktops[rec]
        desk_map = {d: pair_summaries[(rec, d)] for d in applies}
        check_rows.append({
            'check': rec,
            'features': feats,
            'desktops': applies,
            'results': desk_map,
            'counts': dict(Counter(s['status'] for s in desk_map.values())),
        })

    # Optional nightly.json summary (especially for unpublished aliases like hml)
    nightly_summary = None
    if nightly_path and nightly_path.is_file():
        nj = json.loads(nightly_path.read_text(encoding='utf-8'))
        nightly_summary = {
            'tag': nj.get('tag'),
            'harness': nj.get('harness'),
            'desktops': len(nj.get('rows', [])),
            'passed': sum(r['passed'] for r in nj.get('rows', [])),
            'failed': sum(len(r['failed']) for r in nj.get('rows', [])),
            'unverified': sum(len(r['unverified']) for r in nj.get('rows', [])),
            'unpublished_rows': [r for r in nj.get('rows', []) if r['desktop'] in aliases],
        }

    return {
        'generated_at_utc': dt.datetime.now(dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
        'evidence_commit': fetched['commit'],
        'evidence_files': len(fetched['files']),
        'desktops': desktop_ids,
        'unpublished_desktop_aliases': aliases,
        'counts': {
            'model_interactions_total': len(model['interactions']),
            'model_interactions_by_coverage': dict(model_features_status),
            'model_nonlocal_by_reason': dict(nonlocal_feature_buckets),
            'source_unmodelled_by_kind': unmodelled_counts,
            'source_unmodelled_total': sum(unmodelled_counts.values()),
            'source_unmodelled_container_feasible': unmodelled_feasible,
            'source_unmodelled_container_infeasible': unmodelled_infeasible,
            'recipes_total': len(recipes),
            'recipes_local': len(local_recipes),
            'recipes_nonlocal_only': len(recipes) - len(local_recipes),
            'local_pairs_total': sum(pair_counts.values()),
            'local_pairs_by_status': dict(pair_counts),
            'local_recipes_never_run_on_any_desktop': len(never_run_anywhere),
            'local_recipes_never_run_on_some_desktop': len(never_run_recipes),
            'local_recipes_with_failure': len(failed_recipes),
            'local_recipes_with_only_couldnt_run': len(couldnt_run_recipes),
            'local_recipes_with_any_nonpass': len(nonpass_recipes),
            'never_run_anywhere_names': never_run_anywhere,
            'per_desktop': {d: dict(per_desktop[d]) for d in desktop_ids},
        },
        'nightly_summary': nightly_summary,
        'model_features_without_local_check': [r for r in model_rows if not r['has_local']],
        'source_unmodelled': unmodelled,
        'checks': check_rows,
    }


def fmt_result(summary: dict) -> str:
    st = summary['status']
    if st == 'never_run':
        return 'never run'
    if st == 'only_couldnt_run':
        lat = summary['latest']
        return f"couldn't run ({lat['at'][:10]} {lat['build']})"
    lr = summary['last_real']
    tag = f"{lr['at'][:10]} {lr['build']}"
    if st == 'passed':
        return f"passed ({tag})"
    if st == 'passed_then_couldnt_run':
        lat = summary['latest']
        return f"passed ({tag}); later couldn't run ({lat['at'][:10]} {lat['build']})"
    if st == 'failed_confirmed':
        issue = f" #{lr['issue']}" if lr.get('issue') else ''
        return f"FAILED{issue} ({tag})"
    return f"FAILED unexplained ({tag})"


def render_markdown(inv: dict, include_passed: bool = False) -> str:
    c = inv['counts']
    pc = c['local_pairs_by_status']
    lines = [
        f"# put.gd Coverage Inventory ({inv['generated_at_utc']})",
        '',
        f"- Evidence: `put.gd-evidence@{inv['evidence_commit'][:12]}` ({inv['evidence_files']} files; container results only, grouped by `(check, desktop)` across package and scale)",
        f"- Published container desktop profiles: **{len(inv['desktops'])}**"
        + (f" (+ {len(inv['unpublished_desktop_aliases'])} unpublished alias: {', '.join(sorted(inv['unpublished_desktop_aliases']))})"
           if inv['unpublished_desktop_aliases'] else ''),
        '',
        '## Summary counts',
        '',
        '### 1a. Features without a local container check',
        f"- In `model.json` ({c['model_interactions_total']} total): "
        f"**{c['model_interactions_by_coverage'].get('no_check_at_all', 0)}** with no check at all, "
        f"**{c['model_interactions_by_coverage'].get('only_legacy_or_external_claim', 0)}** with legacy/external claims only, "
        f"**{c['model_interactions_by_coverage'].get('only_nonlocal_check', 0)}** with only non-local recipes "
        f"(of which **{c['model_nonlocal_by_reason'].get('timeout_over_600s', 0)}** are excluded only for `timeout > 600s`).",
    ]
    if c['source_unmodelled_total']:
        u = c['source_unmodelled_by_kind']
        lines.append(
            f"- In `put.gd-desktop` source missing from `model.json` and tests: **{c['source_unmodelled_total']}** total "
            f"(**{c['source_unmodelled_container_feasible']}** container-testable, "
            f"**{c['source_unmodelled_container_infeasible']}** live-account/infeasible): "
            f"{u.get('user_features', 0)} distinct user/UI features, "
            f"{u.get('local_server_methods', 0)} uncovered RPC methods, "
            f"{u.get('mcp_tools', 0)} uncovered MCP tools."
        )
    lines += [
        '',
        '### 1b. Local checks never run on an applicable desktop',
        f"- Applicable `(check, desktop)` pairs: **{c['local_pairs_total']}** across **{c['recipes_local']}** local checks and **{len(inv['desktops'])}** desktops.",
        f"- Never run at all: **{pc.get('never_run', 0)}** pairs across **{c['local_recipes_never_run_on_some_desktop']}** checks "
        f"(**{c['local_recipes_never_run_on_any_desktop']}** never run on any desktop"
        + (f": `{', '.join(c['never_run_anywhere_names'])}`" if c['never_run_anywhere_names'] else '') + ').',
        f"- No real pass/fail yet (`never_run + only_couldnt_run`): **{pc.get('never_run', 0) + pc.get('only_couldnt_run', 0)}** pairs.",
        '',
        '### 2. Checks whose last real result is a failure',
        f"- Failed pairs: **{pc.get('failed_confirmed', 0) + pc.get('failed_unexplained', 0)}** "
        f"(**{pc.get('failed_confirmed', 0)}** confirmed with issue, **{pc.get('failed_unexplained', 0)}** unexplained) "
        f"across **{c['local_recipes_with_failure']}** checks.",
        '',
        "### 3. Checks that couldn't run",
        f"- Only `couldn't run` (never got a real pass/fail): **{pc.get('only_couldnt_run', 0)}** pairs across **{c['local_recipes_with_only_couldnt_run']}** checks.",
        f"- Passed earlier, then `couldn't run` later: **{pc.get('passed_then_couldnt_run', 0)}** pairs.",
        f"- Cleanly passed (last result = passed): **{pc.get('passed', 0)}** pairs.",
        '',
        '## Per-desktop breakdown',
        '',
        '| Desktop | Applicable | Passed | Pass then CR | Failed (known) | Failed (unexplained) | Only CR | Never run |',
        '| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |',
    ]
    for d in inv['desktops']:
        dc = c['per_desktop'][d]
        tot = sum(dc.values())
        lines.append(
            f"| {d} | {tot} | {dc.get('passed', 0)} | {dc.get('passed_then_couldnt_run', 0)} | "
            f"{dc.get('failed_confirmed', 0)} | {dc.get('failed_unexplained', 0)} | "
            f"{dc.get('only_couldnt_run', 0)} | {dc.get('never_run', 0)} |"
        )

    lines += [
        '',
        '## Unified table (features without a check, checks with never-run / failing / couldn\'t-run desktops)',
        '',
        '| Feature | Check | Desktops it applies to | Last real result per desktop (date, nightly) |',
        '| --- | --- | --- | --- |',
    ]
    # Part A: unmodelled source features
    for items in inv.get('source_unmodelled', {}).values():
        for f in items:
            note = 'no check' if f['container_feasible'] else f"not in container: {f['reason']}"
            lines.append(f"| `{f['id']}` — {f['label']} | — (none) | all applicable | {note} |")
    # Part B: model.json features without a local check
    for row in inv['model_features_without_local_check']:
        chk = ', '.join(f"`{x}`" for x in row['checks']) if row['checks'] else '— (none)'
        lines.append(f"| `{row['feature']}` — {row['label'][:80]} | {chk} | none (non-local) | {row['reason']} |")
    # Part C: local checks with any non-green desktop (or all if include_passed)
    for row in inv['checks']:
        interesting = [
            (d, s) for d, s in row['results'].items()
            if include_passed or s['status'] != 'passed'
        ]
        if not interesting:
            continue
        feats = ', '.join(f"`{f}`" for f in row['features'][:4])
        if len(row['features']) > 4:
            feats += f" (+{len(row['features']) - 4} more)"
        applies = f"{len(row['desktops'])} desktops" if len(row['desktops']) == len(inv['desktops']) else ', '.join(row['desktops'])
        parts = []
        never_d = [d for d, s in interesting if s['status'] == 'never_run']
        other_d = [(d, s) for d, s in interesting if s['status'] != 'never_run']
        for d, s in other_d:
            parts.append(f"{d}: {fmt_result(s)}")
        if never_d:
            parts.append(f"never run ({len(never_d)}): {', '.join(never_d)}")
        lines.append(f"| {feats} | `{row['check']}` | {applies} | {'; '.join(parts)} |")
    return '\n'.join(lines) + '\n'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--results', type=Path, help='Directory populated by evidence_results.py fetch')
    parser.add_argument('--fetch', action='store_true', help='Fetch fresh put.gd-evidence records to a temp dir')
    parser.add_argument('--app', type=Path, help='Path to a put.gd-desktop checkout for source feature scan')
    parser.add_argument('--lab', type=Path, help='Path to lab.json (optional; defaults to ../lab/lab.json or suite_plan.desktops())')
    parser.add_argument('--nightly', type=Path, help='Path to a nightly.json summary (optional)')
    parser.add_argument('--out-json', type=Path, help='Write structured JSON inventory here')
    parser.add_argument('--out-md', type=Path, help='Write Markdown summary and table here')
    parser.add_argument('--all', action='store_true', help='Include already-passed pairs in the Markdown table')
    args = parser.parse_args(argv)

    if not args.results and not args.fetch:
        parser.error('pass --results DIR or --fetch')

    if args.fetch:
        with tempfile.TemporaryDirectory(prefix='putgd-inventory-') as tmp:
            evidence_results.fetch(tmp)
            inv = build_inventory(Path(tmp), args.app, args.lab, args.nightly)
    else:
        inv = build_inventory(args.results, args.app, args.lab, args.nightly)

    if args.out_json:
        args.out_json.parent.mkdir(parents=True, exist_ok=True)
        args.out_json.write_text(json.dumps(inv, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    md = render_markdown(inv, include_passed=args.all)
    if args.out_md:
        args.out_md.parent.mkdir(parents=True, exist_ok=True)
        args.out_md.write_text(md, encoding='utf-8')

    print('\n'.join(md.splitlines()[:48]))
    return 0


if __name__ == '__main__':
    sys.exit(main())
