"""Exercises the compiled ELF via real SPL instructions without public RPC."""
import unittest
from solders.litesvm import LiteSVM
from solders.transaction_metadata import FailedTransactionMetadata
from client import Demo, signed, deploy, ELF, Keypair, Pubkey, SYSTEM, RESERVE, Instruction, TOKEN, TOKEN_2022, acct, u64

CAPS = [30_000, 50_000, 75_000, 100_000, 150_000, 250_000, 500_000, 750_000,
         1_000_000, 2_000_000, 5_000_000, 10_000_000, 25_000_000, 50_000_000,
         100_000_000, 250_000_000, 500_000_000, 10**9, 5*10**9, 10**10]
TOTALS = [100,250,400,600,800,1000,1200,1450,1700,2000,2300,2600,2900,3200,3500,3800,4100,4400,4700,5000]

class Local:
    def __init__(self):
        self.vm, self.payer = LiteSVM(), Keypair()
        self.vm.airdrop(self.payer.pubkey(), 2_000_000_000)
        self.rent = self.vm.minimum_balance_for_rent_exemption
        self.hash = self.vm.latest_blockhash

    def send(self, label, ixs, extra=()):
        self.vm.expire_blockhash()
        result = self.vm.send_transaction(signed(self, ixs, extra))
        if isinstance(result, FailedTransactionMetadata):
            raise ValueError(label, str(result.err()), result.meta().logs())
        return result

    def wait(self, n=20): self.vm.warp_to_slot(self.slot() + n)
    def slot(self): return self.vm.get_clock().slot
    def read(self, key): return self.vm.get_account(key).data

