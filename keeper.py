"""GOAT keeper. Read-only by default. Never give it the creator key."""
import argparse, os, time, json, base64, struct
from hashlib import sha256
from pathlib import Path
from dataclasses import dataclass
from bisect import bisect_right
from solders.transaction import Transaction,VersionedTransaction
from solders.keypair import Keypair
from solders.hash import Hash
from solders.system_program import ID as SYSTEM, create_account, CreateAccountParams
from solders.instruction import Instruction
from solders.compute_budget import set_compute_unit_limit
from markets import (raw,pk,uint,check,ata,pda,K,Pubkey,RPC,MAIN,GENESIS,CREATOR,vault_layout,
                     Market,TOKEN22,ATA,PUMP,sysvar,snapshot)
from client import LOADER,LIVE_ELF,acct,RESERVE
CAPS=(30000,50000,75000,100000,150000,250000,500000,750000,1000000,2000000,
      5000000,10000000,25000000,50000000,100000000,250000000,500000000,1000000000,5000000000,10000000000)
TEST_PAYER=K(os.environ['GOAT_TEST_PAYER'].strip()) if os.getenv('GOAT_TEST_PAYER','').strip() else Pubkey.default()
RELEASE='6c825d4b0b019457ee504c0e23f2d917848efe7a431fdb6bf3e8a416aa5e09d0'
def emit(**kw):print(json.dumps(dict(timestamp=int(time.time()),**kw)),flush=True)

def verify_creation(m,signature,result,creator=CREATOR):
    """Require direct Pump create_v2 signed by both the launch wallet and mint."""
    check(result and result['meta'] and result['meta']['err'] is None,'creation transaction missing or failed')
    encoded,fmt=result['transaction']
    check(fmt=='base64','transaction encoding')
    tx=VersionedTransaction.from_bytes(base64.b64decode(encoded,validate=True))
    tx.sanitize()
    tx.verify_and_hash_message()
    check(str(tx.signatures[0])==signature,'wrong transaction')
    msg=tx.message
    keys=list(msg.account_keys)
    signers=keys[:msg.header.num_required_signatures]
    check(creator in signers and m.mint in signers and creator!=m.mint,'wrong launch signers')
    loaded=result['meta'].get('loadedAddresses') or {}
    for group in ('writable','readonly'):
        keys.extend(map(K,loaded.get(group,[])))
    for ix in msg.instructions:
        if keys[ix.program_id_index]!=PUMP or ix.data[:8]!=bytes([214,144,76,236,95,139,49,180]):
            continue
        if len(ix.accounts)>=16 and [keys[ix.accounts[i]] for i in (0,2,5,7)]==[m.mint,m.curve,creator,TOKEN22]:
            return result['slot']
    raise ValueError('no matching direct create_v2')

def launch_record(rpc,m,sig):
    check(sig,'supply the public --creation-signature')
    result=rpc.call('getTransaction',sig,dict(encoding='base64',commitment='finalized',maxSupportedTransactionVersion=0))
    return verify_creation(m,sig,result)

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
    def ix(self,op):
        check(op in (0,1,2),'invalid opcode')
        a=[acct(self.state,True,op==0),acct(self.keeper,False,op!=2),acct(self.market.mint,True),
           acct(self.vault,True),acct(self.authority),acct(self.market.token),acct(sysvar.CLOCK)]
        if op==1:a.extend(acct(x) for x in self.market.extras)
        return Instruction(self.program,bytes([op]),a)
    def init(self,rent):
        create=create_account(CreateAccountParams(from_pubkey=self.keeper,to_pubkey=self.state,
                            lamports=rent,space=120,owner=self.program))
        vault=Instruction(ATA,b'\x01',[acct(self.keeper,True,True),acct(self.vault,True),
                acct(self.authority),acct(self.market.mint),acct(SYSTEM),acct(self.market.token)])
        return [create,vault,self.ix(0)]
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

def next_action(policy,slot,a):
    s=policy.inspect(a)
    if s['paid']==20:return None,dict(s,reason='complete')
    funded=s['active'] or s['balance']>=RESERVE
    if funded and s['highest']>s['paid']:
        return 2,dict(s,reason='confirmed debt')
    # No stale pre-migration quote is used while the pool is being created.
    snap=snapshot(policy.market,a)
    check(snap['venue']>=s['venue'],'venue regression')
    tier=bisect_right(CAPS,snap['cap_usd'])
    due=slot>=s['last']+16 and max(tier,s['pending'])>s['highest']
    return (1 if due else None),dict(s,market=snap,tier=tier,reason='observe' if due else 'watch')

def verify_binary(rpc,program):
    check(rpc.call('getGenesisHash')==GENESIS,'wrong cluster')
    pd=pda(LOADER,program)
    _,a=rpc.batch([program,pd],'finalized')
    pr=raw(a[program],LOADER,36);data=raw(a[pd],LOADER,45)
    check(a[program]['executable'] and pr[:4]==bytes([2,0,0,0]) and pk(pr,4)==pd and data[:4]==bytes([3,0,0,0]),'not loader v3')
    check(data[12]==0,'program must first be independently verified and immutable')
    elf=LIVE_ELF.read_bytes()
    check(sha256(elf).hexdigest()==RELEASE,'unexpected release hash')
    check(data[45:45+len(elf)]==elf and not any(data[45+len(elf):]),'deployed bytecode mismatch')
    check(elf!=LIVE_ELF.with_name('goat-test-only.so').read_bytes(),'fixture prohibited')

