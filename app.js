'use strict'
const $=id=>document.getElementById(id)
const paths={
 flame:'<path fill="currentColor" stroke="none" d="M12 1C13 7 6 8 7 13c-1-1-2-2-2-4-7 13 11 19 15 9 3-7-4-13-8-17Zm0 20c-5-2 1-6 1-9 4 4 3 8-1 9Z"/>',
 chart:'<path d="M3 18l6-7 4 4 8-10m-7 0h7v7"/>',
 vault:'<rect x="3" y="3" width="18" height="18" rx="4"/><circle cx="12" cy="12" r="4"/><path d="M12 8V6m-4 6H6m6 4v2m4-6h2"/>',
 target:'<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="5"/><circle cx="12" cy="12" r="1"/>',
 arrow:'<path d="M5 19 19 5M6 5h13v13"/>',prev:'<path d="m15 6-6 6 6 6"/>',next:'<path d="m9 6 6 6-6 6"/>',
 lock:'<rect x="5" y="10" width="14" height="11" rx="3"/><path d="M8 10V7a4 4 0 0 1 8 0v3m-4 5v2"/>',
 check:'<path stroke-width="2.8" d="m5 12 4 4L19 6"/>',reset:'<path d="M3 4v6h6M4 9a9 9 0 1 1 0 6"/>',
 menu:'<path d="M4 7h16M4 12h16M4 17h16"/>',close:'<path d="m6 6 12 12M6 18 18 6"/>'}
