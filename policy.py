# Read-only validation extracted from the GOAT keeper. No transaction construction.
from dataclasses import dataclass
from hashlib import sha256
import struct
from markets import raw,pk,uint,check,ata,pda,K,Pubkey,GENESIS,CREATOR,vault_layout,Market,TOKEN22,PUMP
RESERVE=500_000_000_000_000
LOADER=K("BPFLoaderUpgradeab1e11111111111111111111111")
RELEASE='6c825d4b0b019457ee504c0e23f2d917848efe7a431fdb6bf3e8a416aa5e09d0'
def check_launch(m,a,*,active=False):
    """Only standard SOL Token-2022 launches, with matching creator and embedded metadata."""
    curve=raw(a[m.curve],PUMP,115)
    check(curve[:8]==bytes([23,183,248,55,96,216,172,96]) and pk(curve,49)==CREATOR,'wrong creator or curve')
    check(not curve[81] and pk(curve,83) in (Pubkey.default(),K('So11111111111111111111111111111111111111112')) and uint(curve,40)==10**15,'unsupported curve')
    mint=raw(a[m.mint],TOKEN22,238)
    minimum=0 if active else RESERVE
    check(mint[:4]==mint[46:50]==bytes(4) and mint[44:46]==bytes([6,1]) and minimum<=uint(mint,36)<=2*RESERVE,'mint authority, freeze, decimals or supply')
    check(mint[165]==1 and len(mint)!=355,'unsupported mint layout')
    i=166
    found=set()
    while i<len(mint):
        kind,n=struct.unpack_from('<HH',mint,i)
        i+=4
        d=mint[i:i+n]
        check(len(d)==n and kind in (18,19) and kind not in found and d[:32]==bytes(32) and pk(d,32)==m.mint,'unsupported or mutable metadata')
        if kind==18:check(n==64,'pointer length')
        else:
            check(n>=80,'short metadata')
            j=64
            for expected in (b'The Burning Goat',b'GOAT'):
                length=struct.unpack_from('<I',d,j)[0];j+=4
                check(length==len(expected) and d[j:j+length]==expected,'on-chain name/symbol mismatch')
                j+=length
        found.add(kind);i+=n
    check(found=={18,19},'need self-referential metadata')

@dataclass(frozen=True)
class Policy:
    program:Pubkey
    state:Pubkey
    keeper:Pubkey
    market:Market
    @property
    def authority(self):return pda(self.program,b'burn',self.state)
    @property
    def vault(self):return ata(self.authority,self.market.token,self.market.mint)
    def public(self):
        return dict(program=str(self.program),state=str(self.state),keeper=str(self.keeper),
                    mint=str(self.market.mint),creator=str(CREATOR),authority=str(self.authority),
                    vault=str(self.vault),token=str(self.market.token))
    @classmethod
    def load(cls,cfg):
        p=cls(K(cfg['program']),K(cfg['state']),K(cfg['keeper']),Market(K(cfg['mint']),TOKEN22))
        check(p.public()==cfg,'configuration mismatch')
        return p
    def inspect(self,a):
        d=raw(a[self.state],self.program,120)
        check(len(d)==120 and d[0]==71 and d[7]==1,'wrong state or test build')
        check((pk(d,16),pk(d,48),pk(d,80))==(self.keeper,self.market.mint,self.vault),'state binding mismatch')
        check(0<=d[2]<=d[4]<=20 and d[3]<=20 and d[5]<=1 and d[6]<=2,'invalid state')
        v=raw(a[self.vault],self.market.token,165)
        check(d[1]==Pubkey.find_program_address([b'burn',bytes(self.state)],self.program)[1] and
              (d[5] or not d[2]),'invalid policy')
        check(vault_layout(v,self.market.token) and pk(v,0)==self.market.mint and pk(v,32)==self.authority and v[108]==1 and
              v[72:76]==v[109:113]==v[129:133]==bytes(4),'bad vault')
        return dict(paid=d[2],pending=d[3],highest=d[4],active=bool(d[5]),venue=d[6],
                    balance=uint(v,64),last=uint(d,112))

def verify_binary(rpc,program):
    check(rpc.call('getGenesisHash')==GENESIS,'wrong cluster')
    pd=pda(LOADER,program)
    _,a=rpc.batch([program,pd],'finalized')
    pr=raw(a[program],LOADER,36);data=raw(a[pd],LOADER,45)
    check(a[program]['executable'] and pr[:4]==bytes([2,0,0,0]) and pk(pr,4)==pd and data[:4]==bytes([3,0,0,0]),'not loader v3')
    check(data[12]==0,'program must first be independently verified and immutable')
    check(sha256(data[45:45+15120]).hexdigest()==RELEASE and not any(data[45+15120:]),'unexpected program bytes')
