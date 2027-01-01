"""Offline launch rehearsal. Run python -B test_rehearsal.py beside goat.so.

The launch engine signs and submits its usual transactions to an in-memory
LiteSVM running the release ELF. No external wallet, cluster or URL is used.
Pump, Pyth and launch history are synthetic. Finality is simulated.
Slot counts describe this simulation only and cannot predict launch latency.
"""
import base64
import json
import struct
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from time import perf_counter
from unittest.mock import patch

from solders.transaction_metadata import FailedTransactionMetadata

import engine
import keeper
import markets
import test_accounts
from client import INITIAL, RESERVE, Instruction, Pubkey, Transaction, acct
from markets import GENESIS, PUMP, TOKEN22, K


class Sandbox:
    """Replace the RPC transport, including all writes, for a single test."""

    def __init__(self):
        t = self.t = test_accounts.AccountPricing()
        t.setUp()
        self.d, self.vm, self.n = t.d, t.vm, t.n
        self.n.wait(100)
        self.vm.airdrop(self.d.keeper, 200_000_000)
        self.statuses, self.events, self.trace = {}, [], []
        self.calls = 0
        self.lost_ack = False
        self.creation_failed = False
        self.registration_lag = 0
        self.unfinalized_keys = set()
        self.start = self.n.slot()
        self.prepare_launch()

    def prepare_launch(self):
        d, m = self.d, self.t.m
        # Keep the existing self-referential metadata pointer. Replace the
        # local test's mutable metadata with sealed launch metadata.
        mint = self.n.read(m.mint)[:234]
        fields = (b'The Burning Goat', b'GOAT', b'https://example.invalid/goat')
        md = bytes(32) + bytes(m.mint)
        md += b''.join(struct.pack('<I', len(v)) + v for v in fields) + bytes(4)
        self.t.install(m.mint, TOKEN22, mint + struct.pack('<HH', 19, len(md)) + md)
        self.t.curve(100_000)

        # Signed history stub for the direct create_v2 discriminator and
        # account order. The Pump launch itself is not run in LiteSVM.
        keys = [acct(Pubkey.new_unique()) for _ in range(16)]
        keys[0], keys[2] = acct(m.mint, True, True), acct(m.curve, True)
        keys[5], keys[7] = acct(d.payer, True, True), acct(TOKEN22)
        ix = Instruction(PUMP, bytes([214, 144, 76, 236, 95, 139, 49, 180]), keys)
        tx = Transaction.new_signed_with_payer([ix], d.payer, [self.n.payer, d.mint_key], self.n.hash())
        self.creation = base64.b64encode(bytes(tx)).decode()
        self.sig = str(tx.signatures[0])

    def read(self, key):
        a = self.vm.get_account(K(key))
        if a is None:
            return None
        return dict(owner=str(a.owner), data=[base64.b64encode(a.data).decode(), 'base64'],
                    lamports=a.lamports, executable=a.executable)

    def submit(self, encoded):
        tx = Transaction.from_bytes(base64.b64decode(encoded, validate=True))
        tx.verify()
        sig = str(tx.signatures[0])
        if sig in self.statuses:
            return sig
        d = self.d
        keys = tx.message.account_keys
        assert keys[0] == d.keeper
        result = self.vm.send_transaction(tx)
        if isinstance(result, FailedTransactionMetadata):
            raise AssertionError((result.err(), result.meta().logs()))
        self.statuses[sig] = dict(slot=self.n.slot(), err=None, confirmations=None,
                                  confirmationStatus='finalized')
        for ix in tx.message.instructions:
            if keys[ix.program_id_index] != d.pid:
                continue
            (op,) = ix.data
            if op == 0:
                d.state, d.vault, d.authority = [keys[ix.accounts[i]] for i in (0, 3, 4)]
                self.unfinalized_keys = {str(d.state), str(d.vault)}
            s = d.status()
            self.trace.append(dict(slot=self.n.slot()-self.start, opcode=op, venue=s['venue'],
                                   highest=s['highest'], paid=s['paid'], supply=d.ledger()[1]//10**6))
        if self.lost_ack:
            self.lost_ack = False
            raise RuntimeError('simulated response loss after execution')
        return sig

    def call(self, method, *params):
        self.calls += 1
        if self.calls > 1200:
            raise AssertionError(self.events[-5:])
        slot = self.n.slot()
        def context(value):
            return dict(context=dict(slot=slot), value=value)
        if method == 'getGenesisHash':
            return GENESIS
        if method == 'getBalance':
            return context(self.vm.get_balance(K(params[0])))
        if method == 'getMinimumBalanceForRentExemption':
            return self.n.rent(params[0])
        if method == 'getSignaturesForAddress':
            if params[0] not in (str(self.d.payer), str(self.d.mint)):
                return []
            return [dict(signature=self.sig, slot=10, confirmationStatus='finalized', err=None)]
        if method == 'getTransaction':
            if params[0] != self.sig:
                return None
            return dict(slot=10, meta=dict(err='failed' if self.creation_failed else None),
                        transaction=[self.creation, 'base64'])
        if method == 'getMultipleAccounts':
            report = context([self.read(k) for k in params[0]])
            if params[1]['commitment'] == 'finalized' and slot < self.start + self.registration_lag:
                report['context']['slot'] = self.start-1
                for i, key in enumerate(params[0]):
                    if key in self.unfinalized_keys:
                        report['value'][i] = None
            return report
        if method == 'getLatestBlockhash':
            self.vm.expire_blockhash()
            return context(dict(blockhash=str(self.n.hash()), lastValidBlockHeight=slot+150))
        if method == 'getBlockHeight':
            return slot
        if method == 'getSlot':
            return slot
        if method == 'sendTransaction':
            return self.submit(params[0])
        if method == 'getSignatureStatuses':
            rows = [self.statuses.get(sig) for sig in params[0]]
            if slot < self.start + self.registration_lag:
                rows = [dict(row, confirmationStatus='confirmed', confirmations=1) if row else None
                        for row in rows]
            return context(rows)
        raise AssertionError('Unhandled RPC method ' + method)


class SimulatedStop:
    """Advance virtual slots instead of sleeping in the keeper loop."""
    def __init__(self, sandbox, until, limit):
        self.box = sandbox
        self.until = until
        self.limit = sandbox.n.slot() + limit
        self.stopped = False

    def set(self):
        self.stopped = True

    def is_set(self):
        return self.stopped

    def wait(self, timeout):
        if not self.stopped:
            self.box.n.wait(max(1, round(2.5*timeout)))
            if self.until() or self.box.n.slot() >= self.limit:
                self.set()
        return self.stopped


class Rehearsal(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        temp = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        b = self.b = Sandbox()
        d = self.d = b.d
        self.settings = dict(program=str(d.pid), keeper=str(d.keeper), fee_key=str(temp/'unused.json'),
                             directory=temp, rpc='https://offline.invalid', backup_rpc=None,
                             live=True, creation_signature=None)
        # The only keypairs are disposable, generated in RAM for this test.
        stack.enter_context(patch('urllib.request.urlopen', side_effect=AssertionError('network blocked')))
        stack.enter_context(patch.object(markets.RPC, 'call', new=b.call))
        stack.enter_context(patch.object(engine, 'signing_key', return_value=d.signers[0]))
        for module in (engine, markets, keeper):
            stack.enter_context(patch.object(module, 'CREATOR', d.payer, create=True))
        verify = keeper.verify_creation
        def local_verify(m, sig, result, creator=d.payer):
            return verify(m, sig, result, creator)
        for module in (keeper, engine):
            stack.enter_context(patch.object(module, 'verify_creation', new=local_verify, create=True))

    def drive(self, until=lambda: False, limit=150, expect_error=False):
        b = self.b
        start = len(b.events)
        def emit(event, **fields):
            b.events.append((event, fields))
        stop = SimulatedStop(b, until, limit)
        engine.run(self.settings, str(self.d.mint), emit, stop)
        errors = [fields for name, fields in b.events[start:] if name == 'error']
        self.assertEqual(bool(errors), expect_error, errors)

    def test_late_reserve_restart_and_migration(self):
        begin = perf_counter()
        b, d = self.b, self.d
        self.drive(lambda: d.status()['highest'] == 4)
        self.assertEqual(d.status()['highest'], 4, b.events[-5:])
        self.assertEqual(d.ledger(), (0, INITIAL, 0))
        policy = d.state, d.vault
        # Restart with the same config after price has fallen and a partial
        # transfer has landed. Neither event may remove the confirmed high.
        b.t.curve(25_000)
        d.fund(RESERVE-1)
        self.drive(limit=25)
        self.assertEqual(d.ledger(), (0, INITIAL, RESERVE-1))
        self.assertEqual(d.status()['highest'], 4)
        # Simulate completion before the pool exists and an expired oracle.
        b.t.curve(migrated=True)
        b.t.oracle(age=91)
        d.fund(1)
        self.drive(lambda: d.status()['paid'] == 4)
        d.check(4, 600)
        self.assertEqual((d.state, d.vault), policy)
        b.t.swap(2_000_000, adjustment=1_000_000_000)
        self.drive(limit=24)
        d.check(4, 600)
        b.t.oracle()
        self.drive(lambda: d.status()['paid'] == 10)
        d.check(10, 2000)
        self.drive(limit=25)
        d.check(10, 2000)
        self.assertEqual([r['opcode'] for r in b.trace], [0, 1, 1, 2, 1, 1])
        for i in (1, 4):
            gap = b.trace[i+1]['slot'] - b.trace[i]['slot']
            self.assertTrue(16 <= gap <= 150)
        self.assertEqual([r['venue'] for r in b.trace if r['opcode'] == 1], [1, 1, 2, 2])
        if __name__ == '__main__':
            print(json.dumps(dict(local_seconds=round(perf_counter()-begin, 4),
                                  simulated_relative_slots=b.trace), indent=2))

    def test_lost_registration_response(self):
        self.b.lost_ack = True
        self.drive(lambda: self.d.status()['highest'] == 4, limit=300)
        self.assertEqual(self.d.status()['highest'], 4, self.b.events[-5:])
        self.assertEqual([r['opcode'] for r in self.b.trace], [0, 1, 1])

    def test_failed_launch_cannot_register(self):
        self.b.creation_failed = True
        self.drive(limit=36)
        self.assertFalse(self.b.trace)
        self.assertFalse(self.b.statuses)

    def test_observe_before_finalized_registration_but_withhold_destination(self):
        # Confirmed operations may run on the state. The destination must
        # remain hidden until the state and vault pass finalized inspection.
        b = self.b
        b.registration_lag = 32
        self.drive(lambda: self.d.status()['highest'] == 4)
        self.assertEqual(self.d.status()['highest'], 4)
        self.assertLess(b.trace[-1]['slot'], b.registration_lag)
        self.assertNotIn('registered', [event for event, _ in b.events])
        self.drive(lambda: any(event == 'registered' for event, _ in b.events))
        ready = [fields['policy'] for event, fields in b.events if event == 'registered']
        self.assertEqual([p['vault'] for p in ready], [str(self.d.vault)])
        self.assertEqual([r['opcode'] for r in b.trace], [0, 1, 1])

    def test_observed_peak_before_ready_must_still_confirm(self):
        b = self.b
        self.drive(lambda: self.d.status()['pending'] == 4)
        self.assertEqual(self.d.status()['pending'], 4)
        b.t.curve(25_000)
        self.d.fund()
        self.drive(limit=30)
        self.assertEqual(self.d.status()['highest'], 0)
        self.d.check(0, 0)
        b.t.swap(100_000)
        self.drive(lambda: self.d.status()['paid'] == 4)
        self.d.check(4, 600)

    def test_read_only_preview(self):
        self.settings['live'] = False
        self.drive()
        self.assertFalse(self.b.statuses)
        self.assertFalse(list(self.settings['directory'].glob('*.json')))

    def test_changed_journal_cannot_redirect_vault(self):
        self.drive(lambda: self.d.status()['highest'] == 4)
        path = self.settings['directory'] / (str(self.d.mint) + '.json')
        data = json.loads(path.read_text())
        data['record']['policy']['vault'] = str(Pubkey.new_unique())
        path.write_text(json.dumps(data))
        self.d.fund()
        self.drive(expect_error=True)
        self.d.check(0, 0)
        self.assertEqual([r['opcode'] for r in self.b.trace], [0, 1, 1])


if __name__ == '__main__':
    unittest.main(verbosity=2)
