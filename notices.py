"""Nonblocking notifications and read-only public dashboard checks."""
import json,time,urllib.request,re
from tkinter import Frame,Label,Toplevel
from markets import check

def origin(url):
    host=url.strip().rstrip('/').lower()
    check(re.fullmatch(r'https://[a-z0-9][a-z0-9.-]*[a-z0-9]\.vercel\.app',host)
          and '..' not in host,'Use the production https://…vercel.app alias.')
    return host

def get_status(url):
    host=origin(url)
    req=urllib.request.Request(host+'/api/status?check='+str(time.time_ns()),headers={'Cache-Control':'no-cache'})
    with urllib.request.urlopen(req,timeout=6) as f:
        check(f.status==200 and f.geturl()==req.full_url,'Unexpected site response.')
        return json.loads(f.read(65536))

def consistent(data,policy,full):
    paid,high=data.get('paid'),data.get('highest')
    if not (data.get('mode')=='live' and data.get('mint')==policy['mint'] and
            data.get('vault')==policy['vault'] and data.get('policy')==policy and
            type(data.get('slot')) is int and data['slot']>0 and type(data.get('time')) is int and
            -8<=time.time()-data['time']<=90 and type(paid) is int and type(high) is int
            and 0<=paid<=high<=20 and type(data.get('active')) is bool
            and type(data.get('balance')) in (float,int) and 0<=data['balance']<=1_000_000_000):
        return False
    state=data.get('reserve_status')
    if state=='complete':return paid==20 and data['active']
    if state=='active':return data['active'] and paid<20
    if data['active'] or paid:return False
    if state=='funded':return data['balance']>=500_000_000
    return not full and ((state=='unfunded' and not data['balance']) or
                         (state=='partial' and 0<data['balance']<500_000_000))

def verify_site(url,policy,full,stop):
    for _ in range(18):
        if stop.is_set():return False
        try:
            if consistent(get_status(url),policy,full):return True
        except Exception:pass
        if stop.wait(4):break
    return False

def units(raw):
    return f'{raw//1_000_000:,}.{raw%1_000_000:06d}'.rstrip('0').rstrip('.')

def popup(root,badge,title,body,warning=False):
    if root.state()=='withdrawn':return
    panel=Toplevel(root)
    panel.withdraw()
    panel.overrideredirect(True)
    panel.attributes('-topmost',True)
    bg='#fff9ed'
    accent='#b83910' if warning else '#236844'
    outer=Frame(panel,bg=accent,padx=2,pady=2)
    outer.pack()
    row=Frame(outer,bg=bg,padx=14,pady=12)
    row.pack()
    Label(row,bg=bg,image=badge).grid(row=0,column=0,rowspan=2,padx=(0,12))
    Label(row,text=title,bg=bg,fg=accent,font=('Segoe UI',12,'bold'),anchor='w').grid(row=0,column=1,sticky='w')
    Label(row,text=body,bg=bg,fg='#472714',font=('Segoe UI',10),wraplength=310,justify='left').grid(row=1,column=1,sticky='w')
    panel.update_idletasks()
    x=max(0,root.winfo_screenwidth()-panel.winfo_reqwidth()-22)
    y=max(0,root.winfo_screenheight()-panel.winfo_reqheight()-85)
    panel.geometry(f'+{x}+{y}')
    panel.bind('<Button-1>',lambda e:panel.destroy())
    panel.deiconify()
    panel.after(9000,panel.destroy)
    return panel

