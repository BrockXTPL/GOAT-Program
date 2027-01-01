"""Finalized reserve notices with synthetic account buffers and real Policy.inspect.

No signing, secret keys, RPC requests or transactions.
"""
import base64
import struct
import threading
import time
import unittest
from unittest.mock import Mock, patch

import engine
from client import INITIAL, RESERVE, Pubkey, u32, u64
from keeper import Policy
from markets import CREATOR, PUMP, TOKEN22, Market


def account(owner, data):
    return dict(owner=str(owner), data=[base64.b64encode(data).decode(), 'base64'])


class Funding(unittest.TestCase):
    def setUp(self):
        self.events = []
        m = Market(Pubkey.new_unique(), TOKEN22)
        p = self.policy = Policy(Pubkey.new_unique(), Pubkey.new_unique(), Pubkey.new_unique(), m)
        x = self.x = object.__new__(engine.Engine)
        x.policy, x.market = p, m
        x.emit = lambda event, **kw: self.events.append((event, kw))
        x.stop = threading.Event()
        x.final, x.rpc = Mock(), Mock()
        x.rpc.min_slot = 0
        x.last_root = x.last_slot = 0
        x.root_changed = x.slot_changed = time.monotonic()
        x.record = dict(init=None, operation=None)
        x.ready = False
        x.last_funding = None

    def accounts(self, balance=0, paid=0, *, supply=None, active=None, highest=None):
        p = self.policy
        m = p.market
        if active is None:
            active = bool(paid)
        if highest is None:
            highest = paid
        if supply is None:
            supply = INITIAL - engine._BURNED[paid]
        bump = Pubkey.find_program_address([b'burn', bytes(p.state)], p.program)[1]
        state = (bytes([71, bump, paid, 0, highest, active, 1, 1]) + bytes(8) +
                 bytes(p.keeper) + bytes(m.mint) + bytes(p.vault) + bytes(8))
        vault = bytearray(170)
        vault[:72] = bytes(m.mint) + bytes(p.authority) + u64(balance)
        vault[108] = 1
        vault[165:] = bytes([2, 7, 0, 0, 0])
        mint = bytearray(166)
        mint[36:46] = u64(supply) + bytes([6, 1])
        mint[165] = 1
        ptr = bytes(32) + bytes(m.mint)
        meta = ptr + b''.join(u32(len(v))+v for v in (b'The Burning Goat', b'GOAT', b'')) + bytes(4)
        mint += struct.pack('<HH', 18, len(ptr)) + ptr + struct.pack('<HH', 19, len(meta)) + meta
        curve = bytearray(115)
        curve[:8] = bytes.fromhex('17b7f83760d8ac60')
        curve[40:48] = u64(INITIAL)
        curve[49:81] = bytes(CREATOR)
        return {p.state:account(p.program, state), p.vault:account(TOKEN22, vault),
                m.mint:account(TOKEN22, mint), m.curve:account(PUMP, curve)}

    def finalized(self, slot, accounts):
        self.x.final.batch.return_value = slot, accounts

    def register(self, slot=100, **kwargs):
        self.finalized(slot, self.accounts(**kwargs))
        self.assertTrue(self.x.registration())

    def poll(self, slot, accounts, confirmed=None):
        self.finalized(slot, accounts)
        self.x.poll_funding(self.policy.inspect(confirmed or accounts))

    def notices(self):
        return [info for event, info in self.events if event == 'funding']

    def test_partial_full_and_excess_only_emit_for_new_receipts(self):
        self.register()
        first, = self.notices()
        self.assertEqual([event for event, _ in self.events], ['registered', 'funding'])
        self.assertTrue(first['initial'])
        self.assertEqual(first['remaining'], RESERVE)
        self.assertEqual(first['mint'], str(self.policy.market.mint))
        self.assertEqual(first['vault'], str(self.policy.vault))
        self.poll(101, self.accounts(RESERVE-1))
        self.poll(102, self.accounts(RESERVE-1))
        self.poll(103, self.accounts(RESERVE))
        self.poll(104, self.accounts(RESERVE-60*10**12, paid=4))
        self.register(105, balance=RESERVE-60*10**12, paid=4)
        self.poll(106, self.accounts(RESERVE-60*10**12+1, paid=4))
        self.assertEqual([(r['slot'], r['full'], r['remaining']) for r in self.notices()],
                         [(100, False, RESERVE), (101, False, 1), (103, True, 0), (106, True, 0)])
        self.assertEqual(self.notices()[-1]['received'], RESERVE+1)
        self.assertTrue(all(not n['initial'] for n in self.notices()[1:]))
        for call in self.x.final.batch.call_args_list:
            self.assertEqual(call.args[1], 'finalized')

    def test_burn_before_first_snapshot_or_between_reads(self):
        self.register(balance=440*10**12, paid=4, highest=10)
        n, = self.notices()
        self.assertEqual((n['balance'], n['burned'], n['received'], n['full']),
                         (440*10**12, 60*10**12, RESERVE, True))
        self.x.last_funding = None
        self.register(101, balance=0, paid=20)
        self.assertEqual(self.notices()[-1]['received'], RESERVE)
        self.assertTrue(self.notices()[-1]['full'])

    def test_external_burn_does_not_supply_reserve(self):
        self.register(balance=100, supply=INITIAL-60*10**12, highest=4)
        n, = self.notices()
        self.assertEqual((n['received'], n['burned'], n['remaining']), (100, 0, RESERVE-100))

    def test_confirmed_fork_disappears_and_real_deposit_later_finalizes(self):
        self.register()
        self.poll(101, self.accounts(), self.accounts(RESERVE))
        self.poll(102, self.accounts())
        self.assertEqual(len(self.notices()), 1)
        self.poll(103, self.accounts(1), self.accounts(RESERVE))
        self.assertFalse(self.notices()[-1]['full'])
        self.poll(104, self.accounts(440*10**12, paid=4))
        self.assertEqual([n['received'] for n in self.notices()], [0, 1, RESERVE])

    def test_reorg_or_conflicting_root_never_announces(self):
        self.register(balance=25)
        for slot, amount in ((99, 30), (100, 30), (101, 10)):
            with self.assertRaises(RuntimeError):
                self.poll(slot, self.accounts(amount), self.accounts(RESERVE))
        self.finalized(102, {self.policy.state:None})
        with self.assertRaisesRegex(RuntimeError, 'disappeared'):
            self.x.registration()
        self.assertEqual(len(self.notices()), 1)

    def test_foreign_account_and_inconsistent_balances_rejected(self):
        self.register()
        wrong = self.accounts(RESERVE)
        wrong[self.policy.vault] = wrong[self.policy.market.mint]
        for bad in (wrong, self.accounts(RESERVE+1, supply=RESERVE),
                    self.accounts(1, active=True), self.accounts(RESERVE, paid=4, supply=INITIAL)):
            with self.assertRaises(ValueError):
                self.poll(101, bad, self.accounts(RESERVE))
        self.assertEqual(len(self.notices()), 1)

    def test_receipt_visible_even_if_quote_fails(self):
        self.register()
        data = self.accounts(RESERVE)
        self.x.rpc.batch.return_value = 150, data
        self.finalized(110, data)
        with patch('keeper.snapshot', side_effect=ValueError('stale or uncertain Pyth quote')):
            with self.assertRaisesRegex(ValueError, 'stale'):
                self.x.tick()
        self.assertTrue(self.notices()[-1]['full'])

    def test_schedule_complete_waits_for_finality(self):
        self.register()
        done = self.accounts(0, paid=20)
        self.x.rpc.batch.return_value = 150, done
        self.finalized(110, self.accounts())
        self.assertFalse(self.x.tick())
        self.assertFalse(self.notices()[-1]['full'])
        self.finalized(150, done)
        self.assertTrue(self.x.tick())
        self.assertTrue(self.notices()[-1]['full'])
        self.assertEqual(self.notices()[-1]['burned'], RESERVE)


if __name__ == '__main__':
    unittest.main(verbosity=2)
