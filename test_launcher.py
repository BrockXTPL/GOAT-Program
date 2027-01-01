"""Private GUI event tests, with isolated settings and mocked paste. No access to the real clipboard."""
from pathlib import Path
import tkinter as tk
from unittest.mock import Mock,patch
import unittest,time,tempfile,subprocess
import gc
import launcher
from solders.keypair import Keypair
from keeper import Policy
from markets import Market,TOKEN22,CREATOR

class LaunchUI(unittest.TestCase):
    def setUp(self):
        self.addCleanup(self.dispose_gui)
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root=tk.Tk()
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        self.w=w=launcher.Window(self.root,Path(folder.name))
        self.addCleanup(lambda:self.root.after_cancel(self.w.timer))
        self.p=p=Policy(Keypair().pubkey(),Keypair().pubkey(),Keypair().pubkey(),Market(Keypair().pubkey(),TOKEN22))
        self.ca=str(p.market.mint)
        self.conf={'program':str(p.program),'keeper':str(p.keeper),'fee_key':'dummy','live':True}
        w.settings=self.conf
        w.worker=Mock()
        self.clip=Mock(return_value=self.ca)
        self.root.clipboard_get=self.clip
    def dispose_gui(self):
        # Tk objects must be collected on the thread that created them, before
        # a subsequent test allocates objects on a simulated RPC worker.
        self.w=None
        self.clip=None
        self.root=None
        gc.collect()
    def enable(self):
        self.w.receive('prepared',dict(armed=True,message='Ready'))
    def test_disarmed_never_reads_clipboard(self):
        self.w.paste()
        self.clip.assert_not_called()
        self.w.worker.assert_not_called()
    def test_invalid_allows_retry(self):
        self.enable()
        for value in ('https://example.invalid',str(CREATOR),'',self.conf['program'],self.conf['keeper'],'x'*88,'[]'):
            self.clip.return_value=value
            self.w.paste()
            self.assertEqual(self.w.mode,'armed')
            self.w.worker.assert_not_called()
    def test_expired_arm(self):
        self.enable()
        self.w.deadline=time.monotonic()-1
        self.w.paste()
        self.w.worker.assert_not_called()
        self.assertEqual(self.w.mode,'idle')
    def test_single_paste_dispatch_and_double_event(self):
        self.root.attributes('-alpha',0.0)
        self.root.deiconify()
        self.root.update()
        self.enable()
        self.w.box.event_generate('<<Paste>>')
        self.w.box.event_generate('<<Paste>>')
        self.assertEqual(self.w.mint.get(),self.ca)
        self.assertEqual(self.w.mode,'running')
        self.w.worker.assert_called_once()
        with patch.object(launcher.engine,'run') as run:
            self.w.worker.call_args.args[0]()
            run.assert_called_once()
            self.assertEqual(run.call_args.args[1],self.ca)
        self.assertNotIn(str(self.p.vault),self.w.vault.get())
        self.w.receive('registered',dict(policy=self.p.public()))
        self.assertEqual(self.w.vault.get(),str(self.p.vault))
        self.w.halt()
        self.assertTrue(self.w.stop.is_set())
    def watch_ready(self):
        self.w.reset()
        self.w.set_mode('priming')
        self.w.receive('watch_ready',dict(session=self.w.stop,deadline=time.monotonic()+900,floor=90))
        self.assertEqual(self.w.mode,'watching')
        return dict(session=self.w.stop,match=(self.ca,'proof',91))
    def test_watch_cannot_paste_or_dispatch_twice(self):
        match=self.watch_ready()
        self.w.paste()
        self.clip.assert_not_called()
        self.w.receive('watch_match',match)
        self.w.receive('watch_match',match)
        self.w.worker.assert_called_once()
        self.assertEqual(self.w.mode,'running')
        self.assertEqual(self.w.settings['creation_signature'],'proof')
        self.assertEqual(self.w.settings['watch_floor'],90)
        self.assertEqual(self.w.mint.get(),self.ca)
    def test_watch_ignores_late_previous_session(self):
        old=self.watch_ready()
        self.w.halt()
        self.watch_ready()
        self.w.receive('watch_match',old)
        self.w.receive('watch_end',dict(session=old['session'],message='failure'))
        self.w.worker.assert_not_called()
        self.assertEqual(self.w.mode,'watching')
    def test_watch_timeout_and_old_slot(self):
        match=self.watch_ready()
        self.w.deadline=time.monotonic()-1
        self.w.receive('watch_match',match)
        self.assertEqual(self.w.mode,'idle')
        match=self.watch_ready()
        self.w.receive('watch_match',dict(match,match=(self.ca,'proof',90)))
        self.assertEqual(self.w.mode,'idle')
        self.w.worker.assert_not_called()
    def test_button_to_actual_simulated_burn(self):
        import test_watch
        case=test_watch.WatchTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        case.add(slot=3,mint=Keypair())
        case.add(slot=10)
        def pulse():
            if case.d.status()['highest']==4 and not case.d.ledger()[2] and not case.d.status()['paid']:
                case.b.t.curve(25000)
                case.d.fund()
            return case.d.status()['paid']==4
        stop=test_watch.sim.SimulatedStop(case.b,pulse,200)
        def reset():
            self.w.stop=stop
        self.w.reset=reset
        self.w.worker=lambda fn:fn()
        with patch.object(launcher,'load_settings',return_value={}),patch.object(launcher,'configure',return_value=case.case.settings),patch.object(launcher.watch,'checkpoint',return_value=9):
            self.w.auto.invoke()
            self.root.after_cancel(self.w.timer)
            self.w.drain()
        self.clip.assert_not_called()
        self.assertEqual(self.w.mint.get(),str(case.d.mint),self.w.status.get())
        self.assertEqual(self.w.policy.vault,case.d.vault)
        self.assertEqual([row['opcode'] for row in case.b.trace],[0,1,1,2])
        case.d.check(4,600)
    def test_mismatch_hides_destination(self):
        self.enable()
        self.w.paste()
        self.w.settings['keeper']=str(CREATOR)
        self.w.receive('registered',dict(policy=self.p.public()))
        self.assertTrue(self.w.stop.is_set())
        self.assertNotIn(str(self.p.vault),self.w.vault.get())
    def test_no_site_publication_by_default(self):
        self.enable()
        self.w.paste()
        self.w.worker.reset_mock()
        self.w.receive('registered',dict(policy=self.p.public()))
        self.w.worker.assert_not_called()
    def test_publication_isolated(self):
        def validate(args,**kwargs):
            self.assertIn('--prod',args)
            d=Path(kwargs['cwd'])
            self.assertFalse(any(f.name in ['engine.py','keeper.py','launcher.py','verified-policy.json','settings.json'] for f in d.rglob('*')))
            self.assertNotIn('GOAT_RPC',kwargs['env'])
            self.assertIn(self.ca,(d/'bound_policy.py').read_text())
            self.assertEqual(kwargs['env']['VERCEL_PROJECT_ID'],'prj_LOCAL')
            return subprocess.CompletedProcess(args,0)
        with patch('shutil.which',return_value='mock'),patch.dict('os.environ',{'GOAT_RPC':'test'}),patch('subprocess.run',side_effect=validate):
            launcher.publish(self.p.public(),'prj_LOCAL','team_LOCAL')
    def test_missing_setup_stays_disarmed(self):
        self.w.prepare(True)
        self.w.worker.assert_not_called()
        self.assertEqual(self.w.mode,'idle')
    def test_paste_through_compiled_contract(self):
        import test_rehearsal as sim
        case=sim.Rehearsal()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.root.attributes('-alpha',0.0)
        self.root.deiconify()
        self.root.update()
        self.clip.return_value=str(case.d.mint)
        self.w.settings=case.settings
        def pulse():
            if case.d.status()['highest']==4 and case.d.ledger()[2]==0 and not case.d.status()['paid']:
                case.b.t.curve(25000)
                case.d.fund()
            return case.d.status()['paid']==4
        self.w.stop=sim.SimulatedStop(case.b,pulse,200)
        self.w.worker=lambda fn:fn()
        self.enable()
        self.w.box.event_generate('<<Paste>>')
        self.w.box.event_generate('<<Paste>>')
        self.root.after_cancel(self.w.timer)
        self.w.drain()
        self.assertEqual(self.w.policy.vault,case.d.vault)
        self.assertEqual([row['opcode'] for row in case.b.trace],[0,1,1,2])
        case.d.check(4,600)
if __name__=='__main__':unittest.main(verbosity=2)
