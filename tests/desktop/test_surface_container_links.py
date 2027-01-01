"""Offline contracts for the five explicitly selected browser jobs. No desktop or network."""
import copy
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, call, patch

from tests.desktop.offline import setUpModule, tearDownModule  # noqa: F401
from tools.lab.map_suite import proof, results
from tools.lab.surface_driver import browser, run
from tools.lab.surface_driver.api import Context, Frame, RecipeBlocked, RecipeFailed
from tools.lab.surface_driver.fixtures import checks_keyring, checks_links as checks
from tools.lab.surface_driver.fixtures.base import Fixture
from tools.lab.surface_driver.recipes import about_website as about, links, update_browser


class ChecksPod(unittest.TestCase):
    def setUp(self):
        self.name = 'links.history_open_link'
        self.ctx = NS(host='container', placement='native', destination='local', red=False,
                      desktop='kubuntu-kde-wayland', profile={}, fixture=Mock(), recipe=NS(name=self.name))
        config = dict(name='container', transport='local', user='lab', host='127.0.0.1', vnc_port=5900)
        self.target = self.ctx.target = NS(placement='native', physical=NS(config=config), run=Path('/unused'),
                                           info={'profile': self.ctx.desktop}, _verify_endpoints=Mock())
        self.settings = dict(profile=self.ctx.desktop, recipes=self.name, red=False)
        root = '/var/lib/kubelet/pods/11111111-2222-3333-4444-555555555555'
        self.mounts = '\n'.join([
            '1 0 0:1 / / rw - overlay overlay rw',
            f'2 1 0:2 {root}/etc-hosts /etc/hosts rw - xfs disk rw',
            f'3 1 0:3 {root}/volumes/kubernetes.io~configmap/test /lab-test ro - xfs disk rw',
            '4 1 0:4 /..2026/version-count-off /etc/putgd/version-count-off ro - tmpfs tmpfs rw'])
        self.pod = 'checks-abcdef-ab12-abc12'
        self.files = {'/proc/self/mountinfo': self.mounts, checks_keyring.MARK: self.pod,
                      '/etc/resolv.conf': 'search runs.svc.cluster.local svc.cluster.local'}

    def simulate_pod(self):
        self.enterContext(patch.dict(os.environ, dict(HOME='/home/lab', DBUS_SESSION_BUS_ADDRESS=checks_keyring.BUS), clear=True))
        self.enterContext(patch.object(checks_keyring.desktop_lock, 'in_container', return_value=True))
        self.enterContext(patch.object(os, 'getuid', return_value=1000))
        self.enterContext(patch.object(os, 'geteuid', return_value=1000))
        self.enterContext(patch.object(os, 'uname', return_value=NS(nodename=self.pod)))
        self.exists = self.enterContext(patch.object(os.path, 'lexists', return_value=False))
        self.enterContext(patch.object(Path, 'read_text', lambda path: json.dumps(self.settings)
                                       if str(path) == '/lab-test/settings.json' else self.files[str(path)]))

    def test_job_must_be_tokenless_and_bound_to_the_exact_invocation(self):
        self.simulate_pod()
        checks.guard(self.ctx, self.target, self.name)
        self.target._verify_endpoints.assert_called_once()
        self.settings['collectionSeconds'] = 1320
        checks.guard(self.ctx, self.target, self.name)
        for where, key, value in [
            (self.settings, 'collectionSeconds', True), (self.settings, 'collectionSeconds', 1321),
            (self.settings, 'privateSource', {}), (self.settings, 'gpu', 'unexpected'),
            (vars(self.ctx), 'host', 'm74'), (vars(self.ctx), 'placement', 'guest'),
            (vars(self.ctx), 'destination', 's3'), (vars(self.ctx), '_live_admitted', True),
            (vars(self.target), '_verify_endpoints', None), (self.target.physical.config, 'host', 'localhost'),
            (self.target.physical.config, 'transport', 'ssh'), (self.target.info, 'profile', 'other'),
            (self.settings, 'profile', 'other'), (self.settings, 'red', True), (self.settings, 'recipes', '*'),
            (self.settings, 'recipes', self.name + ',links.notification_open'), (self.settings, 'provider', True),
            (self.files, checks_keyring.MARK, 'other'), (self.files, '/etc/resolv.conf', 'search providers.svc.cluster.local'),
            (self.files, '/proc/self/mountinfo', self.mounts + '\n5 1 0:5 /data /home/lab rw - xfs disk rw'),
            (os.environ, 'HTTP_PROXY', 'set'), (os.environ, 'PROVIDER_TOKEN', ''), (os.environ, 'KUBECONFIG', 'set')
        ]:
            with self.subTest(key=key), patch.dict(where, {key: value}), self.assertRaises(RecipeBlocked):
                checks.guard(self.ctx, self.target, self.name)
        for suffix in ('serviceaccount', 'qmp.sock'):
            self.exists.side_effect = lambda path: str(path).endswith(suffix)
            self.assertRaises(RecipeBlocked, checks.guard, self.ctx, self.target, self.name)

    def test_refused_before_start_or_failure_frame(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / 'out'
            args = ['--desktop', self.ctx.desktop, '--host', 'container', '--placement', 'native',
                    '--host-profile', 'unused', '--package', 'deb', '--destination', 'local',
                    '--recipes', self.name, '--catalog', folder, '--build', 'abcdef012345',
                    '--out', str(out), '--coverage', str(out / 'coverage.json')]
            with patch.object(run, 'Target') as target, patch.object(run, 'guard_target'), \
                    patch.object(checks, 'guard', side_effect=RecipeBlocked('refused job')) as guard:
                target.return_value.close.return_value = []
                target.return_value.run = Path(folder)
                target.return_value.private_cleanup = 'not-owned-or-retained'
                target.return_value.buffer_witness = None
                self.assertNotEqual(run.main(args), 0)
                guard.assert_called_once()
                target.return_value.identity.assert_not_called()
                target.return_value.start.assert_not_called()
                target.return_value.capture_image.assert_not_called()

    def test_no_eager_upload_or_banner_even_on_hyprland(self):
        self.ctx.profile['compositor'] = {'kind': 'hyprctl'}
        with patch.object(checks, 'guard', side_effect=RecipeBlocked('refused job')) as guard:
            for name in checks.RECIPES:
                self.ctx.recipe, = run.discover(name)
                self.assertFalse(self.ctx.recipe.needs)
                with self.subTest(name=name), self.assertRaises(RecipeBlocked):
                    self.ctx.recipe.function(self.ctx)
                guard.assert_called_with(self.ctx, self.target, name)
        self.ctx.fixture.assert_not_called()

    def test_the_isolated_resident_cannot_start_with_an_account(self):
        self.target.root, self.target._created_root = '/private', True
        self.ctx.call = Mock(return_value={'metadata': {'path': '/private/config/putgd/config.json'},
                                           'document': {'profiles': [{'id': 'existing'}]}})
        with patch.object(checks, 'guard'):
            self.assertRaises(RecipeBlocked, links.history_open_link, self.ctx)
        self.ctx.fixture.assert_not_called()

    def test_original_non_container_guards_do_not_accept_a_physical_or_boat_head(self):
        self.ctx.blocked = Mock(side_effect=RecipeBlocked('no guest'))
        self.ctx.profile['compositor'] = {'kind': 'hyprctl'}
        for self.ctx.host, self.ctx.placement in (('m74', 'native'), ('boat', 'boat')):
            for name in checks.RECIPES - {checks.ABOUT}:
                recipe, = run.discover(name)
                self.assertRaises(RecipeBlocked, recipe.function, self.ctx)
        self.ctx.fixture.assert_not_called()


class Destination(unittest.TestCase):
    def setUp(self):
        self.base = 'http://127.0.0.1:34567'
        token = '012345' + '6789ab'
        profile = dict(provider='s3', id='surface-' + token, credentials=dict(mode='keychain', reference='made-up'),
                       settings=dict(endpoint=self.base, bucket='surface-fixture', objectPrefix='campaign-' + token + '/',
                                     publicUrlBase=self.base + '/surface-fixture'))
        self.server = Fixture(loopback=True, isolated=True, private=True, endpoint=self.base, port=34567,
                              profile=profile, profile_id=profile['id'], keyring=Fixture(private=True, reference='made-up'),
                              config_path='/private/config/putgd/config.json')
        self.current = dict(metadata=dict(path=self.server.config_path), document=dict(profiles=[copy.deepcopy(profile)]))
        self.ctx = NS(host='container', target=NS(root='/private'), _fixture_manager=NS(scope=NS(token=token)),
                      fixture=Mock(return_value=self.server), call=Mock(return_value=self.current))
        self.link = self.base + '/surface-fixture/campaign-' + token + '/a.png'

    def test_resident_and_server_must_agree_and_be_isolated(self):
        self.assertIs(checks.publication(self.ctx), self.server)
        doc = self.current['document']
        for where, key, wrong in [(self.server, 'private', False), (self.server, 'loopback', False),
                                  (self.server, 'port', 34568), (self.server.keyring, 'private', False),
                                  (self.current['metadata'], 'path', '/other'), (doc, 'shorteners', ['other']),
                                  (doc, 'profiles', doc['profiles'] * 2), (doc['profiles'][0], 'provider', 'other'),
                                  (doc['profiles'][0]['settings'], 'endpoint', 'https://outside.invalid')]:
            with self.subTest(key=key), patch.dict(where, {key: wrong}), self.assertRaises(RecipeBlocked):
                checks.publication(self.ctx)

    def test_only_this_unsigned_publication_matches(self):
        expected = checks.image(self.server, self.link, 'a.png')
        self.assertNotIn(self.link, json.dumps(expected))
        self.assertTrue(expected['synthetic_image'])
        for wrong in (self.link.replace('34567', '34568'), self.link.replace('127.0.0.1', '127.0.0.1@outside.invalid'),
                      self.link.replace('campaign-', 'other-'), self.link + '?x', self.link + '#x',
                      self.link.replace('a.png', '%2e%2e/a.png'), self.link.replace('a.png', 'b.png')):
            self.assertRaises(RecipeBlocked, checks.image, self.server, wrong, 'a.png')
        client = Mock()
        client.call.return_value = ['one']
        with patch.object(browser.time, 'sleep'):
            for actual in (self.link + '?different', self.link.replace('34567', '34568'), self.link):
                client.script.side_effect = [{'matched': True}, True, actual]
                self.assertEqual(bool(browser._observe(client, expected)), actual == self.link)

    def test_open_uses_all_three_entry_points_and_checks_the_mcp_reply(self):
        ctx = self.ctx
        ctx.environment, ctx.red, ctx.profile = dict(desktop='kubuntu-kde-wayland'), False, {}
        upload = Fixture(name='a.png', link=self.link, history_id='row')
        ctx.fixture.side_effect = {'upload': upload, 'loopback-s3': self.server}.__getitem__
        ctx.click, ctx.keys, ctx.view, ctx.note = Mock(), Mock(), Mock(), Mock()
        ctx.mcp = Mock(return_value={'ok': True, 'result': {'opened': True}})

        def expect(ok, words):
            if not ok:
                raise RecipeFailed(words)
        ctx.expect = expect
        with patch.object(checks, 'prepare'), patch.object(links, 'default_browser') as firefox, \
                patch.object(links.history, '_click_history_node'), patch.object(links.history, '_wait_menu'), \
                patch.object(links.in_turn, 'end'), patch.object(links.in_turn, 'look', side_effect=lambda c, omit, see, *a, **kw: see()), \
                patch.object(links, 'open_and_verify', side_effect=lambda c, trigger, expect, what: trigger()) as opened:
            links.history_open_link(ctx)
            firefox.assert_called_once_with(ctx, 'firefox', restrict_to=self.base)
            self.assertEqual(ctx.click.call_args_list, [call('openHistoryLink', window='history'),
                                                      call('text:Open in browser', window='historyRowMenu')])
            ctx.keys.assert_called_once_with('Shift+F10')
            ctx.mcp.assert_called_once_with('open_history_link', {'id': 'row'})
            self.assertEqual(len({c.args[3] for c in opened.call_args_list}), 3)
            self.assertTrue(all(c.args[2]['url_digest'] == checks.digest(self.link) for c in opened.call_args_list))
            ctx.mcp.return_value['result']['opened'] = False
            self.assertRaisesRegex(RecipeFailed, 'MCP reports', links.history_open_link, ctx)

    def test_a_tiled_kiosk_cannot_be_made_fullscreen_by_the_check(self):
        for expected in (checks.image(self.server, self.link, 'a.png'), dict(url_digest=checks.digest('page'))):
            client = Mock()
            client.call.return_value = ['tab']
            client.script.return_value = {'matched': False, 'diagnostic': {'fullscreen': False}}
            with patch.object(browser, '_only_beside', return_value=True):
                result = browser._observe(client, expected)
            self.assertIn('pending', result)
            self.assertEqual(client.call.call_args_list, [call('WebDriver:GetWindowHandles'),
                                                          call('WebDriver:SwitchToWindow', {'handle': 'tab', 'focus': False})])
        client.script.return_value = False
        self.assertFalse(browser._blank(client, 0, restricted=True))
        self.assertNotIn(call('WebDriver:FullscreenWindow'), client.call.call_args_list)

    @unittest.skipUnless(shutil.which('node'), 'Node is required for the offline image viewer contract')
    def test_viewport_requires_a_focused_kiosk_and_png_jobs_also_need_the_centred_picture(self):
        program = '''
const location = {href: 'http://127.0.0.1/a.png'};
const screen = {width:1280, height:720}, innerHeight=720, devicePixelRatio=1;
const getComputedStyle = () => ({visibility:'visible'});
function read({left=320, status=200, complete=true, focus=true, naturalWidth=640, type='image/png', html=false, innerWidth=1280}) {
  const performance = {getEntriesByType:()=>[{responseStatus:status}]};
  const img = {tagName:'IMG', src:location.href, complete, naturalWidth, naturalHeight:320,
    getBoundingClientRect: () => ({left, top:200, width:640, height:320})};
  const document = {title:'a.png', hasFocus:()=>focus, visibilityState:'visible', body:{innerText:'page'},
    readyState:'complete', documentURI:location.href, contentType:type, images:[img], querySelectorAll:()=>[img]};
  const observe = function() {''' + browser._OBSERVE + '''};
  return observe(html ? {name:'page', kind:'local', url_digest:'required'} :
    {name:'a.png', kind:'s3', preview:true, synthetic_image:true, url_digest:'required'}).viewport;
}
console.log(JSON.stringify([{}, {left:30}, {status:0}, {complete:false}, {focus:false},
  {naturalWidth:356}, {type:'text/html'}, {html:true, type:'text/html'},
  {html:true, focus:false}, {html:true, innerWidth:1300}].map(read)));
'''
        result = subprocess.check_output(['node', '-e', program], text=True, timeout=10)
        self.assertEqual(json.loads(result), [[1280, 720, 1]] + [None] * 6 + [[1280, 720, 1], None, None])

    def test_release_page_uses_the_running_build_and_refuses_a_wrong_address(self):
        version = '26.1225.11794-nightly'
        build = dict(version=version, supported=True)
        snapshot = dict(build=dict(version=version, dirty=False))
        self.ctx.call.side_effect = lambda method: {'update.status': dict(build=build), 'ui.snapshot': snapshot}[method]
        self.server.update(url=self.base + '/', root='/private/state/feed-01234567')
        self.ctx.blocked, self.ctx.note = Mock(side_effect=RecipeBlocked('wrong release')), Mock()
        source = update_browser.GITHUB + update_browser.notes(version)
        with patch.object(checks, 'prepare'), patch.object(update_browser, '_write_page') as write, \
                patch.object(links, 'default_browser') as firefox:
            for where, key, wrong in [(build, 'supported', False), (build, 'version', 'dev'),
                                      (snapshot['build'], 'dirty', True), (snapshot['build'], 'version', '26.1225.1'),
                                      (build, 'releaseLink', {'url': source + '0'}), (self.server, 'url', 'https://outside.invalid/')]:
                with patch.dict(where, {key: wrong}), self.assertRaises(RecipeBlocked):
                    links._release_browser(self.ctx)
            write.assert_not_called()
            firefox.assert_not_called()
            expect, _ = links._release_browser(self.ctx)
            destination = self.base + '/github.com/' + update_browser.notes(version)
            firefox.assert_called_once_with(self.ctx, 'firefox', restrict_to=self.base, stand_in={source: destination})
            self.assertEqual(expect['url_digest'], checks.digest(destination))
            self.assertIn(version, expect['text'])

    def test_notification_rejects_an_earlier_upload_before_clicking(self):
        from tools.lab.surface_driver.recipes import outcomes, tray
        ctx = self.ctx
        ctx.red = False
        ctx.fixture.side_effect = {'image': NS(path='/private/synthetic.png'), 'loopback-s3': self.server}.__getitem__
        ctx.notifications = Mock(return_value=[{'id': 9}])
        ctx._fixture_manager.scope.defer = Mock()
        row = dict(name='a.png', operationId='older', receipt={'directUrl': self.link})
        answers = {'settings.get': self.current, 'upload.files': {'operationId': 'new'}, 'history.list': {'records': [row]}}
        ctx.call.side_effect = lambda method, *args: answers[method]

        def expect(ok, words):
            if not ok:
                raise RecipeFailed(words)
        ctx.expect = expect
        with patch.object(checks, 'prepare'), patch.object(links, 'default_browser') as firefox, \
                patch.object(update_browser, '_uncovered'), patch.object(outcomes, '_show_banners'), \
                patch.object(tray, '_earlier_banners_away'), patch.object(tray, '_notice', return_value={'id': 10}) as notice, \
                patch.object(tray, '_action') as action, patch.object(links.in_turn, 'end'), \
                patch.object(links.in_turn, 'look', side_effect=lambda c, omit, see, *a, **kw: see()), \
                patch.object(links, '_uploaded_page', side_effect=lambda c, trigger, expect: trigger()) as page:
            self.assertRaisesRegex(RecipeFailed, 'one new upload', links.notification_open, ctx)
            action.assert_not_called()
            row['operationId'] = 'new'
            for receipt in (None, {}, 'invalid'):
                with patch.dict(row, receipt=receipt), self.assertRaises(RecipeBlocked):
                    links.notification_open(ctx)
                action.assert_not_called()
            links.notification_open(ctx)
            firefox.assert_called_with(ctx, 'firefox', restrict_to=self.base)
            notice.assert_called_with(ctx, 'Upload complete', exclude={9}, timeout=30)
            action.assert_called_once_with(ctx, {'id': 10}, 'default')
            self.assertEqual(page.call_args.args[2]['url_digest'], checks.digest(self.link))

    def test_red_turns_repair_from_fresh_focused_blanks(self):
        # Number of deliberate misses and number of browser repairs. The
        # clipboard has its own miss, and the private About trial has no repair.
        for name, misses, repairs in [('links.history_open_link', 3, 3), ('links.history_link_field', 2, 1),
                                      ('links.notification_open', 1, 1), ('links.shell_version_link', 1, 1),
                                      (checks.ABOUT, 1, 0)]:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as folder:
                self._red(name, misses, repairs, Path(folder) / 'run')

    def _red(self, name, misses, repairs, out):
        from tools.lab.surface_driver.recipes import outcomes, tray
        out.mkdir()
        ctx = Context()
        ctx.recipe, = run.discover(name)
        ctx.host, ctx.destination, ctx.profile = 'container', 'local', {}
        ctx.environment = dict(desktop='kubuntu-kde-wayland')
        ctx.red, ctx.broken, ctx.frames, ctx.out = True, False, [], out
        ctx.break_here = lambda: run.DriverContext.break_here(ctx)
        ctx.note, ctx.review = Mock(), Mock()
        ctx.target, ctx._fixture_manager = self.ctx.target, self.ctx._fixture_manager
        ctx._fixture_manager.scope.defer = Mock()
        upload = Fixture(name='a.png', link=self.link, history_id='row')
        self.server.update(url=self.base + '/', root='/private/state/feed-' + ctx._fixture_manager.scope.token[:8])
        ctx.fixture = {'upload': upload, 'loopback-s3': self.server, 'image': NS(path='/private/synthetic.png'),
                       'settings-update-feed': self.server}.__getitem__
        build = dict(version='26.1225.11794-nightly', supported=True, dirty=False)
        row = dict(name=upload.name, operationId='new', receipt={'directUrl': self.link})
        answers = {'settings.get': self.current, 'upload.files': {'operationId': 'new'}, 'history.list': {'records': [row]},
                   'update.status': dict(build=build), 'ui.snapshot': dict(build=build)}
        ctx.call = lambda method, *args: answers[method]
        ctx.notifications, ctx.geometry, ctx.accessible = lambda: [], lambda window: {'pid': 57}, lambda query: True
        ctx.clipboard_text = lambda: ctx.clipboard
        attempts, restored, observed = [], [], []

        def wait(predicate, what, **kwargs):
            value = predicate()
            ctx.expect(value, 'timeout: ' + what)
            return value

        def frame(label, window=None):
            kept = Frame(label, str(len(ctx.frames)) + '.png', window)
            (out / kept.path).write_text(label)
            ctx.frames.append(kept)
            return kept

        def behind(*args):
            ctx.focused = False

        def dispatch(*args):
            ctx.focused = ctx.loaded = True
            return {'ok': True, 'result': {'opened': True}}

        def click(control, window):
            if control not in ('applicationMenu', 'historyLink'):
                dispatch()

        def keys(*chords):
            if 'Ctrl+C' in chords:
                ctx.clipboard = self.link

        def paste(ctx, behind):
            self.assertTrue(behind)
            ctx.focused = True
            ctx.loaded = ctx.clipboard == self.link

        def remote(ctx, action, values, **kwargs):
            if action == 'prepare':
                self.assertTrue(values.get('restrict_to'))
                attempts.append(ctx.broken)
                ctx.focused, ctx.loaded = True, False
                return dict(directory='/private/firefox-%d' % len(attempts), pid=42 + len(attempts))
            if action == 'restore':
                restored.append(values['directory'])
                return {'restored': True}
            if action == 'blank':
                # Switching tabs cannot recover focus lost to History or Show Desktop.
                client = Mock()
                client.call.return_value = ['tab']
                client.script.side_effect = lambda script: ctx.focused if 'document.hasFocus()' in script else True
                ctx.loaded = False
                return {'safe': browser._blank(client, 0, restricted=True)}
            if action == 'observe':
                observed.append(ctx.loaded and ctx.focused)
                if not observed[-1]:
                    return {'pending': 'blank'}
                return dict(matched=True, title='page', url_host='127.0.0.1', viewport=[1280, 720, 1])
            self.assertEqual(action, 'owner')
            return {'original': True}

        ctx.wait, ctx.frame, ctx.view, ctx.click, ctx.keys, ctx.mcp = wait, frame, behind, click, keys, dispatch
        with patch.object(checks, 'prepare'), patch.object(browser, '_remote', side_effect=remote), \
                patch.object(browser, '_left_behind'), \
                patch.object(checks, 'browser_frame', side_effect=lambda *a, **kw: frame('browser-content')), \
                patch.multiple(links.history, _click_history_node=Mock(), _wait_menu=Mock()), \
                patch.object(links, 'write_clipboard', side_effect=lambda c, text: setattr(c, 'clipboard', text)), \
                patch.object(links, '_paste', side_effect=paste), patch.object(links.in_turn, 'keep'), \
                patch.object(update_browser, '_write_page'), patch.object(update_browser, '_uncovered', side_effect=behind), \
                patch.object(outcomes, '_show_banners'), \
                patch.multiple(tray, _earlier_banners_away=Mock(), _notice=Mock(), _action=dispatch), \
                patch.object(about.settings, 'about_open'), self.assertRaises(RecipeFailed) as failed:
            ctx.recipe.function(ctx)
        self.assertNotIn(id(ctx), browser._ACTIVE)
        self.assertEqual(attempts, [True, False] * repairs if repairs else [False])
        self.assertEqual(restored, ['/private/firefox-%d' % (i + 1) for i in range(len(attempts))])
        self.assertEqual(observed, [False, True] * repairs if repairs else [False])
        if name == checks.ABOUT:
            self.assertIn('the About button loads', str(failed.exception))
        else:
            self.assertTrue(failed.exception.every_break)
            self.assertEqual(len(set(ctx.missed)), misses)
            self.assertEqual(len([f for f in ctx.frames if f.label.startswith('missed-')]), misses)
            recorded = proof.read(out)['missed']
            self.assertEqual(len({part['shown_by'] for part in recorded}), misses)
            self.assertEqual({part['name'] for part in recorded}, set(ctx.recipe.interactions + ctx.recipe.checks))
            for part in recorded:
                if 'file' in part:
                    self.assertNotEqual((out / part['file']).read_text(), 'browser-content')


class FirefoxPicture(unittest.TestCase):
    """A matching document alone cannot prove that a person saw it."""
    def setUp(self):
        from PIL import Image
        from tools.lab import lab
        self.screen = Image.new('RGB', (1280, 720))
        for i, colour in enumerate(lab.FIXTURE_RGB):
            x, y = 320 + 320 * (i % 2), 200 + 160 * (i // 2)
            self.screen.paste(colour, (x, y, x + 320, y + 160))
        self.viewer = dict(pid=42, owned=True, id='kiosk', rect=[0, 0, 1280, 720], stack=2, focus=True, minimized=False)
        self.history = dict(pid=57, id='history', rect=[60, 50, 1100, 600], stack=1, focus=False, minimized=False)
        self.ctx = Context()
        self.ctx.out = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ctx.note = Mock()
        self.ctx._layout = Mock(return_value=[self.history, self.viewer])
        self.ctx.frame = Mock(side_effect=self.save)
        self.ctx.host = 'container'
        self.ctx.profile = {}
        self.ctx.wait = lambda observe, what, timeout: observe()
        self.expected = dict(kind='s3', name='a.png', preview=True, url_digest=checks.digest('a'), synthetic_image=True)
        active = dict(manager=NS(on_click=False, restrict_to='http://127.0.0.1:34567'), state=dict(pid=42, directory='/private/kiosk'), timeouts=browser._TIMEOUTS)
        self.enterContext(patch.dict(browser._ACTIVE, {id(self.ctx): active}))
        self.remote = self.enterContext(patch.object(browser, '_remote', side_effect=self.answer))
        self.enterContext(patch.object(browser, '_failure_frame'))

    def save(self, label, window):
        self.screen.save(self.ctx.out / 'kept.png')
        return Frame(label, 'kept.png', window)

    def answer(self, ctx, action, values, **kwargs):
        return {'blank': dict(safe=True), 'owner': dict(original=True),
                'observe': dict(matched=True, title='a.png', url_host='127.0.0.1', viewport=[1280, 720, 1])}[action]

    def show(self):
        return links._uploaded_page(self.ctx, lambda: None, self.expected)

    def test_one_saved_frame_between_two_read_only_checks(self):
        events = Mock()
        events.attach_mock(self.ctx._layout, 'layout')
        events.attach_mock(self.ctx.frame, 'save')
        self.assertEqual(self.show()['frames'][0]['path'], 'kept.png')
        self.assertEqual(events.mock_calls, [call.layout(), call.save('browser-content', window=None), call.layout()])
        self.assertEqual([c.args[1] for c in self.remote.call_args_list], ['blank', 'observe', 'owner'])

    def test_html_needs_the_same_focused_kiosk_and_an_uncovered_page_but_no_png_colours(self):
        self.screen.paste((240, 240, 240), (0, 0, *self.screen.size))
        expected = dict(kind='local', name='page', preview=False, url_digest=checks.digest('page'))
        show = lambda: browser.open_and_verify(self.ctx, lambda: None, expected)
        for change in (dict(focus=False), dict(owned=False), dict(pid=77), dict(minimized=True), dict(rect=[0, 0, 640, 360])):
            with self.subTest(change=change), patch.dict(self.viewer, change), self.assertRaises(RecipeFailed):
                show()
        with patch.dict(self.history, stack=4, rect=[0, 0, 200, 60]), self.assertRaisesRegex(RecipeFailed, 'uncovered'):
            show()
        self.ctx.frame.assert_not_called()
        self.ctx._layout.side_effect = [[self.viewer], [dict(self.viewer, id='other')]]
        self.assertRaisesRegex(RecipeFailed, 'stayed in front', show)
        self.ctx._layout.side_effect = None
        self.assertEqual(show()['frames'][0]['path'], 'kept.png')
        self.remote.side_effect = lambda c, action, *a, **kw: ({'original': False} if action == 'owner'
                                                               else self.answer(c, action, *a, **kw))
        self.assertRaisesRegex(RecipeFailed, 'survived capture', show)

    def test_firefox_own_inner_x11_window_covers_nothing(self):
        inner = dict(pid=None, owned=False, id='inner', rect=[0, 0, 1280, 720], stack=2, focus=False, minimized=False)
        self.ctx._layout.return_value = [self.history, self.viewer, inner]
        self.assertEqual(self.show()['frames'][0]['path'], 'kept.png')
        with patch.dict(inner, stack=3), self.assertRaisesRegex(RecipeFailed, 'uncovered'):
            self.show()

    def test_desktop_focus_and_stacking_are_required_even_with_a_perfect_picture(self):
        for change in (dict(focus=False), dict(owned=False), dict(pid=77), dict(minimized=True), dict(rect=[0, 0, 640, 360])):
            with self.subTest(change=change), patch.dict(self.viewer, change), self.assertRaises(RecipeFailed):
                self.show()
        with patch.dict(self.history, stack=3), self.assertRaisesRegex(RecipeFailed, 'uncovered'):
            self.show()
        with patch.dict(self.history, stack=None), self.assertRaises(RecipeBlocked):
            self.show()
        with patch.dict(self.history, pid=42), self.assertRaises(RecipeBlocked):
            self.show()
        self.ctx.frame.assert_not_called()

    def test_labwc_needs_the_same_focused_private_kiosk_and_its_picture(self):
        self.ctx.profile = {'compositor': {'kind': 'toplevel-pixels'}}
        kiosk = dict(id='test-toplevel', wm_class='kiosk', pid=None,
                     focus=True, minimized=False, fullscreen=True)
        history = dict(id='history', wm_class='putgd-ui', pid=None,
                       focus=False, minimized=False, fullscreen=False)
        rows = dict(windows=[history, kiosk])
        self.ctx._probe = Mock(return_value=rows)
        for change in (dict(focus=False), dict(fullscreen=False), dict(minimized=True)):
            with self.subTest(change=change), patch.dict(kiosk, change), self.assertRaises(RecipeFailed):
                self.show()
        with patch.dict(kiosk, wm_class='unrelated'), self.assertRaises(RecipeBlocked):
            self.show()
        with self.assertRaisesRegex(RecipeBlocked, 'HTML link on labwc'):
            checks.browser_frame(self.ctx, 42, [1280, 720, 1], picture=False)
        self.ctx.frame.assert_not_called()

        self.ctx._probe.side_effect = [rows, dict(windows=[history, dict(kiosk, id='replaced')])]
        self.assertRaisesRegex(RecipeFailed, 'stayed in front', self.show)
        self.ctx._probe.side_effect = None
        self.assertEqual(self.show()['frames'][0]['path'], 'kept.png')
        self.ctx._layout.assert_not_called()

        self.screen.paste((0, 0, 0), (320, 200, 960, 520))
        self.assertRaisesRegex(RecipeFailed, 'uploaded picture', self.show)

    def test_a_later_omitted_action_cannot_reuse_the_saved_picture(self):
        self.show()
        self.remote.side_effect = [dict(safe=True), dict(matched=False)]
        self.assertRaisesRegex(RecipeFailed, 'URL, title and page content', self.show)
        self.assertEqual([c.args[1] for c in self.remote.call_args_list], ['blank', 'observe', 'owner', 'blank', 'observe'])
        self.ctx.frame.assert_called_once_with('browser-content', window=None)

    def test_reused_firefox_pid_cannot_supply_a_match(self):
        state = dict(directory=str(self.ctx.out), pid=42, pid_start='123', port=1234, restricted=True)
        (self.ctx.out / 'transaction.json').write_text(json.dumps(state))
        with patch.object(browser, '_Marionette'), patch.object(browser, '_foreign', return_value=[]), \
                patch.object(browser, '_observe', return_value={'matched': True}), \
                patch.object(browser, '_alive') as alive:
            for expected in (self.expected, dict(url_digest=checks.digest('page'))):
                alive.side_effect = [True, False]
                self.assertRaisesRegex(browser._TargetError, 'original private Firefox', browser._target, 'observe',
                                       dict(state, expect=expected))
                self.assertEqual(alive.call_args_list, [call((42, '123'))] * 2)
                alive.reset_mock()
            for action in ('blank', 'observe', 'owner'):
                for change in (dict(pid=43), dict(pid_start='124'), dict(port=1235)):
                    self.assertRaisesRegex(browser._TargetError, 'original private Firefox', browser._target, action,
                                           dict(state, **change))
            alive.assert_not_called()

    def test_scaled_viewport_and_an_unrelated_banner_outside_the_picture(self):
        self.screen = self.screen.resize((2560, 1440))
        self.history.update(stack=4, rect=[1100, 605, 180, 115])
        checks.browser_frame(self.ctx, 42, [1280, 720, 2], picture=True)
        self.assertRaisesRegex(RecipeFailed, 'saved display', checks.browser_frame, self.ctx, 42, [1280, 720, 1], picture=True)

    def test_window_change_or_new_cover_during_capture_fails(self):
        for later in ([dict(self.viewer, id='other')], [self.viewer, dict(self.history, stack=4)]):
            self.ctx._layout.side_effect = [[self.viewer], later]
            self.assertRaises(RecipeFailed, self.show)

    def test_details_preview_wrong_quadrants_and_missing_colour_fail_on_the_saved_pixels(self):
        from tools.lab import lab
        full = self.screen.copy()
        preview = full.crop((320, 200, 960, 520)).resize((356, 178))
        self.screen.paste((255, 255, 255), (0, 0, *full.size))
        self.screen.paste(preview, (900, 100))  # Over 15,000 pixels of each colour, as in Details.
        self.assertRaisesRegex(RecipeFailed, 'uploaded picture', self.show)
        self.screen = full.copy()
        self.screen.paste(lab.FIXTURE_RGB[1], (320, 200, 640, 360))
        self.screen.paste(lab.FIXTURE_RGB[0], (640, 200, 960, 360))
        self.assertRaisesRegex(RecipeFailed, 'uploaded picture', self.show)
        self.screen = full
        self.screen.paste((0, 0, 0), (640, 360, 960, 520))
        self.assertRaisesRegex(RecipeFailed, 'uploaded picture', self.show)


class RestrictedBrowser(unittest.TestCase):
    def test_startup_pins_the_process_and_disables_simulated_focus(self):
        from tests.desktop.test_surface_recipes_links import _real_setup
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, XDG_RUNTIME_DIR=str(home)))
        for item in _real_setup(home, [home / '.config', home / 'isolated/config'], [b'a', b'b']):
            self.enterContext(item)
        self.enterContext(patch.object(browser, '_terminate'))
        state = browser._prepare({'restrict_to': about.ADDRESS})
        directory = Path(state['directory'])
        self.assertIn('user_pref("focusmanager.testmode", false);', (directory / 'user.js').read_text())
        self.assertEqual(state['pid_start'], '7')
        self.assertEqual(browser._target('owner', state), {'original': True})
        self.assertTrue(browser._restore(state)['restored'])

    def test_profile_options_cannot_supply_a_different_handler_or_relay(self):
        ctx = NS(host='container', destination='local', review=Mock(), note=Mock(),
                 profile={'browser': dict(stand_in={'other': 'remote'}, command=['other'], on_click=True,
                                          profile_root='/elsewhere', live_downloads=True)})
        manager = browser.default_browser(ctx, restrict_to=about.ADDRESS)
        with patch.object(browser, '_remote', side_effect=[{'directory': '/private', 'port': 12}, {'restored': True}]) as remote:
            with manager:
                self.assertEqual(remote.call_args.args[2], {'restrict_to': about.ADDRESS, 'timeouts': None})
        self.assertNotIn(id(ctx), browser._ACTIVE)

    def test_no_other_public_origin_or_arbitrary_redirect(self):
        origin = 'http://127.0.0.1:23456'
        for name, sites in [('https://put.gd.example', {}), ('http://put.gd', {}), ('http://localhost:23456', {}),
                            (origin, {'https://github.com/': origin + '/'}),
                            (origin, {'https://github.com/putgd/put.gd-desktop/releases/tag/v26.101.1': 'https://outside.invalid/'})]:
            with self.subTest(name=name), self.assertRaises(ValueError):
                browser._restrict({}, None, name, sites)

    @unittest.skipUnless(shutil.which('node'), 'Node is required for the offline Firefox listener contract')
    def test_real_listener_blocks_other_requests_and_only_rewrites_the_declared_release(self):
        origin = 'http://127.0.0.1:23456'
        release = update_browser.GITHUB + update_browser.notes('26.101.1')
        page = origin + '/' + release.removeprefix('https://')
        home = about.ADDRESS + '/'
        reject = {'cancel': True}
        for allowed, sites, urls, expected in [
            (about.ADDRESS, {}, [home, home + 'private', home + '?x', 'https://put.gd.invalid/', page, home],
             [{'cancel': False}, reject, reject, reject, reject, reject]),
            (origin, {release: page}, [page, release, page, page, release + '0', release + '?x', home, 'http://127.0.0.1:23457/'],
             [reject, {'redirectUrl': page}, {'cancel': False}, reject, reject, reject, reject, reject]),
            (origin, {}, [origin + '/a.png', home, 'http://127.0.0.1:23457/'], [{'cancel': False}, reject, reject])
        ]:
            with self.subTest(origin=allowed), tempfile.TemporaryDirectory() as directory:
                folder = Path(directory) / 'addon'
                prefs = {}
                browser._restrict(prefs, folder, allowed, sites)
                self.assertFalse(prefs['network.proxy.failover_direct'])
                self.assertEqual(prefs.get('network.dns.forceResolve'), None if allowed == about.ADDRESS else '127.0.0.1')
                program = '''
let request;
const browser = {webRequest: {onBeforeRequest: {addListener: f => {request = f;}}}};
''' + (folder / 'pages.js').read_text() + '''
const urls = JSON.parse(process.argv[1]);
console.log(JSON.stringify([...urls.map(url => request({url, method:'GET', type:'main_frame', tabId:7})),
  request({url:urls[0], method:'POST', type:'main_frame'}),
  request({url:urls[0], method:'GET', type:'image'})]));
'''
                actual = subprocess.check_output(['node', '-e', program, json.dumps(urls)], text=True, timeout=10)
                self.assertEqual(json.loads(actual), [*expected, reject, reject])


