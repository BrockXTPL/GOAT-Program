"""Private local control. No listener, clipboard polling, browser or wallet adapter."""
import os,sys,threading,queue,subprocess,json,time,re,shutil
from pathlib import Path
from tkinter import Tk,Toplevel,Frame,Label,Entry,Button,StringVar,Text,PhotoImage,END,DISABLED,NORMAL,messagebox,filedialog
import engine,watch,notices
from markets import K,CREATOR,Pubkey,check
from keeper import TEST_PAYER,Policy

HERE=Path(__file__).resolve().parent
USER=Path(os.getenv('LOCALAPPDATA') or Path.home())/'BurningGoat'/'Source-Profile'
INK='#472714'; PAPER='#fff9ed'; CREAM='#ffefc9'; RED='#b83910'; SUB='#805539'; GREEN='#276535'
def load_settings(directory):
    config=directory/'settings.json'
    if not config.exists():return {}
    d=json.loads(config.read_text(encoding='utf-8-sig'))
    return {k:d.get(k,'') for k in ['program','keeper','fee_key','project','team','site']}

def configure(d,directory,live):
    for key in ('program','keeper','fee_key'):
        check(bool(d.get(key)), 'Open Setup first. The immutable mainnet program and dedicated keeper are required.')
    settings=dict(d,live=live,directory=directory/'records',rpc=os.getenv('GOAT_RPC'),backup_rpc=os.getenv('GOAT_BACKUP_RPC'))
    settings['creation_signature']=os.getenv('GOAT_CREATION_SIGNATURE') or None
    if settings.get('project') or settings.get('team') or settings.get('site'):
        check(settings.get('project') and settings.get('team'),'Website setup is incomplete.')
        settings['site']=notices.origin(settings.get('site',''))
    return settings

def valid_mint(text,settings):
    ca=text.strip()
    check(bool(re.fullmatch('[1-9A-HJ-NP-Za-km-z]{32,44}',ca)), 'Paste one Solana mint address only. No URLs or private keys.')
    try: key=K(ca)
    except Exception:raise ValueError('Invalid Solana address.') from None
    check(str(key)==ca and key.is_on_curve() and key not in (CREATOR,TEST_PAYER,Pubkey.default()) and ca not in
          [settings.get('program'),settings.get('keeper')], 'Paste the token mint. Wallet and program addresses cannot start this launch.')
    return ca

