"""Offline watch mode. Disposable signers, a simulated RPC and the production program in LiteSVM."""
import base64,threading,time,unittest
from unittest.mock import patch,Mock
from solders.keypair import Keypair
from client import Instruction,Transaction,Pubkey,acct
from markets import Market,TOKEN22,PUMP,GENESIS
import engine,keeper,watch,test_rehearsal as sim


class WatchTests(unittest.TestCase):
    def setUp(self):
        case=self.case=sim.Rehearsal()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.b,self.d=case.b,case.d
        self.rpc=engine.RPC('https://offline.invalid')
        self.stop=threading.Event()
        self.detector=watch.Detector(9)
        self.rows=[]
        self.txs={}
        self.fetched=[]
        original=self.b.call
        def transport(rpc,method,*params):
            if method=='getSignaturesForAddress':
                self.assertEqual(params[0],str(self.d.payer))
                self.assertEqual(params[1]['commitment'],'finalized')
                return self.rows[:params[1]['limit']]
            if method=='getTransaction':
                self.fetched.append(params[0])
                return self.txs[params[0]]
            return original(method,*params)
        ctx=patch.object(engine._RPC,'call',new=transport)
        ctx.start()
        self.addCleanup(ctx.stop)

    def add(self,slot=10,name=b'The Burning Goat',symbol=b'GOAT',signer=None,mint=None,
            program=PUMP,creator=None,mayhem=0):
        payer=signer or self.b.n.payer
        mint=mint or self.d.mint_key
        m=Market(mint.pubkey(),TOKEN22)
        keys=[acct(Pubkey.new_unique()) for _ in range(16)]
        keys[0],keys[2]=acct(m.mint,True,True),acct(m.curve,True)
        keys[5],keys[7]=acct(payer.pubkey(),True,True),acct(TOKEN22)
        data=watch.CREATE+b''.join(len(x).to_bytes(4,'little')+x for x in (name,symbol,b'https://example.invalid'))
        data+=bytes(creator or self.d.payer)+bytes([mayhem,0])
        ix=Instruction(program,data,keys)
        tx=Transaction.new_signed_with_payer([ix],payer.pubkey(),[payer,mint],self.b.n.hash())
        sig=str(tx.signatures[0])
        self.rows.insert(0,dict(signature=sig,slot=slot,err=None,confirmationStatus='finalized'))
        self.txs[sig]=dict(slot=slot,meta=dict(err=None),transaction=[base64.b64encode(bytes(tx)).decode(),'base64'])
        return sig

    def scan(self):
        return self.detector.scan(self.rpc,self.stop)

    def test_prior_identical_goat_and_unfinalized_at_arm_are_excluded(self):
        for n in range(1,10):self.add(n,mint=Keypair())
        self.assertIsNone(self.scan())
        self.assertEqual(self.fetched,[])
        sig=self.add()
        self.assertEqual(self.scan(),(str(self.d.mint),sig,10))
        self.assertEqual(self.fetched,[sig])

    def test_wrong_signer_asset_issuer_program_and_similar_names(self):
        for kwargs in (dict(signer=Keypair()),dict(creator=Keypair().pubkey()),
                       dict(program=Pubkey.new_unique()),dict(mayhem=1),
                       dict(name=b'The Burning Goat '),dict(symbol=b'$GOAT'),
                       dict(name=b'Other'),dict(symbol=b'goat')):
            self.add(**kwargs)
        self.assertIsNone(self.scan())
        self.assertFalse(self.b.trace)

    def test_failed_and_nonfinalized(self):
        self.add()
        self.rows[0]['err']={'InstructionError':1}
        self.add()
        self.rows[0]['confirmationStatus']='confirmed'
        self.assertIsNone(self.scan())
        self.assertFalse(self.fetched)

    def test_index_delay_is_retried(self):
        sig=self.add()
        actual=self.txs[sig]
        self.txs[sig]=None
        with self.assertRaises(RuntimeError):self.scan()
        self.txs[sig]=actual
        self.assertEqual(self.scan()[1],sig)

    def test_no_partial_history(self):
        for i in range(2):self.add(slot=10+i)
        with patch.object(watch,'LIMIT',2),self.assertRaisesRegex(ValueError,'overflow'):self.scan()

    def test_mismatched_slot_stops(self):
        sig=self.add()
        self.txs[sig]['slot']=9
        with self.assertRaisesRegex(ValueError,'slot'):self.scan()

    def test_corrupted_signature_stops(self):
        sig=self.add()
        tx=self.txs[sig]['transaction']
        raw=bytearray(base64.b64decode(tx[0]));raw[65]^=1
        tx[0]=base64.b64encode(raw).decode()
        with self.assertRaises(Exception):self.scan()
        self.assertFalse(self.b.trace)

    def test_mismatch_with_sealed_metadata_is_rejected(self):
        self.add()
        raw=self.b.n.read(self.d.mint).replace(b'The Burning Goat',b'The Burning Boat')
        self.b.t.install(self.d.mint,TOKEN22,raw)
        with self.assertRaisesRegex(ValueError,'name/symbol'):self.scan()

    def test_multiple_eligible_mints_stop_instead_of_guessing(self):
        self.add()
        other=Keypair()
        self.add(slot=11,mint=other)
        target=Market(other.pubkey(),TOKEN22)
        self.b.t.install(target.mint,TOKEN22,self.b.n.read(self.d.mint).replace(bytes(self.d.mint),bytes(target.mint)))
        self.b.t.install(target.curve,PUMP,self.b.n.read(self.b.t.m.curve))
        with self.assertRaisesRegex(ValueError,'Multiple new'):self.scan()
        self.assertFalse(self.b.trace)

    def test_scan_rechecks_newer_rows(self):
        self.add()
        with patch.object(self.detector,'history',side_effect=[self.detector.history(self.rpc),{}]):
            with self.assertRaisesRegex(RuntimeError,'changed'):self.scan()

    def test_late_result_after_stop_or_timeout_is_ignored(self):
        for cancel in (True,False):
            stop=threading.Event()
            if cancel:stop.set()
            with self.assertRaises(engine.Stopped):
                watch.watch(self.case.settings,9,time.monotonic()+(20 if cancel else -1),stop,Mock())
        self.assertFalse(self.b.trace)

    def test_hand_off_rechecks_floor_before_signing(self):
        sig=self.add()
        self.case.settings.update(creation_signature=sig,watch_floor=10)
        self.case.drive(expect_error=True)
        self.assertFalse(self.b.trace)

    def test_detect_register_catch_up_and_burn(self):
        self.add(slot=8,mint=Keypair())
        self.add(symbol=b'FAKE',mint=Keypair())
        sig=self.add()
        ca,proof,slot=watch.watch(self.case.settings,9,time.monotonic()+15,self.stop,Mock())
        self.assertEqual((ca,proof,slot),(str(self.d.mint),sig,10))
        self.assertFalse(self.b.trace)
        self.case.settings.update(creation_signature=proof,watch_floor=9)
        self.case.drive(lambda:self.d.status()['highest']==4)
        self.assertEqual(self.d.ledger()[2],0)
        self.b.t.curve(25000)
        self.d.fund()
        self.case.settings.pop('watch_floor')
        self.case.drive(lambda:self.d.status()['paid']==4)
        self.d.check(4,600)
        self.assertEqual([x['opcode'] for x in self.b.trace],[0,1,1,2])


class CheckpointTests(unittest.TestCase):
    def check(self,clock=0,stalled=False):
        def rpc(base):
            r=Mock()
            slots=iter([base,base+34]+[base+(34 if stalled else 35)]*5)
            r.call.side_effect=lambda method,*args:next(slots) if method=='getSlot' else {
                'getGenesisHash':GENESIS,'getBlockTime':int(time.time())-clock,
                'getSignaturesForAddress':[]}[method]
            return r
        with patch.object(engine,'RPC',side_effect=[rpc(43),rpc(42)]),patch.object(engine,'nap'):
            return watch.checkpoint(dict(live=True,rpc='a',backup_rpc='b'),threading.Event())

    def test_uses_highest_processed_tip_across_providers(self):
        self.assertEqual(self.check(),78)

    def test_stale_or_stalled_providers_cannot_arm(self):
        with self.assertRaises(ValueError):self.check(clock=120)
        with self.assertRaises(ValueError):self.check(stalled=True)

