"""Reserve notifications, dashboard checks and Vercel handoff. No live actions."""
import unittest,time,threading
from unittest.mock import Mock,patch
import launcher,notices,test_launcher

class UI(unittest.TestCase):
    setUp=test_launcher.LaunchUI.setUp
    dispose_gui=test_launcher.LaunchUI.dispose_gui
    def start(self,linked=False):
        w=self.w
        w.set_mode('running');w.mint.set(self.ca)
        w.notify=Mock()
        if linked:w.settings.update(project='prj_TEST',team='team_TEST',site='https://sample.vercel.app')
        w.receive('launch_verified',dict(mint=self.ca,slot=100))
        w.receive('registered',dict(policy=self.p.public()))
    def receipt(self,n,burn=0):
        self.w.receive('funding',dict(received=n*10**12,balance=(n-burn)*10**12,burned=burn*10**12,
            remaining=max(0,500-n)*10**12,full=n>=500,vault=str(self.p.vault),mint=self.ca))
    def test_dedup_and_confirmations(self):
        self.start()
        self.w.receive('launch_verified',dict(mint=self.ca,slot=101))
        self.receipt(0);self.receipt(100);self.receipt(500,60);self.receipt(500,60)
        self.assertEqual([x.args[0] for x in self.w.notify.call_args_list],
                         ['GOAT launch verified','Partial reserve confirmed','Reserve confirmed'])
        self.assertIn('60,000,000',self.w.notify.call_args.args[1])
        self.assertEqual(self.w.web_state.get(),'Site not linked')
        self.w.worker.assert_not_called()
    def test_wrong_vault_no_notice(self):
        self.start()
        self.w.receive('funding',dict(mint=self.ca,vault='wrong'))
        self.assertTrue(self.w.stop.is_set())
        self.w.notify.assert_called_once()
    def test_slow_site_receipt_during_build(self):
        self.start(True)
        self.receipt(500)
        self.w.worker.assert_called_once()
        self.root.after_cancel(self.w.timer)
        with patch('notices.get_status',return_value={}),patch('launcher.publish') as deploy,patch('notices.verify_site',return_value=True) as verify:
            self.w.worker.call_args.args[0]()
            self.w.drain()
            self.assertEqual(self.w.worker.call_count,2)
            self.root.after_cancel(self.w.timer)
            self.w.worker.call_args.args[0]()
            self.w.drain()
            deploy.assert_called_once_with(self.p.public(),'prj_TEST','team_TEST')
            self.assertEqual([c.args[2] for c in verify.call_args_list],[False,True])
            self.assertIn('Site funded',self.w.web_state.get())
    def test_failed_deploy_never_announces_live_or_stops_keeper(self):
        self.start(True)
        with patch('notices.get_status',return_value={}),patch('launcher.publish',side_effect=RuntimeError()):
            self.w.worker.call_args.args[0]()
            self.root.after_cancel(self.w.timer);self.w.drain()
        self.assertEqual(self.w.web_state.get(),'Site unverified')
        self.assertFalse(self.w.stop.is_set())
    def test_public_site_rejects_stale_lookalike_and_missing_funds(self):
        p=self.p.public()
        d=dict(mode='live',policy=p,mint=self.ca,vault=p['vault'],paid=0,highest=4,balance=0,slot=100,time=int(time.time()),active=False,reserve_status='unfunded')
        self.assertTrue(notices.consistent(d,p,False))
        self.assertFalse(notices.consistent(d,p,True))
        d.update(balance=500_000_000,reserve_status='funded')
        self.assertTrue(notices.consistent(d,p,True))
        for change in [dict(policy=dict(p,keeper='other')),dict(mint='other'),dict(vault='other'),dict(mode='demo'),dict(time=d['time']-100),dict(balance=0)]:
            self.assertFalse(notices.consistent(dict(d,**change),p,True))
    def test_verification_cancellable_and_origin_restricted(self):
        stop=threading.Event();stop.set()
        with patch('notices.get_status') as read:
            self.assertFalse(notices.verify_site('x',{},False,stop))
            read.assert_not_called()
        for url in ['http://x.vercel.app','https://x.vercel.app@fake.com','http://localhost:8000','https://x.vercel.app/test']:
            with self.assertRaises(ValueError):notices.origin(url)

