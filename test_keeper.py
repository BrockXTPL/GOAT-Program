"""Offline integration of public launch provenance, keeper decisions and live ELF."""
import unittest
from pathlib import Path
import json, base64, struct
from unittest.mock import Mock
from solders.keypair import Keypair
from client import LOADER, LIVE_ELF, RESERVE, INITIAL
import test_accounts
from markets import Market, K, CREATOR, TOKEN22, PYTH, GENESIS, sysvar, pda
from keeper import verify_creation, check_launch, verify_binary, Policy, next_action

def account(owner, data):
    return dict(owner=str(owner),data=[base64.b64encode(data).decode(),'base64'])

class Identity(unittest.TestCase):
    def setUp(self):
        from test_rehearsal import Sandbox
        fixture=Sandbox()
        self.r=fixture.call('getTransaction',fixture.sig)
        self.m=fixture.t.m
        self.sig=fixture.sig
        self.user=fixture.d.payer

    def test_synthetic_signed_transaction(self):
        self.assertEqual(verify_creation(self.m,self.sig,self.r,self.user),self.r['slot'])

    def test_substitution_or_failed_transaction(self):
        for m,s,r,u in [(self.m,self.sig,self.r,CREATOR),
                        (Market(CREATOR,TOKEN22),self.sig,self.r,self.user),
                        (self.m,self.sig+'x',self.r,self.user),
                        (self.m,self.sig,dict(self.r,meta={'err':'failure'}),self.user)]:
            with self.assertRaises(ValueError): verify_creation(m,s,r,u)

    def test_only_matching_sealed_metadata(self):
        mint=bytearray(166)
        mint[165]=1
        mint[44:46]=bytes((6,1))
        struct.pack_into('<Q',mint,36,INITIAL)
        ptr=bytes(32)+bytes(self.m.mint)
        md=ptr+b''.join(struct.pack('<I',len(v))+v for v in (b'The Burning Goat',b'GOAT',b''))+bytes(4)
        mint+=struct.pack('<HH',18,len(ptr))+ptr+struct.pack('<HH',19,len(md))+md
        curve=bytearray(115)
        curve[:8]=bytes.fromhex('17b7f83760d8ac60')
        curve[49:81]=bytes(CREATOR)
        struct.pack_into('<Q',curve,40,INITIAL)
        from markets import PUMP
        def run():
            check_launch(self.m,{self.m.mint:account(TOKEN22,mint),self.m.curve:account(PUMP,curve)})
        run()
        for b,i in ((curve,49),(mint,170),(mint,238),(mint,0),(mint,46),(mint,mint.index(b'GOAT'))):
            b[i]^=1
            with self.assertRaises(ValueError):run()
            b[i]^=1

        struct.pack_into('<Q',mint,36,RESERVE-1)
        with self.assertRaises(ValueError):run()
        check_launch(self.m,{self.m.mint:account(TOKEN22,mint),self.m.curve:account(PUMP,curve)},active=True)

    def test_loader_rejects_upgrades_and_wrong_binary(self):
        rpc=Mock()
        rpc.call.return_value=GENESIS
        pid=Keypair().pubkey()
        pd=pda(LOADER,pid)
        program=dict(account(LOADER,bytes([2,0,0,0])+bytes(pd)),executable=True)
        data=bytearray(bytes([3])+bytes(44)+LIVE_ELF.read_bytes())
        def verify():
            rpc.batch.return_value=(123,{pid:program,pd:account(LOADER,data)})
            verify_binary(rpc,pid)
        verify()
        for i in (12,47,-1):
            data[i]^=1
            with self.assertRaises(ValueError):verify()
            data[i]^=1
        rpc.call.return_value='Devnet'
        with self.assertRaises(ValueError):verify()

class Watch(unittest.TestCase):
    def setUp(self):
        t=self.t=test_accounts.AccountPricing()
        t.setUp()
        self.d=t.d
        t.vm.airdrop(self.d.keeper,10_000_000)
        state=Keypair()
        self.p=Policy(self.d.pid,state.pubkey(),self.d.keeper,t.m)
        t.n.send('register',self.p.init(t.n.rent(120)),[state,*self.d.signers])
        self.d.state=self.p.state
        self.d.authority=self.p.authority
        self.d.vault=self.p.vault
        self.assertEqual(Policy.load(self.p.public()),self.p)

    def data(self):
        a={}
        for k in [self.p.state,self.p.vault,*self.t.m.keys]:
            v=self.t.vm.get_account(k)
            a[k]=account(v.owner,v.data) if v else None
        return a

    def step(self,expected,gap=20,without_oracle=False):
        self.t.n.wait(gap)
        a=self.data()
        if without_oracle:a[PYTH]=None
        op,s=next_action(self.p,self.t.n.slot(),a)
        self.assertEqual(op,expected,s)
        if op:
            self.t.n.send('keeper tick',[self.p.ix(op)],self.d.signers if op==1 else [])
        return s

    def test_predeposit_then_catchup_even_on_feed_outage(self):
        self.t.swap(100000)
        self.step(1)
        self.step(None,5)
        self.step(1)
        self.t.swap(25000)
        self.step(None)
        self.d.fund(RESERVE-1)
        self.step(None)
        self.d.fund(1)
        self.step(2,without_oracle=True)
        self.d.check(4,600)
        self.step(None)
        self.d.check(4,600)

    def test_clear_candidate_on_dip_then_migrate(self):
        self.t.curve(100000)
        self.step(1)
        self.t.curve(25000)
        self.step(1)
        self.step(None)
        self.t.curve(100000)
        self.step(1)
        self.assertEqual(self.d.status()['highest'],0)
        self.t.swap(100000)
        self.step(1)
        self.assertEqual(self.d.status()['highest'],0)
        self.step(1)
        self.assertEqual(self.d.status()['highest'],4)

    def test_first_seen_high_after_deposit(self):
        self.d.fund()
        self.t.swap(100000)
        self.step(1)
        self.d.check(0,0)
        self.step(1)
        self.d.check(4,600)
        self.step(None)

    def test_reject_unrelated_vault_and_manifest(self):
        a=self.data()
        a[self.p.vault]=a[self.t.m.mint]
        with self.assertRaises(ValueError): self.p.inspect(a)
        with self.assertRaises(ValueError): Policy.load(dict(self.p.public(),vault=str(CREATOR)))

if __name__=='__main__':unittest.main(verbosity=2)
