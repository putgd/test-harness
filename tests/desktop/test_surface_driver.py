#!/usr/bin/env python3
"""Fast host contracts: no app, desktop, credentials, network or VM required."""
import ast
import dataclasses
import importlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT))
from tools.lab.surface_driver.api import DriverFailed, GuestUnreachable, Recipe, RecipeBlocked, RecipeFailed, ReceiptRow, Stopped
from tools.lab.surface_driver.catalog import Catalog, compare
from tools.lab.surface_driver.context import DriverContext
from tools.lab.surface_driver.critical import critical
from tools.lab.surface_driver.profiles import load_profile
from tools.lab.surface_driver.receipts import write_receipts
from tools.lab.surface_driver.run import guard_target, main, native_endpoint, run_recipes, verify_physical_endpoints
from tools.lab import desktop_lock, lab
from tools.lab.record_run import RunError
from tools.lab.surface_driver.target import Target
from tools.lab.surface_map import surface_map
sys.path.insert(0,str(ROOT/'tests/desktop'))
import lab_machines
from surface_live_fixture import pinned, write_catalog
from tools.lab import lab
try:
    from PIL import Image
except ImportError:
    Image=None


def setUpModule():
    global machines
    machines=lab_machines.made_up(desktop_lock)
    machines.__enter__()


def tearDownModule():
    machines.__exit__(None,None,None)


class UpdateMenu(unittest.TestCase):
    def test_only_a_shortcut_mark_is_taken_out_of_a_label(self):
        from tools.lab.surface_driver import catalog, probe
        for text, shown in (('Save & share', 'Save & share'), ('&Open\tCtrl+O', 'Open'), ('Region && edit', 'Region & edit')):
            self.assertEqual(probe.label(text), shown)
            self.assertEqual(catalog.control_labels({'text': text}), [shown])

    def test_current_label_before_and_after_first_check(self):
        from tools.lab.surface_driver.recipes import events
        for result, label in [(None, 'Check for updates'), ({'updateAvailable': False}, 'Check for updates'),
                              ({'updateAvailable': True}, 'Update available')]:
            with self.subTest(result=result), patch.object(events, '_feed', return_value={'version': 'v2'}):
                ctx = Mock()
                ctx.geometry.return_value = {'pid': 123}
                ctx.accessible.return_value = [{'name': label}]
                ctx.wait.side_effect = lambda check, *args, **kwargs: self.assertTrue(check())
                after = {'attemptedAt': 'now', 'checking': False, 'result': {'latest': 'v2', 'updateAvailable': True}}
                ctx.call.side_effect = [{'supported': True, 'result': result}, after, after, after, {}]
                events.app_menu_check_updates(ctx)
                # As an entry of put.gd's own menu: GNOME's check of what is under the pointer doesn't know such a menu.
                self.assertEqual(ctx.click.call_args_list, [call('applicationMenu', window='history'),
                                                            call('text:' + label, window='applicationMenuPopup')])
                ctx.click_accessible.assert_not_called()


class Mapping(unittest.TestCase):
    def test_selectors_and_ambiguity(self):
        with tempfile.TemporaryDirectory() as td:
            p=Path(td); inv={'width':100,'height':50,'controls':[{'name':'editorUpload','text':'&Upload','class':'QPushButton','rect':[1,2,3,4]}]}
            (p/'01-editor.controls.json').write_text(json.dumps(inv))
            cat=Catalog(p,{})
            for selector in ('editorUpload','text:Upload','text-glob:Up*','glob:editor*','class:QPushButton'):
                self.assertEqual(cat.resolve(selector,'editor')[2]['name'],'editorUpload')
            inv['controls'].append({'name':'editorOther','text':'Upload','class':'QPushButton','rect':[10,2,3,4]})
            (p/'02-editor.controls.json').write_text(json.dumps(inv))
            with self.assertRaisesRegex(RecipeBlocked,'distinct matches'):
                Catalog(p,{}).resolve('text:Upload','editor')
            with self.assertRaises(RecipeBlocked): cat.reference('../escaped')

    def test_a_control_no_inventory_names_is_known_by_what_a_screen_reader_hears(self):
        with tempfile.TemporaryDirectory() as td:
            page = Path(td)
            def picture(name, controls, widgets):
                (page/(name+'.controls.json')).write_text(json.dumps({'width': 100, 'height': 50, 'controls': controls}))
                (page/(name+'.text.json')).write_text(json.dumps({'widgets': widgets}))
            # The page as it opens: Clear logs is folded away, and the help button's inventory has only its explanation.
            picture('05-settings', [{'name': 'delayHelp', 'text': 'Waits first.', 'class': 'QToolButton', 'rect': [1, 2, 3, 4]}],
                    [{'path': 'page/delayHelp', 'class': 'QToolButton', 'accessibleName': 'Help for Wait'}])
            picture('elsewhere', [], [{'path': 'page/card/clearLogs', 'class': 'QPushButton', 'text': 'Clear logs…'},
                                      {'path': 'page/delayHelp', 'class': 'QToolButton', 'accessibleName': 'Help for something else'}])
            catalog = Catalog(page, {})
            self.assertEqual([(c['class'], c['accessibleName']) for c in catalog.candidates('clearLogs', 'settings')],
                             [('QPushButton', 'Clear logs…')])
            self.assertEqual([c.get('accessibleName') for c in catalog.candidates('delayHelp', 'settings')], [None, 'Help for Wait'])
            self.assertEqual(catalog.candidates('Logs', 'settings'), [])
            self.assertEqual(catalog.candidates('text:Clear logs…', 'settings'), [])
            with self.assertRaises(RecipeBlocked):      # it has no place there
                catalog.resolve('clearLogs', 'settings')


class FakeTarget:
    root='/tmp/sd-test';socket=root+'/runtime/putgd/session.sock';physical=None
    def capture_image(self,head=0):
        return Image.new('RGB',(20,10),'white')
    def cli(self,*args,timeout=60):
        return {'returncode':0,'stdout':'{"ok":true,"result":{"ready":true}}','stderr':''}
    def execute(self,script,timeout=60):
        return {'returncode':0,'stdout':'','stderr':''}
    def key(self,codes):pass


