"""GOAT launch controller. Explicit live mode uses a dedicated fee-only wallet.

The GUI supplies a private local directory, a stop Event and emit(kind, **fields).
Never open a creator wallet. Every broadcast is durable before it leaves the process.
"""
from concurrent.futures import ThreadPoolExecutor, as_completed
from concurrent.futures import ThreadPoolExecutor as _ReadPool
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit
import base64
import hmac
import json
import os
import tempfile
import time

from solders.compute_budget import set_compute_unit_limit
from solders.hash import Hash
from solders.keypair import Keypair
from solders.signature import Signature
from solders.transaction import Transaction
from client import INITIAL, RESERVE
from keeper import (Policy, TEST_PAYER, verify_binary, signing_key, verify_creation,
                    check_launch, next_action)
from markets import (CREATOR, MAIN, TOKEN22, K, Market, RPC as _RPC, Pubkey, check,
                     raw, snapshot, uint)

FEE_FLOOR = 100_000
FINAL = "finalized"
CONF = "confirmed"
READ_DEADLINE = 4.5
_READS = _ReadPool(max_workers=12, thread_name_prefix="goat-read")

# Cumulative paid amounts for the release ELF, indexed by Policy.inspect's
# paid tier. Keep integer base units even for single-microtoken deposits.
_BURNED = tuple(bps * (INITIAL // 10_000) for bps in
                (0, 100, 250, 400, 600, 800, 1000, 1200, 1450, 1700, 2000,
                 2300, 2600, 2900, 3200, 3500, 3800, 4100, 4400, 4700, 5000))


class RPC(_RPC):
    """A wall-clock read deadline independent of the transport's socket timeout."""
    def call(self,method,*params):
        # A wire submission stays synchronous. A timed-out read may still be
        # draining inside urllib, but can never send or update our slot floor.
        if method == "sendTransaction":
            return super().call(method,*params)
        future=_READS.submit(super().call,method,*params)
        try:
            return future.result(timeout=READ_DEADLINE)
        except TimeoutError:
            future.cancel()
            raise RuntimeError("RPC read deadline exceeded.") from None


class Stopped(Exception):
    pass


def nap(stop, seconds):
    if stop.is_set() or stop.wait(seconds):
        raise Stopped()


@contextmanager
def lockfile(path):
    """Non-blocking advisory lock. The OS releases it even on a crash."""
    path = Path(path)
    with path.open("a+b") as f:
        if not f.tell():
            f.write(b"0")
            f.flush()
        f.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise ValueError("Another launcher is already running for this mint.") from None
        try:
            yield
        finally:
            f.seek(0)
            if os.name == "nt":
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(f, fcntl.LOCK_UN)


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def _write(path, value):
    # Atomic replace on the same volume. No secret key or serialized transaction.
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
        temp = Path(file.name)
        file.write(_json(value))
        file.flush()
        os.fsync(file.fileno())
    try:
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def _config(settings):
    check(CREATOR!=Pubkey.default() and CREATOR.is_on_curve(), "Set GOAT_CREATOR to the public creator address.")
    program, keeper = (K(str(settings[n]).strip()) for n in ("program", "keeper"))
    check(program not in (Pubkey.default(), keeper, CREATOR, TEST_PAYER), "Invalid program ID.")
    check(keeper.is_on_curve() and keeper not in (CREATOR, TEST_PAYER, Pubkey.default()),
          "A dedicated fee-only keeper is required.")
    check(isinstance(settings.get("live", False), bool), "Live mode must be a boolean.")
    keyfile = Path(settings["fee_key"])
    check(keyfile.is_absolute(), "Provide an absolute fee-only key path.")
    payer = signing_key(keyfile, keeper)
    urls = list(dict.fromkeys(filter(None, [settings.get("rpc") or MAIN, settings.get("backup_rpc")])))
    for url in urls:
        parsed = urlsplit(url)
        check(parsed.scheme == "https" and parsed.hostname and not parsed.username and not parsed.fragment,
              "RPC must be a valid HTTPS endpoint.")
    return program, payer, urls


def _balance(rpc, keeper):
    return rpc.call("getBalance", str(keeper), {"commitment": CONF})["value"]


def _rent(rpc):
    return tuple(rpc.call("getMinimumBalanceForRentExemption", n) for n in (120, 170))


def preflight(settings, *, require_new=False):
    """Read-only. Neither creates a policy nor starts a worker."""
    program, payer, urls = _config(settings)
    for url in urls:
        try:
            rpc = RPC(url)
            verify_binary(rpc, program)
            balance = _balance(rpc, payer.pubkey())
            floor = FEE_FLOOR + rpc.call("getMinimumBalanceForRentExemption",0)
            needed = sum(_rent(rpc)) + floor
            check(balance >= floor, f"Keeper needs at least {floor/1e9:.7f} SOL to resume.")
            if balance < needed:
                check(not require_new, f"New launch needs at least {needed/1e9:.7f} SOL in the fee wallet.")
                return (f"Immutable program verified. Fee-only keeper has {balance/1e9:.7f} SOL. "
                        f"Existing registrations can resume. New registrations need {needed/1e9:.7f} SOL.")
            return (f"Immutable mainnet program verified. Fee-only keeper has {balance/1e9:.7f} SOL. "
                    f"New registration reserve {needed/1e9:.7f} SOL including a fee buffer.")
        except RuntimeError:
            continue
    raise RuntimeError("Cannot reach the configured RPC endpoints.")


def discover(rpc, market, stop, hint=None, rejected=None):
    """Scan only creator history. An active mint can accumulate thousands of swaps before finality."""
    if rejected is None:
        rejected=set()
    if hint:
        candidates = [str(Signature.from_string(str(hint).strip()))]
    else:
        rows = rpc.call("getSignaturesForAddress", str(CREATOR), {"limit":25, "commitment":FINAL})
        candidates = [r["signature"] for r in rows[:25] if r.get("err") is None
                      and r["signature"] not in rejected]
    def fetch(sig):
        if stop.is_set():
            raise Stopped()
        try:
            record = rpc.call("getTransaction", sig, dict(encoding="base64", commitment=FINAL,
                                                        maxSupportedTransactionVersion=0))
        except RuntimeError as exc:
            if "-32015" not in str(exc):
                raise
            return False
        if not record:  # RPC has not yet indexed this transaction
            return None
        try:
            return {"signature":sig, "slot":verify_creation(market, sig, record)}
        except Exception:
            return False
    # At most three lookups in flight. A valid result need not wait for a slow
    # unrelated transaction. Never infer a match from a transaction label.
    pool = ThreadPoolExecutor(max_workers=3)
    try:
        failure=False
        for i in range(0,len(candidates),3):
            jobs={pool.submit(fetch,sig):sig for sig in candidates[i:i+3]}
            for future in as_completed(jobs):
                try:
                    result=future.result()
                except RuntimeError:
                    failure=True
                    continue
                if result:
                    return result
                if result is False:
                    if hint:
                        raise ValueError("The supplied transaction does not prove this mint's creation.")
                    rejected.add(jobs[future])
        if failure:
            raise RuntimeError("Creation history temporarily unavailable.")
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return None


class Engine:
    def __init__(self, settings, mint, emit, stop):
        self.emit, self.stop = emit, stop
        self.live = settings.get("live") is True
        self.watch_floor = settings.get("watch_floor")
        self.hint = str(settings.get("creation_signature") or "").strip()
        self.directory = Path(settings["directory"])
        check(self.directory.is_absolute(), "An absolute private runtime directory is required.")
        self.program, self.payer, self.urls = _config(settings)
        self.keeper = self.payer.pubkey()
        self.market = Market(K(str(mint).strip()), TOKEN22)
        check(self.market.mint.is_on_curve() and self.market.mint not in
              (self.keeper, self.program, CREATOR, TEST_PAYER, Pubkey.default()), "Invalid launch mint.")
        # The same mint, program and fee wallet always produce one state signer,
        # even if two processes race, use separate folders or lose their journals.
        domain = bytes(self.program) + bytes(self.market.mint)
        self.state = Keypair.from_seed(hmac.digest(self.payer.secret(), b"GOAT-state-v1" + domain, "sha256"))
        self.seal = hmac.digest(self.payer.secret(), b"GOAT-journal-v1" + domain, "sha256")
        self.policy = Policy(self.program, self.state.pubkey(), self.keeper, self.market)
        self.path = self.directory / (str(self.market.mint) + ".json")
        self.record = {"policy": self.policy.public(), "launch": None, "init": None, "operation": None}
        self.ready = False
        self.confirmed_registration = False
        self.last_message = ""
        self.last_slot = 0
        self.last_root = 0
        # Survives endpoint changes. A new run gets one initial snapshot.
        self.last_funding = None
        self.launch_notified = False
        self.root_changed = time.monotonic()
        self.rejected = set()
        self.pending_wire = {}
        self.price_errors = 0
        self.slot_changed = time.monotonic()

    def say(self, message):
        if self.last_message != message:
            self.emit("status", message=message)
            self.last_message = message

    def save(self):
        check(self.live, "Preview cannot change registration.")
        tag = hmac.digest(self.seal, _json(self.record), "sha256").hex()
        _write(self.path, {"record": self.record, "tag": tag})

    def restore(self):
        if not self.path.exists():
            return
        data = json.loads(self.path.read_text(encoding="utf-8"))
        record = data["record"]
        tag = hmac.digest(self.seal, _json(record), "sha256").hex()
        check(hmac.compare_digest(tag, data["tag"]) and record["policy"] == self.policy.public(),
              "Journal does not match this program, mint and keeper. Registration stopped.")
        check(not self.hint or self.hint == record["launch"]["signature"],
              "Creation transaction differs from the verified launch.")
        check(self.watch_floor is None, "Existing policy. Verify and use Arm paste to resume.")
        self.record = record

    def connect(self, url):
        # Never mix minimum-slot watermarks between confirmed and finalized reads.
        self.final, self.rpc = RPC(url), RPC(url)
        verify_binary(self.final, self.program)
        self.endpoint = url
        self.final.min_slot = max(self.last_root,self.final.min_slot)
        self.root_changed = time.monotonic()
        self.rpc.min_slot = self.last_slot
        self.slot_changed = time.monotonic()
        self.ready = False
        self.confirmed_registration = False
        self.rents = _rent(self.final)
        self.payer_rent = self.final.call("getMinimumBalanceForRentExemption",0)

    def finalized(self,keys):
        slot, accounts = self.final.batch(keys,FINAL)
        if slot > self.last_root:
            self.last_root, self.root_changed = slot, time.monotonic()
        elif slot < self.last_root or time.monotonic()-self.root_changed > 16:
            raise RuntimeError("Finalized RPC slot stalled or regressed.")
        return slot, accounts

    def identify(self):
        def read_mint():
            slot, accounts = self.finalized([self.market.curve, self.market.mint])
            if any(v is None for v in accounts.values()):
                return None
            # On resume, paid burns may already have reduced the supply.
            check_launch(self.market, accounts, active=True)
            return slot
        while not self.stop.is_set():
            launch = self.record["launch"]
            if not launch:
                with ThreadPoolExecutor(max_workers=2) as pool:
                    proof = pool.submit(discover, self.final, self.market, self.stop, self.hint, self.rejected)
                    seen = read_mint()
                    launch = proof.result()
            else:
                seen = read_mint()
            if launch and seen is not None and seen >= launch["slot"]:
                if self.watch_floor is not None:
                    check(self.hint and launch["signature"] == self.hint and launch["slot"] > self.watch_floor,
                          "Creation does not match the armed wallet watch.")
                self.record["launch"] = launch
                if self.live:
                    self.save()
                if not self.launch_notified:
                    self.launch_notified=True
                    self.emit("launch_verified",mint=str(self.market.mint),signature=launch["signature"],slot=launch["slot"])
                self.say("Finalized creation and creator signature verified.")
                return
            self.say("Waiting for finalized create_v2. For older or very busy launches supply the creation signature.")
            nap(self.stop, 1.5)
        raise Stopped()

    def submit(self, name, ixs, extra=()):
        check(self.live and self.record[name] is None, "Duplicate submission blocked.")
        if self.stop.is_set():
            raise Stopped()
        need = self.payer_rent + FEE_FLOOR + (sum(self.rents) if name == "init" else 0)
        # Independent reads. Both must finish and pass validation before signing.
        with ThreadPoolExecutor(max_workers=2) as pool:
            balance = pool.submit(_balance, self.rpc, self.keeper)
            bh = self.rpc.call("getLatestBlockhash", {"commitment": CONF, "minContextSlot": self.rpc.min_slot})
            check(balance.result() >= need, f"Insufficient fee-only balance. Need {need/1e9:.7f} SOL.")
        if self.stop.is_set():
            raise Stopped()
        v = bh["value"]
        tx = Transaction.new_signed_with_payer([set_compute_unit_limit(400_000), *ixs],
            self.keeper, [self.payer, *extra], Hash.from_string(v["blockhash"]))
        payload = bytes(tx)
        check(len(payload) <= 1232, "Oversized transaction.")
        sig = str(tx.signatures[0])
        self.record[name] = dict(signature=sig, expiry=v["lastValidBlockHeight"], blockhash=v["blockhash"])
        self.save()
        if self.stop.is_set():
            raise Stopped()
        args=(base64.b64encode(payload).decode(),
              dict(encoding="base64", preflightCommitment=CONF, minContextSlot=self.rpc.min_slot, maxRetries=8))
        self.pending_wire[sig]=[args,time.monotonic(),0,self.endpoint]
        result = self.rpc.call("sendTransaction", *args)
        check(result == sig, "RPC returned a mismatched signature. Check the journal before retrying.")
        self.say("Registration submitted." if name == "init" else "Keeper transaction submitted.")

    def reconcile(self, name):
        pending = self.record[name]
        if not pending:
            return None
        status = self.rpc.call("getSignatureStatuses", [pending["signature"]],
                               {"searchTransactionHistory": True})["value"][0]
        if status:
            level = status.get("confirmationStatus")
            if status.get("err") is not None:
                if level != FINAL:
                    return "waiting"
                err = status["err"]
                self.record[name] = None
                self.pending_wire.pop(pending["signature"],None)
                self.save()
                detail=err.get("InstructionError") if isinstance(err,dict) else None
                code=detail[1].get("Custom") if isinstance(detail,list) and len(detail)==2 and isinstance(detail[1],dict) else None
                if name=="operation" and code in (17,18,34,37,40,46,48) and self.price_errors<3:
                    self.price_errors+=1
                    self.say("Refreshing the market after a rejected observation.")
                    return "expired"
                raise ValueError("Transaction failed on-chain. Inspect the finalized result before restarting.")
            if level in (CONF, FINAL):
                self.rpc.min_slot = max(self.rpc.min_slot, status["slot"])
                if name == "operation":
                    self.record[name] = None
                    self.price_errors=0
                    self.pending_wire.pop(pending["signature"],None)
                    self.save()
                return level
        if not status and self.final.call("getBlockHeight", {"commitment": FINAL}) > pending["expiry"]:
            # Never replace a possibly landed registration until the NEXT
            # finalized read checks the same deterministic state address.
            self.record[name] = None
            self.pending_wire.pop(pending["signature"],None)
            self.save()
            return "expired"
        wire=self.pending_wire.get(pending["signature"])
        if not status and wire and wire[2]<2 and not self.stop.is_set() and (
                self.endpoint != wire[3] or time.monotonic()-wire[1]>5):
            # Only relay an identical signed packet, never re-sign an unknown transaction.
            wire[1]=time.monotonic()
            wire[2]+=1
            wire[3]=self.endpoint
            result=self.rpc.call("sendTransaction",*wire[0])
            check(result==pending["signature"],"Relay signature mismatch.")
        return "waiting"

    def funding_snapshot(self, slot, a):
        """A single finalized bank must prove the mint, policy and actual vault."""
        p = self.policy
        check(all(a.get(k) is not None for k in (p.state, p.vault, self.market.curve, self.market.mint)),
              "Incomplete finalized vault snapshot.")
        s = p.inspect(a)
        check_launch(self.market, a, active=s["active"])
        # A burn can land before the deposit is first visible to this process.
        # Other holders' burns must never count towards the committed reserve.
        burned = _BURNED[s["paid"]]
        received = s["balance"] + burned
        supply = uint(raw(a[self.market.mint], TOKEN22, 82), 36)
        check(s["balance"] <= supply <= INITIAL - burned and
              (not s["active"] or received >= RESERVE), "Inconsistent finalized token totals.")
        old = self.last_funding
        if old:
            if (slot < old["slot"] or received < old["received"] or burned < old["burned"] or
                (slot == old["slot"] and (received, burned) != (old["received"], old["burned"]))):
                raise RuntimeError("Finalized vault history regressed or conflicted.")
        return dict(slot=slot, mint=str(self.market.mint), vault=str(p.vault),
                    received=received, balance=s["balance"], burned=burned,
                    remaining=max(0, RESERVE - received), full=received >= RESERVE,
                    initial=old is None)

    def publish_funding(self, snapshot):
        old = self.last_funding
        self.last_funding = snapshot
        if old is None or snapshot["received"] > old["received"]:
            self.emit("funding", **snapshot)

    def poll_funding(self, status):
        # A confirmed change only triggers a read. Never advertise that fork's
        # balance, and keep polling until the deposit finalizes or disappears.
        if not self.ready or self.stop.is_set():
            return
        previous = self.last_funding
        received = status["balance"] + _BURNED[status["paid"]]
        if previous and received <= previous["received"] and (
                status["paid"] < 20 or previous["burned"] == RESERVE):
            return
        p = self.policy
        slot, a = self.finalized([p.state, p.vault, self.market.curve, self.market.mint])
        self.publish_funding(self.funding_snapshot(slot, a))

    def registration(self):
        p = self.policy
        slot, a = self.finalized([p.state, p.vault, self.market.curve, self.market.mint])
        if a[p.state] is not None:
            funding = self.funding_snapshot(slot, a)
            self.rpc.min_slot = max(slot, self.rpc.min_slot)
            if self.record["init"] is not None:
                self.pending_wire.pop(self.record["init"]["signature"],None)
                self.record["init"] = None
                self.save()
            self.ready = True
            self.emit("registered", policy=p.public())
            self.publish_funding(funding)
            return True
        if self.last_funding is not None:
            raise RuntimeError("Previously finalized registration disappeared.")
        if self.record["init"] is not None:
            # A successful confirmed signature need not be looked up on every
            # poll. Still require the finalized account before showing a vault.
            if self.confirmed_registration:
                return True
            level = self.reconcile("init")
            self.say("Waiting for finalized vault registration.")
            self.confirmed_registration = level in (CONF, FINAL)
            return self.confirmed_registration
        check_launch(self.market, a)
        self.submit("init", p.init(self.rents[0]), [self.state])
        return False

    def tick(self):
        p = self.policy
        operation=self.reconcile("operation")
        slot, a = self.rpc.batch([p.state, p.vault, *self.market.keys], CONF)
        if slot > self.last_slot:
            self.last_slot, self.slot_changed = slot, time.monotonic()
        elif time.monotonic() - self.slot_changed > 20:
            raise RuntimeError("RPC stalled.")
        if a[p.state] is None and not self.ready:
            self.confirmed_registration = False
            return False
        try:
            action, status = next_action(p, slot, a)
        except ValueError:
            # Feed staleness or migration can block price reads, not receipt
            # verification. The real state and vault must still pass inspect.
            if self.ready:
                self.poll_funding(p.inspect(a))
            raise
        if self.ready:
            self.emit("tick", status=status, slot=slot)
        if operation not in ("waiting", "expired") and action and not self.record["operation"]:
            # Reconciliation can have advanced min_slot beyond the snapshot.
            if slot >= self.rpc.min_slot:
                self.submit("operation", [p.ix(action)])
        # Submit time-sensitive keeper work before any extra receipt read.
        self.poll_funding(status)
        return (operation not in ("waiting", "expired") and status["paid"] == 20 and
                self.ready and self.last_funding["burned"] == RESERVE)

    def loop(self):
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        with lockfile(self.path.with_suffix(".lock")):
            self.restore()
            failures = 0
            cursor = 0
            while not self.stop.is_set():
                try:
                    self.connect(self.urls[cursor])
                    self.identify()
                    if not self.live:
                        slot,a = self.rpc.batch(self.market.keys)
                        snap = snapshot(self.market,a,creator=CREATOR)
                        self.say(f"Read-only preview. Current mint value USD {snap['cap_usd']:,}. No registration submitted.")
                        return
                    while not self.stop.is_set():
                        if self.ready or self.registration():
                            try:
                                if self.tick():
                                    self.say("Burn schedule complete.")
                                    return
                            except ValueError as exc:
                                # An unavailable price must not prevent later catch-up.
                                if str(exc) not in ("waiting for complete migration","required account unavailable",
                                                   "stale or uncertain Pyth quote","no liquid quote","empty real quote vault"):
                                    raise
                                self.say("Waiting for usable market and oracle data.")
                        failures = 0
                        nap(self.stop, 1.25 if self.ready else 0.65)
                except RuntimeError:
                    failures += 1
                    cursor = (cursor+1) % len(self.urls)
                    self.say("RPC unavailable. Reconciling outstanding signatures before retrying.")
                    nap(self.stop, min(10, 0.5 * 2**min(failures-1,5)))


def run(settings, mint_text, emit, stop):
    """Blocking controller for one worker thread. Only literal live=True permits broadcast."""
    try:
        if not stop.is_set():
            Engine(settings, mint_text, emit, stop).loop()
    except Stopped:
        return
    except ValueError as exc:
        emit("error", message=str(exc))
    except Exception as exc:
        # Avoid leaking file paths, RPC credentials or untrusted response bodies.
        emit("error", message=f"Launcher stopped safely ({type(exc).__name__}).")
