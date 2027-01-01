"""Public read-only snapshot. Operators configure a single mint in Vercel."""
from http.server import BaseHTTPRequestHandler
import json,os,time
from markets import CREATOR,Pubkey,RPC,MAIN,GENESIS,Market,TOKEN22,K,check,snapshot,raw,sysvar,uint
from policy import check_launch,Policy,verify_binary,RESERVE
try:
    from bound_policy import PUBLIC_POLICY
except ModuleNotFoundError as exc:
    if exc.name!='bound_policy':raise
    PUBLIC_POLICY=None

# Cumulative units are derived from the same 20 milestones as the pinned program.
BURNS=(10,15,15,20,20,20,20,25,25)+(30,)*11
def reserve_status(state,supply):
    paid,balance=state['paid'],state['balance']
    remaining=RESERVE-sum(BURNS[:paid])*10**12
    check(balance<=supply and (not state['active'] or balance>=remaining),
          'inconsistent vault balance')
    if paid==len(BURNS):return 'complete'
    if state['active']:return 'active'
    if balance>=RESERVE:return 'funded'
    return 'partial' if balance else 'unfunded'

def get_status(env,rpc=None):
    mint=env.get('GOAT_MINT','').strip()
    manifest=env.get('GOAT_POLICY','').strip()
    if PUBLIC_POLICY is not None:
        pinned=Policy.load(PUBLIC_POLICY)
        check(not mint or mint==str(pinned.market.mint),'project already bound to another mint')
        check(not manifest or Policy.load(json.loads(manifest))==pinned,'conflicting project policy')
        mint=str(pinned.market.mint)
        manifest=json.dumps(pinned.public())
    if not mint and not manifest:
        check(env.get('VERCEL_ENV')!='production','missing production config')
        return {'mode':'demo'}
    check(CREATOR!=Pubkey.default() and CREATOR.is_on_curve(),'public creator not configured')
    m=Market(K(mint),TOKEN22)
    rpc=rpc or RPC(env.get('GOAT_RPC') or MAIN)
    keys=m.keys
    if manifest:
        p=Policy.load(json.loads(manifest))
        check(p.market==m,'incorrect mint')
        verify_binary(rpc,p.program)
        keys=[*keys,p.state,p.vault]
    else:
        check(rpc.call('getGenesisHash')==GENESIS,'wrong network')
    slot,a=rpc.batch(keys,'finalized')
    if manifest:s=p.inspect(a)
    check_launch(m,a,active=s['active'] if manifest else True)
    now=int(time.time())
    check(-8<=now-uint(raw(a[sysvar.CLOCK],n=40),32)<=90,'stale RPC bank')
    result=dict(mode='mint',mint=str(m.mint),slot=slot,time=now,cap=None,venue=None,paid=None,balance=None)
    if manifest:
        status=reserve_status(s,uint(raw(a[m.mint]),36))
        result.update(mode='live',policy=p.public(),vault=str(p.vault),
                      paid=s['paid'],highest=s['highest'],balance=s['balance']/1000000,
                      active=s['active'],reserve_status=status,last_observation=s['last'])
    try:
        market=snapshot(m,a)
        check(not manifest or market['venue']>=s['venue'],'venue regression')
        result.update(cap=market['cap_usd'],venue=market['venue'])
    except (ValueError,KeyError):
        pass
    return result

class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        try:
            body=get_status(os.environ)
            code=200
        except Exception:
            body={'error':'verified data unavailable'}
            code=503
        msg=json.dumps(body).encode()
        self.send_response(code)
        self.send_header('Content-Type','application/json')
        self.send_header('Cache-Control','no-store')
        if code==200:self.send_header('Vercel-CDN-Cache-Control','public, s-maxage=8')
        self.send_header('Content-Length',str(len(msg)))
        self.end_headers()
        self.wfile.write(msg)
    def do_POST(self):
        self.send_error(405)

