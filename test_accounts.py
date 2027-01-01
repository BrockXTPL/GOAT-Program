"""Offline SBF integration tests. Account buffers are synthetic and prices never
enter observation data. SPL mint, vault, signatures and burns run in LiteSVM.
"""
import random
import struct
import unittest
from solders.account import Account
from solders.clock import Clock
from client import (Demo, LIVE_ELF, INITIAL, RESERVE, TOKEN_2022, Instruction,
                    Pubkey, Keypair, SYSTEM, acct, u64)
from markets import Market, PUMP, SWAP, SOL, SPL, PYTH, RECEIVER, FEED
from test_local import Local, CAPS, TOTALS

NOW = 1_800_000_000
PRICE = 100 * 10**8  # USD 100.00 per SOL
BASE = 100_000_000 * 10**6


def put(buf, i, value):
    b = bytes(value)
    buf[i:i+len(b)] = b


class AccountPricing(unittest.TestCase):
    def setUp(self):
        self.n = Local()
        self.vm = self.n.vm
        clock = self.vm.get_clock()
        self.vm.set_clock(Clock(clock.slot,NOW,clock.epoch,clock.leader_schedule_epoch,NOW))
        pid = Pubkey.new_unique()
        self.vm.add_program_from_file(pid, str(LIVE_ELF))
        self.d = Demo(self.n,pid,TOKEN_2022,keeper=Keypair())
        self.d.create_tokens(allocation=0,metadata=True)
        self.d.init()
        self.assertEqual(self.d.status()["version"],1)
        self.m = Market(self.d.mint,TOKEN_2022)
        self.oracle()
        self.curve()

    def install(self, key, owner, data, lamports=None):
        self.vm.set_account(key, Account(lamports or self.n.rent(len(data)),bytes(data),owner))

    def oracle(self, age=2, price=PRICE, confidence=100_000, exponent=-8):
        d=bytearray(134)
        put(d,0,bytes.fromhex("22f123639d7ef4cd"))
        put(d,8,self.d.payer)
        d[40]=1
        put(d,41,FEED)
        struct.pack_into("<qQiqqqQQ",d,73,price,confidence,exponent,NOW-age,
                         NOW-age-1,price,confidence,self.n.slot())
        self.install(PYTH,RECEIVER,d)

    def quote_at(self,cap,base=BASE,px=PRICE):
        # Reference uses unlimited-precision integers. Round quote UP just
        # enough to hit the requested dollar at current outstanding supply.
        den=px*self.d.ledger()[1]
        return (cap*base*10**17+den-1)//den

    def curve(self, cap=30_000, migrated=False):
        d=bytearray(206)
        put(d,0,bytes.fromhex("17b7f83760d8ac60"))
        if not migrated:
            base=400_000_000*10**6
            quote=self.quote_at(cap,base)
            struct.pack_into("<QQQQ",d,8,base,quote,base//3,quote//2)
        put(d,40,u64(INITIAL))
        d[48]=int(migrated)
        put(d,49,self.d.payer)
        self.install(self.m.curve,PUMP,d)

    def swap(self, cap=100_000, adjustment=0, quote=None, base=BASE, px=PRICE):
        self.curve(migrated=True)
        m=self.m
        d=bytearray(301)
        put(d,0,bytes.fromhex("f19a6d0411b16dbc"))
        pool,bump=Pubkey.find_program_address(
            [b"pool",bytes(2),bytes(m.authority),bytes(m.mint),bytes(SOL)],SWAP)
        self.assertEqual(pool,m.pool)
        d[8]=bump
        for off,key in [(11,m.authority),(43,m.mint),(75,SOL),(107,Pubkey.new_unique()),
                        (139,m.base),(171,m.quote),(211,self.d.payer)]:
            put(d,off,key)
        put(d,203,u64(10**9))
        put(d,245,adjustment.to_bytes(16,"little",signed=True))
        self.install(m.pool,SWAP,d)
        raw=self.quote_at(cap,base,px)-adjustment if quote is None else quote
        for key,tp,mint,amount,native in [(m.base,TOKEN_2022,m.mint,base,False),
                                         (m.quote,SPL,SOL,raw,True)]:
            v=bytearray(165 if native else 170)
            put(v,0,mint)
            put(v,32,m.pool)
            put(v,64,u64(amount))
            v[108]=1
            rent=self.n.rent(len(v))
            if native:
                v[109]=1
                put(v,113,u64(rent))
            else:
                put(v,165,bytes([2,7,0,0,0]))
            self.install(key,tp,v,rent+amount if native else rent)

    def observe(self, ix=None):
        self.n.wait(20)
        ix=ix or self.d.observe_ix(*self.m.extras)
        return self.n.send("Live observe",[ix],self.d.signers)

    def confirm(self):
        self.observe()
        self.observe()

    def rejected(self,ix=None):
        state=self.n.read(self.d.state)
        ledger=self.d.ledger()
        with self.assertRaisesRegex(ValueError,"Custom"):
            self.observe(ix)
        self.assertEqual(self.n.read(self.d.state),state)
        self.assertEqual(self.d.ledger(),ledger)

    def corrupt(self,key,offset,blob):
        original=self.vm.get_account(key)
        data=bytearray(original.data)
        put(data,offset,blob)
        self.install(key,original.owner,data,original.lamports)
        try:
            self.rejected()
        finally:
            self.vm.set_account(key,original)

    def test_curve_to_pool_one_mint_and_deferred_catch_up(self):
        d=self.d
        self.confirm()
        self.assertEqual(d.status()["highest"],1)
        self.assertEqual(d.ledger(),(0,INITIAL,0))
        self.curve(50_000)
        self.observe()
        self.swap(2_000_000)
        self.observe()
        self.assertEqual(d.status()["venue"],2)
        self.assertEqual(d.status()["highest"],1)  # no cross-venue pairing
        self.observe()
        self.assertEqual(d.status()["highest"],10)
        # Deposits can be split and can include unsolicited extra tokens.
        rng=random.Random(712)
        total=0
        for _ in range(5):
            units=rng.randrange(1,(RESERVE-total)//2)
            d.fund(units)
            total+=units
            d.settle()
            self.assertFalse(d.status()["active"])
            self.assertEqual(d.ledger(),(0,INITIAL,total))
        d.fund(RESERVE-total+333)
        self.oracle(age=91)
        self.rejected()
        d.settle()  # no oracle or venue needed to discharge confirmed debt
        self.assertEqual(d.ledger(),(10,800*10**12,300*10**12+333))
        self.oracle()
        self.curve()
        self.rejected()  # no migration reversal
        for cap,paid,burned in [(100_000_000,15,350*10**12),(10**10,20,RESERVE),
                                (12*10**9,20,RESERVE)]:
            self.swap(cap)
            self.confirm()
            self.assertEqual(d.ledger(),(paid,INITIAL-burned,RESERVE-burned+333))

    def test_executed_burn_reduces_next_observation_cap(self):
        self.d.fund()
        self.confirm()
        self.d.check(1,100)
        self.observe()  # same reserve ratio, 990M supply values the mint at $29,700
        self.assertEqual(self.d.status()["pending"],0)
        self.d.check(1,100)

    def test_every_threshold_one_lamport_below_and_exact(self):
        # Keep the vault empty to hold supply constant during the whole sweep.
        for i,cap in enumerate(CAPS,1):
            with self.subTest(cap=cap):
                q=self.quote_at(cap)
                self.swap(quote=q-1)
                self.observe()
                self.assertEqual(self.d.status()["pending"],i-1)
                self.swap(quote=q)
                self.confirm()
                self.assertEqual(self.d.status()["highest"],i)
        self.d.fund()
        self.d.settle()
        self.d.check(len(CAPS),TOTALS[-1])

    def test_negative_and_positive_virtual_quote_reserves(self):
        raw=self.quote_at(50_000)
        self.swap(quote=raw,adjustment=-1)
        self.confirm()
        self.assertEqual(self.d.status()["highest"],1)
        self.swap(quote=raw-1,adjustment=1)
        self.confirm()
        self.assertEqual(self.d.status()["highest"],2)
        for adjustment in (-raw,-raw-1,-(2**96),2**96,(2**64)-raw):
            with self.subTest(adjustment=adjustment):
                self.swap(quote=raw,adjustment=adjustment)
                self.rejected()

    def test_price_confidence_and_freshness(self):
        for opts in (dict(age=91),dict(age=-1),dict(price=-1),dict(price=0),
                     dict(exponent=-7),dict(confidence=PRICE//100+1)):
            with self.subTest(opts=opts):
                self.oracle(**opts)
                self.rejected()
        self.oracle(age=90,confidence=PRICE//100)
        self.confirm()
        self.assertEqual(self.d.status()["highest"],1)

    def test_random_fractional_prices_near_tier_boundaries(self):
        rng=random.Random(251231)
        for i in range(48):
            base=rng.randrange(10**12,4*10**14)
            px=rng.randrange(2*10**9,7*10**10)
            q=self.quote_at(rng.choice(CAPS),base,px)+rng.choice([-1,0,1])
            adjustment=rng.randrange(-q//2,q//2)
            with self.subTest(case=i):
                self.oracle(price=px)
                self.swap(quote=q-adjustment,adjustment=adjustment,base=base)
                self.observe()
                dollars=q*INITIAL*px//(10**17*base)
                self.assertEqual(self.d.status()["pending"],sum(dollars>=c for c in CAPS))

    def test_short_layouts_and_partial_vqr_or_fees(self):
        self.swap()
        for key,length in [(PYTH,133),(self.m.curve,114),(self.m.base,164),(self.m.quote,164),
                           (self.m.pool,244),(self.m.pool,250),(self.m.pool,270),(self.m.pool,286)]:
            with self.subTest(key=key,length=length):
                original=self.vm.get_account(key)
                self.install(key,original.owner,original.data[:length])
                try:
                    self.rejected()
                finally:
                    self.vm.set_account(key,original)

    def test_bad_curve_and_oracle_layouts(self):
        for key,i,value in [(PYTH,0,b"X"),(PYTH,40,bytes([0])),(PYTH,41,bytes(32)),
                            (self.m.curve,0,b"X"),(self.m.curve,48,bytes([2])),
                            (self.m.curve,40,u64(INITIAL-1)),(self.m.curve,81,bytes([1])),
                            (self.m.curve,83,bytes(self.d.payer)),(self.m.curve,8,u64(0)),
                            (self.m.curve,16,u64(0))]:
            with self.subTest(offset=i,key=key):
                self.corrupt(key,i,value)
        self.curve(migrated=True)
        self.rejected()  # no canonical pool

    def test_bad_pool_vault_layouts_and_depleted_quote(self):
        self.swap()
        m=self.m
        q=self.quote_at(100_000)
        bad_bump=bytes([self.n.read(m.pool)[8]^1])
        for key,i,value in [(m.curve,8,u64(1)),(m.pool,0,b"X"),(m.pool,8,bad_bump),
                (m.pool,9,bytes([1])),(m.pool,11,bytes(32)),(m.pool,43,bytes(32)),
                (m.pool,75,bytes(32)),(m.pool,139,bytes(32)),(m.pool,171,bytes(32)),
                (m.pool,243,bytes([1])),(m.pool,271,u64(q)),(m.pool,279,u64(q+1)),
                (m.base,0,bytes(32)),(m.quote,32,bytes(32)),(m.base,64,u64(0)),
                (m.quote,108,bytes([2])),(m.quote,109,bytes([0])),(m.base,72,bytes([1])),
                (m.quote,129,bytes([1]))]:
            with self.subTest(key=key,offset=i):
                self.corrupt(key,i,value)
        self.confirm()
        self.assertEqual(self.d.status()["highest"],4)

    def test_wrong_account_addresses_owners_and_access(self):
        self.swap()
        for i,key in enumerate(self.m.extras):
            with self.subTest(index=i):
                original=self.vm.get_account(key)
                # Even a bit-identical clone at a different address must fail.
                fake=Pubkey.new_unique()
                self.vm.set_account(fake,original)
                keys=self.m.extras
                keys[i]=fake
                self.rejected(self.d.observe_ix(*keys))
                self.install(key,SYSTEM,original.data,original.lamports)
                self.rejected()
                self.vm.set_account(key,original)
                ix=self.d.observe_ix(*self.m.extras)
                metas=ix.accounts
                metas[i+7]=acct(key,True)
                self.rejected(Instruction(ix.program_id,ix.data,metas))

    def test_signed_price_overrides_frozen_out_of_live_program(self):
        live=self.d.observe_ix(*self.m.extras)
        fake=self.d.ix(10**10,venue=2)
        self.rejected(fake)
        self.rejected(Instruction(live.program_id,fake.data,live.accounts))
        self.rejected(Instruction(live.program_id,live.data,live.accounts[:-1]))
        self.confirm()
        self.assertEqual(self.d.status()["highest"],1)


if __name__=="__main__":
    unittest.main(verbosity=2)
