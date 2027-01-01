"""Read-only, single-use detector for a fresh direct Pump launch."""
import base64
import time
from solders.transaction import VersionedTransaction
import engine
import keeper
from markets import GENESIS, MAIN, PUMP, TOKEN22, K, Market, check

CREATE=bytes([214,144,76,236,95,139,49,180])
FINAL={"commitment":"finalized"}
LIMIT=100
WINDOW=900


def urls(settings):
    return list(dict.fromkeys(filter(None,[settings.get('rpc') or MAIN,settings.get('backup_rpc')])))


def checkpoint(settings,stop):
    # A finalized watermark alone would admit transactions already processed
    # before arming but not yet rooted. Use the highest fresh processed tip.
    check(settings.get('live') is True, 'Watching requires explicit mainnet arming.')
    floors=[]
    for url in urls(settings):
        if stop.is_set():raise engine.Stopped()
        rpc=engine.RPC(url)
        try:
            check(rpc.call('getGenesisHash')==GENESIS,'Wrong cluster for wallet watch.')
            root=rpc.call('getSlot',FINAL)
            stamp=rpc.call('getBlockTime',root)
            if type(stamp)!=int or not -5<=time.time()-stamp<=45:continue
            tip=rpc.call('getSlot',{'commitment':'processed'})
            if type(tip)!=int or not 0<tip-root<=125:continue
            # Prove history access now, before showing WATCHING.
            rows=rpc.call('getSignaturesForAddress',str(keeper.CREATOR),dict(FINAL,limit=1,minContextSlot=root))
            if not isinstance(rows,list):continue
            for _ in range(5):
                engine.nap(stop,0.25)
                nxt=rpc.call('getSlot',{'commitment':'processed','minContextSlot':tip})
                if type(nxt)==int and nxt>tip:
                    floors.append(nxt)
                    break
        except RuntimeError:
            continue
    check(floors,'No fresh, advancing mainnet history. Check RPC and PC clock before launching.')
    return max(floors)


def fields(data):
    pos=8
    for expected in (b'The Burning Goat',b'GOAT',None):
        if pos+4>len(data):return False
        n=int.from_bytes(data[pos:pos+4],'little')
        pos+=4
        if pos+n>len(data) or (expected is not None and data[pos:pos+n]!=expected):return False
        pos+=n
    return data[pos:pos+33]==bytes(keeper.CREATOR)+b'\0'


def candidates(sig,record):
    if record['meta']['err'] is not None:return []
    raw,fmt=record['transaction']
    check(fmt=='base64','Unknown transaction encoding. Use manual verification.')
    tx=VersionedTransaction.from_bytes(base64.b64decode(raw,validate=True))
    tx.sanitize()
    msg=tx.message
    keys=list(msg.account_keys)
    if keeper.CREATOR not in keys[:msg.header.num_required_signatures]:return []
    for group in ('writable','readonly'):
        keys.extend(map(K,(record['meta'].get('loadedAddresses') or {}).get(group,[])))
    matches=[]
    for ix in msg.instructions:
        if keys[ix.program_id_index]!=PUMP or not ix.data.startswith(CREATE):continue
        if len(ix.accounts)<16 or not fields(ix.data):continue
        market=Market(keys[ix.accounts[0]],TOKEN22)
        if [keys[ix.accounts[i]] for i in (2,5,7)]!=[market.curve,keeper.CREATOR,TOKEN22]:continue
        keeper.verify_creation(market,sig,record,keeper.CREATOR)
        matches.append(market)
    return matches


class Detector:
    def __init__(self,floor):
        self.floor=floor
        self.rejected=set()

    def history(self,rpc):
        rows=rpc.call('getSignaturesForAddress',str(keeper.CREATOR),dict(FINAL,limit=LIMIT))
        if len(rows)>=LIMIT and all(r['slot']>self.floor for r in rows):
            raise ValueError('Wallet history overflow. Disarmed. Verify and paste the exact mint manually.')
        return {r['signature']:r['slot'] for r in rows
                if r['slot']>self.floor and r['err'] is None and r['confirmationStatus']=='finalized'}

    def scan(self,rpc,stop):
        rows=self.history(rpc)
        matches={}
        for sig,slot in rows.items():
            if stop.is_set():raise engine.Stopped()
            if sig in self.rejected:continue
            tx=rpc.call('getTransaction',sig,dict(FINAL,encoding='base64',maxSupportedTransactionVersion=0))
            if tx is None:raise RuntimeError('Index pending')
            check(tx['slot']==slot and slot>self.floor,'Inconsistent creation slot. Disarmed.')
            for market in candidates(sig,tx):
                rpc.min_slot=max(slot,rpc.min_slot)
                _,accounts=rpc.batch([market.mint,market.curve],'finalized')
                if any(v is None for v in accounts.values()):raise RuntimeError('Missing launch accounts')
                keeper.check_launch(market,accounts)
                matches[str(market.mint)]=(sig,slot)
            if not matches:self.rejected.add(sig)
        if not matches:return None
        check(len(matches)==1,'Multiple new GOAT launches. Disarmed. Verify and paste the intended mint manually.')
        # Do not commit a match if newer history arrived during the checks.
        if rows!=self.history(rpc):raise RuntimeError('History changed')
        ca,(sig,slot)=next(iter(matches.items()))
        return ca,sig,slot


def watch(settings,floor,deadline,stop,notify):
    detector=Detector(floor)
    endpoints=urls(settings)
    failures=0
    last_root=0
    changed=time.monotonic()
    while not stop.is_set() and time.monotonic()<deadline:
        rpc=engine.RPC(endpoints[failures%len(endpoints)])
        try:
            check(rpc.call('getGenesisHash')==GENESIS,'Wallet watch stopped. Wrong cluster.')
            while not stop.is_set() and time.monotonic()<deadline:
                root=rpc.call('getSlot',FINAL)
                if root<last_root or (root==last_root and time.monotonic()-changed>15):
                    raise RuntimeError('Stalled RPC')
                if root>last_root:changed=time.monotonic()
                last_root=root
                if root>floor:
                    match=detector.scan(rpc,stop)
                    if match and not stop.is_set() and time.monotonic()<deadline:
                        return match
                if failures:notify('Wallet history restored. Watching for a new GOAT launch.')
                failures=0
                engine.nap(stop,1.0)
        except RuntimeError:
            failures+=1
            if failures==1:notify('Waiting for finalized history or RPC recovery. Check the connection before launch.')
            engine.nap(stop,min(failures,3))
    raise engine.Stopped()

