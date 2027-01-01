"""Compare the program with exact integer arithmetic using synthetic accounts."""
from bisect import bisect_right
import random,struct,unittest
from client import INITIAL
from test_local import CAPS
import test_accounts

class PricingChecks(unittest.TestCase):
    def test_product_against_python_unbounded_integers(self):
        case=test_accounts.AccountPricing()
        case.setUp()
        rng=random.Random(519359)
        m=case.vm.get_account(case.d.mint)
        for index in range(480):
            base=rng.randrange(1,INITIAL)
            supply=rng.randrange(base,INITIAL+1)
            px=rng.randrange(1,2**63)
            threshold=CAPS[index%len(CAPS)]
            boundary=(threshold*10**17*base+px*supply-1)//(px*supply)
            quote=(rng.randrange(1,2**63) if index%4==3 else
                   max(1,min(2**63-1,boundary+(index//len(CAPS))%3-1)))
            mint=bytearray(m.data)
            struct.pack_into('<Q',mint,36,supply)
            case.install(case.d.mint,m.owner,mint,m.lamports)
            case.oracle(price=px,confidence=1)
            case.swap(quote=quote,base=base,px=px)
            case.observe()
            expected=bisect_right(CAPS,(quote*supply*px)//(10**17*base))
            self.assertEqual(case.d.status()['pending'],expected,(index,quote,supply,px,base))

if __name__=='__main__':
    unittest.main(verbosity=2)
