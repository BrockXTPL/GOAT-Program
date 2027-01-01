// Gentle movement for the coin, with a short celebratory shower on each burn.
(()=>{
const motion=document.getElementById('motion'),canvas=document.getElementById('sparks')
const ctx=canvas.getContext('2d'),reduced=matchMedia('(prefers-reduced-motion: reduce)')
let paused=reduced.matches,frame=0
function setButton(){
 const title=paused?'Play animation':'Pause animation'
 document.body.classList.toggle('paused',paused)
 motion.title=title;motion.setAttribute('aria-label',title)
 motion.innerHTML='<svg viewBox="0 0 24 24" fill="currentColor"><path d="'+(paused?'M9 6l9 6-9 6Z':'M8 7h3v10H8zm5 0h3v10h-3z')+'"/></svg>'
 if(paused){cancelAnimationFrame(frame);ctx.clearRect(0,0,720,510)}
}
motion.onclick=()=>{paused=!paused;setButton()}
reduced.onchange=()=>{paused=reduced.matches;setButton()}
setButton()
canvas.width=1440;canvas.height=1020;ctx.scale(2,2)
window.flare=()=>{
 if(paused)return
 cancelAnimationFrame(frame)
 const gold=['#ff7a27','#ffb316','#fff9ec','#ff9845','#ed5726']
 const pieces=Array.from({length:62},(_,i)=>{
  let angle=Math.random()*Math.PI*2
  return {dx:Math.cos(angle),dy:Math.sin(angle),v:90+Math.random()*175,r:3+Math.random()*4,c:gold[i%5]}
 })
 const start=performance.now()
 function draw(now){
  ctx.clearRect(0,0,720,510)
  const t=(now-start)/1000
  if(t>1.55||paused)return
  for(const s of pieces){
   const distance=158+s.v*(1-Math.exp(-t*2.3))
   ctx.save();ctx.translate(360+distance*s.dx,240+distance*s.dy+135*t*t-62*t)
   ctx.rotate(5*t+s.dx);ctx.globalAlpha=Math.min(1,(1.55-t)*1.25)
   ctx.fillStyle=s.c;ctx.fillRect(-s.r*.5,-s.r,s.r,2*s.r);ctx.restore()
  }
  frame=requestAnimationFrame(draw)
 }
 frame=requestAnimationFrame(draw)
}
})()
