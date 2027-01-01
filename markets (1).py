"""Read-only SOL-pair adapter. No token-list discovery or symbol-based routing."""
import base64, json, struct, urllib.request, urllib.error, time, hashlib
from dataclasses import dataclass
from solders.pubkey import Pubkey
from solders.token import ID as SPL
from solders import sysvar
K=Pubkey.from_string
PUMP=K("6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P")
SWAP=K("pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA")
TOKEN22=K("TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb")
SOL=K("So11111111111111111111111111111111111111112")
ATA=K("ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL")
PYTH=K("7UVimffxr9ow1uXYxsr4LHAcV58mLzhmwaeKvJ1pjLiE")
RECEIVER=K("rec5EKMGg6MxZYaMdyBfgwp4d5rB9T1VQH5pJv5LtFJ")
FEED=bytes.fromhex('ef0d8b6fda2ceba41da15d4095d1da392a0d2f8ed0c6c7bc0f4cfac8c280b56d')
import os
# A checkout has no connection to an operator until configured externally.
CREATOR=K(os.environ['GOAT_CREATOR'].strip()) if os.getenv('GOAT_CREATOR','').strip() else Pubkey.default()
MAIN='https://api.mainnet-beta.solana.com'
GENESIS='5eykt4UsFv8P8NJdTREpY1vzqKqZKvdpKuc147dw2N9d'
def check(ok,why):
    if not ok: raise ValueError(why)
def pda(program,*seeds):
    return Pubkey.find_program_address([bytes(s) for s in seeds],program)[0]
def ata(owner,token,mint):return pda(ATA,owner,token,mint)
def uint(d,i):return struct.unpack_from('<Q',d,i)[0]
def pk(d,i):return Pubkey.from_bytes(d[i:i+32])

class RPC:
    def __init__(self,url=MAIN):
        check(url.startswith('https://'),"HTTPS required")
        self.url=url
        self.min_slot=0
    def call(self,method,*params):
        body=json.dumps({'id':1,'jsonrpc':'2.0','method':method,'params':params}).encode()
        try:
            req=urllib.request.Request(self.url,body,{'Content-Type':'application/json'})
            with urllib.request.urlopen(req,timeout=12) as f: out=json.load(f)
        except Exception as e:raise RuntimeError(method+': '+type(e).__name__) from None
        if 'error' in out: raise RuntimeError(f"{method} RPC error {out['error'].get('code')}")
        return out['result']
    def batch(self,keys,commit='confirmed'):
        keys=list(keys)
        r=self.call('getMultipleAccounts',list(map(str,keys)),dict(encoding='base64',commitment=commit,minContextSlot=self.min_slot))
        slot=r['context']['slot']
        check(slot>=self.min_slot and len(keys)==len(r['value']),'stale or incomplete batch')
        self.min_slot=slot
        return slot,dict(zip(keys,r['value']))

def raw(acct,owner=None,n=0):
    check(acct is not None,'required account unavailable')
    if owner: check(acct['owner']==str(owner),'account owner mismatch')
    d=base64.b64decode(acct['data'][0],validate=True)
    check(len(d)>=n,'short account')
    return d

def vault_layout(v,token):
    return len(v)==165 or (token==TOKEN22 and len(v)==170 and v[165:]==bytes([2,7,0,0,0]))

@dataclass(frozen=True)
class Market:
    mint:Pubkey
    token:Pubkey
    def __post_init__(self):
        check(self.token in (SPL,TOKEN22),'unsupported mint owner')
    @property
    def curve(self):return pda(PUMP,b'bonding-curve',self.mint)
    @property
    def authority(self):return pda(PUMP,b'pool-authority',self.mint)
    @property
    def pool(self):return pda(SWAP,b'pool',bytes(2),self.authority,self.mint,SOL)
    @property
    def base(self):return ata(self.pool,self.token,self.mint)
    @property
    def quote(self):return ata(self.pool,SPL,SOL)
    @property
    def extras(self):return [self.curve,self.pool,self.base,self.quote,PYTH]
    @property
    def keys(self):return [self.mint,*self.extras,sysvar.CLOCK]

def price(r,now):
    d=raw(r,RECEIVER,134)
    check(len(d)==134 and d[:8]==bytes.fromhex('22f123639d7ef4cd') and d[40]==1 and d[41:73]==FEED,'invalid Pyth account')
    px,conf,exp,published=struct.unpack_from('<qQiq',d,73)
    check(exp==-8 and px>0 and 100*conf<=px and 0<=now-published<=90,'stale or uncertain Pyth quote')
    return px,published

def snapshot(m,a,creator=None):
    mint=raw(a[m.mint],m.token,82)
    check(mint[44:46]==bytes([6,1]) and 0<uint(mint,36)<=10**15,'unsupported mint')
    d=raw(a[m.curve],PUMP,115)
    check(d[:8]==bytes([23,183,248,55,96,216,172,96]) and d[48] in (0,1) and not d[81] and pk(d,83) in (SOL,Pubkey.default()) and uint(d,40)==10**15,'unsupported curve')
    if creator:check(pk(d,49)==creator,'creator mismatch')
    now=struct.unpack_from('<q',raw(a[sysvar.CLOCK],n=40),32)[0]
    px,published=price(a[PYTH],now)
    if not d[48]:
        base,quote=uint(d,8),uint(d,16)
        venue=1
    else:
        check(d[8:40]==bytes(32),'waiting for complete migration')
        p=raw(a[m.pool],SWAP,245)
        check(len(p) in (245,261,271) or len(p)>=287,'truncated pool')
        check(p[8]==Pubkey.find_program_address([b'pool',bytes(2),bytes(m.authority),bytes(m.mint),bytes(SOL)],SWAP)[1],'pool bump')
        check(p[:8]==bytes([241,154,109,4,17,177,109,188]) and p[9:11]==bytes(2) and pk(p,11)==m.authority and pk(p,43)==m.mint and pk(p,75)==SOL and pk(p,139)==m.base and pk(p,171)==m.quote and p[243]==0,'noncanonical pool')
        def amount(addr,token,mint):
            v=raw(a[addr],token,165)
            check(vault_layout(v,token) and pk(v,0)==mint and pk(v,32)==m.pool and v[108]==1,'bad pool vault')
            check(v[72:76]==v[129:133]==bytes(4) and int.from_bytes(v[109:113],'little')==int(mint==SOL),'unexpected pool vault flags')
            return uint(v,64)
        base=amount(m.base,m.token,m.mint)
        quote=amount(m.quote,SPL,SOL)
        check(quote>0,'empty real quote vault')
        if len(p)>=287:check(quote>uint(p,271)+uint(p,279),'no liquid quote')
        if len(p)>=261:quote+=int.from_bytes(p[245:261],'little',signed=True)
        venue=2
    check(base>0 and 0<quote<2**64,'no liquidity')
    return dict(venue=venue,cap_usd=quote*px*uint(mint,36)//(10**17*base),sol_usd_e8=px,published=published,age=now-published,base_units=base,quote_lamports=quote)

def discover(rpc,mint):
    _,a=rpc.batch([mint])
    check(a[mint] is not None,'mint not found')
    return Market(mint,K(a[mint]['owner']))

if __name__=='__main__':
    import sys
    rpc=RPC()
    m=discover(rpc,K(sys.argv[1]))
    slot,a=rpc.batch(m.keys)
    print(json.dumps(dict(mint=str(m.mint),curve=str(m.curve),pool=str(m.pool),slot=slot,**snapshot(m,a)),indent=2))
