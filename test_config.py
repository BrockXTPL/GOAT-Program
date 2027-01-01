"""A clean checkout must not silently select a developer wallet."""
from unittest import TestCase
from unittest.mock import patch
from solders.pubkey import Pubkey
import engine
class ConfigTests(TestCase):
    def test_unset_creator_blocks_preflight_before_key_access(self):
        with patch.object(engine,'CREATOR',Pubkey.default()), patch.object(engine,'signing_key') as signer:
            with self.assertRaisesRegex(ValueError,'GOAT_CREATOR'):
                engine.preflight({'live':True})
            signer.assert_not_called()
