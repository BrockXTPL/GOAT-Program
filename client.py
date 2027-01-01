"""Synthetic GOAT lifecycle. Deployment is restricted to LiteSVM, Devnet or Testnet."""
from pathlib import Path
import struct
from solders import sysvar
from solders.instruction import AccountMeta, Instruction
from solders.keypair import Keypair
from solders.pubkey import Pubkey
from solders.system_program import ID as SYSTEM, create_account, CreateAccountParams
from solders.token import ID as TOKEN
from solders.transaction import Transaction

LOADER = Pubkey.from_string("BPFLoaderUpgradeab1e11111111111111111111111")
TOKEN_2022 = Pubkey.from_string("TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb")
LIVE_ELF = Path(__file__).with_name("goat.so")
TEST_ELF = Path(__file__).with_name("goat-test-only.so")
ELF = TEST_ELF  # Legacy test harness alias. Never the account-priced build.
INITIAL = 10**15
RESERVE = INITIAL // 2
u64 = lambda n: struct.pack("<Q", n)
u32 = lambda n: struct.pack("<I", n)
def acct(key, writable=False, signer=False):
    return AccountMeta(key, signer, writable)

def signed(network, instructions, extra=()):
    fee = network.payer
    tx = Transaction.new_signed_with_payer(instructions, fee.pubkey(), [fee, *extra], network.hash())
    if len(bytes(tx)) > 1232:
        raise ValueError("Oversized transaction")
    return tx

def create(network, key, length, owner, funded_size=None):
    return create_account(CreateAccountParams(from_pubkey=network.payer.pubkey(), to_pubkey=key,
                         lamports=network.rent(funded_size or length), space=length, owner=owner))

def deploy(network, elf=TEST_ELF):
    from solders.litesvm import LiteSVM
    local=isinstance(getattr(network, "vm", None),LiteSVM)
    if not local:
        clusters={
            "Devnet":("https://api.devnet.solana.com","EtWTRABZaYq6iMfeYKouRu166VU2xqa1wcaWoxPkrZBG"),
            "Testnet":("https://api.testnet.solana.com","4uhcVJyU9pJkvQyS88uRDiswHXSCkY3zQawwpjk2NsNY"),
        }
        log=getattr(network,"log",{})
        if (log.get("rpc"),log.get("genesis"))!=clusters.get(type(network).__name__) or elf not in (TEST_ELF,LIVE_ELF):
            raise RuntimeError("This test fixture requires a genesis-verified Devnet or Testnet driver")
    # Equivalent to a loader-v3 deployment. Keep the expendable test payer as
    # upgrade authority. Never use these keys for real tokens.
    pid, buf = Keypair(), Keypair()
    program, buffer = pid.pubkey(), buf.pubkey()
    code = elf.read_bytes()
    pd = Pubkey.find_program_address([bytes(program)], LOADER)[0]
    pay = network.payer.pubkey()
    network.send("Initialize loader buffer", [
        create(network, buffer, 37 + len(code), LOADER),
        Instruction(LOADER, u32(0), [acct(buffer, True), acct(pay)])], [buf])
    for offset in range(0, len(code), 900):
        chunk = code[offset:offset+900]
        data = u32(1) + u32(offset) + u64(len(chunk)) + chunk
        network.send(f"Write ELF at {offset}", [Instruction(LOADER, data,
                     [acct(buffer, True), acct(pay, False, True)])])
    if network.read(buffer)[37:] != code:
        raise RuntimeError("Loader buffer mismatch")
    network.send("Deploy program", [
        create(network, program, 36, LOADER),
        Instruction(LOADER, u32(2) + u64(len(code)), [
            acct(pay, True, True), acct(pd, True), acct(program, True), acct(buffer, True),
            acct(sysvar.RENT), acct(sysvar.CLOCK), acct(SYSTEM), acct(pay, False, True)
        ])], [pid])
    network.wait(2)
    if network.read(pd)[45:] != code:
        raise RuntimeError("Deployed bytes mismatch")
    return program