class Policy(unittest.TestCase):
    def setUp(self):
        self.net = Local()
        pid = Pubkey.new_unique()
        self.net.vm.add_program_from_file(pid, str(ELF))
        self.d = Demo(self.net, pid)

    def ready(self):
        self.d.create_tokens()
        self.d.init()
        self.d.check(0,0)

    def confirm(self, value):
        for _ in range(2):
            self.net.wait()
            self.d.report(value)

    def test_real_loader_deployment(self):
        self.d = Demo(self.net, deploy(self.net))
        self.ready()
        self.confirm(30000)
        self.d.check(1,100)

    def test_all_20_boundaries_and_limit(self):
        self.ready()
        for n, (cap, bps) in enumerate(zip(CAPS, TOTALS)):
            self.confirm(cap-1)
            self.d.check(n, TOTALS[n-1] if n else 0)
            self.confirm(cap)
            self.d.check(n+1,bps)
        self.confirm(2**64 - 1)
        self.d.check(20,5000)

    def test_plain_token_2022(self):
        self.d=Demo(self.net,self.d.pid,TOKEN_2022)
        self.ready()
        self.confirm(2_000_000)
        self.d.check(10,2000)
        self.confirm(10_000_000_000)
        self.d.check(20,5000)

    def test_extended_2022_immutable_vault_and_self_metadata(self):
        self.d=Demo(self.net,deploy(self.net),TOKEN_2022)
        self.d.create_tokens(metadata=True)
        self.assertGreater(len(self.net.read(self.d.mint)),234)
        self.assertEqual(len(self.net.read(self.d.vault)),170)
        self.d.init()
        for i,(cap,bps) in enumerate(zip(CAPS,TOTALS)):
            self.confirm(cap)
            self.d.check(i+1,bps)
        self.confirm(30_000)
        self.d.check(20,5000)

    def test_reject_2022_permanent_delegate(self):
        self.d=Demo(self.net,self.d.pid,TOKEN_2022)
        self.d.create_tokens(permanent_delegate=True)
        with self.assertRaisesRegex(ValueError, "Custom.*6"):
            self.d.init()

    def test_reject_wrong_token_program_even_if_supported(self):
        self.ready()
        with self.assertRaisesRegex(ValueError,"Custom.*6"):
            self.d.report(30000,token=TOKEN_2022)
        self.d.check(0,0)

    def test_skips_drop_recross_and_spike(self):
        self.ready()
        self.confirm(2000000)
        self.d.check(10,2000)
        self.confirm(1)
        self.confirm(2000000)
        self.d.check(10,2000)
        self.net.wait()
        self.d.report(10**10)
        self.d.check(10,2000)
        self.net.wait()
        self.d.report(100000000)
        self.d.check(15,3500)
        self.confirm(10**10)
        self.d.check(20,5000)

    def test_stale_future_replay_and_gap(self):
        self.ready()
        self.d.report(30000)
        first=self.net.slot()
        self.net.wait(15)
        with self.assertRaisesRegex(ValueError, "Custom.*18"):
            self.d.report(30000)
        self.net.wait()
        for bad in [first, self.net.slot()-33, self.net.slot()+1]:
            with self.assertRaisesRegex(ValueError,"Custom.*17"):
                self.d.report(30000, slot=bad)
        self.net.wait(151)
        self.d.report(30000)
        self.d.check(0,0)
        self.net.wait()
        self.d.report(30000)
        self.d.check(1,100)

    def test_reject_wrong_reporter_unsigned_and_bad_accounts(self):
        self.ready()
        other = Keypair()
        with self.assertRaisesRegex(ValueError, "Custom.*16"):
            self.net.send("Reject reporter", [self.d.ix(10**10, reporter=other.pubkey())], [other])
        for kw, code in [
                (dict(reporter=other.pubkey(),sign=False),3),
                (dict(vault=self.d.dev),9), (dict(token=SYSTEM),4),
                (dict(mint=self.d.dev),6), (dict(auth=SYSTEM),9), (dict(clock=SYSTEM),5)]:
            with self.assertRaisesRegex(ValueError,"Custom.*"+str(code)):
                self.d.report(10**10, **kw)
        with self.assertRaisesRegex(ValueError, "Custom.*12"):
            self.net.send("Reject reinitialization", [self.d.ix()], [self.d.state_key])
        self.d.check(0,0)

    def test_last_unit_activates_and_settles_once(self):
        self.d.create_tokens(RESERVE-1)
        self.d.init()
        self.confirm(10**10)
        self.d.settle()
        self.assertEqual(self.d.status()["highest"],20)
        self.assertFalse(self.d.status()["active"])
        self.assertEqual(self.d.ledger(),(0,RESERVE*2,RESERVE-1))
        self.d.fund(1)
        self.d.settle()
        self.d.check(20,5000)
        self.assertTrue(self.d.status()["active"])
        self.d.settle()
        self.d.check(20,5000)

    def test_late_funding_separate_keeper_catchup_after_drop(self):
        self.d=Demo(self.net,deploy(self.net),TOKEN_2022,keeper=Keypair())
        self.d.create_tokens(allocation=0,metadata=True)
        self.d.init()
        self.confirm(2_000_000)
        self.confirm(1)
        self.assertEqual(self.d.status()["highest"],10)
        self.assertEqual(self.d.ledger(),(0,RESERVE*2,0))
        self.d.fund()
        with self.assertRaisesRegex(ValueError,"Custom.*16"):
            self.net.send("Wrong keeper",[self.d.settle_ix(reporter=self.d.payer)])
        self.net.wait(1000)
        self.d.settle()
        self.d.check(10,2000)
        self.assertEqual(self.d.status()["version"],2)
        self.confirm(100_000_000)
        self.d.check(15,3500)

    def test_third_party_burn_and_initial_excess(self):
        d=self.d
        d.create_tokens(allocation=RESERVE+100)
        burn=Instruction(TOKEN,bytes([8])+u64(1234),[
            acct(d.dev,True),acct(d.mint,True),acct(d.payer,False,True)])
        self.net.send("External burn before initialization",[burn])
        d.init()
        self.confirm(30000)
        self.net.send("External burn while active",[burn])
        self.confirm(10**10)
        self.assertEqual(d.ledger(),(20,RESERVE-2468,100))

    def test_pair_resets_on_migration_and_cannot_reverse(self):
        self.ready()
        self.d.report(2_000_000,venue=1)
        self.net.wait()
        self.d.report(2_000_000,venue=2)
        self.d.check(0,0)
        self.net.wait()
        for invalid_venue in (0,1,3):
            with self.assertRaisesRegex(ValueError,"Custom.*20"):
                self.d.report(2_000_000,venue=invalid_venue)
        self.d.report(2_000_000,venue=2)
        self.d.check(10,2000)
        self.assertEqual(self.d.status()["venue"],2)

    def test_settlement_never_confirms_unpaired_quote(self):
        self.d.create_tokens(allocation=0)
        self.d.init()
        self.d.report(10**10)
        self.d.fund()
        self.net.wait()
        self.d.settle()
        self.d.check(0,0)
        self.d.report(30_000)
        self.d.check(1,100)

    def test_permissionless_settlement_but_signed_observation(self):
        self.d=Demo(self.net,self.d.pid,TOKEN_2022,keeper=Keypair())
        d=self.d
        d.create_tokens(allocation=0,metadata=True)
        d.init()
        self.confirm(100_000)
        d.fund()
        # A third, unrelated wallet has neither the creator nor keeper key.
        self.net.payer=Keypair()
        self.net.vm.airdrop(self.net.payer.pubkey(),1_000_000_000)
        self.net.wait()
        with self.assertRaisesRegex(ValueError,"Custom.*3"):
            self.net.send("Unsigned observation",[d.ix(10**10,sign=False)])
        with self.assertRaisesRegex(ValueError,"Custom.*16"):
            self.net.send("Substitute keeper",[d.settle_ix(reporter=self.net.payer.pubkey())])
        self.assertFalse(d.settle_ix().accounts[1].is_signer)
        old=d.status()
        self.net.send("Pay confirmed amount",[d.settle_ix()])
        d.check(4,600)
        self.assertEqual(d.status()["last_execution"],old["last_execution"])
        self.assertEqual(d.status()["highest"],old["highest"])
        self.net.send("Idempotent settlement",[d.settle_ix()])
        d.check(4,600)

    def test_test_only_rejects_live_observation_and_extra_accounts(self):
        self.ready()
        bad=self.d.observe_ix(*[Pubkey.new_unique() for _ in range(5)])
        with self.assertRaisesRegex(ValueError,"Custom.*1"):
            self.net.send("Wrong account list",[bad])
        with self.assertRaisesRegex(ValueError,"Custom.*14"):
            self.net.send("Missing mock data",[Instruction(self.d.pid,bytes([1]),bad.accounts[:7])])
        self.d.check(0,0)

    def test_deploy_rejects_unverified_network(self):
        with self.assertRaisesRegex(RuntimeError,"genesis-verified"):
            deploy(object())

    def test_live_mint_authority(self):
        self.d.create_tokens(revoke=False)
        with self.assertRaisesRegex(ValueError,"Custom.*8"):
            self.d.init()

    def test_payer_cannot_transfer_or_directly_burn_from_pda(self):
        self.ready()
        d=self.d
        for tag, destination in [(3, d.dev), (8, d.mint)]:
            instruction=Instruction(TOKEN, bytes([tag])+u64(1), [
                acct(d.vault,True), acct(destination,True), acct(d.payer,False,True)])
            with self.assertRaisesRegex(ValueError, "Custom.*4"):
                self.net.send("PDA required", [instruction])
        self.d.check(0,0)

    def test_failed_transaction_reverts_burn(self):
        self.ready()
        self.d.report(30000)
        self.net.wait()
        valid=self.d.ix(30000)
        bad=Instruction(self.d.pid,bytes([99]),valid.accounts)
        with self.assertRaisesRegex(ValueError,"Custom.*14"):
            self.net.send("Atomic rollback", [valid,bad])
        self.d.check(0,0)
        # The valid observation still works, including its original slot.
        self.net.send("Retry valid instruction", [valid])
        self.d.check(1,100)

    def test_unsolicited_tokens_cannot_extend_the_burn_limit(self):
        self.ready()
        d=self.d
        gift=Instruction(TOKEN, bytes([3])+u64(1000000), [
            acct(d.dev,True),acct(d.vault,True),acct(d.payer,False,True)])
        self.net.send("Donation", [gift])
        self.confirm(10**10)
        self.confirm(2**64-1)
        self.assertEqual(d.ledger(),(20,RESERVE,1000000))

if __name__=="__main__":
    unittest.main(verbosity=2)