def publish(policy,project,team):
    # Opt-in only. No shell. Upload a separate public site directory with a minimal environment.
    import tempfile
    check(bool(re.fullmatch('prj_[a-zA-Z0-9]+',project)) and bool(re.fullmatch('team_[a-zA-Z0-9]+',team)), 'Check Vercel project and team IDs.')
    Policy.load(policy)
    cli=shutil.which('vercel.cmd' if os.name=='nt' else 'vercel')
    check(cli,'Vercel CLI missing.')
    with tempfile.TemporaryDirectory() as tmp:
        site=Path(tmp)
        source=HERE/'dashboard'
        for rel in ('markets.py','policy.py','requirements.txt','vercel.json','api/status.py'):
            (site/rel).parent.mkdir(exist_ok=True)
            shutil.copyfile(source/rel,site/rel)
        (site/'public').mkdir()
        for name in ('index.html','app.js','fire.js','style.css','goat.png','fredoka.woff2','nunito.woff2','fredoka-license.txt','nunito-license.txt'):
            shutil.copyfile(source/'public'/name,site/'public'/name)
        js=site/'public'/'app.js'
        js.write_text(js.read_text(encoding='utf-8').replace('__GOAT_CREATOR__',str(K(policy['creator']))),encoding='utf-8')
        # Only verified public keys go into the deployment. No signer files, secrets or journal.
        (site/'bound_policy.py').write_text('PUBLIC_POLICY = '+repr(policy)+'\n',encoding='utf-8')
        env={k:v for k,v in os.environ.items() if not k.upper().startswith(('GOAT_','VERCEL_'))}
        env.update(VERCEL_ORG_ID=team,VERCEL_PROJECT_ID=project,VERCEL_TELEMETRY_DISABLED='1',CI='1')
        vercel=site/'.vercel';vercel.mkdir()
        (vercel/'project.json').write_text(json.dumps({'projectId':project,'orgId':team}))
        job=subprocess.run([cli,'deploy','--prod','--yes'],cwd=site,env=env,stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=210,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        check(job.returncode==0,'Website deployment failed. Keeper runs independently. Check Vercel sign-in and project settings.')

class Window:
    def __init__(self,root,directory=USER):
        self.root=root;self.directory=Path(directory)
        root.title('The Burning Goat')
        root.iconbitmap(default=str(HERE/'Goat.ico'))
        root.configure(bg=PAPER);root.geometry('790x740');root.minsize(760,700)
        self.mode='idle';self.live=False;self.q=queue.Queue();self.stop=threading.Event()
        self.threads=[];self.closing=False
        self.start=0;self.deadline=0;self.policy=None;self.settings={};self.last_tick=0;self.publishing=False
        self.alert=None
        self.launch_state=StringVar(value='Launch pending')
        self.fund_state=StringVar(value='Awaiting reserve')
        self.web_state=StringVar(value='Site not linked')
        self.launch_seen=False;self.full_seen=False;self.site_live=False;self.last_received=0
        self.status=StringVar(value='Ready for a rehearsal. Mainnet is disarmed.')
        self.health=StringVar(value='No observations yet');self.elapsed=StringVar(value='OFFLINE')
        self.vault=StringVar(value='Hidden until registration is finalized')
        self.mint=StringVar()
        def label(parent,text,size=11,color=INK,weight='bold',bg=PAPER,**kw):
            return Label(parent,text=text,font=('Segoe UI',size,weight),bg=bg,fg=color,**kw)
        def button(parent,text,cmd,main=False):
            return Button(parent,text=text,command=cmd,relief='flat',bd=0,padx=11,pady=8,
                font=('Segoe UI',10,'bold'),bg='#ff8c37' if main else CREAM,fg=INK,activebackground='#ffc06c',cursor='hand2')
        self.button=button;self.label=label
        top=Frame(root,bg=CREAM,padx=23,pady=12);top.pack(fill='x')
        self.badge=PhotoImage(master=root,file=str(HERE/'badge.png'))
        Label(top,image=self.badge,bg=CREAM,bd=0).pack(side='left',padx=(0,12))
        label(top,'The Burning Goat',18,bg=CREAM).pack(side='left')
        label(top,'',10,RED,bg=CREAM,textvariable=self.elapsed).pack(side='right')
        f=Frame(root,bg=PAPER,padx=24,pady=10);f.pack(fill='both',expand=True)
        label(f,'1   Prepare before launch',13).pack(anchor='w',pady=(2,3))
        buttons=Frame(f,bg=PAPER);buttons.pack(fill='x',pady=5)
        self.setupbtn=button(buttons,'Setup',self.setup)
        self.demo=button(buttons,'Run rehearsal',self.rehearse)
        self.check=button(buttons,'Check setup',lambda:self.prepare(False))
        self.arm=button(buttons,'Arm paste',lambda:self.prepare(True))
        self.auto=button(buttons,'Watch new GOAT',self.arm_watch,True)
        self.cancel=button(buttons,'Stop',self.halt)
        self.wallets=button(buttons,'Wallets',self.show_wallets)
        for b in [self.setupbtn,self.demo,self.check,self.arm,self.auto,self.cancel,self.wallets]:b.pack(side='left',padx=(0,9))
        label(f,'Both arming options authorize real fees and irreversible scheduled burns for one verified mint.',10,SUB,'normal').pack(anchor='w',pady=2)
        label(f,'2   Watch for a new launch or use Arm paste (Ctrl+V)',13).pack(anchor='w',pady=(12,4))
        self.box=Entry(f,textvariable=self.mint,font=('Consolas',14),bg='white',fg=INK,disabledbackground='#f5ebd7',
                       disabledforeground=SUB,relief='solid',bd=1)
        self.box.pack(fill='x',ipady=9)
        self.box.bind('<<Paste>>',self.paste);self.box.bind('<Control-v>',self.paste)
        self.box.bind('<Control-V>',self.paste);self.box.bind('<Shift-Insert>',self.paste)
        self.box.bind('<Button-3>',self.paste);self.box.bind('<Key>',lambda e:'break')
        label(f,('Watch only new launches by '+str(CREATOR)+'.' if CREATOR!=Pubkey.default() else 'Offline only. Set GOAT_CREATOR to a public creator address before live use.'),10,SUB,'normal').pack(anchor='w',pady=4)
        label(f,'',11,RED,textvariable=self.status,wraplength=645,anchor='w',justify='left',height=3).pack(fill='x')
        label(f,'',10,GREEN,textvariable=self.health,wraplength=645,anchor='w',justify='left').pack(fill='x',pady=(0,7))
        label(f,'3   Verify the vault token account independently',12).pack(anchor='w')
        Entry(f,textvariable=self.vault,font=('Consolas',13),state='readonly',readonlybackground='white',fg=INK,
              relief='solid',bd=1).pack(fill='x',ipady=7,pady=5)
        label(f,'Check the finalized policy and destination before any transfer. No refunds or excess recovery.',10,SUB,'normal').pack(anchor='w')
        bar=Frame(f,bg=PAPER);bar.pack(fill='x',pady=(8,0))
        for v in (self.launch_state,self.fund_state,self.web_state):
            label(bar,'',10,INK,bg=CREAM,textvariable=v,pady=7).pack(side='left',expand=True,fill='both',padx=2)
        self.log=Text(f,bg='#fff0d1',fg=INK,height=7,font=('Consolas',10),relief='flat',padx=10,pady=10,wrap='word',state=DISABLED)
        self.log.pack(fill='both',expand=True,pady=10)
        self.line('Local controls only. Do not use a creator key or the Devnet wallet.')
        try:
            if load_settings(self.directory).get('site'):self.web_state.set('Site configured')
        except Exception:pass
        self.set_mode('idle');root.protocol('WM_DELETE_WINDOW',self.close);self.timer=root.after(40,self.drain)

    def line(self,s):
        self.log.config(state=NORMAL)
        self.log.insert(END,time.strftime('%H:%M:%S')+'   '+s+'\n')
        if int(self.log.index('end-1c').split('.')[0])>200:self.log.delete('1.0','51.0')
        self.log.see(END);self.log.config(state=DISABLED)
    def say(self,s):
        self.status.set(s);self.line(s)
    def set_mode(self,mode):
        self.mode=mode
        for b in (self.setupbtn,self.demo,self.arm,self.auto,self.check):b.config(state=NORMAL if mode=='idle' else DISABLED)
        self.cancel.config(state=NORMAL if mode in ('armed','running','watching','priming') else DISABLED)
        self.box.config(state=NORMAL if mode=='armed' else DISABLED)
        self.elapsed.set(mode.upper() if mode!='idle' else 'DISARMED')
    def worker(self,fn):
        self.threads=[t for t in self.threads if t.is_alive()]
        t=threading.Thread(target=fn,daemon=True)
        self.threads.append(t);t.start()
    def emit(self,event,**fields):
        self.q.put((event,fields))
    def show_wallets(self):
        try:
            public=json.loads((self.directory/'public.json').read_text())
            cfg=load_settings(self.directory)
            check(public['program']==cfg['program'] and public['keeper']==cfg['keeper'],'Settings changed.')
            for name in ('deployer','keeper'):K(public[name])
        except Exception:
            self.say('Local public wallet record unavailable or settings changed. Do not fund.');return
        w=Toplevel(self.root);w.title('Mainnet SOL wallets');w.config(bg=PAPER,padx=20,pady=18)
        self.label(w,'Mainnet SOL only',15).pack(anchor='w')
        self.label(w,'Confirm each full address before sending. Never send GOAT to these wallets.',10,RED).pack(anchor='w',pady=6)
        for role,title in [('deployer','Program deployment'),('keeper','Registration and monitoring fees')]:
            self.label(w,title,11).pack(anchor='w',pady=(12,3))
            row=Frame(w,bg=PAPER);row.pack(fill='x')
            field=Entry(row,font=('Consolas',11),width=47,readonlybackground='white')
            field.insert(0,public[role]);field.config(state='readonly');field.pack(side='left',ipady=6)
            def copy(value=public[role]):
                w.clipboard_clear();w.clipboard_append(value)
            self.button(row,'Copy',copy).pack(side='right',padx=6)
        self.label(w,'Funding does not deploy or arm the program.',10,SUB).pack(anchor='w',pady=14)
    def notify(self,title,body,warning=False):
        self.line(title+'  |  '+body)
        try:
            if self.alert is not None and self.alert.winfo_exists():self.alert.destroy()
            self.alert=notices.popup(self.root,self.badge,title,body,warning)
        except Exception:self.line('Popup unavailable. See the status row.')
    def setup(self):
        if self.mode!='idle':return
        w=Toplevel(self.root);w.title('Local settings');w.config(bg=PAPER,padx=22,pady=20);w.grab_set()
        try:d=load_settings(self.directory)
        except Exception:d={}
        inputs={}
        self.label(w,'Mainnet setup',15).pack(anchor='w')
        self.label(w,'Use only a dedicated fee-only wallet. Never enter a wallet secret.',10,SUB).pack(anchor='w',pady=(0,10))
        for k,title in [('program','Immutable GOAT program ID'),('keeper','Keeper public address'),('fee_key','Local fee-only key file (.dpapi or Solana JSON)')]:
            self.label(w,title).pack(anchor='w',pady=(8,2))
            inputs[k]=StringVar(value=d.get(k,''))
            Entry(w,textvariable=inputs[k],font=('Consolas',11),width=63).pack(ipady=4)
        def browse():
            f=filedialog.askopenfilename(parent=w,filetypes=[('Local fee wallet','*.dpapi *.json')])
            if f:inputs['fee_key'].set(f)
        self.button(w,'Choose file',browse).pack(anchor='w',pady=6)
        self.label(w,'Optional automatic Vercel production update',11).pack(anchor='w',pady=(12,0))
        self.label(w,'Leave all three blank to skip. Linking authorizes production publishing at registration.',10,SUB,'normal',wraplength=510,justify='left').pack(anchor='w')
        for k,title in [('project','Vercel project ID (prj_…)'),('team','Vercel team ID (team_…)'),('site','Stable production URL (https://your-site.vercel.app)')]:
            self.label(w,title,10).pack(anchor='w',pady=(3,1))
            inputs[k]=StringVar(value=d.get(k,''))
            Entry(w,textvariable=inputs[k],font=('Consolas',11),width=63).pack(ipady=3)
        def save():
            data={k:v.get().strip() for k,v in inputs.items()}
            try:
                for k in ('keeper','program'):K(data[k])
                check(Path(data['fee_key']).is_absolute() and Path(data['fee_key']).is_file(),'Select a valid file path.')
                if data['project'] or data['team'] or data['site']:
                    data['site']=notices.origin(data['site'])
                    check(re.fullmatch('prj_[a-zA-Z0-9]+',data['project']) and re.fullmatch('team_[a-zA-Z0-9]+',data['team']),'Provide both IDs or leave both blank.')
                self.directory.mkdir(parents=True,exist_ok=True)
                engine._write(self.directory/'settings.json',data)
            except Exception:
                messagebox.showerror('Check settings','Check public addresses, fee file path and all three optional site fields.',parent=w);return
            w.destroy();self.say('Local settings saved. Run Check setup before launch.')
        self.button(w,'Save local settings',save,True).pack(anchor='e',pady=(16,0))
    def reset(self):
        self.policy=None;self.vault.set('Hidden until registration is finalized')
        self.health.set('No observations yet');self.last_tick=0;self.mint.set('');self.stop=threading.Event()
        self.launch_seen=False;self.full_seen=False;self.site_live=False;self.last_received=0
        self.launch_state.set('Launch pending');self.fund_state.set('Awaiting reserve');self.web_state.set('Site not linked')
    def prepare(self,arm):
        if self.mode!='idle':return
        if self.publishing:self.say('Wait for the previous site check to finish.');return
        self.reset()
        try:self.settings=configure(load_settings(self.directory),self.directory,arm)
        except Exception:
            self.say('Setup required. Configure the immutable program and dedicated funded keeper first.');return
        self.set_mode('checking');self.say('Checking mainnet deployment, key match and balance…')
        def work():
            try:self.emit('prepared',message=engine.preflight(self.settings),armed=arm)
            except Exception as exc:self.emit('failed',message=str(exc) if isinstance(exc,ValueError) else 'Setup check failed. Verify credentials and RPC availability.')
        self.worker(work)
    def arm_watch(self):
        if self.mode!='idle':return
        if self.publishing:self.say('Wait for the previous site check to finish.');return
        self.reset()
        try:
            self.settings=configure(load_settings(self.directory),self.directory,True)
            self.settings['creation_signature']=None
        except Exception:
            self.say('Check Setup. Configure the program and fee wallet. Link all three Vercel fields or leave them blank.');return
        self.set_mode('priming')
        self.say('Checking mainnet and recording a fresh slot. Wait for WATCHING before creating GOAT.')
        settings=self.settings.copy()
        stop=self.stop
        def send(event,**info):
            self.emit(event,session=stop,**info)
        def work():
            try:
                engine.preflight(settings,require_new=True)
                floor=watch.checkpoint(settings,stop)
                deadline=time.monotonic()+watch.WINDOW
                send('watch_ready',floor=floor,deadline=deadline)
                result=watch.watch(settings,floor,deadline,stop,lambda message:send('watch_note',message=message))
                send('watch_match',match=result)
            except engine.Stopped:
                send('watch_end',message='Wallet watch ended. No mint submitted.')
            except ValueError as exc:
                send('watch_end',message=str(exc) if type(exc) is ValueError else 'Invalid launch data. Disarmed.')
            except Exception:
                send('watch_end',message='Wallet watch failed. Check RPC history and setup. Disarmed.')
        self.worker(work)
    def rehearse(self):
        if self.mode!='idle':return
        if self.publishing:self.say('Wait for the previous site check to finish.');return
        self.reset();self.set_mode('rehearsal');self.say('Running the compiled program in LiteSVM with synthetic data…')
        def work():
            try:
                command=[sys.executable,'--rehearse'] if getattr(sys,'frozen',False) else [sys.executable,str(HERE/'desktop.py'),'--rehearse']
                r=subprocess.run(command,cwd=HERE,stdin=subprocess.DEVNULL,
                       stdout=subprocess.PIPE,stderr=subprocess.PIPE,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0),timeout=60)
                ok=r.returncode==0
            except Exception:ok=False
            self.emit('rehearsed',ok=ok)
        self.worker(work)
    def paste(self,event=None):
        if self.mode!='armed':return 'break'
        if time.monotonic()>=self.deadline:
            self.halt();return 'break'
        try:ca=valid_mint(self.root.clipboard_get(),self.settings)
        except Exception:
            self.say('Invalid paste. Use only the 32–44 character public mint address. Still armed.');return 'break'
        self.start_mint(ca)
        return 'break'
    def start_mint(self,ca):
        self.start=time.monotonic();self.mint.set(ca);self.set_mode('running')
        self.web_state.set('Site linked' if self.settings.get('site') else 'Site not linked')
        self.say('Checking the exact mint, creator signature and finalized launch…')
        settings=self.settings.copy();stop=self.stop
        def work():
            try:engine.run(settings,ca,self.emit,stop)
            except Exception:self.emit('error',message='Unexpected engine failure. Verify chain state before resuming.')
            finally:self.emit('finished')
        self.worker(work)
    def halt(self):
        if self.mode in ('priming','watching'):
            self.stop.set();self.set_mode('idle');self.say('Wallet watch disarmed. No mint submitted. Use Arm paste if already launched.');return
        if self.mode=='armed':
            self.set_mode('idle');self.say('Disarmed. No mint submitted.');return
        if self.mode=='running':
            self.stop.set();self.set_mode('stopping');self.say('Stopping. Already submitted transactions can still finalize.')
    def close(self):
        if self.closing:return
        if self.mode in ('running','stopping','watching','priming') or self.publishing:
            if not messagebox.askyesno('Stop this launcher?','Closing stops local monitoring. Submitted transactions and deployments can still complete.'):return
        self.stop.set();self.closing=True
        self.root.after_cancel(self.timer)
        self.set_mode('closing')
        self.status.set('Stopping. Waiting for outstanding requests to finish…')
        self.finish_close()
    def finish_close(self):
        if any(t.is_alive() for t in self.threads):
            self.root.after(100,self.finish_close)
        else:
            self.root.destroy()
    def website(self,deploy):
        stop=self.stop
        public=self.policy.public()
        project,team,site=(self.settings.get(k) for k in ('project','team','site'))
        if self.publishing or stop.is_set() or not (project and team and site):return
        full=self.full_seen
        self.publishing=True
        self.web_state.set('Publishing…' if deploy else 'Checking website…')
        def send():
            try:
                if deploy and not stop.is_set():
                    # Reuse an already verified live deployment on resume.
                    try:present=notices.consistent(notices.get_status(site),public,False)
                    except Exception:present=False
                    if not present and not stop.is_set():publish(public,project,team)
                ok=notices.verify_site(site,public,full,stop)
            except Exception:ok=False
            self.emit('website',session=stop,ok=ok,full=full)
        self.worker(send)
    def receive(self,event,info):
        msg=info.get('message','')
        if event in ('failed','watch_end') and msg=='required account unavailable':msg='Mainnet program missing. Funding alone does not deploy it. Do not launch yet.'
        if event.startswith('watch_'):
            if info['session'] is not self.stop or self.stop.is_set() or self.mode not in ('priming','watching'):return
            if event=='watch_end':
                self.stop.set();self.set_mode('idle');self.say(msg);return
            if event=='watch_ready':
                self.deadline=info['deadline'];self.floor=info['floor'];self.set_mode('watching')
                self.say(f'WATCHING  |  Launch now. Only The Burning Goat (GOAT) created after slot {self.floor:,} can start monitoring.')
                if self.settings.get('project'):self.line('Production website update enabled after registration.')
                return
            if event=='watch_note':self.say(msg);return
            if event=='watch_match' and self.mode=='watching':
                if time.monotonic()>=self.deadline:self.halt();return
                ca,sig,slot=info['match']
                try:
                    check(slot>self.floor,'Old launch')
                    ca=valid_mint(ca,self.settings)
                except Exception:
                    self.halt();self.say('Ineligible mint. Disarmed.');return
                self.settings['creation_signature']=sig
                self.settings['watch_floor']=self.floor
                self.line(f'New signed GOAT launch at slot {slot}  {ca}')
                self.start_mint(ca)
            return
        if event=='prepared':
            self.line(msg)
            if not info['armed']:
                self.set_mode('idle');self.status.set(msg);return
            self.deadline=time.monotonic()+900;self.set_mode('armed')
            if self.settings.get('project'):self.line('Automatic production update enabled for '+self.settings['project'])
            self.status.set('RESUME ONLY  •  Balance below new account rent. Paste an existing mint to resume.' if 'Existing registrations can resume' in msg else 'ARMED  •  Paste once to start real monitoring. Fees and scheduled burns are enabled.')
            self.box.focus_set()
        elif event=='failed':
            self.set_mode('idle');self.say(msg)
        elif event=='rehearsed':
            self.set_mode('idle')
            self.say('Rehearsal passed. Old launches ignored. New GOAT detected. Simulated burns reached 60M at $100K and 200M after migration.' if info['ok'] else 'Rehearsal failed. Do not launch until the checks pass.')
        elif event in ('status','error'):self.say(msg)
        elif event=='launch_verified':
            if info['mint']!=self.mint.get() or self.stop.is_set() or self.launch_seen:return
            self.launch_seen=True
            self.launch_state.set('✓  Launch verified')
            ca=info['mint']
            self.notify('GOAT launch verified',f'Creator signed the finalized launch. Mint {ca[:6]}…{ca[-6:]}.')
        elif event=='registered':
            p=Policy.load(info['policy'])
            if str(p.market.mint)!=self.mint.get() or str(p.keeper)!=self.settings['keeper'] or str(p.program)!=self.settings['program']:
                self.stop.set();self.say('Policy mismatch. Do not fund.');return
            if self.policy is not None:
                if self.policy!=p:self.stop.set();self.say('Unexpected state change. Do not fund.')
                return
            self.policy=p;self.vault.set(str(p.vault))
            self.say('Registration finalized. Compare this token account with an independent check before funding.')
            self.line('State  '+str(p.state))
            try:engine._write(self.directory/'verified-policy.json',p.public())
            except OSError:self.line('Public manifest could not be saved. Check disk space.')
            self.website(True)
        elif event=='funding':
            if not self.policy or self.stop.is_set():return
            if info['mint']!=self.mint.get() or info['vault']!=str(self.policy.vault):
                self.stop.set();self.say('Vault receipt mismatch. Check on-chain status.');return
            received=info['received']
            if received<=self.last_received:return
            self.last_received=received
            if info['full']:
                if self.full_seen:
                    self.line('Additional GOAT received. The 500M cap stays fixed.');return
                self.full_seen=True;self.fund_state.set('✓  500M funded')
                body='Finalized deposits cover 500M GOAT. '
                body+=('Already burned '+notices.units(info['burned'])+' GOAT.' if info['burned'] else 'Scheduled burns can now settle.')
                self.notify('Reserve confirmed',body)
                self.website(False)
            else:
                self.fund_state.set('Partial deposit')
                self.notify('Partial reserve confirmed',notices.units(received)+' GOAT finalized. '+notices.units(info['remaining'])+' still needed. Recheck before sending.',True)
        elif event=='website':
            self.publishing=False
            if info['session'] is not self.stop or self.stop.is_set():return
            self.site_live=info['ok']
            if info['ok']:
                self.web_state.set('✓  Site funded' if info['full'] else '✓  Site live')
                self.line('Public site verified for the correct mint and vault.'+(' Reserve confirmed online.' if info['full'] else ''))
            else:
                self.web_state.set('Site unverified')
                self.notify('Website unverified','Check the production URL, Vercel login and RPC. The keeper runs separately.',True)
            if self.full_seen and not info['full']:self.website(False)
        elif event=='tick':
            s=info['status'];self.last_tick=time.monotonic()
            self.health.set(f"Slot {info['slot']}   •   Confirmed {s['highest']}/20   •   Paid {s['paid']}/20   •   Vault {s['balance']/1e6:,.6f}")
            if self.policy and self.mode=='running':
                self.status.set('Monitoring. Keep this window open and the PC awake. Verify the destination independently before funding.')
        elif event=='finished':
            self.set_mode('idle');self.line('Monitoring stopped. Choose Arm paste and paste the same mint to resume.')
            if self.stop.is_set():self.status.set('Stopped. Outstanding transactions may still finalize.')
            self.vault.set('Monitoring stopped');self.health.set('No active monitoring')
    def drain(self):
        try:
            while True:
                ev,info=self.q.get_nowait();self.receive(ev,info)
        except queue.Empty:pass
        now=time.monotonic()
        if self.mode in ('armed','watching'):
            left=max(0,int(self.deadline-now+0.999))
            if left<=0:self.halt()
            else:self.elapsed.set(self.mode.upper()+'   %02d:%02d'%divmod(left,60))
        if self.mode=='running':
            sec=int(now-self.start)
            self.elapsed.set('MAINNET   %02d:%02d'%divmod(sec,60))
            if now-(self.last_tick or self.start)>20:
                self.health.set('No fresh status for over 20 seconds. Check the log and RPC before funding.')
        self.timer=self.root.after(40,self.drain)

def main():
    root=Tk()
    Window(root)
    root.mainloop()
