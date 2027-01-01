"""Launcher fault-injection tests. In-memory keys, synthetic RPC, no network."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
import base64
import json
import tempfile
import threading
import unittest
from unittest.mock import patch, Mock

from solders.hash import Hash
from solders.keypair import Keypair
from solders.signature import Signature
from solders.transaction import Transaction
import engine as e

class Deadline(unittest.TestCase):
    def test_stalled_read_is_abandoned_before_socket_timeout(self):
        gate=threading.Event()
        try:
            with patch.object(e,"READ_DEADLINE",0.025),patch.object(e._RPC,"call",side_effect=lambda *a:gate.wait(2)):
                with self.assertRaisesRegex(RuntimeError,"deadline"):
                    e.RPC("https://unused.invalid").call("getGenesisHash")
        finally:
            gate.set()


class Ledger:
    def __init__(self):
        self.balance=10_000_000
        self.sent=[]
        self.height=500
        self.status=None
        self.min_slot=0
        self.hash=Hash.new_unique()
        self.lose=False
        self.registration=None

    def batch(self,keys,commit="confirmed"):
        return (75,{k:None for k in keys})

    def call(self,method,*args):
        if method=="getBalance":
            return {"value":self.balance}
        if method=="getMinimumBalanceForRentExemption":
            return 1_500_000
        if method=="getLatestBlockhash":
            return {"value":{"blockhash":str(self.hash),"lastValidBlockHeight":self.height+150}}
        if method=="sendTransaction":
            wire=base64.b64decode(args[0])
            tx=Transaction.from_bytes(wire)
            tx.verify()
            self.sent.append(wire)
            if self.lose:
                raise RuntimeError("Simulated transport failure")
            return str(tx.signatures[0])
        if method=="getSignatureStatuses":
            return {"value":[self.status]}
        if method=="getBlockHeight":
            return self.height
        raise AssertionError(method)


class Safety(unittest.TestCase):
    def setUp(self):
        stack=ExitStack()
        self.addCleanup(stack.close)
        folder=Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.stop=threading.Event()
        self.pair=Keypair()
        self.mint=str(Keypair().pubkey())
        self.cfg=dict(directory=folder,program=str(Keypair().pubkey()),keeper=str(self.pair.pubkey()),
                      live=True,fee_key=str(folder/"never-opened"),rpc="https://rpc.invalid")
        self.rpc=Ledger()
        self.emit=Mock()
        stack.enter_context(patch("urllib.request.urlopen",side_effect=AssertionError("network forbidden")))
        stack.enter_context(patch.object(e,'CREATOR',Keypair().pubkey()))
        self.binary=stack.enter_context(patch.object(e,"verify_binary"))
        stack.enter_context(patch.object(e,"signing_key",return_value=self.pair))
        stack.enter_context(patch.object(e,"RPC",return_value=self.rpc))
        stack.enter_context(patch.object(e,"check_launch"))

    def worker(self):
        x=e.Engine(self.cfg,self.mint,self.emit,self.stop)
        x.connect(self.cfg["rpc"])
        x.record["launch"]={"signature":str(Signature.new_unique()),"slot":1}
        return x

    def test_lock_excludes_concurrent_process_or_thread(self):
        path=self.cfg["directory"]/"launch.lock"
        def second():
            with e.lockfile(path):
                return True
        with e.lockfile(path), ThreadPoolExecutor(1) as pool:
            with self.assertRaisesRegex(ValueError,"already running"):
                pool.submit(second).result(2)
        self.assertTrue(second())

    def test_stable_state_address_without_saving_signer_material(self):
        x=self.worker()
        x.save()
        self.cfg["directory"]=self.cfg["directory"]/"second"
        y=self.worker()
        self.assertEqual(x.policy.public(),y.policy.public())
        self.assertEqual(set(json.loads(x.path.read_text())["record"]),
                         {"policy","launch","init","operation"})
        self.mint=str(Keypair().pubkey())
        self.assertNotEqual(x.state.pubkey(),self.worker().state.pubkey())

    def test_restart_unknown_submission_never_replaces_active_hash(self):
        x=self.worker()
        self.rpc.lose=True
        with self.assertRaisesRegex(RuntimeError,"transport"):
            x.registration()
        y=self.worker()
        y.restore()
        self.assertEqual(y.record,x.record)
        pending=y.record["init"]
        self.assertEqual(str(Transaction.from_bytes(self.rpc.sent[0]).signatures[0]),pending["signature"])
        for height in (500,640,pending["expiry"]):
            self.rpc.height=height
            self.assertFalse(y.registration())
        self.assertEqual(len(self.rpc.sent),1)
        self.assertNotIn("registered",[c.args[0] for c in self.emit.call_args_list])

    def test_expiry_requires_absence_recheck_and_same_state(self):
        x=self.worker()
        x.registration()
        self.rpc.height+=151
        self.rpc.hash=Hash.new_unique()
        y=self.worker()
        y.restore()
        self.assertFalse(y.registration())
        self.assertIsNone(y.record["init"])
        self.assertEqual(len(self.rpc.sent),1)
        self.assertFalse(y.registration())
        self.assertEqual(len(self.rpc.sent),2)
        txs=[Transaction.from_bytes(wire) for wire in self.rpc.sent]
        self.assertNotEqual(txs[0].signatures,txs[1].signatures)
        self.assertEqual(txs[0].message.account_keys,txs[1].message.account_keys)
        self.assertEqual(x.state.pubkey(),y.state.pubkey())

    def test_relay_is_byte_identical_and_bounded(self):
        x=self.worker()
        with patch.object(e.time,"monotonic",side_effect=[0,6,6,12,12,20,20]):
            x.registration()
            for _ in range(4):
                self.assertEqual(x.reconcile("init"),"waiting")
        self.assertEqual(len(self.rpc.sent),3)
        self.assertEqual(len(set(self.rpc.sent)),1)

    def test_stuck_finalized_slot_registration_and_identification(self):
        x=self.worker()
        x.finalized([x.market.curve,x.market.mint])
        x.root_changed-=17
        with self.assertRaisesRegex(RuntimeError,"stalled"):
            x.identify()
        with self.assertRaisesRegex(RuntimeError,"stalled"):
            x.registration()
        self.assertFalse(self.rpc.sent)
        backup=Ledger()
        backup.batch=lambda keys,commit:(98,{k:None for k in keys})
        with patch.object(e,"RPC",return_value=backup):
            x.connect("https://backup.invalid")
            self.assertEqual(x.finalized([x.market.curve])[0],98)
        self.binary.assert_called_with(backup,x.program)

    def test_backup_verified_before_immediate_identical_relay(self):
        x=self.worker()
        self.rpc.lose=True
        with self.assertRaisesRegex(RuntimeError,"transport"):
            x.registration()
        backup=Ledger()
        with patch.object(e,"RPC",return_value=backup):
            self.binary.side_effect=ValueError("wrong cluster")
            with self.assertRaisesRegex(ValueError,"cluster"):
                x.connect("https://unverified.invalid")
            self.assertFalse(backup.sent)
            self.binary.side_effect=None
            x.connect("https://backup.invalid")
            self.binary.assert_called_with(backup,x.program)
            self.assertEqual(x.reconcile("init"),"waiting")
        self.assertEqual(backup.sent,self.rpc.sent)
        self.assertEqual(len(backup.sent),1)

    def test_active_registration_avoids_new_rent_check(self):
        self.rpc.balance=1_600_000
        self.assertIn("resume",e.preflight(self.cfg))
        with self.assertRaisesRegex(ValueError,"Insufficient"):
            self.worker().registration()
        self.assertFalse(self.rpc.sent)
        self.rpc.balance=1_599_999
        with self.assertRaisesRegex(ValueError,"needs"):
            e.preflight(self.cfg)

    def test_wrong_binary_or_cluster_fails_before_signing(self):
        self.binary.side_effect=ValueError("wrong cluster")
        with self.assertRaisesRegex(ValueError,"cluster"):
            e.preflight(self.cfg)
        e.run(self.cfg,self.mint,self.emit,self.stop)
        self.emit.assert_called_with("error",message="wrong cluster")
        self.assertFalse(self.rpc.sent)

    def test_busy_launch_creator_only_fallback_and_unsupported_version(self):
        x=self.worker()
        signatures=[str(Signature.new_unique()) for _ in range(25)]
        def get(method,*args):
            if method=="getSignaturesForAddress":
                self.assertEqual(args[0],str(e.CREATOR))
                self.assertEqual(args[1]["commitment"],"finalized")
                return [{"signature":s,"err":None} for s in signatures]
            self.assertEqual(method,"getTransaction")
            if args[0]==signatures[0]:
                raise RuntimeError("getTransaction RPC error -32015")
            return {"slot":42}
        def verify(m,sig,tx):
            if sig!=signatures[-1]:
                raise ValueError("wrong mint")
            return tx["slot"]
        with patch.object(self.rpc,"call",side_effect=get),patch.object(e,"verify_creation",side_effect=verify):
            proof=e.discover(self.rpc,x.market,self.stop)
            self.assertEqual(proof,{"signature":signatures[-1],"slot":42})
            with self.assertRaisesRegex(ValueError,"does not prove"):
                e.discover(self.rpc,x.market,self.stop,hint=signatures[1])

    def test_no_broadcast_without_explicit_boolean(self):
        for live in (False, "true",1):
            self.cfg["live"]=live
            with self.assertRaises(ValueError):
                self.worker().registration()
        self.assertEqual(self.rpc.sent,[])

    def test_unconfirmed_operation_errors_are_never_cleared_early(self):
        x=self.worker()
        x.submit("operation",[x.policy.ix(1)])
        self.rpc.status=dict(confirmationStatus="confirmed",slot=80,err={"InstructionError":[1,{"Custom":34}]})
        self.assertEqual(x.reconcile("operation"),"waiting")
        self.assertTrue(x.record["operation"])
        self.rpc.status["confirmationStatus"]="finalized"
        self.assertEqual(x.reconcile("operation"),"expired")
        self.assertIsNone(x.record["operation"])

    def test_verified_pin_resume_rechecks_mint_without_history_scan(self):
        x=self.worker()
        x.save()
        y=self.worker()
        y.restore()
        with patch.object(y.final,"batch",return_value=(50,{y.market.mint:{}, y.market.curve:{}})), \
             patch.object(e,"discover",side_effect=AssertionError("unexpected rescan")):
            y.identify()
        self.assertEqual(y.record["launch"],x.record["launch"])


if __name__=="__main__":
    unittest.main(verbosity=2)