def send(rpc,payer,ixs,extra=(),finalize=False):
    recent=rpc.call('getLatestBlockhash',dict(commitment='confirmed',minContextSlot=rpc.min_slot))
    tx=Transaction.new_signed_with_payer([set_compute_unit_limit(400000),*ixs],payer.pubkey(),[payer,*extra],Hash.from_string(recent['value']['blockhash']))
    check(len(bytes(tx))<=1232,'oversized transaction')
    config=dict(encoding='base64',preflightCommitment='confirmed',minContextSlot=rpc.min_slot,maxRetries=2)
    sig=str(tx.signatures[0])
    emit(submitting=sig)
    check(rpc.call('sendTransaction',base64.b64encode(bytes(tx)).decode(),config)==sig,'signature mismatch')
    for _ in range(60 if finalize else 16):
        time.sleep(1)
        r=rpc.call('getSignatureStatuses',[sig])['value'][0]
        if r is not None:
            check(not r['err'],'transaction failed')
            if r['confirmationStatus']=='finalized' or (not finalize and r['confirmationStatus']=='confirmed'):
                rpc.min_slot=max(r['slot'],rpc.min_slot)
                emit(signature=sig,status=r['confirmationStatus'])
                return
    raise RuntimeError('confirmation unknown, reconcile state before retry')

def signing_key(path,expected):
    check(expected not in (CREATOR,TEST_PAYER),'use a separate fee-only keeper')
    check(path is not None and path.is_file(),'missing fee-only keeper file')
    try:
        if path.suffix.lower()=='.dpapi':
            from wallet_store import read_local
            pair=read_local(path)
        else:pair=Keypair.from_json(path.read_text().strip())
    except Exception:raise ValueError('invalid local keeper file') from None
    check(pair.pubkey()==expected,'keeper key mismatch')
    return pair

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('mode',choices=['register','verify-vault','watch','settle'])
    ap.add_argument('--config',type=Path,required=True)
    for arg in ('mint','program','keeper'):ap.add_argument('--'+arg,type=K,required=True)
    ap.add_argument('--fee-key',type=Path)
    ap.add_argument('--payer',type=K,help='alternate fee payer for settlement')
    ap.add_argument('--state',type=K,help='policy address from finalized registration')
    ap.add_argument('--creation-signature',help='finalized launch transaction, required for register and verify-vault')
    ap.add_argument('--broadcast',action='store_true',help='explicit opt-in to mainnet fees and irreversible burns')
    ap.add_argument('--once',action='store_true')
    args=ap.parse_args()
    check(CREATOR!=Pubkey.default() and CREATOR.is_on_curve(),'Set GOAT_CREATOR to the public creator address.')
    check(args.mode=='settle' or not args.payer,'only settle supports an alternate payer')
    check(args.mode!='verify-vault' or not args.broadcast,'verify-vault is read-only')
    check(args.keeper not in (CREATOR,TEST_PAYER) and args.keeper.is_on_curve(),'use a dedicated keeper')
    rpc=RPC(os.getenv('GOAT_RPC',MAIN))
    verify_binary(rpc,args.program)
    if args.mode=='register':
        state=Keypair()
        p=Policy(args.program,state.pubkey(),args.keeper,Market(args.mint,TOKEN22))
        launch_slot=launch_record(rpc,p.market,args.creation_signature)
        slot,a=rpc.batch([p.market.curve,p.market.mint],'finalized')
        check_launch(p.market,a)
        emit(validated_mint=str(args.mint),slot=slot,creator=str(CREATOR),launch_slot=launch_slot)
        if not args.broadcast:return
        key=signing_key(args.fee_key,p.keeper)
        rent=rpc.call('getMinimumBalanceForRentExemption',120)
        with args.config.open('x') as f:json.dump(p.public(),f,indent=2)
        send(rpc,key,p.init(rent),[state],finalize=True)
        _,a=rpc.batch([p.state,p.vault],'finalized');p.inspect(a)
        emit(registered=p.public())
        return
    p=Policy.load(json.loads(args.config.read_text()))
    check((p.program,p.market.mint,p.keeper,p.state)==(args.program,args.mint,args.keeper,args.state),'untrusted manifest or missing --state')
    if args.mode=='verify-vault':
        launch_slot=launch_record(rpc,p.market,args.creation_signature)
        slot,a=rpc.batch([p.state,p.vault,p.market.curve,p.market.mint],'finalized')
        s=p.inspect(a)
        check_launch(p.market,a,active=s['active'])
        missing=0 if s['active'] else max(0,RESERVE-s['balance'])
        emit(finalized_slot=slot,launch_slot=launch_slot,policy=p.public(),status=s,
             missing_raw_units=missing,decimals=6,warning='No refunds. Excess is locked. Recheck balance before funding.')
        return
    key=signing_key(args.fee_key,args.payer or p.keeper) if args.broadcast else None
    errors=0
    while True:
        try:
            slot,a=rpc.batch([p.state,p.vault,*p.market.keys])
            action,s=next_action(p,slot,a)
            emit(slot=slot,opcode=action,status=s)
            if s['paid']==20:return
            if args.mode=='settle':check(action==2,'no confirmed debt to settle')
            if key and action:
                check(rpc.call('getBalance',str(key.pubkey()),dict(commitment='confirmed'))['value']>=100000,'keeper fee reserve low')
                send(rpc,key,[p.ix(action)])
            errors=0
            if args.mode=='settle' or args.once:return
        except (RuntimeError,ValueError,KeyError,struct.error) as e:
            errors+=1
            emit(error=str(e),failures=errors)
            if args.once or args.mode=='settle':raise
        time.sleep(min(24,2**min(5,errors+1)))
if __name__=='__main__':main()