class Demo:
    def __init__(self, network, program, token_program=TOKEN, keeper=None):
        self.net, self.pid = network, program
        if token_program not in (TOKEN, TOKEN_2022):
            raise ValueError("Unsupported SPL token program")
        self.token_program=token_program
        self.payer = network.payer.pubkey()
        self.keeper = keeper.pubkey() if keeper is not None else self.payer
        self.signers = [] if self.keeper == self.payer else [keeper]
        self.state_key = Keypair()
        self.state = self.state_key.pubkey()
        self.authority = Pubkey.find_program_address([b"burn", bytes(self.state)], self.pid)[0]
        self.mint_key, self.vault_key, self.dev_key = Keypair(), Keypair(), Keypair()
        self.mint = self.mint_key.pubkey()
        self.vault = self.vault_key.pubkey()
        self.dev = self.dev_key.pubkey()

    def create_tokens(self, allocation=RESERVE, revoke=True, metadata=False, permanent_delegate=False):
        # SPL InitializeMint2, InitializeAccount3, MintToChecked,
        # SetAuthority(None), TransferChecked. These are fresh test tokens.
        a = acct
        net, pay, tp = self.net, self.payer, self.token_program
        if (metadata or permanent_delegate) and tp != TOKEN_2022:
            raise ValueError("These extensions require Token-2022")
        mint_size=234 if metadata else 202 if permanent_delegate else 82
        if metadata and permanent_delegate:
            raise ValueError("Choose one test fixture")
        extensions=[]
        if metadata:
            # Self-referential metadata pointer with no pointer authority.
            extensions.append(Instruction(tp,bytes([39,0])+bytes(32)+bytes(self.mint), [a(self.mint, True)]))
        if permanent_delegate:
            # Negative-test fixture. The burn program must reject this extension.
            extensions.append(Instruction(tp,bytes([35])+bytes(pay), [a(self.mint, True)]))
        immutable = [Instruction(tp,bytes([22]), [a(self.vault, True)])] if metadata else []
        net.send("Create synthetic mint and accounts", [
            create(net, self.mint, mint_size, tp, 512 if metadata else None), *extensions,
            Instruction(tp, bytes([20, 6]) + bytes(pay) + bytes([0]), [a(self.mint, True)]),
            create(net, self.dev, 165, tp),
            Instruction(tp, bytes([18]) + bytes(pay), [a(self.dev, True), a(self.mint)]),
            create(net, self.vault, 170 if metadata else 165, tp), *immutable,
            Instruction(tp, bytes([18]) + bytes(self.authority), [a(self.vault, True), a(self.mint)]),
        ], [self.mint_key, self.dev_key, self.vault_key])
        if metadata:
            # Initialize TokenMetadata while the test mint authority is still live.
            data = bytes([210,225,30,162,88,184,77,141])
            for field in (b"GOAT local test", b"DEMO", b"https://example.invalid/test"):
                data += u32(len(field))+field
            net.send("Initialize embedded test metadata", [Instruction(tp, data, [
                     a(self.mint, True), a(pay), a(self.mint), a(pay, False, True)])])
        mint = Instruction(tp, bytes([14]) + u64(INITIAL) + bytes([6]), [
            a(self.mint, True), a(self.dev, True), a(pay, False, True)])
        seal = Instruction(tp, bytes([6, 0, 0]), [a(self.mint, True), a(pay, False, True)])
        fund = Instruction(tp, bytes([12]) + u64(allocation) + bytes([6]), [
            a(self.dev, True), a(self.mint), a(self.vault, True), a(pay, False, True)])
        net.send("Mint, fund vault and finalize", [mint, seal, fund] if revoke else [mint, fund])

    def _accounts(self, init=False, reporter=None, sign=True, token=None, vault=None,
                  mint=None, auth=None, clock=sysvar.CLOCK):
        return [acct(self.state, True, init), acct(reporter or self.keeper, False, sign),
                acct(mint or self.mint, True), acct(vault or self.vault, True),
                acct(auth or self.authority), acct(token or self.token_program), acct(clock)]

    def ix(self, usd=None, slot=None, venue=None, **opts):
        """Initialization or signed simulated observation for the TEST_ONLY binary."""
        if usd is None:
            data = bytes([0])
        else:
            data = bytes([1]) + u64(self.net.slot() if slot is None else slot) + u64(usd)
            if venue is not None:
                data += bytes([venue])
        return Instruction(self.pid, data, self._accounts(init=usd is None, **opts))

    def observe_ix(self,curve,pool,base_vault,quote_vault,pyth):
        """The account-priced build takes neither a price nor an attested slot."""
        return Instruction(self.pid,bytes([1]),self._accounts()+[
            acct(k) for k in (curve,pool,base_vault,quote_vault,pyth)])

    def settle_ix(self, **opts):
        opts.setdefault("sign",False)
        return Instruction(self.pid,bytes([2]),self._accounts(**opts))

    def init(self, **opts):
        self.net.send("Initialize burn policy", [
            create(self.net, self.state, 120, self.pid), self.ix(**opts)], [self.state_key,*self.signers])

    def report(self, usd, **kwargs):
        return self.net.send(f"Test USD {usd:,}", [self.ix(usd, **kwargs)], self.signers)

    def fund(self,amount=RESERVE):
        """Transfer base units from the synthetic developer account to the vault."""
        ix=Instruction(self.token_program, bytes([12])+u64(amount)+bytes([6]), [
            acct(self.dev,True),acct(self.mint),acct(self.vault,True),acct(self.payer,False,True)])
        return self.net.send("Fund burn vault",[ix])

    def settle(self):
        return self.net.send("Settle confirmed burns",[self.settle_ix()])

    def status(self):
        state=self.net.read(self.state)
        if len(state)!=120 or state[0]!=71 or state[7] not in (1,2):
            raise ValueError("Invalid burn policy layout")
        return dict(paid=state[2],pending=state[3],highest=state[4],active=bool(state[5]),
                    venue=state[6],version=state[7],last_observation=struct.unpack_from("<Q",state,8)[0],
                    last_execution=struct.unpack_from("<Q",state,112)[0])

    def ledger(self):
        state = self.net.read(self.state)
        supply = struct.unpack_from("<Q", self.net.read(self.mint), 36)[0]
        vault = struct.unpack_from("<Q", self.net.read(self.vault), 64)[0]
        return state[2], supply, vault

    def check(self, tier, total_bps):
        burned = total_bps * (INITIAL // 10000)
        target = (tier, INITIAL - burned, RESERVE - burned)
        actual = self.ledger()
        if actual != target:
            raise RuntimeError(f"Expected {target}, got {actual}")
        return actual

    def addresses(self):
        return {k:str(getattr(self,k)) for k in ("pid","mint","dev","state","vault","authority","payer","keeper","token_program")}