const icon=name=>'<b data-icon="'+name+'" aria-hidden="true"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">'+paths[name]+'</svg></b>'
document.querySelectorAll('b[data-icon]').forEach(el=>el.outerHTML=icon(el.dataset.icon))
const caps=[30000,50000,75000,100000,150000,250000,500000,750000,1e6,2e6,5e6,10e6,25e6,50e6,100e6,250e6,500e6,1e9,5e9,10e9]
const burns=[10,15,15,20,20,20,20,25,25,...Array(11).fill(30)].map(x=>x*1e6)
const total=n=>burns.slice(0,n).reduce((x,y)=>x+y,0)
const num=x=>Math.round(x).toLocaleString('en-US')
const fmt=x=>x>=1e9?x/1e9+'B':x>=1e6?x/1e6+'M':x>=1e3?x/1e3+'K':num(x)
const cap=i=>'$'+fmt(caps[i])
const example=()=>({mode:'demo',paid:4,cap:124850,balance:440e6})
const reserveLabels={unfunded:'Awaiting reserve',partial:'Partly funded',funded:'Funded · awaiting activation',active:'Reserve active',complete:'Burn schedule complete'}
const policyLabels={mint:'Mint',vault:'Vault token account',state:'Policy state',program:'Burn program',keeper:'Keeper',creator:'Creator',authority:'Vault authority',token:'Token program'}
const address=s=>typeof s==='string'&&/^[1-9A-HJ-NP-Za-km-z]{32,44}$/.test(s)
const whole=n=>Number.isSafeInteger(n)&&n>=0
const tokens=n=>n.toLocaleString('en-US',{maximumFractionDigits:6})
function valid(d){
 if(!['live','mint'].includes(d.mode)||!address(d.mint)||!whole(d.time)||!whole(d.slot)||!d.slot)return false
 const age=Date.now()/1000-d.time
 if(age< -8||age>90||d.slot<data.slot||data.mint&&d.mint!==data.mint)return false
 if(d.cap===null?d.venue!==null:!whole(d.cap)||![1,2].includes(d.venue))return false
 if(d.mode==='mint')return data.mode!=='live'&&d.paid===null&&d.balance===null&&!d.vault&&!d.policy
 const p=d.policy
 if(!p||p.vault!==d.vault||p.mint!==d.mint||p.creator!=='__GOAT_CREATOR__'||p.token!=='TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb')return false
 if(!Object.keys(policyLabels).every(k=>address(p[k])&&(!data.policy||data.policy[k]===p[k])))return false
 if(!whole(d.paid)||!whole(d.highest)||d.paid>d.highest||d.highest>20||typeof d.active!=='boolean')return false
 if(!Number.isFinite(d.balance)||d.balance<0||d.balance>1e9||!whole(d.last_observation)||d.last_observation>d.slot)return false
 if(d.active?d.balance<500e6-total(d.paid):d.paid!==0)return false
 if(data.mode==='live'&&(d.paid<data.paid||d.highest<data.highest||data.active&&!d.active||d.last_observation<data.last_observation))return false
 return d.reserve_status===(d.paid===20?'complete':d.active?'active':d.balance>=500e6?'funded':d.balance?'partial':'unfunded')
}
let data={},start=0,timer,animation,modal,stale=false
const dialog=document.querySelector('dialog')
const visible=()=>innerWidth<480?4:innerWidth<740?5:innerWidth<950?6:8
function toast(s){
 clearTimeout(timer);$('toast').textContent=s;$('toast').classList.add('show')
 timer=setTimeout(()=>$('toast').classList.remove('show'),3200)
}
function drawRail(){
 const n=visible(),paid=data.paid
 start=Math.max(0,Math.min(start,20-n))
 $('prev').disabled=!start;$('nextPage').disabled=start+n===20
 $('rail').innerHTML=caps.slice(start,start+n).map((v,k)=>{
  const i=start+k,done=i<paid,up=i===paid
  return '<button data-id="'+i+'" class="tier '+(done?'done':up?'next':'')+'" aria-label="'+cap(i)+' market cap, '+fmt(burns[i])+' GOAT, '+(done?'burned':up?'next':'upcoming')+'"><strong>'+cap(i)+'</strong><span class="point">'+icon(done?'check':up?'flame':'lock')+'</span><small>'+fmt(burns[i])+' GOAT</small>'+(up?'<span class="flag">NEXT</span>':'')+'</button>'
 }).join('')
}
function table(ids,all){
 return '<table><thead><tr><th>Market cap</th><th>Burn size</th><th>Supply %</th><th>'+(all?'Status':'Total burned')+'</th></tr></thead><tbody>'+ids.map(i=>'<tr class="'+(i===data.paid?'active':'')+'"><td>'+cap(i)+'</td><td><em>'+icon('flame')+fmt(burns[i])+'</em></td><td>'+burns[i]/1e7+'%</td><td>'+(all?(i<data.paid?'Burned':i===data.paid?'Next':'Upcoming'):fmt(total(i+1))+' GOAT')+'</td></tr>').join('')+'</tbody></table>'
}
function update(d,animate=false){
 const old=total(data.paid||0),demo=d.mode==='demo',ready=d.paid!=null
 const switched=d.mode!==data.mode
 if(switched){clearTimeout(timer);$('toast').classList.remove('show')}
 data=d
 const amount=ready?total(d.paid):0,percent=amount/5e6
 $('mode').querySelector('span').textContent=demo?'Preview mode':stale?'Delayed':ready?'On-chain':'Tracking mint'
 $('mode').classList.toggle('live',!demo&&!stale&&ready)
 $('simulate').hidden=$('reset').hidden=!demo
 $('simulate').disabled=d.paid===20
 $('explorer').hidden=!d.mint;$('vault').hidden=!d.vault
 if(d.mint)$('explorer').href='https://explorer.solana.com/address/'+d.mint
 if(d.vault)$('vault').href='https://explorer.solana.com/address/'+d.vault
 $('reserve').hidden=d.mode!=='live'
 if(d.mode==='live'){
  $('reserve').classList.toggle('active',d.active&&!stale)
  $('reserveLabel').textContent=(stale?'Last reading · ':'')+reserveLabels[d.reserve_status]
  $('progress').textContent=d.highest+' confirmed · '+d.paid+' settled'
 }
 const notices=[]
 if(stale)notices.push(demo?'Sample data only. Launch check interrupted. Retrying automatically.':'Updates interrupted. Showing the last verified reading.')
 if(!ready)notices.push('Waiting for a verified burn vault. Market tracking only.')
 if(!demo&&ready&&!d.active&&d.balance<500e6)notices.push('Reserve funding incomplete. Burns wait for 500M GOAT.')
 if(!demo&&d.highest>d.paid)notices.push(fmt(total(d.highest)-amount)+' GOAT in confirmed burns awaiting settlement.')
 if(!demo&&d.cap==null)notices.push('Market price unavailable. Waiting for verified reserves and a fresh price.')
 $('warning').hidden=!notices.length;$('warning').textContent=notices.join(' ')
 $('cap').textContent=d.cap==null?'—':'$'+(d.cap>=1e7?fmt(Math.floor(d.cap/1e5)*1e5):num(d.cap))
 $('balance').textContent=d.balance==null?'—':d.balance>=1e6?fmt(Math.floor(d.balance/1e5)*1e5):d.balance>0&&d.balance<1?'<1':num(Math.floor(d.balance))
 $('balance').title=d.balance==null?'':tokens(d.balance)+' GOAT'
 $('next').innerHTML=ready?(d.paid===20?'Complete':fmt(burns[d.paid])+' <small>at '+cap(d.paid)+'</small>'):'—'
 document.querySelector('h1').classList.toggle('long',amount>=100e6)
 $('percent').textContent=ready?percent+'%':'—'
 $('count').textContent=(ready?d.paid:'—')+' / 20'
 const meter=document.querySelector('.meter')
 if(ready)meter.setAttribute('aria-valuenow',percent);else meter.removeAttribute('aria-valuenow')
 meter.querySelector('.fill').style.width=percent+'%'
 meter.querySelector('.fill').classList.toggle('empty',!amount)
 cancelAnimationFrame(animation)
 $('amount').textContent=ready?num(amount):'—'
 if(animate&&amount>old){
  window.flare?.()
  toast((demo?'Simulation · ':'')+fmt(amount-old)+' $GOAT burned at '+cap(d.paid-1))
  if(!document.body.classList.contains('paused')){
   const t=performance.now()
   const count=now=>{
    const x=Math.min(1,(now-t)/840);$('amount').textContent=num(old+(amount-old)*(1-(1-x)**3))
    if(x<1)animation=requestAnimationFrame(count)
   }
   animation=requestAnimationFrame(count)
  }
 }
 $('source').textContent=demo?'Sample data':stale?'Delayed':ready?'Finalized':'Waiting'
 $('rows').innerHTML=ready&&d.paid?table(Array.from({length:d.paid},(_,i)=>d.paid-1-i),false):'<p class="emptyrow">No confirmed burns to display.</p>'
 if(switched||animate||!$('rail').children.length)start=Math.max(0,(d.paid||0)-Math.floor(visible()/2))
 drawRail()
 if(dialog.open)show(modal)
}
function show(kind){
 modal=kind
 let title='',body=''
 if(kind==='plan'){
  title='Burn schedule'
  body='<p>Each milestone is measured in USD market cap. Burn sizes use the original 1B supply.'+(data.mode==='demo'?' Statuses are simulated.':'')+'</p>'+table(caps.map((_,i)=>i),true)
 }else if(kind==='about'){
  title='How burns work'
  body='<p><strong>500M GOAT across 20 milestones.</strong> The burn reserve is half of the original billion tokens. At $30K market cap, 10M tokens burn. At $100K, the running total reaches 60M.</p><p><strong>Two readings per milestone.</strong> The program uses the current mint supply, Pump.fun or PumpSwap reserves and a Pyth SOL/USD price. Two accepted readings on the same venue must be 16–150 Solana slots apart. Brief spikes can be missed.</p><p><strong>Delayed funding.</strong> Confirmed milestones carry over until the reserve reaches 500M GOAT. A keeper submits observations and settlement transactions. A deposit alone does not trigger a burn. Each paid tier counts once, including when several settle together.</p><p>This site only displays progress. It cannot transfer or burn tokens. Never send assets to a preview address.</p><button data-modal="plan">See all 20 milestones '+icon('arrow')+'</button>'
 }else if(kind==='status'){
  title=data.mode==='demo'?'Preview mode':'Data source'
  if(data.mode==='demo')body='<p>This simulation uses sample amounts. No real tokens are moving. This page checks for launch automatically.</p><button id="resetModal">Reset demo</button>'
  else if(data.mint){
   body='<p>Solana mainnet · finalized slot '+data.slot+'<br>'+(stale?'Delayed · ':'')+'Last read · '+new Date(data.time*1000).toLocaleString()+'<br>Market · '+(data.venue===1?'Pump.fun':data.venue===2?'PumpSwap':'Unavailable')+'</p>'
   if(data.policy){
    body+='<p><strong>'+reserveLabels[data.reserve_status]+'</strong><br>'+tokens(data.balance)+' GOAT in the vault<br>'+data.highest+' milestones confirmed · '+data.paid+' settled<br>'+(data.last_observation?'Last observation at slot '+data.last_observation:'No observations recorded yet')+'</p>'
    body+=Object.entries(policyLabels).map(([k,label])=>'<p><strong>'+label+'</strong><br>'+data.policy[k]+'</p>').join('')
   }else body+='<p>Mint<br>'+data.mint+'</p><p>Vault registration pending.</p>'
  }else body='<p>No verified data available. Retrying automatically.</p>'
 }else if(kind==='menu'){
  title='The Burning Goat';body='<button data-modal="plan">Burn schedule</button><button data-modal="about">How it works</button><button data-modal="status">Data source</button>'
 }else{
  const i=Number(kind)
  title='Milestone '+(i+1)+' of 20'
  body='<p class="big">'+cap(i)+' market cap</p><p><strong>'+num(burns[i])+' GOAT</strong> · '+burns[i]/1e7+'% of original supply</p><p>Scheduled total through this milestone<br><strong>'+num(total(i+1))+' GOAT</strong> · '+total(i+1)/5e6+'% of the target</p><p>'+(data.mode==='demo'?'Simulation · ':'')+(i<data.paid?'Burned':i===data.paid?'Next milestone':'Upcoming')+'</p><button data-modal="plan">View full schedule '+icon('arrow')+'</button>'
 }
 dialog.querySelector('h2').textContent=title;$('content').innerHTML=body
 if(!dialog.open)dialog.showModal()
}
document.addEventListener('click',e=>{
 const target=e.target.closest('[data-modal],[data-id]')
 if(target){show(target.dataset.modal??target.dataset.id);dialog.scrollTop=0}
 if(e.target.closest('#close'))dialog.close()
 if(e.target===dialog){const r=dialog.getBoundingClientRect();if(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom)dialog.close()}
 if(e.target.closest('#resetModal,#reset')&&data.mode==='demo'){dialog.close();start=0;update(example());toast('Preview reset')}
})
$('simulate').onclick=()=>{
 if(data.mode!=='demo'||data.paid>=20)return
 const paid=data.paid+1
 update({...data,paid,balance:500e6-total(paid),cap:caps[paid-1]},true)
}
$('prev').onclick=()=>{start-=visible()-1;drawRail()}
$('nextPage').onclick=()=>{start+=visible()-1;drawRail()}
let touch
$('rail').ontouchstart=e=>touch=e.touches[0].clientX
$('rail').ontouchend=e=>{let d=e.changedTouches[0].clientX-touch;if(Math.abs(d)>42)$(d>0?'prev':'nextPage').click()}
let lastWidth=innerWidth
window.addEventListener('resize',()=>{if(data.mode&&innerWidth!==lastWidth){lastWidth=innerWidth;start=Math.max(0,(data.paid||0)-Math.floor(visible()/2));drawRail()}})
let pollTimer,inFlight=false
async function poll(){
 if(inFlight)return
 clearTimeout(pollTimer)
 inFlight=true
 const controller=new AbortController()
 const timeout=setTimeout(()=>controller.abort(),13500)
 try{
  const res=await fetch('/api/status',{cache:'no-store',signal:controller.signal})
  if(!res.ok)throw Error()
  const d=await res.json()
  if(d.mode==='demo'&&!data.mint){
   const interrupted=stale
   stale=false
   if(data.mode!=='demo')update(example())
   else if(interrupted)update(data)
   return
  }
  if(!valid(d))throw Error()
  stale=false;update(d,data.mode==='live'&&d.paid>data.paid)
 }catch{
  stale=true
  if(data.mode)update(data)
  else{$('mode').querySelector('span').textContent='Unavailable';$('warning').hidden=false;$('warning').textContent='No verified readings available. Retrying automatically.';drawRail()}
 }finally{
  inFlight=false
  clearTimeout(timeout)
  pollTimer=setTimeout(poll,15000)
 }
}
document.addEventListener('visibilitychange',()=>{if(!document.hidden)poll()})
window.addEventListener('pageshow',e=>{if(e.persisted)poll()})
poll()