class Running(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.path=Path(self.temp.name)
        self.env=dict(desktop='mint-cinnamon-x11',host='boat',placement='boat',guest='cinnamon-x11',package='deb',destination='local',build='abcdef')
        profile=load_profile(self.env['desktop'])
        self.ctx=DriverContext(FakeTarget(),self.env,profile,self.path,self.path)
    def tearDown(self):self.temp.cleanup()


    def test_unicode_input_refuses_before_partial_typing(self):
        sent=[];self.ctx.target.key=lambda value:sent.append(value)
        with self.assertRaises(RecipeBlocked):self.ctx.type_text('hello ☃')
        self.assertEqual(sent,[])
        self.ctx._current_window='editor'
        self.ctx._guard=lambda **kwargs:None
        self.ctx.type_text('Ab!')
        self.assertEqual(sent,[['shift','a'],['b'],['shift','1']])

    def test_main_refuses_live_destinations_until_secret_safe_evidence(self):
        from tools.lab.surface_driver import run as runner, receipts, context
        write_catalog(self.path)
        pin = pinned(self.path); pin.start(); self.addCleanup(pin.stop)
        self.assertEqual(runner.secret_safe_evidence_blockers('boat', self.path, 'abcdef012345'), [])
        failures = ((receipts, 'Redactor'), (receipts, 'save_frame'),
                    (receipts, 'scan_run'), (runner, 'finish_evidence'), (runner, 'run_recipes'), (context, 'Evidence'))
        for destination in ('s3','b2','proton'):
            for module, name in failures:
                with self.subTest(destination=destination, missing=name):
                    out=self.path/('live-'+destination+'-'+name)
                    args=['--desktop',self.env['desktop'],'--host','boat','--placement','boat','--boat-id','bx_test',
                          '--guest','cinnamon-x11','--run',str(self.path),'--package','deb','--destination',destination,
                          '--recipes','core_demo','--catalog',str(self.path),'--build','abcdef012345','--out',str(out)]
                    replacement = (lambda *a:None) if name == 'which' else None
                    with patch.object(module,name,replacement), patch.object(runner,'Target') as target:
                        with self.assertRaises(SystemExit) as raised:
                            runner.main(args)
                        target.assert_not_called()
                    self.assertIn('blocked by secret-safe evidence',str(raised.exception))
                    self.assertFalse(out.exists())

    @unittest.skipUnless(Image,'requires python3-pil')
    def test_main_allows_live_destinations_with_the_complete_evidence_pipeline(self):
        from tools.lab.surface_driver import run as runner
        for destination in ('s3','b2','proton'):
            with self.subTest(destination=destination):
                target=FakeTarget();target.info={'id':'run-id','profile':'cinnamon-x11'};target.run=self.path
                target.start=lambda:None;target.close=lambda:None
                target.identity=lambda:{'session_type':'x11','desktop':'X-Cinnamon'}
                def cli(method,*args,**kw):
                    result=({'build':{'gitCommit':'abcdef0123456789abcdef0123456789abcdef01','dirty':False}} if method=='ui.snapshot'
                            else {'metadata':{'observedRevision':'revision'}} if method=='settings.get' else {})
                    return {'returncode':0,'stdout':json.dumps({'ok':True,'result':result}),'stderr':''}
                target.cli=cli;target.execute=lambda script,timeout=60:{'returncode':0,'stdout':'123','stderr':''}
                # The desktop shell baseline (#857) runs before the recipes, on the admitted context.
                shell={'process':'cinnamon','instances':[{'pid':5,'start':1,'dumping':False}],'crash_windows':[],'cores':[]}
                target.probe=lambda name,query,source,timeout=15:{'ok':True,'result':shell} if name=='shell_state' else {'ok':False,'error':name}
                touched=[]
                recipe=Recipe(('editor.undo',),lambda ctx:touched.append(ctx.destination),destinations=(destination,))
                check=Recipe((),recipe.function,destinations=(destination,),checks=('start.tray',))   # it proves no interaction
                runner.validate_recipes([check])
                out=self.path/('admitted-'+destination)
                args=['--desktop',self.env['desktop'],'--host','boat','--placement','boat','--boat-id','bx_test',
                      '--guest','cinnamon-x11','--run',str(self.path),'--package','deb','--destination',destination,
                      '--recipes','core_demo','--catalog',str(write_catalog(self.path/'catalog')),'--build','abcdef012345','--out',str(out),
                      '--coverage',str(out/'coverage.json')]
                with patch.object(runner,'Target',return_value=target),patch.object(runner,'guard_target'),patch.object(runner,'discover',return_value=[recipe,check]), \
                        patch.object(runner,'prove_disposable'),pinned(self.path/'catalog'):
                    self.assertEqual(runner.main(args),0)
                self.assertEqual(touched,[destination]*2)
                receipt=json.loads((out/'receipt.json').read_text())
                self.assertEqual([(r.get('interaction'),r['functional']) for r in receipt['interactions']],[('editor.undo','passed'),(None,'passed')])
                self.assertEqual([e['interaction'] for e in json.loads((out/'coverage.json').read_text())['entries']],['editor.undo'])
                self.assertTrue(receipt['secret_scan']['passed'])
                self.assertEqual(receipt['environment']['shell_health'],{'process':'cinnamon','pid':5,'start':1,'cores_readable':True})


    def test_a_recipe_names_what_it_proves(self):
        from tools.lab.surface_driver.run import validate_recipes
        for interactions,said in (((),'neither an interaction nor a check'),(('no.such',),'unknown interaction')):
            with self.assertRaisesRegex(ValueError,said):
                validate_recipes([Recipe(interactions,lambda ctx:None)])

    def test_target_removes_only_its_private_session_root_after_exit(self):
        target=Target.__new__(Target)
        target._rfb=None;target.monitor_pid=None;target.started=False;target._created_root=True
        target.root=str(self.path/'owned space');Path(target.root).mkdir(mode=0o700)
        sibling=self.path/'preserve';sibling.write_text('unrelated')
        def execute(script,**kwargs):
            reply=subprocess.run(script,shell=True,text=True,capture_output=True,timeout=10)
            return {'returncode':reply.returncode,'stdout':reply.stdout,'stderr':reply.stderr}
        target.execute=execute
        self.assertEqual(target.close(),[])
        self.assertFalse(Path(target.root).exists());self.assertEqual(sibling.read_text(),'unrelated')
        Path(target.root).mkdir(mode=0o700);target._created_root=True
        fixtures='private session root cleanup refused: %d folders of its fixtures are left'
        (Path(target.root)/'fx-pending').mkdir(mode=0o700)
        self.assertEqual(target.close(),[fixtures%1])
        self.assertEqual(target.cleanup_doubts,[fixtures%1])
        self.assertTrue(Path(target.root).exists())
        self.assertEqual(target.guest_local_cleanup,[])
        # A fixture directory left by a scope that could not reach the guest holds guest state alone.
        target.guest_local_roots={'fx-pending'}
        self.assertEqual(target.close(),[fixtures%1])
        self.assertEqual(target.guest_local_cleanup,[fixtures%1])
        # Any other leftover keeps the refusal an error.
        (Path(target.root)/'fx-other').mkdir(mode=0o700)
        self.assertEqual(target.close(),[fixtures%2])
        self.assertEqual(target.guest_local_cleanup,[])
        self.assertTrue(Path(target.root).exists())
        (Path(target.root)/'fx-other').rmdir();(Path(target.root)/'fx-pending').rmdir()
        mountinfo='1 0 0:1 / '+target.root.replace(' ',chr(92)+'040')+'/runtime/doc rw - tmpfs tmpfs rw\n'
        target.CLEANUP_SECONDS=.3
        target.execute=lambda script,**kwargs:execute(script.replace("Path('/proc/self/mountinfo').read_text()",repr(mountinfo)),**kwargs)
        self.assertEqual(target.close(),['private session root cleanup refused: mounted in it: runtime/doc'])
        self.assertEqual((target.guest_local_cleanup,target.cleanup_doubts),([],[]))
        self.assertTrue(Path(target.root).exists())
        target.execute=execute
        Path(target.root).chmod(0o755)
        self.assertEqual(target.close(),['private session root cleanup refused: it is not the folder this run made'])
        self.assertEqual(target.cleanup_doubts,['private session root cleanup refused: it is not the folder this run made'])
        self.assertTrue(Path(target.root).exists())

    def test_the_private_session_root_is_removed_once_it_is_at_rest(self):
        target=Target.__new__(Target)
        target._rfb=None;target.monitor_pid=None;target.started=False
        target.root=str(self.path/'busy SECONDS')
        def execute(script,**kwargs):
            # The shell and the interpreter of the cleanup have the private runtime too, as in a real run.
            script='export XDG_RUNTIME_DIR='+shlex.quote(target.root+'/runtime')+'\n'+script
            reply=subprocess.run(script,shell=True,text=True,capture_output=True,timeout=20)
            return {'returncode':reply.returncode,'stdout':reply.stdout,'stderr':reply.stderr}
        target.execute=execute
        def beside(name,program):
            """A process of that session under this name, which does something in its folder."""
            shutil.copy(shutil.which('sh'),self.path/name)
            process=subprocess.Popen([str(self.path/name),'-c',program],env=dict(os.environ,XDG_RUNTIME_DIR=target.root+'/runtime'),cwd=self.path)
            threading.Thread(target=process.wait,daemon=True).start()
            self.addCleanup(process.kill)
            return process
        def made():
            shutil.rmtree(target.root,ignore_errors=True)
            Path(target.root).mkdir(mode=0o700);target._created_root=True
        made();beside('putgd-record','sleep .5; :')
        self.assertEqual(target.close(),[])
        self.assertFalse(Path(target.root).exists())
        made();late=beside('putgd-record','while :; do sleep .1; done');target.CLEANUP_SECONDS=.3
        self.assertEqual(target.close(),['private session root cleanup refused: still running: putgd-record'])
        self.assertEqual(target.cleanup_doubts,['private session root cleanup refused: still running: putgd-record'])
        self.assertTrue(Path(target.root).exists())
        # An earlier step that failed keeps the folder. Whether put.gd ended is looked at all the same.
        def closed():
            target._rfb=Mock(close=Mock(side_effect=OSError))
            return target.close()
        self.assertEqual(closed(),['VNC connection cleanup failed','private session root cleanup refused: still running: putgd-record'])
        self.assertEqual(target.cleanup_doubts,['private session root cleanup refused: still running: putgd-record'])
        late.kill();late.wait()
        self.assertEqual((closed(),target.cleanup_doubts),(['VNC connection cleanup failed'],[]))
        self.assertTrue(Path(target.root).exists() and target._created_root)
        # A file that can't be removed is named without the folder this check runs in; rmtree tells its last part alone, or its folder.
        made();state=Path(target.root)/'state';state.mkdir();(state/'session.sock').touch();state.chmod(0o500)
        beside('kio-worker','while :; do sleep .1; done')
        said,=target.close()
        state.chmod(0o700)
        self.assertRegex(said,'^private session root cleanup refused: PermissionError at (state|session.sock|state/session.sock); its processes: kio-worker(, sleep)?$')
        self.assertEqual(target.cleanup_doubts,[])
        # The first try to remove it meets a folder that is still written to.
        made();target.CLEANUP_SECONDS=5
        broken='import shutil\nremove,tries=shutil.rmtree,[]\ndef rmtree(path):\n tries.append(1)\n if len(tries)<%d:raise OSError(39,"Directory not empty",str(path)+"/state")\n remove(path)\nshutil.rmtree=rmtree\nroot='
        target.execute=lambda script,**kwargs:execute(script.replace('root=',broken%3,1),**kwargs)
        self.assertEqual(target.close(),[])
        self.assertFalse(Path(target.root).exists())
        made();target.CLEANUP_SECONDS=.3
        target.execute=lambda script,**kwargs:execute(script.replace('root=',broken%99,1),**kwargs)
        said,=target.close()
        self.assertRegex(said,'^private session root cleanup refused: OSError at state; its processes: kio-worker(, sleep)?$')
        # A fault of the cleanup itself is told as well.
        target.execute=lambda script,**kwargs:{'returncode':1,'stdout':'','stderr':'Traceback\n  File "<stdin>", line 7, in <module>\nNameError: /home/somebody/x\n'}
        self.assertEqual(target.close(),['private session root cleanup refused (line 7, NameError)'])
        self.assertEqual(target.cleanup_doubts,['private session root cleanup refused (line 7, NameError)'])
        target.execute=Mock(side_effect=RecipeBlocked('no answer'))
        self.assertEqual(target.close(),['private session root cleanup unavailable'])
        self.assertEqual(target.cleanup_doubts,['private session root cleanup unavailable'])
        # The folder is gone before anybody cleaned it up.
        target.execute=execute;shutil.rmtree(target.root)
        said,=target.close()
        self.assertRegex(said,r'^private session root cleanup refused \(line \d+, FileNotFoundError\)$')
        self.assertEqual(target.cleanup_doubts,[said])

    def test_what_keeps_put_gd_from_ending_is_a_doubt(self):
        target=Target.__new__(Target)
        target._rfb=None;target.monitor_pid=None;target.started=True;target._created_root=True
        target.root=str(self.path/'none');target.cli=lambda *a:{'returncode':1}
        rejected='resident quit was rejected; private session retained'
        self.assertEqual((target.close(),target.cleanup_doubts),([rejected],[rejected]))
        target=self.closing_target(RecipeBlocked('no answer'))
        target.close()
        self.assertEqual(target.cleanup_doubts,['resident quit transport unavailable; private session retained'])

    def closing_target(self, transport):
        """A target with every cleanup step armed, whose guest commands all fail the same way."""
        target=Target.__new__(Target)
        target._rfb=None;target._probe_process=None;target.monitor_pid=7;target.started=True
        target._clipboard_lease=object();target._kwin_entries=True;target.physical=None
        target.root='/tmp/sd-none';target.socket=target.root+'/runtime/putgd/session.sock'
        def fail(*args,**kwargs):
            raise transport
        target.execute=fail;target.cli=fail;target.restore_clipboard=fail
        return target


    def test_a_remote_marker_is_written_before_publishing_and_removed_only_when_cleaned(self):
        from tools.lab.surface_driver.fixtures.live_outcomes import RemotePending, capture_name
        marker=self.path/'live-cleanup-pending.json'
        prefix='acceptance/tier1-live/abc/'
        template,key=capture_name(prefix)
        # The key is known before publishing: the profile's capture template is this literal name.
        self.assertEqual(key,prefix+template.replace('{ext}','png'))
        self.assertRegex(key,r'^acceptance/tier1-live/abc/Tier1-[0-9a-f]{32}\.png$')
        self.assertNotEqual(key,capture_name(prefix)[1])
        pending=RemotePending(marker,dict(destination='s3',prefix=prefix,objectKey=key,runId='run-1'))
        self.assertFalse(marker.exists())
        # The recipe sets this just before opening the region selector, so before any publish call.
        pending['remote']=True
        document=json.loads(marker.read_text())
        self.assertEqual((document['destination'],document['prefix'],document['objectKey'],document['runId']),
                         ('s3',prefix,key,'run-1'))
        self.assertEqual(sorted(document),['destination','objectKey','prefix','runId','schemaVersion'])
        self.assertEqual(marker.stat().st_mode&0o777,0o600)
        # The receipt's key keeps the marker current if the destination stored another name.
        pending.record_key(key)
        self.assertEqual(json.loads(marker.read_text())['objectKey'],key)
        pending.record_key(prefix+'renamed.png')
        self.assertEqual(json.loads(marker.read_text())['objectKey'],prefix+'renamed.png')
        # A runner killed here leaves the marker; the next fixture in this run is blocked, not allowed to clear it.
        with self.assertRaises(RecipeBlocked):
            RemotePending(marker,{})
        pending['remote']=False
        self.assertFalse(marker.exists())
        self.assertFalse(pending['remote'])
        pending.record_key(prefix+'late.png')
        self.assertFalse(marker.exists())


    def test_cached_heartbeat_does_not_allow_input_past_expiry(self):
        from types import SimpleNamespace
        target=Target.__new__(Target)
        target._lock=('f44','owned-session');target._last_heartbeat=100;target._lock_valid_until=105
        calls=[]
        target.physical=SimpleNamespace(ssh=lambda *args,**_:calls.append(args) or json.dumps({'ok':True,'state':'expired','expiresInSeconds':0}))
        target.run=self.path
        with patch('tools.lab.surface_driver.target.time.clock_gettime',return_value=110):
            with self.assertRaisesRegex(RecipeBlocked,'no longer held'):target.heartbeat()
        self.assertEqual(len(calls),1)


class CleanupShell(unittest.TestCase):
    """Context.shell(cleanup=True): restoration that outlives the recipe deadline."""
    def setUp(self):
        self.calls=[]
        target=FakeTarget();target.run=Path('/tmp/sd-test-run')
        target.execute=lambda script,timeout=60:self.calls.append((script,timeout)) or {'returncode':0,'stdout':'ran','stderr':''}
        self.target=target
        self.ctx=DriverContext(target,dict(desktop='mint-cinnamon-x11',host='boat',placement='guest',package='deb',destination='local'),
                               load_profile('mint-cinnamon-x11'),'/tmp','/tmp')
        self.ctx._deadline=time.monotonic()-1  # The recipe has overrun.

    def test_cleanup_keeps_the_target_safety_checks(self):
        with patch.object(lab,'verify_owned_guest',side_effect=lab.LabError('Guest preflight requires an owned disposable overlay')):
            with self.assertRaisesRegex(RecipeBlocked,'owned disposable overlay'):
                self.ctx.shell('restore',cleanup=True)
        self.assertFalse(self.calls)
        # Physical targets: the desktop-lock heartbeat lives in Target.execute.
        self.target.physical=object()
        with patch.object(lab,'verify_owned_guest') as owned:
            self.ctx.shell('restore',cleanup=True)
        owned.assert_not_called()
        self.assertEqual(len(self.calls),1)

    def test_resident_cleanup_keeps_ownership_and_method_boundaries(self):
        self.target.cli=Mock()
        with patch.object(lab,'verify_owned_guest',side_effect=lab.LabError('foreign overlay')):
            with self.assertRaisesRegex(RecipeBlocked,'foreign overlay'):
                self.ctx.call('recording.capabilities',cleanup=True)
        for method in ('settings.patch','history.delete','recording.prepare'):
            with self.subTest(method=method):
                with self.assertRaisesRegex(RecipeBlocked,'limited to recording'):
                    self.ctx.call(method,cleanup=True)
                with self.assertRaisesRegex(RecipeBlocked,'limited to recording'):
                    self.ctx.cli(method,'{}',cleanup=True)
        self.target.cli.assert_not_called()


class StillStarting(unittest.TestCase):
    """put.gd refuses with "initializing" until it has read its saved credentials; nothing has begun then."""
    def ask(self, recipe, *answers, method='upload.files'):
        clock=[100.0]
        target=FakeTarget();self.asked=[]
        def cli(*args,timeout=60):
            self.asked.append(args[0]);clock[0]+=1
            code=answers[min(len(self.asked),len(answers))-1]
            reply={'ok':True,'result':{'done':1}} if code is None else {'ok':False,'error':{'code':code}}
            return {'returncode':0,'stdout':json.dumps(reply),'stderr':''}
        target.cli=cli
        ctx=DriverContext(target,dict(desktop='mint-cinnamon-x11',host='boat',placement='guest',package='deb',destination='local'),
                          load_profile('mint-cinnamon-x11'),'/tmp',self.enterContext(tempfile.TemporaryDirectory()))
        with patch('tools.lab.surface_driver.context.time.monotonic',lambda:clock[0]), \
             patch('tools.lab.surface_driver.context.time.sleep',lambda seconds:clock.__setitem__(0,clock[0]+seconds)):
            function=lambda ctx:None
            function.__module__,function.__name__=recipe.split('.')
            ctx.begin(Recipe((),function,timeout=300))
            try:
                return ctx.call(method),ctx.notes
            except DriverFailed as error:
                return str(error),ctx.notes

    def test_a_request_is_made_again_until_putgd_has_started(self):
        result,notes=self.ask('albums.blocking','initializing','initializing',None)
        self.assertEqual((result,len(self.asked)),({'done':1},3))
        self.assertEqual(notes,['put.gd was still starting: it took upload.files 4.0 s after it was first asked'])
        result,notes=self.ask('albums.blocking',*['initializing']*20,None)
        self.assertRegex(notes[0],'unusually long')

    def test_it_ends_after_a_minute_and_says_so(self):
        result,_=self.ask('albums.blocking','initializing')
        self.assertRegex(result,'^resident upload.files: initializing; put.gd had not finished starting 6[01] s')

    def test_no_other_refusal_and_no_tier_1_recipe_is_asked_twice(self):
        for recipe,code in (('albums.blocking','editor_starting'),('albums.blocking','busy'),('outcomes.upload','initializing')):
            result,notes=self.ask(recipe,code,None)
            self.assertEqual((result,len(self.asked),notes),('resident upload.files: '+code,1,[]),(recipe,code))

    def test_two_pictures_are_never_opened_within_one_second(self):
        """put.gd names a picture by the second it was opened in, and a check finds a picture by its name."""
        clock,opened=[1000.2],[]
        target=FakeTarget()
        def cli(*args,timeout=60):
            if args[0]=='editor.open':opened.append(round(clock[0],3))
            clock[0]+=.125
            return {'returncode':0,'stdout':json.dumps({'ok':True,'result':{}}),'stderr':''}
        target.cli=cli
        ctx=DriverContext(target,dict(desktop='mint-cinnamon-x11',host='boat',placement='guest',package='deb',destination='local'),
                          load_profile('mint-cinnamon-x11'),'/tmp',self.enterContext(tempfile.TemporaryDirectory()))
        with patch('tools.lab.surface_driver.context.time.monotonic',lambda:clock[0]), \
             patch('tools.lab.surface_driver.context.time.sleep',lambda seconds:clock.__setitem__(0,clock[0]+seconds)):
            ctx.begin(None)
            def save():
                for method in ('editor.open','editor.submit','operation.inspect'):ctx.call(method)
            save();save()               # the second picture waits until a second after put.gd's answer to the first
            clock[0]+=5
            save()                      # and this one, long after, for nothing
        self.assertEqual(opened,[1000.2,1001.375,1006.75])

    def test_a_history_io_is_noted_with_sqlites_own_code(self):
        """put.gd's answer doesn't say why its database failed, and the private log is gone after the run."""
        from tools.lab.surface_driver.context import DATABASE_CODES
        said=lambda code:json.dumps({'time':'2026-12-23T07:00:0%d.000Z'%(code%10),'message':'The History database reported an error',
                                     'fields':{'sqliteCode':str(code),'sqliteError':'words that stay on the target'}})
        with tempfile.TemporaryDirectory() as state:
            logs=Path(state)/'putgd/logs';logs.mkdir(parents=True)
            (logs/'putgd-1.jsonl').write_text('\n'.join((said(5),'not json','[]','{"message":"another"}',said(261)))+'\n')
            read=subprocess.run([sys.executable,'-c',DATABASE_CODES],env={**os.environ,'XDG_STATE_HOME':state},capture_output=True,text=True,check=True)
        self.assertEqual(json.loads(read.stdout),[['2026-12-23T07:00:01.000Z',261],['2026-12-23T07:00:05.000Z',5]])
        for answer,words in (({'returncode':0,'stdout':read.stdout},'2026-12-23T07:00:01.000Z 261, 2026-12-23T07:00:05.000Z 5'),
                             ({'returncode':0,'stdout':'[]'},'nothing in the log'),({'returncode':1,'stdout':''},'not read, exit 1'),
                             (RecipeBlocked('gone'),'not read, RecipeBlocked')):
            with patch.object(DriverContext,'shell',side_effect=[answer]):
                result,notes=self.ask('albums.one_private_item','history_io',method='operation.inspect')
            self.assertEqual((result,notes),('resident operation.inspect: history_io',['SQLite reported (time, code): '+words]))
        with patch.object(DriverContext,'shell',side_effect=[Stopped('its time is over')]):
            self.assertEqual(self.ask('albums.one_private_item','history_io',method='operation.inspect'),
                             ('its time is over',["put.gd answered history_io; the check was over before SQLite's code was read"]))


class FirstCapture(unittest.TestCase):
    """The font list is there before put.gd starts, and a slow start of put.gd stays visible in the check's notes."""
    def start(self, fonts=0):
        """Target.start up to put.gd's first answer, on a clock of its own: the list takes 6 s, put.gd 2 s."""
        clock,ran=[100.0],[]
        target=Target.__new__(Target)
        target.__dict__.update(root='/tmp/sd-fonts',app_executable='putgd',buffer_witness=None,first_start={})
        def execute(script,timeout=60):
            ran.append(script)
            clock[0]+=6 if 'fc-list' in script else .5
            return {'returncode':fonts if 'fc-list' in script else 0,'stdout':'','stderr':''}
        def cli(method):
            clock[0]+=1.5
            return {'returncode':0,'stdout':json.dumps({'ok':True,'result':{}}),'stderr':''}
        target.execute,target.cli,target.preflight,target.preserve_clipboard=execute,cli,Mock(),Mock()
        with patch('tools.lab.surface_driver.target.time.monotonic',lambda:clock[0]), patch('tools.lab.surface_driver.appimage.prepare'):
            target.start()
        return target.first_start,ran

    def test_the_list_is_built_once_and_before_putgd_starts(self):
        times,ran=self.start()
        self.assertEqual(times,{'fonts':6.0,'app':2.0})        # the list's time is never counted as put.gd's
        at=lambda word:[i for i,script in enumerate(ran) if word in script]
        self.assertEqual(len(at('fc-list')),1)
        self.assertLess(at('fc-list')[0],at('nohup')[0])

    def test_a_desktop_without_the_tool_still_starts(self):
        self.assertEqual(self.start(fonts=127)[0],{'fonts':None,'app':2.0})

    def notes(self, *answers, times, method='scroll.prepare', by='call'):
        """ANSWERS: the seconds each takes, and the error's code or None."""
        clock,left=[100.0],list(answers)
        target=FakeTarget();target.first_start=times
        def reply(*args,timeout=60):
            seconds,code=left.pop(0);clock[0]+=seconds
            if code=='gone':raise RecipeBlocked('target session command unavailable')
            return {'returncode':0,'stdout':json.dumps({'ok':False,'error':{'code':code}} if code else {'ok':True,'result':{}}),'stderr':''}
        target.cli=target.execute=reply
        ctx=DriverContext(target,dict(desktop='mint-cinnamon-x11',host='boat',placement='guest',package='deb',destination='local'),
                          load_profile('mint-cinnamon-x11'),'/tmp',self.enterContext(tempfile.TemporaryDirectory()))
        function=lambda ctx:None
        function.__module__,function.__name__='albums','blocking'
        ctx.begin(Recipe((),function,timeout=300))
        ctx._captured=['a picture']         # what the checks of the selectors keep there is theirs
        with patch('tools.lab.surface_driver.context.time.monotonic',lambda:clock[0]), \
             patch('tools.lab.surface_driver.context.time.sleep',lambda seconds:clock.__setitem__(0,clock[0]+seconds)):
            ctx._deadline=clock[0]+300
            while left:
                try:
                    getattr(ctx,by)(method)
                except (DriverFailed,RecipeBlocked):
                    pass
        return [note for note in ctx.notes if 'first capture' in note]

    LIST='the font list was built before that, in 6.2 s'

    def test_the_first_capture_says_how_long_it_took_and_no_later_one(self):
        for by,method in (('call','scroll.prepare'),('call','recording.prepare'),('cli','scroll.prepare'),('mcp','prepare_scroll_capture')):
            with self.subTest(by=by,method=method):
                self.assertEqual(self.notes((1.3,None),(.4,None),times={'fonts':6.2,'app':2.1},by=by,method=method),
                                 ['first capture of this run: '+method+' was ready after 1.3 s'+(' (the start of the MCP client is part of that)' if by=='mcp' else '')+
                                  '; put.gd itself started in 2.1 s; '+self.LIST])

    def test_a_first_capture_that_fails_says_so_too(self):
        for code in ('scroll_helper_failed','gone'):
            self.assertEqual(self.notes((10.5,code),times={'fonts':None}),
                             ['first capture of this run: scroll.prepare failed after 10.5 s; put.gd itself started in an unknown time; '
                              'the font list could not be built before that'])

    def test_only_an_answer_that_says_so_was_ready(self):
        for reply,how in (({'ok':True},'was ready'),({'ok':False,'error':{'code':'busy'}},'failed'),({'content':[],'isError':True},'failed'),
                          ({'content':[{'type':'text','text':'{}'}],'isError':False},'answered'),({},'failed'),([],'failed')):
            self.assertEqual(DriverContext._how(reply),how,reply)

    def test_a_refusal_while_putgd_starts_is_no_capture_yet(self):
        self.assertEqual(self.notes((.2,'initializing'),(1.3,None),times={'fonts':6.2,'app':2.1}),
                         ['first capture of this run: scroll.prepare was ready after 1.3 s; put.gd itself started in 2.1 s; '+self.LIST])

    def test_other_requests_are_not_the_first_capture(self):
        self.assertEqual(self.notes((1,None),times={},method='scroll.capabilities'),[])


class CleanupShellBounds(unittest.TestCase):
    """Validator B2, N1 and N3 on #680: the cleanup hook's own boundaries."""
    env=dict(desktop='mint-cinnamon-x11',host='boat',placement='guest',package='deb',destination='local')

    def context(self,target):
        return DriverContext(target,self.env,load_profile('mint-cinnamon-x11'),'/tmp','/tmp')

    def test_physical_cleanup_rechecks_the_lock_before_every_command(self):
        # A heartbeat seconds old must not stand in for a lease since lost.
        sent=[]
        def ssh(run,script,timeout=None):
            if 'SD_LOCK' in script:
                sent.append('lock')
                return json.dumps({'ok':True,'state':'released'})
            sent.append('command')
            return '{}' if 'session_environment' in script else json.dumps({'returncode':0,'stdout':'','stderr':''})
        target=Target.__new__(Target)
        target.physical=SimpleNamespace(ssh=ssh,config={'profile':{'name':'mint-cinnamon-x11'}})
        target.run,target.root,target.bin_dir=Path('/tmp/sd-test-run'),'/tmp/sd-test',None
        target._lock=('k72','session-1')
        target._last_heartbeat=time.clock_gettime(time.CLOCK_BOOTTIME)
        target._lock_valid_until=target._last_heartbeat+1800
        with self.assertRaisesRegex(RecipeBlocked,'no longer held'):
            self.context(target).shell('restore',timeout=180,cleanup=True)
        self.assertEqual(sent,['lock'])


class StartedBeforeInput(unittest.TestCase):
    """albums.shared_each_way, Ubuntu Budgie, 2026-12-31: Share album was clicked while put.gd still read its saved credentials. It
    refused, and the check waited 45 seconds for a link."""
    def setUp(self):
        self.path=Path(self.enterContext(tempfile.TemporaryDirectory()))
        target=FakeTarget();target.socket,target.root='/r/s','/r'
        self.ctx=DriverContext(target,dict(desktop='mint-cinnamon-x11',host='boat',placement='guest',package='deb',destination='local'),
                               load_profile('mint-cinnamon-x11'),self.path,self.path)
        self.clock,self.asked,self.sent,self.answers,self.runs=[100.0],[],[],[],True
        def cli(*args,timeout=60):
            self.asked.append(args[0]);self.clock[0]+=.1
            if args[0]!='upload.files':
                return {'returncode':0,'stdout':'{"ok":true,"result":{}}','stderr':''}
            self.assertEqual(self.sent,[])      # the question comes before the input
            code=self.answers.pop(0) if len(self.answers)>1 else self.answers[0]
            details={'errorLogId':'e1'} if code=='files_rejected' else {}
            return {'returncode':0,'stdout':json.dumps({'ok':False,'error':{'code':code,'details':details}}),'stderr':''}
        target.cli=cli
        self.ctx.shell=lambda script,**_:{'returncode':0 if self.runs else 1,'stdout':'','stderr':''}
        target.key=lambda *_:self.sent.append('key')
        target.pointer=lambda *_,**__:self.sent.append('pointer')
        self.ctx.shell_failure=lambda **_:None
        self.ctx._probe=lambda name,query:{'ok':True}
        self.ctx.geometry=lambda role:{'x':0,'y':0,'width':100,'height':80,'pid':7,'window_id':'10'}
        self.ctx._dimensions=lambda head=0:(200,200)
        self.enterContext(patch('tools.lab.surface_driver.context.time.monotonic',lambda:self.clock[0]))
        self.enterContext(patch('tools.lab.surface_driver.context.time.sleep',lambda seconds:self.clock.__setitem__(0,self.clock[0]+seconds)))
        self.begin()

    def begin(self):
        function=lambda ctx:None
        function.__module__,function.__name__='albums','shared_each_way'
        self.ctx.begin(Recipe((),function,timeout=300))
        self.ctx._current_window='album'
        self.asked.clear();self.sent.clear()

    def test_the_first_input_waits_until_putgd_takes_uploads_and_leaves_no_trace(self):
        self.answers=['initializing']*9+['files_rejected']
        self.ctx.keys('Tab')
        self.assertEqual((self.asked,self.sent),(['upload.files']*10+['errors.clear'],['key']))
        self.assertRegex(self.ctx.notes[0],'^put.gd was still starting: the first input waited 2.[0-9] s for it$')
        self.ctx.keys('Tab','Return')           # asked once only
        self.assertEqual((len(self.asked),len(self.sent)),(11,3))

    def test_it_is_asked_again_after_each_start(self):
        self.answers=['files_rejected']
        for again in (lambda:None,lambda:self.ctx.call('ui.quit'),lambda:self.ctx.call('update.restart'),lambda:self.ctx.app_restarts(),self.begin):
            again();self.asked.clear();self.sent.clear()
            self.ctx.keys('Tab')
            self.assertEqual(self.asked,['upload.files','errors.clear'])
        self.assertEqual(self.ctx.notes,[])     # it answered at once: nothing worth a remark

    def test_a_start_that_never_ends_is_no_verdict_about_the_check(self):
        self.answers=['initializing']
        with self.assertRaisesRegex(RecipeBlocked,'had not finished starting 6[01] s after'):
            self.ctx.keys('Tab')
        self.assertEqual(self.sent,[])

    def test_a_putgd_that_a_check_holds_still_is_not_waited_for(self):
        self.ctx.target.cli=Mock(side_effect=RecipeBlocked('resident command timed out'))
        self.ctx.keys('Tab','Tab')
        self.assertEqual((self.sent,self.ctx.target.cli.call_count),(['key','key'],1))
        self.assertIn('did not say whether it has started',self.ctx.notes[0])

    def test_a_lost_desktop_is_no_putgd_that_stands_still(self):
        self.ctx.target.cli=Mock(side_effect=GuestUnreachable('gone'))
        with self.assertRaises(GuestUnreachable):
            self.ctx.keys('Tab')
        self.assertEqual(self.sent,[])

    def test_a_putgd_without_a_database_holds_nothing_up(self):
        cli=self.ctx.target.cli
        self.ctx.target.cli=lambda *args,timeout=60:self.fail('waited too long') if timeout>10 else cli(*args) if args[0]!='errors.clear' else (_ for _ in ()).throw(RecipeBlocked('no answer'))
        self.answers=['files_rejected']
        self.ctx.keys('Tab')
        self.assertEqual(self.sent,['key'])
        self.assertIn('stays in the Error log: no answer',self.ctx.notes[0])

    def test_a_key_that_a_check_sends_without_the_driver_waits_too(self):
        target=Target.__new__(Target)
        target._require_released_modifiers=Mock(side_effect=AssertionError('the key came first'))
        target.before_key=Mock(side_effect=RecipeBlocked('still starting'))
        with self.assertRaisesRegex(RecipeBlocked,'still starting'):
            Target.key(target,['a'])
        self.assertEqual(self.ctx.target.before_key,self.ctx._app_started)

    def test_the_lock_is_proved_between_the_wait_and_the_key(self):
        order=[]
        target=Target.__new__(Target)
        target.before_key=lambda:order.append('wait')
        target._verify_endpoints=lambda:order.append('endpoints')
        target.heartbeat=lambda force=False:order.append('lock')
        target._require_released_modifiers=Mock(side_effect=OSError)
        with self.assertRaisesRegex(RecipeBlocked,'^key desktop transport unavailable'):
            Target.key(target,['a'])
        self.assertEqual(order,['wait','endpoints','lock'])

    def test_nothing_is_waited_for_in_a_clean_up_or_while_a_key_is_down(self):
        self.answers=['initializing']
        for way in 'clean-up','held':
            self.begin()
            with self.subTest(way=way):
                if way=='held':
                    self.ctx._held_codes=['shift']
                    self.ctx._app_started()
                    self.ctx._held_codes=[]
                else:
                    with critical():
                        self.ctx._app_started()
                self.assertEqual((self.asked,self.ctx._app_ready),([],False))     # the next input asks

    def test_an_answer_that_is_none_is_asked_for_once(self):
        self.ctx.target.cli=Mock(return_value={'returncode':1,'stdout':'no such command','stderr':''})
        self.ctx.keys('Tab','Tab')
        self.assertEqual((self.sent,self.ctx.target.cli.call_count),(['key','key'],1))
        self.assertIn('no readable answer',self.ctx.notes[0])

    def test_every_way_to_click_or_type_waits(self):
        # Nothing may be looked for before the wait either: it could move or go meanwhile.
        self.ctx.accessible=self.ctx.geometry=self.ctx._place_of=self.ctx.notifications=Mock(side_effect=AssertionError('looked too early'))
        self.ctx._current_window='album'
        def held():
            with self.ctx.held_keys('Shift'):
                pass
        ways=dict(click=lambda:self.ctx.click('text:Share album','album'),twice=lambda:self.ctx.double_click('text:Share album','album'),
                  twice_at=lambda:self.ctx.double_click_at(9,9),own=lambda:self.ctx.hover_accessible({'owned':True,'pid':7}),held=held,
                  leaves=lambda:self.ctx.drag((9,9),(19,19),leaves=True),notice=lambda:self.ctx.notification_action(1),keys=lambda:self.ctx.keys('Tab'),text=lambda:self.ctx.type_text('a'),at=lambda:self.ctx.click_at(9,9),hover=lambda:self.ctx.hover(9,9),
                  scroll=lambda:self.ctx.scroll(9,9,1),drag=lambda:self.ctx.drag((9,9),(19,19)),focus=lambda:self.ctx.focus('album'),
                  tray=lambda:self.ctx.click_accessible({'application':'panel'}),drawn=lambda:self.ctx.click_drawn(9,9,0,lambda image:True),
                  key=lambda:self.ctx.key_drawn('Tab',0,lambda image:True),dragged=lambda:self.ctx.drag_drawn((9,9),(19,19),0,lambda image:True))
        self.ctx.target.capture_image=lambda head:None
        self.ctx.target.events=lambda *_:None
        self.answers=['initializing']
        self.enterContext(patch('tools.lab.surface_driver.context.STARTING_SECONDS',1))
        for name,act in ways.items():
            self.begin()
            with self.subTest(way=name),self.assertRaisesRegex(RecipeBlocked,'had not finished starting'):
                act()
            self.assertEqual(self.sent,[])
        self.begin()
        self.ctx.geometry=lambda role:{'x':0,'y':0,'width':100,'height':80,'pid':7,'window_id':'10'}
        self.ctx.focus('album',looks_only=True)     # a look waits for nothing
        self.assertEqual(self.asked,[])

    def test_a_check_can_act_while_putgd_starts(self):
        """A keyring's question comes from put.gd's own start, and one check clicks in this moment on purpose."""
        self.answers=['initializing']
        with self.ctx.while_starting():
            self.ctx.keys('Tab')
        self.assertEqual((self.asked,self.sent),([],['key']))
        self.sent.clear()
        with self.assertRaises(RecipeBlocked):
            self.ctx.keys('Tab')

    def test_without_a_running_putgd_nothing_is_waited_for(self):
        self.runs,self.answers=False,['initializing','files_rejected']
        self.ctx.keys('Tab')
        self.assertEqual((self.asked,self.sent),([],['key']))
        self.runs=True;self.sent.clear()        # and once it runs, it is asked
        self.ctx.keys('Tab')
        self.assertEqual(self.asked,['upload.files','upload.files','errors.clear'])


class InputFoundations(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.path=Path(self.temp.name)
        self.ctx=DriverContext(FakeTarget(),dict(desktop='mint-cinnamon-x11',host='boat',placement='boat',package='deb',destination='local'),
                               load_profile('mint-cinnamon-x11'),self.path,self.path)
        self.g={'x':0,'y':0,'width':100,'height':80,'scale':1,'head':0,'pid':7,'window_id':'10'}
        self.ctx.geometry=lambda role:dict(self.g)
        self.ctx._dimensions=lambda head=0:(200,200)
        self.ctx._current_window='editor'

    def test_obstruction_stops_every_input_and_names_window(self):
        self.ctx._probe=lambda name,query:{'ok':False,'obscuring_window':'First launch Settings','active':'20'}
        sent=[]
        self.ctx.target.pointer=lambda *args,**kwargs:sent.append(args)
        self.ctx.target.key=lambda *args:sent.append(args)
        for action in (lambda:self.ctx.click_at(10,10), lambda:self.ctx.drag((10,10),(20,20)),
                       lambda:self.ctx.keys('T'),lambda:self.ctx.type_text('x'),
                       lambda:self.ctx.scroll(10,10,1),lambda:self.ctx.hover(10,10)):
            with self.assertRaisesRegex(RecipeFailed,'editor.*First launch Settings'):
                action()
        self.assertEqual(sent,[])

    def test_a_search_with_the_wheel_asks_for_the_target_again_with_every_tenth_notch(self):
        turned = lambda events: sum(e[0]['data']['down'] for e in events)
        for search, clicks, asked in ((False, 25, 26), (True, 25, 4), (True, -3, 2), (True, 10, 2), (True, 60, 7)):
            guards, events = [], []
            self.ctx._guard = lambda **query: guards.append(turned(events))
            self.ctx.target.pointer = lambda *args, **kwargs: None
            self.ctx.target.events = lambda sent, head: events.append(sent)
            with patch('tools.lab.surface_driver.context.time.sleep'):
                self.ctx.scroll(10, 10, clicks, search=search)
            self.assertEqual((turned(events), len(guards)), (abs(clicks), asked), (search, clicks))
            self.assertEqual(guards[-1], abs(clicks) if search else 24)     # a search looks once more after the last notch
            self.assertEqual({e[0]['data']['button'] for e in events}, {'wheel-up' if clicks > 0 else 'wheel-down'})
        # Something came over the window on the way: no more notches than that.
        def guard(**query):
            if turned(events) >= 10:
                raise RecipeFailed('obscured')
        events = []
        self.ctx._guard = guard
        self.ctx.target.events = lambda sent, head: events.append(sent)
        with patch('tools.lab.surface_driver.context.time.sleep'), self.assertRaisesRegex(RecipeFailed, 'obscured'):
            self.ctx.scroll(10, 10, 60, search=True)
        self.assertEqual(turned(events), 10)

    def test_a_physical_desktop_gets_the_wheel_as_before_also_in_a_search(self):
        did = []
        self.ctx.target.physical = object()
        self.ctx._guard = lambda **query: did.append('asked')
        self.ctx.target.scroll_vnc = lambda *args: did.append(args)
        for search in (False, True):
            self.ctx.scroll(10, 10, -3, search=search)
        self.assertEqual(did, ['asked', (10, 10, -3)] * 2)

    def test_focus_is_rechecked_between_chords(self):
        probes=[];sent=[]
        def probe(name,query):
            probes.append(query)
            return {'ok':len(probes)==1,'obscuring_window':'Other client'}
        self.ctx._probe=probe;self.ctx.target.key=sent.append
        with self.assertRaisesRegex(RecipeFailed,'Other client'):
            self.ctx.keys('T','R')
        self.assertEqual(sent,[['t']])
        # One check per chord, then three more after clearing the screen.
        self.assertEqual(sum('geometry' in query for query in probes),5)

    def test_held_keys_release_on_exception(self):
        self.ctx._probe=lambda *a:{'ok':True}
        events=[];self.ctx.target.key_state=lambda *args:events.append(args)
        with self.assertRaisesRegex(RecipeFailed,'during drag'):
            with self.ctx.held_keys('Ctrl','Shift'):
                raise RecipeFailed('during drag')
        self.assertEqual(events,[(['ctrl','shift'],True),(['shift','ctrl'],False)])
        self.assertEqual(self.ctx._held_codes,[])

    def test_overlapping_held_key_chord_refuses_before_release(self):
        self.ctx._probe=lambda *a:{'ok':True}
        sent=[];self.ctx.target.key_state=lambda *args:sent.append(args)
        with self.ctx.held_keys('AltGr'):
            with self.assertRaisesRegex(RecipeBlocked,'held by held_keys'):
                self.ctx.keys('AltGr+E')
        self.assertEqual(sent,[(['alt_r'],True),(['alt_r'],False)])

    def test_drag_failure_releases_held_button(self):
        guards=[];events=[]
        def guard(**kwargs):
            guards.append(kwargs)
            if len(guards)>1:raise RecipeFailed('focus changed during drag')
        self.ctx._guard=guard;self.ctx.target.pointer=lambda *args,**kw:events.append(args)
        with self.assertRaisesRegex(RecipeFailed,'focus changed'):
            self.ctx.drag((10,10),(30,30))
        self.assertEqual(events[0][4],True)
        self.assertEqual(events[-1][4],False)

    def test_read_only_tray_inventory_is_private_and_hashes_pixmaps(self):
        from tools.lab.surface_driver import probe
        from types import SimpleNamespace
        props={'Id':'putgd','Title':'put.gd','Status':'Active','IconName':'putgd',
               'IconPixmap':[(1,1,[255,0,0,0])],'ToolTip':('',[],'put.gd','Idle'),'Menu':'/Menu'}
        class Interface:
            def Get(self,*a):return [':1.7/Item',':1.8/Item']
            def GetNameOwner(self,service):return service
            def GetConnectionUnixProcessID(self,service):return 7 if service==':1.7' else 8
            def GetAll(self,*a):return props
        fake=SimpleNamespace(SessionBus=lambda:SimpleNamespace(get_object=lambda *a:None),Interface=lambda *a:Interface())
        with patch.dict(sys.modules,dbus=fake),patch.object(probe,'owned',side_effect=lambda pid:pid==7),patch.object(probe,'notifier_process',return_value='owned-start'):
            rows=probe.tray({})
        self.assertEqual(len(rows),1);self.assertEqual(rows[0]['pid'],7)
        self.assertEqual(rows[0]['tooltip'],{'title':'put.gd','text':'Idle'})
        self.assertEqual(rows[0]['icon_pixmaps'][0]['bytes'],4)
        self.assertEqual(len(rows[0]['icon_pixmaps'][0]['sha256']),64)

    def test_uncertain_key_down_attempts_release_before_propagating(self):
        self.ctx._probe=lambda *a:{'ok':True}
        sent=[]
        def state(codes,down):
            sent.append((codes,down))
            if down:raise RecipeFailed('reply lost after dispatch')
        self.ctx.target.key_state=state
        with self.assertRaisesRegex(RecipeFailed,'reply lost'):
            with self.ctx.held_keys('Ctrl'):
                self.fail('acquisition did not complete')
        self.assertEqual(sent,[(['ctrl'],True),(['ctrl'],False)])
        self.assertEqual(self.ctx._held_codes,[])

    def test_unconfirmed_key_release_blocks_subsequent_input(self):
        def state(codes,down):
            if not down:raise RecipeBlocked('transport lost')
        self.ctx.target.key_state=state
        self.ctx._probe=lambda *a:{'ok':True}
        with self.assertRaisesRegex(RecipeBlocked,'transport lost'):
            with self.ctx.held_keys('Ctrl'):
                pass
        with self.assertRaisesRegex(RecipeBlocked,'release was not confirmed'):
            self.ctx.keys('T')

    def test_physical_held_keys_and_vnc_altgr_block_before_dispatch(self):
        target=Target.__new__(Target);target.physical=object();target.run=self.path
        target.heartbeat=lambda **kwargs:None
        sent=Mock();target.vnc=lambda:SimpleNamespace(key=sent)
        target.key(['compose']);sent.assert_called_once_with('menu')
        target.events=lambda *a:self.fail('physical held input must not dispatch')
        target.vnc=lambda:self.fail('unsupported VNC chord must not dispatch')
        with self.assertRaisesRegex(RecipeBlocked,'scoped cleanup'):
            target.key_state(['ctrl'],True)
        with self.assertRaisesRegex(RecipeBlocked,'AltGr requires'):
            target.key(['alt_r','e'])

    def test_matching_catalog_cannot_replace_missing_live_control_witness(self):
        self.ctx.profile['at_spi']['available']=False
        self.ctx.target.pointer=lambda *a,**kw:self.fail('static coordinates must not dispatch input')
        with self.assertRaisesRegex(RecipeBlocked,'live AT-SPI control geometry'):
            self.ctx.click('text:Save','editor')

    def test_live_controls_fail_closed_even_when_catalog_exists(self):
        inv={'width':100,'height':80,'controls':[{'name':'save','text':'Save','rect':[1,2,4,4]}]}
        (self.path/'editor.controls.json').write_text(json.dumps(inv));self.ctx.catalog=Catalog(self.path,{})
        def missing(*args):raise RecipeBlocked('hidden or disabled')
        self.ctx._probe=missing
        with self.assertRaisesRegex(RecipeBlocked,'hidden or disabled'):
            self.ctx.click('save','editor')

    def test_wayland_missing_compositor_witness_blocks(self):
        from tools.lab.surface_driver import probe
        with patch.dict('os.environ',{'XDG_SESSION_TYPE':'wayland'}):
            with self.assertRaisesRegex(RuntimeError,'compositor focus/stacking witness unavailable'):
                probe.foreground({'geometry':self.g})

    def test_wayland_shell_pick_requires_the_expected_compositor_node(self):
        from tools.lab.surface_driver import probe
        from types import SimpleNamespace
        node=SimpleNamespace(name='Synthetic notice',get_process_id=lambda:50,getRoleName=lambda:'label')
        component=SimpleNamespace(getAccessibleAtPoint=lambda *a:node,getExtents=lambda *a:[10,10,80,40])
        node.queryComponent=lambda:component
        window=SimpleNamespace(queryComponent=lambda:component)
        class App(list):
            def get_process_id(self):return 50
        fake=SimpleNamespace(DESKTOP_COORDS=0)
        query={'desktop_node':{'application':'gnome-shell','name':'Synthetic notice','role':'label','pid':50,'rect':[10,10,80,40]},
               'point':[40,30],'shell_application':'gnome-shell*'}
        with patch.dict(sys.modules,pyatspi=fake),patch.object(probe,'desktop_root',return_value=[App([window])]):
            self.assertTrue(probe.shell_hit(query)['ok'])
            query['desktop_node']['application']='other app'
            with self.assertRaisesRegex(RuntimeError,'profile compositor'):
                probe.shell_hit(query)

    def test_x11_active_and_stacking_reject_same_process_obscurer(self):
        from tools.lab.surface_driver import probe
        settings=dict(self.g,window_id='20',name='Settings')
        def run(*args):
            return '_NET_ACTIVE_WINDOW(WINDOW): window id # 0xa' if args[-1]=='_NET_ACTIVE_WINDOW' else '_NET_CLIENT_LIST_STACKING(WINDOW): window id # 0xa, 0x14'
        with patch.object(probe,'run',side_effect=run),patch.object(probe,'x11_windows',return_value=[dict(self.g,name='Editor'),settings]):
            result=probe.x11_foreground({'geometry':self.g})
        self.assertFalse(result['ok']);self.assertEqual(result['obscuring_window'],'Settings')

    def test_x11_the_shadow_of_a_panel_covers_no_window(self):
        from tools.lab.surface_driver import probe
        def front(window=(0, 0, 1920, 1044), panel=(0, 1039, 1920, 41), strut='0, 0, 0, 36, 0, 0, 0, 0, 0, 0, 0, 1919', kind='DOCK', screen='1920, 1080'):
            told = {'_NET_ACTIVE_WINDOW': '_NET_ACTIVE_WINDOW(WINDOW): window id # 0xa',
                    '_NET_CLIENT_LIST_STACKING': '_NET_CLIENT_LIST_STACKING(WINDOW): window id # 0xa, 0x14',
                    '_NET_DESKTOP_GEOMETRY': '_NET_DESKTOP_GEOMETRY(CARDINAL) = ' + screen,
                    '_NET_WM_STRUT_PARTIAL': '_NET_WM_WINDOW_TYPE(ATOM) = _NET_WM_WINDOW_TYPE_' + kind + '\n_NET_WM_STRUT_PARTIAL' +
                                             ('(CARDINAL) = ' + strut if strut else ':  not found.')}
            box = lambda values, **more: dict(zip(('x', 'y', 'width', 'height'), values), **more)
            window, panel = box(window, pid=7, window_id='10', name='Editor'), box(panel, pid=9, window_id='20', name='panel')
            with patch.object(probe, 'run', side_effect=lambda *args: told[args[-1]]), patch.object(probe, 'x11_windows', return_value=[window, panel]):
                return probe.x11_foreground({'geometry': window})['ok']
        self.assertTrue(front())                                # Budgie: the panel's window is five pixels taller than the strip it keeps free
        self.assertFalse(front(window=(0, 0, 1920, 1047)))      # the editor really reaches under the panel
        self.assertFalse(front(window=(0, 0, 1920, 1080)))
        self.assertFalse(front(strut=''))                       # a panel that keeps nothing free lies over the window
        self.assertFalse(front(strut='0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0'))
        self.assertFalse(front(kind='NORMAL'))                  # any other window
        self.assertFalse(front(panel=(0, 500, 1920, 580)))      # a panel that opened over half the editor
        # A hidden panel keeps one pixel free and slides out over the window.
        self.assertFalse(front(window=(0, 0, 1920, 1079), panel=(0, 1040, 1920, 40), strut='0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 1919'))
        # The other edges.
        self.assertTrue(front(window=(0, 36, 1920, 1044), panel=(0, 0, 1920, 41), strut='0, 0, 36, 0, 0, 0, 0, 0, 0, 1919, 0, 0'))
        self.assertFalse(front(window=(0, 34, 1920, 1046), panel=(0, 0, 1920, 41), strut='0, 0, 36, 0, 0, 0, 0, 0, 0, 1919, 0, 0'))
        self.assertTrue(front(window=(48, 0, 1872, 1080), panel=(0, 0, 53, 1080), strut='48, 0, 0, 0, 0, 1079, 0, 0, 0, 0, 0, 0'))
        self.assertFalse(front(window=(46, 0, 1874, 1080), panel=(0, 0, 53, 1080), strut='48, 0, 0, 0, 0, 1079, 0, 0, 0, 0, 0, 0'))
        self.assertTrue(front(window=(0, 0, 1872, 1080), panel=(1867, 0, 53, 1080), strut='0, 48, 0, 0, 0, 0, 0, 1079, 0, 0, 0, 0'))
        self.assertFalse(front(window=(0, 0, 1874, 1080), panel=(1867, 0, 53, 1080), strut='0, 48, 0, 0, 0, 0, 0, 1079, 0, 0, 0, 0'))
        # A smaller second monitor: its panel ends 360 pixels above the bottom of the whole screen, and only counts below that monitor.
        second = dict(panel=(1920, 679, 1280, 41), strut='0, 0, 0, 396, 0, 0, 0, 0, 0, 0, 1920, 3199', screen='3200, 1080')
        self.assertTrue(front(window=(1920, 0, 1280, 684), **second))
        self.assertFalse(front(window=(1920, 0, 1280, 687), **second))
        self.assertFalse(front(window=(1920, 0, 1280, 720), **second))

    def test_x11_inventory_retains_unmanaged_obscurer_without_pid(self):
        from tools.lab.surface_driver import probe
        from types import SimpleNamespace
        def run(*args):
            if args[0]=='xprop' and args[1]=='-root':return 'window id # 0x14'
            if args[1]=='getwindowpid':raise subprocess.CalledProcessError(1,args)
            if args[0]=='xwininfo':return '  Absolute upper-left X:  0\n  Absolute upper-left Y:  0\n  Width: 100\n  Height: 80\n  Override Redirect State: no\n'
            if args[1]=='getwindowname':return 'Other client without PID'
            return ''
        with patch.object(probe.subprocess,'run',return_value=SimpleNamespace(stdout='20',stderr='')),patch.object(probe,'run',side_effect=run):
            rows=probe.x11_windows({'owned':False})
        self.assertEqual(rows[0]['name'],'Other client without PID')
        self.assertIsNone(rows[0]['pid'])

    def test_accessibility_shape_text_filters_and_protected_text(self):
        from tools.lab.surface_driver import probe
        from types import SimpleNamespace
        class Node:
            def __init__(self,name,role,text='',children=()):
                self.name,self.role,self.text,self.children=name,role,text,children
                self.description='description'
            def getRoleName(self):return self.role
            def get_process_id(self):return 7
            def getAttributes(self):return ['id:field']
            def getState(self):return SimpleNamespace(contains=lambda value:value in ('visible','showing','enabled'))
            def queryComponent(self):return SimpleNamespace(getExtents=lambda coords:(1,2,30,40))
            def queryText(self):
                if self.role=='password text':raise AssertionError('protected text must not be read')
                return SimpleNamespace(characterCount=len(self.text),getText=lambda a,b:self.text[a:b])
            def queryAction(self):raise NotImplementedError
            def __iter__(self):return iter(self.children)
        field=Node('File name','text','/tmp/synthetic.png')
        secret=Node('Password','password text','must stay private')
        app=Node('putgd-ui','application',children=[Node('Open image','file chooser',children=[field,secret]),
                 Node('Edit image','filler',children=[Node('Image being edited','filler')])])
        fake=SimpleNamespace(DESKTOP_COORDS=0,**{'STATE_'+k.upper():k for k in ('visible','showing','enabled')})
        # On Wayland a query without a compositor gets no position (#2808).
        with patch.dict(os.environ,XDG_SESSION_TYPE='x11'),\
             patch.dict(sys.modules,pyatspi=fake),patch.object(probe,'owned',return_value=True),\
             patch.object(probe,'desktop_root',return_value=Node('desktop','desktop frame',children=[app])):
            rows=probe.accessible({'text':'/tmp/*.png','role':'text','owned':True})
            self.assertEqual(len(rows),1)
            row=rows[0]
            for key in ('name','role','text','states','rect','bounds','pid','application','window','accelerator','ancestors'):
                self.assertIn(key,row)
            self.assertEqual(row['window'],'Open image');self.assertEqual(row['rect'],[1,2,30,40])
            self.assertEqual(probe.accessible({'name':'Password'})[0]['text'],'')
            self.assertEqual(probe.accessible({'objectName':'missing'}),[])
            self.assertEqual(probe.accessible({'name':'Image being edited'})[0]['window'],'Edit image')
            with self.assertRaisesRegex(ValueError,'unknown accessibility'):
                probe.accessible({'typo':True})


class TargetSafety(unittest.TestCase):
    def test_container_picture_uses_the_login_socket_and_capture_deadline(self):
        env = {'WAYLAND_DISPLAY': '/run/user/1000/wayland-1'}
        with patch.object(desktop_lock, 'in_container', return_value=True), \
                patch('tools.lab.surface_driver.target.shutil.which', return_value='/bin/wayvnc'), \
                patch('tools.lab.record_run.session_environment', return_value=(env, 'budgie-panel')), \
                patch('subprocess.run', side_effect=subprocess.TimeoutExpired('grim', .5)) as capture:
            with self.assertRaises(TimeoutError):
                Target._read_display(self.target(), 0, .5)
        capture.assert_called_once_with(['grim', '-t', 'ppm', '-'], capture_output=True, env=env, timeout=.5)

    def setUp(self):
        endpoint_check=patch('tools.lab.surface_driver.run.verify_physical_endpoints')
        self.endpoint_check=endpoint_check.start()
        self.addCleanup(endpoint_check.stop)
        guest_check=patch('tools.lab.surface_driver.run.verify_guest_endpoint')
        self.guest_check=guest_check.start()
        self.addCleanup(guest_check.stop)

    def arguments(self, host='f44', placement='native', session='owned-session'):
        return SimpleNamespace(host=host, placement=placement, lock_session=session, boat_id='bx_test', boat_cli='/trusted/boat')

    def target(self, address='192.0.2.70', user='someone', port=22):
        return SimpleNamespace(physical=SimpleNamespace(config={'host':address,'user':user,'ssh_port':port}),
                               run=Path('/tmp/sd-guard'), require_lock=Mock(), _virtual_outputs=None)

    def test_every_host_placement_profile_and_lock_combination(self):
        # The declaration never exempts a builder, including boat/boat and boat/guest.
        from tools.lab.surface_driver.api import HOSTS, PLACEMENTS
        for host in HOSTS:
            for placement in PLACEMENTS:
                for profile in (*desktop_lock.HOSTS, 'unknown', 'guest', 'boat'):
                    for session in (None, 'owned-session'):
                        with self.subTest(host=host, placement=placement, profile=profile, lock=session):
                            address=desktop_lock.HOSTS[profile][0] if profile in desktop_lock.HOSTS else ('127.0.0.1' if profile=='boat' else 'unknown.example')
                            target = self.target(address)
                            target.physical.ssh=Mock(return_value='boot-id\n')
                            if profile=='guest':
                                target.physical=None
                            args=self.arguments(host,placement,session)
                            builder=profile in desktop_lock.HOSTS
                            allowed = (builder and host==profile and placement=='native' and session) or (profile=='guest' and placement!='native') or (profile=='boat' and host=='boat' and placement=='boat')
                            command=b'qemu-system-x86_64\0-qmp\0unix:/tmp/sd-guard/qmp.sock,server=on,wait=off\0'
                            reply=SimpleNamespace(stdout=json.dumps({'sandbox':{'id':'bx_test','hydrated':True}}))
                            proof=SimpleNamespace(stdout=json.dumps({'exitCode':0,'stdout':'boot-id\n'}))
                            with patch.object(lab,'verify_owned_guest',return_value={'pid':123}),patch.object(Path,'read_bytes',return_value=command),patch.object(Path,'read_text',return_value='boot-id\n'),patch('tools.lab.surface_driver.run.subprocess.run',side_effect=lambda command,**kwargs:reply if command[1]=='info' else proof):
                                if allowed:
                                    guard_target(args,target)
                                else:
                                    with self.assertRaises(RecipeBlocked):guard_target(args,target)
                            if builder and allowed:
                                target.require_lock.assert_called_once_with(profile,'owned-session')
                            else:
                                target.require_lock.assert_not_called()

    def test_all_builders_use_actual_endpoint_not_profile_name(self):
        for builder,(address,_) in desktop_lock.HOSTS.items():
            target=self.target(address)
            target.physical.config['name']='boat-sandbox'
            guard_target(self.arguments(builder),target)
            target.require_lock.assert_called_once_with(builder,'owned-session')
            for user,port in (('other',22),('someone',2222)):
                with self.assertRaises(RecipeBlocked):
                    guard_target(self.arguments(builder),self.target(address,user,port))

    def test_without_the_lab_settings_every_physical_profile_is_refused(self):
        unset={host:(None,label) for host,(_,label) in desktop_lock.HOSTS.items()}
        with patch.dict(desktop_lock.HOSTS,unset),patch.object(desktop_lock,'USER',''):
            for address,user in (('192.0.2.70','someone'),(None,''),('','')):
                target=self.target(address,user)
                with self.subTest(address=address),self.assertRaises(RecipeBlocked):guard_target(self.arguments(),target)
                target.require_lock.assert_not_called()
        with patch.object(desktop_lock,'USER',''),self.assertRaises(RecipeBlocked):
            guard_target(self.arguments(),self.target(user=''))

    def test_a_container_needs_no_lock_and_drives_only_its_own_desktop(self):
        def target(address='127.0.0.1', transport='local'):
            it = self.target(address)
            it.physical.config['transport'] = transport
            return it
        here = self.arguments('container', session=None)
        with self.assertRaises(RecipeBlocked):
            guard_target(here, target())                       # it only says that it is one
        with patch.object(desktop_lock, 'CONTAINER', Path(__file__)), patch('tools.lab.surface_driver.run.guard_physical_endpoints') as endpoints:
            mine = target()
            guard_target(here, mine)
            endpoints.assert_called_once_with(mine)
            mine.require_lock.assert_not_called()
            for other in (target('192.0.2.9'), target(transport='ssh'), target(desktop_lock.HOSTS['f44'][0])):
                with self.assertRaises(RecipeBlocked):
                    guard_target(here, other)

    def test_unknown_or_non_qemu_run_is_not_a_guest_exemption(self):
        target=self.target();target.physical=None
        for problem in (lab.LabError('physical state'),OSError('missing QEMU'),RuntimeError('symlink')):
            with patch.object(lab,'verify_owned_guest',side_effect=problem):
                with self.assertRaisesRegex(RecipeBlocked,'unverified input target'):
                    guard_target(self.arguments('boat','guest'),target)
        with patch.object(lab,'verify_owned_guest',return_value={'pid':123}),patch.object(Path,'read_bytes',return_value=b'qemu-system-x86_64\0-qmp\0unix:/another/qmp.sock,server=on,wait=off\0'):
            with self.assertRaisesRegex(RecipeBlocked,'unverified input target'):
                guard_target(self.arguments('boat','boat'),target)

    def test_boat_profile_needs_authenticated_sandbox_and_local_machine(self):
        target=self.target('127.0.0.1', 'user')
        target.physical.ssh=Mock(return_value='boot-id\n')
        args=self.arguments('boat','boat')
        for identity,hydrated,remote_boot,allowed in (
                ('bx_other',True,'boot-id',False),('bx_test',False,'boot-id',False),
                ('bx_test',True,'different',False),('bx_test',True,'boot-id',True)):
            target.physical.ssh.return_value=remote_boot
            reply=SimpleNamespace(stdout=json.dumps({'sandbox':{'id':identity,'hydrated':hydrated}}))
            proof=SimpleNamespace(stdout=json.dumps({'exitCode':0,'stdout':'boot-id\n'}))
            with patch('tools.lab.surface_driver.run.subprocess.run',side_effect=[reply,proof]),patch.object(Path,'read_text',return_value='boot-id\n'):
                if allowed:guard_target(args,target)
                else:
                    with self.assertRaises(RecipeBlocked):guard_target(args,target)
        # A supplied BOAT_ID and matching local SSH boot identity do not prove
        # that the runner is the authenticated sandbox.
        reply=SimpleNamespace(stdout=json.dumps({'sandbox':{'id':'bx_test','hydrated':True}}))
        for witness in ({'exitCode':0,'stdout':'other-boot'}, {'exitCode':1,'stdout':'boot-id'}):
            proof=SimpleNamespace(stdout=json.dumps(witness))
            with patch('tools.lab.surface_driver.run.subprocess.run',side_effect=[reply,proof]),patch.object(Path,'read_text',return_value='boot-id\n'):
                with self.assertRaises(RecipeBlocked):guard_target(args,target)
        with patch('tools.lab.surface_driver.run.subprocess.run',side_effect=FileNotFoundError):
            with self.assertRaises(RecipeBlocked):guard_target(args,target)
        for malformed in ('not-json', '[]', '{}', '{"sandbox":null}'):
            with patch('tools.lab.surface_driver.run.subprocess.run',return_value=SimpleNamespace(stdout=malformed)):
                with self.assertRaises(RecipeBlocked):guard_target(args,target)
        args.boat_id='--api-url=https://untrusted.invalid'
        with patch('tools.lab.surface_driver.run.subprocess.run') as command:
            with self.assertRaises(RecipeBlocked):guard_target(args,target)
            command.assert_not_called()
        args.boat_id='bx_test';target.physical.config['user']='-oProxyCommand=untrusted'
        with patch('tools.lab.surface_driver.run.subprocess.run') as command:
            with self.assertRaises(RecipeBlocked):guard_target(args,target)
            command.assert_not_called()

    def test_bypass_and_missing_native_lock_refuse_before_start_input_or_capture(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            for number,(host,placement,session,address) in enumerate((
                    ('boat','boat',None,'192.0.2.70'),('boat','guest',None,'192.0.2.70'),
                    ('f44','native',None,'192.0.2.70'),('f44','native','owned-session','unknown.example'),
                    ('f44','native','revoked-session','192.0.2.70'))):
                target=self.target(address)
                target.require_lock.side_effect=RecipeBlocked('lock is not held by this session')
                target.info={'id':'fake-target','profile':'cinnamon-x11'}
                target.root='/tmp/sd-fake';target.socket=target.root+'/runtime/putgd/session.sock'
                target.identity=Mock(return_value={'session_type':'x11'})
                target.key=Mock();target.screenshot=Mock();target.close=Mock(return_value=[])
                def unsafe_start():
                    target.key(['t'])
                    raise RecipeFailed('unlocked resident start was reached')
                target.start=Mock(side_effect=unsafe_start)
                args=['--desktop','mint-cinnamon-x11','--host',host,'--placement',placement,
                      '--host-profile',str(root/'pinned.json'),'--boat-id','bx_test','--package','deb',
                      '--destination','local','--recipes','core_demo','--catalog',str(root),'--build','abcdef012345',
                      '--out',str(root/str(number)),'--coverage',str(root/'coverage.json')]
                if session:args+=['--lock-session',session]
                with patch('tools.lab.surface_driver.run.Target',return_value=target),patch('tools.lab.surface_driver.run.resolve_boat_cli',return_value='/trusted/boat'):
                    self.assertEqual(main(args),2)
                for operation in (target.start,target.identity,target.key,target.screenshot):operation.assert_not_called()
                self.assertIn('blocked',json.loads((root/str(number)/'receipt.json').read_text())['environment'])

    def test_each_real_input_rechecks_lock_even_with_cached_lease(self):
        for method,arguments in (('key',(['t'],)),('pointer',(1,1,100,100)),('events',([],)),('scroll_vnc',(1,1,1))):
            target=Target.__new__(Target)
            target._lock=('f44','owned-session');target._last_heartbeat=100;target._lock_valid_until=1000
            target.run=Path('/tmp/sd-guard');target.info={};target._rfb=Mock()
            target.physical=SimpleNamespace(ssh=Mock(side_effect=[
                json.dumps({'ok':True,'state':'held','expiresInSeconds':30}),
                json.dumps({'ok':False,'state':'held','expiresInSeconds':29})]))
            with patch('tools.lab.surface_driver.target.time.clock_gettime',return_value=101),patch.object(lab,'input_events') as events,patch.object(lab,'key') as key,patch.object(lab,'pointer') as pointer:
                getattr(target,method)(*arguments)
                with self.assertRaises(RecipeBlocked):getattr(target,method)(*arguments)
                self.assertEqual(target.physical.ssh.call_count,2)
                # A wheel gesture consists of press plus deadline-safe release;
                # the rejected second gesture must dispatch neither packet.
                expected = 2 if method == 'scroll_vnc' else 1
                self.assertEqual(sum(m.call_count for m in (events,key,pointer,target._rfb.key,target._rfb.pointer_button,target._rfb.scroll)),expected)
                if method == 'scroll_vnc':
                    self.assertEqual(target._rfb.pointer_button.call_args_list,
                                     [call(1,1,'wheel-up',True),call(1,1,'wheel-up',False)])

    def test_unexpired_held_lock_required_at_start(self):
        for reply in ({'ok':True,'state':'expired','expiresInSeconds':0},
                      {'ok':True,'state':'held','expiresInSeconds':0},
                      {'ok':True,'state':'held'}, {'ok':False,'state':'held','expiresInSeconds':30},
                      {'ok':True,'state':'held','expiresInSeconds':float('nan')},
                      {'ok':True,'state':'held','expiresInSeconds':float('inf')},
                      {'ok':True,'state':'held','expiresInSeconds':'30'}):
            target=Target.__new__(Target)
            target.run=Path('/tmp/sd-guard')
            target.physical=SimpleNamespace(ssh=Mock(return_value=json.dumps(reply)))
            with self.assertRaises(RecipeBlocked):target.require_lock('f44','owned-session')

    def test_expiry_during_heartbeat_round_trip_blocks_input(self):
        private=tempfile.TemporaryDirectory();self.addCleanup(private.cleanup)
        target=Target.__new__(Target);target.run=Path(private.name);target._rfb=Mock()
        target._lock=('f44','owned-session')
        target.physical=SimpleNamespace(ssh=Mock(return_value=json.dumps({'ok':True,'state':'held','expiresInSeconds':2})))
        with patch('tools.lab.surface_driver.target.time.clock_gettime',side_effect=[100,102]):
            with self.assertRaises(RecipeBlocked):target.key(['t'])
        target._rfb.key.assert_not_called()

    def test_lock_is_rechecked_after_endpoint_proof_immediately_before_input(self):
        private=tempfile.TemporaryDirectory();self.addCleanup(private.cleanup)
        target=Target.__new__(Target);target.run=Path(private.name)
        target.physical=SimpleNamespace(config={'host':'192.0.2.70','user':'someone'})
        target.require_lock=Mock();target._rfb=Mock()
        guard_target(self.arguments(),target)
        order=[]
        self.endpoint_check.side_effect=lambda *args:order.append('endpoints')
        target.heartbeat=lambda **kwargs:order.append('lock')
        target._rfb.key.side_effect=lambda *args:order.append('input')
        target.key(['t'])
        self.assertEqual(order,['endpoints','lock','input'])

    def test_endpoint_rebinding_blocks_the_next_input(self):
        private=tempfile.TemporaryDirectory();self.addCleanup(private.cleanup)
        target=Target.__new__(Target);target.run=Path(private.name);target.info={}
        target.physical=SimpleNamespace(config={'host':'192.0.2.70','user':'someone'})
        target.heartbeat=Mock();target._rfb=Mock()
        guard_target(self.arguments(),target)
        self.endpoint_check.assert_called_once_with(target)
        self.endpoint_check.side_effect=[None,RecipeBlocked('endpoint changed')]
        target.key(['t'])
        with self.assertRaises(RecipeBlocked):target.key(['t'])
        target._rfb.key.assert_called_once_with('t')

    def test_native_host_input_still_works_under_a_held_lock(self):
        with tempfile.TemporaryDirectory() as td:
            target=Target.__new__(Target);target.run=Path(td)
            (target.run/'qmp.sock').touch()
            held=json.dumps({'ok':True,'state':'held','expiresInSeconds':30})
            target.physical=SimpleNamespace(ssh=Mock(side_effect=[held,held,
                json.dumps({'ok':True,'state':'expired','expiresInSeconds':0})]))
            target.require_lock('f44','owned-session')
            with patch.object(lab,'key') as key:
                target.key(['t'])
                key.assert_called_once_with(target.run,['t'])
                with self.assertRaises(RecipeBlocked):target.key(['t'])
                self.assertEqual(key.call_count,1)
            self.assertEqual(target.physical.ssh.call_count,3)


class EndpointSafety(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.run=Path(self.temp.name)
        self.path=self.run/'qmp.sock'
        self.assertLessEqual(len(str(self.path).encode('utf-8')),107)
        self.listener=socket.socket(socket.AF_UNIX)
        self.listener.bind(str(self.path));self.listener.listen()
        self.addCleanup(self.listener.close)
        self.target=SimpleNamespace(run=self.run,physical=SimpleNamespace(
            config={'host':'192.0.2.70','user':'someone','known_hosts':'/pins','vnc_port':5970},
            ssh=lambda run,command,timeout=None:'1000' if command=='id -u' else ('{"verified":true}' if 'SD_ENDPOINT' in command else 'boot-id')))
        self.argv=['ssh','-NT','-o','StrictHostKeyChecking=yes','-o','UserKnownHostsFile=/pins','-o','ExitOnForwardFailure=yes',
                   '-L','127.0.0.1:5970:127.0.0.1:5901',
                   '-L',str(self.path)+':/run/user/1000/putgd-lab-input.sock','someone@192.0.2.70']
        self.executable='ssh';self.owner=os.getuid();self.rows=True
        original_stat=Path.stat;original_read=Path.read_bytes;original_link=Path.readlink;original_text=Path.read_text
        def proc_stat(path,*args,**kwargs):
            return SimpleNamespace(st_uid=self.owner) if path==Path('/proc/123') else original_stat(path,*args,**kwargs)
        def proc_read(path):
            return '\0'.join(self.argv).encode() if path==Path('/proc/123/cmdline') else original_read(path)
        def proc_link(path):
            return Path('/usr/bin/'+self.executable) if path==Path('/proc/123/exe') else original_link(path)
        def proc_text(path,*args,**kwargs):
            return 'boot-id' if path==Path('/proc/sys/kernel/random/boot_id') else original_text(path,*args,**kwargs)
        def listeners(command,**kwargs):
            self.assertEqual(command[0],'ss')
            address='127.0.0.1:5970' if '-ltnp' in command else str(self.path)
            return SimpleNamespace(stdout='LISTEN 0 128 '+address+' * users:(("ssh",pid=123,fd=4))' if self.rows else '')
        for patcher in (patch.object(Path,'stat',proc_stat),patch.object(Path,'read_bytes',proc_read),
                        patch.object(Path,'readlink',proc_link),patch.object(Path,'read_text',proc_text),
                        patch('tools.lab.surface_driver.run.subprocess.run',side_effect=listeners)):
            patcher.start();self.addCleanup(patcher.stop)

    def test_both_pinned_forwarded_endpoints_are_accepted(self):
        verify_physical_endpoints(self.target)

    def test_mismatched_vnc_qmp_host_pins_and_remote_command_are_rejected(self):
        original=list(self.argv)
        for old,new in (('someone@192.0.2.70','someone@192.0.2.69'),
                        ('127.0.0.1:5970:127.0.0.1:5901','127.0.0.1:5970:127.0.0.1:5900'),
                        (str(self.path)+':/run/user/1000/putgd-lab-input.sock',str(self.path)+':/another/qmp.sock'),
                        ('UserKnownHostsFile=/pins','UserKnownHostsFile=/other-pins')):
            self.argv=[new if value==old else value for value in original]
            with self.subTest(replaced=old):
                with self.assertRaisesRegex(RecipeBlocked,'endpoint binding'):verify_physical_endpoints(self.target)
        self.argv=original+['remote-command','someone@192.0.2.70']
        with self.assertRaises(RecipeBlocked):verify_physical_endpoints(self.target)

    def test_shadowed_pins_ports_and_forwarding_options_are_rejected(self):
        original=list(self.argv)
        for extra in (['-o','StrictHostKeyChecking=no'],['-o','UserKnownHostsFile /other'],['-o','ExitOnForwardFailure=no'],
                      ['-p','2222','-p','22'],['-o','Port=2222'],['-o','LocalForward=5970 127.0.0.1:5900'],
                      ['-L','127.0.0.1:5970:127.0.0.1:5900'],
                      ['-L',str(self.path)+':/another/qmp.sock'],
                      ['-R','127.0.0.1:5901:192.0.2.69:5900'],['-F','other-config']):
            self.argv=[original[0],*extra,*original[1:]]
            with self.subTest(options=extra):
                with self.assertRaises(RecipeBlocked):verify_physical_endpoints(self.target)

    def test_forwarded_service_must_be_native_on_the_authenticated_host(self):
        for reply in ('{"verified":false}', 'null', 'not-json'):
            self.target.physical.ssh=lambda run,command,timeout=None:'1000' if command=='id -u' else reply
            with self.subTest(reply=reply):
                with self.assertRaises(RecipeBlocked):verify_physical_endpoints(self.target)

    def test_native_service_proof_rejects_ssh_and_wrong_input_socket(self):
        with self.assertRaises(ValueError):native_endpoint('vnc','127.0.0.1:5970')
        self.executable='w0vncserver'
        self.assertTrue(native_endpoint('vnc','127.0.0.1:5970'))
        self.executable='python3.12';self.argv=['python3','/lab/host_input.py','serve','--socket',str(self.path)]
        self.assertTrue(native_endpoint('input',str(self.path)))
        self.argv[-1]=str(self.path)+'-other'
        with self.assertRaises(ValueError):native_endpoint('input',str(self.path))

    def test_unknown_or_unowned_listener_is_rejected(self):
        self.rows=False
        with self.assertRaises(RecipeBlocked):verify_physical_endpoints(self.target)
        self.rows=True;self.owner=os.getuid()+1
        with self.assertRaises(RecipeBlocked):verify_physical_endpoints(self.target)
        self.owner=os.getuid();self.executable='socat'
        with self.assertRaises(RecipeBlocked):verify_physical_endpoints(self.target)

    def test_regular_file_or_indirect_input_socket_is_rejected(self):
        self.path.unlink();self.path.write_text('not a socket')
        with self.assertRaises(RecipeBlocked):verify_physical_endpoints(self.target)
        self.path.unlink();self.path.symlink_to(self.run/'another.sock')
        with self.assertRaises(RecipeBlocked):verify_physical_endpoints(self.target)

    def test_a_profile_without_a_host_is_rejected_when_no_address_is_known(self):
        self.path.unlink();self.executable='w0vncserver'
        self.target.physical.config['host']=None
        with patch.dict(desktop_lock.HOSTS,f44=(None,'Fedora')),self.assertRaises(RecipeBlocked):verify_physical_endpoints(self.target)

    def test_direct_native_vnc_requires_the_same_authenticated_machine(self):
        self.path.unlink();self.executable='w0vncserver'
        verify_physical_endpoints(self.target)
        self.target.physical.ssh=lambda *args,**_:'another-boot'
        with self.assertRaises(RecipeBlocked):verify_physical_endpoints(self.target)

    def test_direct_host_input_requires_its_exact_socket(self):
        # The native VNC and Python input listeners have separate PIDs in a
        # real session; select their executable/argv per ss query here.
        socket_argument=str(self.path)
        def listeners(command,**kwargs):
            if '-ltnp' in command:
                self.executable='w0vncserver'
                address='127.0.0.1:5970'
            else:
                self.executable='python3.12';address=str(self.path)
                self.argv=['python3','/lab/host_input.py','serve','--socket',socket_argument]
            return SimpleNamespace(stdout='LISTEN 0 128 '+address+' * users:(("server",pid=123,fd=4))')
        with patch('tools.lab.surface_driver.run.subprocess.run',side_effect=listeners):
            verify_physical_endpoints(self.target)
            socket_argument=str(self.path)+'-other'
            with self.assertRaises(RecipeBlocked):verify_physical_endpoints(self.target)

    def test_unverifiable_endpoints_block_main_before_resident_or_capture(self):
        self.target.info={'id':'fake','profile':'cinnamon-x11'}
        self.target.root='/tmp/sd-fake';self.target.socket='/tmp/sd-fake/runtime/putgd/session.sock'
        self.target.require_lock=Mock();self.target.start=Mock();self.target.identity=Mock()
        self.target.screenshot=Mock();self.target.close=Mock(return_value=[])
        self.argv[-1]='someone@192.0.2.69'
        args=['--desktop','mint-cinnamon-x11','--host','f44','--placement','native','--lock-session','owned',
              '--host-profile','pinned.json','--package','deb','--destination','local','--recipes','core_demo',
              '--catalog',str(self.run),'--build','abcdef012345','--out',str(self.run/'result'),
              '--coverage',str(self.run/'coverage.json')]
        with patch('tools.lab.surface_driver.run.Target',return_value=self.target),patch('tools.lab.surface_driver.run.resolve_boat_cli',return_value='/trusted/boat'):
            self.assertEqual(main(args),2)
        self.target.require_lock.assert_called_once_with('f44','owned')
        for operation in (self.target.start,self.target.identity,self.target.screenshot):operation.assert_not_called()


def session_environment(timeout=None):
    """In place of record_run's, which looks for a desktop's shell. The ssh route sends a function's source, so this is one."""
    shell = Path(os.environ['SD_TEST_SHELL']).read_text().split()
    if not shell:
        raise RunError('no desktop session process')
    return {'HOME': os.environ['HOME'], 'PATH': os.environ['PATH'], 'XDG_RUNTIME_DIR': shell[0], 'DISPLAY': shell[1]}, 'cinnamon'


class CommandsOnThisMachine(unittest.TestCase):
    """With the "local" transport the driver runs a command itself. Whatever happens, a check is told what the ssh route tells it."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.shell = self.folder / 'shell'
        self.shell.write_text('/run/user/7 :7')
        self.enterContext(patch.dict(os.environ, SD_TEST_SHELL=str(self.shell)))
        self.enterContext(patch('tools.lab.record_run.session_environment', session_environment))
        cli = self.folder / 'putgd-cli'
        cli.write_text('#!/bin/sh\necho "$@"\ncat\necho wrong >&2\nexit 4\n')
        cli.chmod(0o700)
        self.here, self.ssh = self.target(), self.target()
        self.ssh.physical.endpoint = 'elsewhere'    # the same machine, by the route for another one

    def target(self):
        from tools.lab.physical_host import PhysicalHost
        target = Target.__new__(Target)
        target.physical = PhysicalHost({'transport': 'local', 'host': '127.0.0.1', 'run': str(self.folder),
                                        'profile': {'name': 'mint-cinnamon-x11'}})
        target.run, target.root, target.bin_dir, target._lock = self.folder, str(self.folder / 'root'), str(self.folder), None
        target.socket = str(self.folder / 'session.sock')
        return target

    def both(self, ask):
        """What ASK gives, which both routes must agree on: a reply, or the kind and words of an error."""
        def answer(target):
            try:
                return ask(target)
            except Exception as error:
                return type(error).__name__, str(error)
        reply = answer(self.here)
        self.assertEqual(reply, answer(self.ssh))
        return reply

    def test_status_and_both_outputs_come_back_apart(self):
        self.assertEqual(self.both(lambda t: t.execute('echo said; echo wrong >&2; exit 3')),
                         {'returncode': 3, 'stdout': 'said\n', 'stderr': 'wrong\n'})
        self.assertEqual(self.both(lambda t: t.execute('kill -9 $$'))['returncode'], -9)
        self.assertEqual(self.both(lambda t: t.execute('false; echo "$UNSET on"'))['stdout'], ' on\n')    # not under the prefix's set -eu

    def test_every_command_goes_to_the_session_that_is_there_now(self):
        def ask():
            return self.both(lambda t: t.execute('echo $DISPLAY $PIPEWIRE_RUNTIME_DIR $XDG_RUNTIME_DIR $(umask)'))['stdout'].split()
        private = self.here.root + '/runtime'
        self.assertEqual(ask(), [':7', '/run/user/7', private, '0077'])
        self.shell.write_text('/run/user/8 :8')     # a new login
        self.assertEqual(ask(), [':8', '/run/user/8', private, '0077'])
        self.assertEqual(self.both(lambda t: t.session('echo $DISPLAY $XDG_RUNTIME_DIR')), ':8 /run/user/8\n')

    def test_a_restarted_resident_gets_the_next_command(self):
        reply = '#!/bin/sh\necho %s\n'
        for resident in ('first', 'second'):
            (self.folder / 'putgd-cli').write_text(reply % resident)
            self.assertEqual(self.both(lambda t: t.cli('capabilities'))['stdout'], resident + '\n')

    def test_parameters_reach_the_cli_on_stdin_only(self):
        calls = []
        def ask(target):
            with patch('subprocess.run', side_effect=subprocess.run) as run:
                try:
                    return target.cli('share.inspect', '{"link": "$HOME `id` \u00e9 secret"}')
                finally:
                    calls.append([call.args for call in run.call_args_list])
        reply = self.both(ask)
        self.assertEqual([len(each) for each in calls], [1, 2])     # here the command alone, there the session's environment first
        self.assertEqual(reply, {'returncode': 4, 'stderr': 'wrong\n', 'stdout': '--socket %s --params-stdin share.inspect\n'
                                 '{"link": "$HOME `id` \u00e9 secret"}' % self.here.socket})
        self.assertNotIn('secret', repr(calls))

    def test_a_command_that_hangs_ends_at_its_time_limit(self):
        for ask in (lambda t: t.execute('exec sleep 60', timeout=1), lambda t: t.cli('capabilities', timeout=1)):
            took = []
            def timed(target):
                began = time.monotonic()
                try:
                    return ask(target)
                finally:
                    took.append(time.monotonic() - began)
            (self.folder / 'putgd-cli').write_text('#!/bin/sh\nexec sleep 60\n')
            self.assertEqual(self.both(timed), ('RecipeBlocked', 'target session command unavailable: LabError exit 1'))
            for seconds in took:
                self.assertTrue(1 <= seconds < 6, took)

    def test_output_that_is_no_text_is_refused(self):
        self.assertEqual(self.both(lambda t: t.execute("printf '\\377'")),
                         ('RecipeBlocked', 'target session command unavailable: LabError exit 1'))

    def test_a_session_that_does_not_answer_in_time_runs_nothing(self):
        with patch('tools.lab.record_run.session_environment', side_effect=subprocess.TimeoutExpired('systemctl', 3)) as asked, \
                patch('subprocess.run') as run:
            with self.assertRaisesRegex(RecipeBlocked, 'target session command unavailable: LabError exit 1'):
                self.here.execute('true', timeout=3)
            with self.assertRaises(lab.LabError):
                self.here.session('true', timeout=3)
        self.assertEqual(asked.call_args_list, [call(3), call(3)])
        run.assert_not_called()

    def test_no_session_runs_nothing(self):
        self.shell.write_text('')       # signed out
        ran = self.folder / 'ran'
        self.assertEqual(self.both(lambda t: t.execute('touch ' + str(ran))),
                         ('RecipeBlocked', 'target session command unavailable: LabError exit 1'))
        self.assertFalse(ran.exists())
        for target in (self.here, self.ssh):
            with self.assertRaises(lab.LabError):
                target.session('touch ' + str(ran))
        self.assertFalse(ran.exists())

    def test_a_lost_lock_stops_the_command(self):
        for ask in (lambda t: t.execute('true'), lambda t: t.cli('capabilities')):
            for target in (self.here, self.ssh):
                target.heartbeat = Mock(side_effect=RecipeBlocked('no longer held'))
            with patch('subprocess.run') as run:
                self.assertEqual(self.both(ask), ('RecipeBlocked', 'no longer held'))
            run.assert_not_called()
            self.here.heartbeat.assert_called_with(force=True)


class ProbeInterpreter(unittest.TestCase):
    """Each reading is a process of its own, split off from a starter that has never looked at the desktop."""
    SOURCE = 'import os, sys\nWALK_SECONDS = 7.5\ndef accessible(query):\n    return [os.getpid(), sys.argv, WALK_SECONDS]\n'
    # Reads who serves a socket, and does its best to be answered from before: it keeps its connection, as probe.py does.
    KEEPING = """
import os, socket
kept = {}
def who(query):
    os.environ['SD_TEST_SEEN'] = os.environ.get('SD_TEST_SEEN', '') + 'x'
    if 'line' not in kept:
        kept['line'] = socket.socket(socket.AF_UNIX)
        kept['line'].connect(query['path'])
        kept['says'] = kept['line'].recv(99).decode()
    return [kept['says'], os.getpid(), os.environ['SD_TEST_SEEN']]
accessible = tray = who
"""

    def server(self, source=None, **limits):
        from tools.lab.surface_driver.target import PROBE_SERVER, probe_limits
        process = subprocess.Popen([sys.executable, '-c', 'SOURCE=%r\nHELPER_DIGESTS={}\nLIMITS=%r\n%s' % (
                                    source or self.SOURCE, {**probe_limits(), **limits}, PROBE_SERVER)],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.process = process
        def close():
            process.stdin.close(); process.wait(10); process.stdout.close()
        self.addCleanup(close)
        def ask(probe='accessible', fails=False, **query):
            process.stdin.write(json.dumps({'probe': probe, 'query': query}) + '\n'); process.stdin.flush()
            reply = json.loads(process.stdout.readline())
            self.assertEqual(reply['ok'], not fails, reply)
            return reply['error' if fails else 'result']
        children = lambda of=process.pid: [int(pid) for pid in Path('/proc/%d/task/%d/children' % (of, of)).read_text().split()]
        return ask, children

    def serve(self, path, says):
        """A program that tells everyone who connects what it is called, until it is killed."""
        program = subprocess.Popen([sys.executable, '-c', 'import socket, sys\ns = socket.socket(socket.AF_UNIX)\ns.bind(sys.argv[1])\n'
                                    's.listen()\nprint(flush=True)\nheld = []\nwhile True:\n    held.append(s.accept()[0])\n'
                                    '    held[-1].send(sys.argv[2].encode())', path, says], stdout=subprocess.PIPE)
        self.addCleanup(lambda: (program.kill(), program.wait(), program.stdout.close()))
        program.stdout.readline()
        return program

    def test_each_reading_is_a_new_process(self):
        ask, children = self.server()
        pids = [ask()[0] for _ in range(3)]
        starter, = children()
        self.assertEqual(len({*pids, starter}), 4)
        self.assertEqual((children(), children(starter)), ([starter], []))

    def test_a_program_replaced_between_two_readings_is_read_anew(self):
        with tempfile.TemporaryDirectory() as folder:
            path = folder + '/s'
            ask, _ = self.server(self.KEEPING)
            first = self.serve(path, 'first')
            (says, pid, seen), kept = ask(path=path), ask('tray', path=path)
            self.assertEqual((says, seen, kept[0]), ('first', 'x', 'first'))
            first.kill(); first.wait()
            self.assertIn('ConnectionRefused', ask(fails=True, path=path))      # gone, and nothing answers in its place
            os.unlink(path)
            self.serve(path, 'second')
            again = ask(path=path)
            self.assertEqual((again[0], again[2]), ('second', 'x'))
            self.assertNotEqual(again[1], pid)
            # The same code in a process that stays is answered from before: so this check can fail.
            self.assertEqual(ask('tray', path=path)[0], 'first')

    def test_a_starter_that_holds_a_connection_or_a_thread_splits_nothing_off(self):
        # A library that opens something as it is loaded.
        with tempfile.TemporaryDirectory() as folder:
            for name in ('libffi.so.8', 'other'):
                Path(folder, name).touch()
            for opens, each in (('held.append(socket.socket())', '-'), ('held.append(os.eventfd(0))', '-'), ('held.append(open("%s/other"))' % folder, '-'),
                                ('threading.Thread(target=time.sleep, args=(60,), daemon=True).start()', '-'),
                                ('held.append(open("%s/libffi.so.8"))' % folder, '-c'), ('import ctypes', '-c')):     # ctypes' own library is neither
                with self.subTest(opens=opens):
                    ask, children = self.server(self.SOURCE + 'import socket, threading, time\nheld = []\ndef load_libraries():\n    ' + opens + '\n')
                    starter = next(iter(children()), None) if each == '-' else None
                    self.assertEqual([ask()[1], ask()[1]], [[each], [each]])      # '-': an interpreter each
                    if starter:
                        self.until(lambda: self.ended(starter))     # no longer of use

    def test_a_lost_starter_fails_one_reading_and_is_not_missed(self):
        ask, children = self.server()
        self.assertEqual(ask()[1], ['-c'])
        os.kill(children()[0], signal.SIGKILL)
        self.assertIn('lost its starter', ask(fails=True))
        self.assertEqual(ask()[1], ['-'])

    def test_a_starter_that_dies_during_a_reading_is_not_asked_again(self):
        ask, _ = self.server('import os, signal, sys\ndef accessible(query):\n    if query: os.kill(os.getppid(), signal.SIGKILL)\n    return sys.argv\n')
        self.assertEqual(ask(), ['-c'])
        self.assertIn('lost its starter', ask(fails=True, die=True))
        self.assertEqual(ask(), ['-'])

    def test_a_closed_channel_ends_the_reading_too(self):
        source = 'import os, time\ndef accessible(query):\n    open(query["pid"], "w").write(str(os.getpid()))\n    time.sleep(60)\n'
        with tempfile.TemporaryDirectory() as folder:
            pid = Path(folder, 'pid')
            _, children = self.server(source)
            server = self.process
            server.stdin.write(json.dumps({'probe': 'accessible', 'query': {'pid': str(pid)}}) + '\n'); server.stdin.flush()
            self.until(lambda: pid.exists() and pid.read_text())
            reading, (starter,) = int(pid.read_text()), children()
            server.kill()
            for pid in (reading, starter):
                self.until(lambda: self.ended(pid))

    def ended(self, pid):
        try:
            return Path('/proc/%d/stat' % pid).read_text().rsplit(') ', 1)[1][0] == 'Z'
        except OSError:
            return True

    def until(self, ready):
        for _ in range(100):
            if ready():
                return
            time.sleep(.05)
        self.fail('not in 5 s')

    def test_a_reading_that_hangs_or_dies_ends_alone(self):
        ask, children = self.server('import os, time\ndef accessible(query):\n    if query.get("die"): os._exit(3)\n'
                                    '    if query.get("hang"): time.sleep(60)\n    return os.getpid()\n', dump=.3, kill=1)
        began = time.monotonic()
        self.assertRegex(ask(fails=True, hang=True), r'timed out in accessible:\d+')
        self.assertTrue(1 <= time.monotonic() - began < 5)
        self.assertIn('exited unsuccessfully', ask(fails=True, die=True))
        self.assertGreater(ask(), 0)
        self.assertEqual(children(children()[0]), [])

    def test_only_the_map_suite_gives_a_walk_more_time(self):
        from tools.lab.surface_driver.target import probe_limits
        with patch.dict(os.environ):
            os.environ.pop('PUTGD_PROBE_WALK_SECONDS', None)
            self.assertEqual(probe_limits(), {'walk': 7.5, 'dump': 11, 'kill': 12, 'reply': 15})
            self.assertEqual(self.server()[0]()[2], 7.5)
            os.environ['PUTGD_PROBE_WALK_SECONDS'] = '25'
            self.assertEqual(probe_limits(), {'walk': 25, 'dump': 28.5, 'kill': 29.5, 'reply': 32.5})
            self.assertEqual(self.server()[0]()[2], 25)

    def test_knows_every_probe_that_the_driver_asks_for(self):
        from tools.lab.surface_driver import probe, target
        known = ast.literal_eval(re.search(r'^functions = (\{.*?\})', target.PROBE_SERVER, re.S | re.M)[1])
        asked = {name for path in Path(target.__file__).parent.rglob('*.py') for name in re.findall(r"\._probe\('(\w+)'", path.read_text())}
        self.assertIn('live_controls', asked)
        self.assertEqual(asked - set(known), set())
        self.assertEqual([name for name in (*known.values(), 'load_libraries') if not callable(getattr(probe, name, None))], [])


if __name__=='__main__':unittest.main()