class AboutTrial(unittest.TestCase):
    def test_page_only_is_explicit_and_never_exported_as_about_website(self):
        trial, = run.discover(checks.ABOUT)
        run.validate_recipes([trial])
        self.assertIs(trial, about.PAGE_TRIAL)
        self.assertFalse(trial.interactions or trial.checks or trial.needs)
        self.assertNotIn(trial, run.discover('*'))
        self.assertRaises(RecipeBlocked, run.discover, checks.ABOUT + ',links.history_open_link')
        self.assertFalse(results.private_trial([dict(recipe='about_website.website')]))
        for result in ('passed', 'failed', 'couldnt-run'):
            self.assertTrue(results.private_trial([dict(recipe=checks.ABOUT, result=result)]))

    def test_no_probe_portal_change_or_copy_even_in_the_omitted_click_case(self):
        for red in (False, True):
            ctx = Mock(host='container', placement='native', destination='local', red=red,
                       environment={'desktop': 'kubuntu-kde-wayland'})
            ctx.blocked.side_effect = RecipeBlocked('guest only')
            ctx.break_here.side_effect = lambda: about.PAGE_TRIAL.red(ctx) if red else None
            with patch.object(checks, 'prepare') as prepare, patch.object(about.settings, 'about_open'), \
                    patch.object(about, 'default_browser') as firefox, patch.object(about, '_nothing_opens_links') as portal, \
                    patch.object(about, 'open_and_verify', side_effect=lambda ctx, click, expected, what: click()) as verify:
                self.assertRaises(RecipeBlocked, about.website, ctx)
                with patch.object(ctx, 'placement', 'guest'):
                    self.assertRaises(RecipeBlocked, about.website, ctx)
                ctx.fixture.assert_not_called()
                about.website_page(ctx)
                prepare.assert_called_once_with(ctx, checks.ABOUT)
                firefox.assert_called_once_with(ctx, 'firefox', restrict_to=about.ADDRESS)
                self.assertEqual(verify.call_args.args[2]['url_digest'], checks.digest('https://put.gd/'))
                if red:
                    ctx.click.assert_not_called()
                else:
                    ctx.click.assert_called_once_with('putgdWebsite', window='about')
                portal.assert_not_called()
                ctx.shell.assert_not_called()
                ctx.clipboard_text.assert_not_called()
