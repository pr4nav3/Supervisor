"""The driver run against a pretend Mac, on any system and with no app: every scenario must finish,
a good app must be all green, and each planted fault must turn the check meant for it red (and
leave nothing 'broken'). It says whether the driver can be trusted, and nothing about the app."""
import sys, os, json, time, types, shutil, tempfile, contextlib, io
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import drive
clock=[0.0]
PAGES=['Let Supervisor see the address bar','Who should remind you?','These count as distractions','Get caught once']
drive.time = types.SimpleNamespace(time=lambda: clock[0], sleep=lambda s: clock.__setitem__(0, clock[0]+s))
SCREEN=(1024,768)
class Fake(drive.Mac):
    def __init__(self, out, granted, faults=()):
        drive.App.__init__(self, out); self.granted=granted; self.row=granted; self.f=set(faults)
        self.look_tool='look'; self.app=drive.Path('/x/Supervisor.app'); self.stage_app=drive.Path('/x/Neutral.app'); self.other_app=drive.Path('/x/Other.app'); self.other=False; self.want=''
        self.running=False; self.unhid=False; self.cur=None; self.frontapp='Finder'; self.since=0; self.site=None; self.rules=[]
        self.dismissed=False; self.quitask=False; self.first=True; self.hidden=False; self.washidden=False; self.minimized=False; self.timeroff=False; self.db=[]; self.asleep=False; self.locked=False; self.full=False; self.typed=drive.Path(out)/'typed.txt'; self.focused=0; self.tick=0
        self.secs={}; self.reports=[]; self.desk=False; self.aside=False; self.tray=False; self.page=0; self.at=[0,0]; self.chrome=False; self.windowless=None; self.began=clock[0]; self.present,self.attended=True,0; self.lastinput=clock[0]-900; self.notice=not granted
    # model
    @property
    def dismissed(self): return self.sent and ('notagain' in self.f or clock[0]-self.sentat<150)
    @dismissed.setter
    def dismissed(self,yes): self.sent=yes; self.sentat=clock[0]
    def off(self): return (drive.DATA/'sessions-dev.db').is_dir()
    def stop(self): self.end('stopped'); self.running=False
    def key(self):
        if self.windowless is not None and 'ghost' not in self.f and clock[0]-self.windowless>3: return 'Finder'
        if self.desk: return 'Finder' if 'desktoplost' in self.f else 'Neutral'
        if self.frontapp in('Safari','Google Chrome'): return self.site if self.row or 'leaky' in self.f else 'other-websites'
        return self.frontapp
    def matched(self):
        if self.windowless is not None and 'ghost' not in self.f and clock[0]-self.windowless>3: return False
        return bool(self.cur) and any(r['value']==self.key() for r in self.rules) and not any(r['value']==self.key() for r in self.cur['exceptions'])
    def carded(self):
        lat = 'nocard' not in self.f and self.matched() and clock[0]-self.since>=30 and not self.dismissed
        return lat or self.rounded() or ('cardstays' in self.f and self.asked())
    def asked(self): return self.quitask and self.frontapp=='Supervisor'
    def phase(self): return 'break' if self.cur and self.cur['round'] and clock[0]-self.cur['t0']>=self.cur['round']*60 else 'work'
    def rounded(self):
        """Round 1 done: held back while the question is in front."""
        if self.phase()!='break' or self.cur.get('gotit'): return False
        if self.asked(): return 'cardcovers' in self.f or ('staysup' in self.f and bool(self.cur.get('seen')))
        if 'heldback' in self.f and self.quitask or 'cardlost' in self.f and not self.quitask: return False
        self.cur['seen']=True; return True
    def upd(self):
        dt=clock[0]-self.tick; self.tick=clock[0]
        if self.cur and ((not self.asleep and not self.locked) or 'countslocked' in self.f): self.focused+=dt
        if self.cur: self.secs[self.key()]=self.secs.get(self.key(),0)+dt
        if self.cur and clock[0]-self.cur['t0']>=self.cur['min']*60: (self.end('completed'), setattr(self,'raised','buried' not in self.f), 'grabs' in self.f and self.go('Supervisor'))
    def end(self, why):
        if self.cur:
            self.endedat=clock[0]; self.over=True; self.late=False; self.more=False; self.washidden=False; self.timeroff=False
            n=clock[0]-self.cur['t0']; self.db.append(dict(goal=self.cur['goal'],ended_reason=why,span_seconds=0 if 'losesspans' in self.f else n)); self.reports.append(self.secs); self.secs={}; self.cur=None
    def go(self,a):
        self.upd(); self.raised=False
        if 'flicker' in self.f and self.cur and a=='Safari': self.secs['Finder']=1
        self.windowless=None; self.desk=False; self.frontapp=a; self.since=clock[0]; self.dismissed=False
    def look(self,*w):
        self.upd()
        if w[0]=='front': return dict(app=self.frontapp,pid=1,bundle=drive.IDENTIFIER if self.frontapp=='Supervisor' else 'x')
        if w[0]=='idle': return dict(seconds=clock[0]-self.lastinput)
        if w[0]=='held': return dict(hardware=[],all=[])
        if w[0]=='cmd-click': return
        if w[0]=='move':
            if 'noinput' not in self.f: self.lastinput=clock[0]
            return
        if w[0]=='session': return dict(locked=self.locked)
        if w[0]=='watched':
            win=next(x for x in self.look('windows') if x['id']==w[1]); size=[win['w'],win['h']]; card=win['pid']==7
            seen=[dict(at=0,size=size)]
            if card and 'nogrow' not in self.f: seen.append(dict(at=1.5,size=[size[0],size[1]+60]))
            gone=('blinks' in self.f) if card else ('blindwatch' not in self.f)
            if gone: seen.append(dict(at=1.6,size=[0,0]))
            return dict(looks=900,without=int(gone),changes=seen)
        if w[0]=='screens': return [dict(frame='{{0, 0}, {1024, 768}}',asleep=self.asleep)]
        if w[0]=='windows':
            out=[]
            mk=lambda pid,app,x,y,ww,h,l: dict(pid=pid,app=app,x=x,y=y,w=ww,h=h,layer=l,alpha=1,id=pid*1000+ww,title='',on_screen=True)
            if self.running and not (self.full and ('notoverfull' in self.f or getattr(self,'late',False))):
                if self.carded(): out.append(mk(7,'Supervisor',300,200,312 if 'nosize' in self.f else 420,286 if 'nosize' in self.f else 325,3))
                elif (self.cur and not self.timeroff and (not self.hidden or self.minimized or 'timerout' in self.f) and not ('timerlost' in self.f and self.washidden)) or 'timerstays' in self.f or ('timerback' in self.f and self.running and not self.cur and self.unhid): out.append(mk(7,'Supervisor',(860 if 'offscreen' in self.f else 796)+self.at[0],30+self.at[1],312 if 'nosize' in self.f else 228,286 if 'nosize' in self.f else 189,3))
            if 'unhides' in self.f and self.hidden and self.carded(): self.hidden=False
            if self.running and not self.hidden and (not self.full or 'fakefull' in self.f): out.append(mk(7,'Supervisor',*getattr(self,'mainat',(50,30)),920,788,0))
            if self.desk or (self.frontapp=='Neutral' and self.windowless is None) or (self.full and self.frontapp in ('Safari','Google Chrome','TextEdit')): out.insert(0 if ('covered' in self.f and self.full) or ('buried' in self.f and not self.full) else len(out), mk(9,'Neutral' if self.desk else self.frontapp,(0 if not (self.desk and self.aside) else 900)+(0 if self.full else getattr(self,'sat',[0,0])[0]),0 if self.full else getattr(self,'sat',[0,0])[1],*((1024,768) if self.full else (760,480)),0))
            if self.other: out.append(mk(13,'Other',80,140,760,508,0))
            if self.frontapp=='Safari' and not self.full: out.append(mk(10,'Safari',100,40,800,600,0))
            if self.chrome or (self.frontapp=='Google Chrome' and not self.full): out.append(mk(11,'Google Chrome',0,0,800,600,0))
            if not (self.full and 'fakefull' not in self.f): out.append(mk(1,'Window Server',0,0,1024,30,24)); out[-1]['title']='Menubar'
            top=getattr(self,'raised',False) or self.frontapp=='Supervisor'; out.sort(key=lambda w: (w['w']==920)!=top if w['w'] in (920,760) else 0)
            if 'dialog' in self.f: out.insert(0,mk(12,'SecurityAgent',382,109,260,362,1000))
            out.insert(0,mk(3,'Dock',0,0,1024,768,20))
            return out
        if w[0]=='key':
            c=w[1]; mods=w[2:]
            if c==4: self.hidden=self.washidden=True; self.go('Finder')
            elif c in(13,46) and self.frontapp=='Neutral': self.windowless=clock[0]
            elif c==50: self.cardkey='nocycle' not in self.f; self.keyat=clock[0]
            elif c==53:
                self.keys=['Escape'] if 'deafpage' not in self.f else []
                if 'deafpage' not in self.f and 'escnothing' not in self.f: self.more=False
            elif c==48: pass
            elif c==49: self.dismissed=True
            elif c in(125,36):
                if c==36 and self.tray: self.tray=False; self.quit_(ask='trayquits' not in self.f,twice='traytwice' in self.f)
            elif mods==('cmd',): self.quit_(ask='cmdw' not in self.f or c!=13)
            elif c==3: self.full=not self.full; self.late=self.full and 'latespace' in self.f and bool(self.cur)
            elif 'ctrl' in mods: self.locked=True
            else: self.typed.write_text((self.typed.read_text() if self.typed.exists() else '')+({7:'x',16:'y',6:'z'}[c] if 'stealskeys' not in self.f else ''))
        if w[0]=='desktop': return []
        if w[0]=='read': return dict(title='Session timer' if getattr(self,'cardkey',False) else 'Supervisor')
        if w[0]=='drag':
            by=[w[3]-w[1],w[4]-w[2]]
            if by[0]>0: self.sat=by
            elif 'nodrag' not in self.f: self.at=by
            return {'from':[w[1],w[2]],'to':[w[3],w[4]]}
        if w[0]=='press':
            if 'noax' in self.f: return dict(windows=1,buttons=[])
            self.dismissed=True; return dict(pressed=w[2],error=0)
        if w[0]=='right-click': self.tray=True; return
        if w[0]=='double' and self.want=='cancel-quit':
            self.quitask=False; self.want=None
            if 'cancelthrough' in self.f: self.cur.update(gotit=True) if self.rounded() else self.cur['exceptions'].append(self.rules[0])
            return
        if w[0]=='double':
            over=self.carded(); file=drive.Path(str(self.typed)+'.clicks')
            if not over: file.write_text('' if 'blindstage' in self.f else '1 2 '); self.mainclicks=[] if 'blindmain' in self.f else [['mousedown',1,'pause'],['mousedown',2,'pause']]
            elif 'deadclick' not in self.f:
                self.clicked()
                if 'doublethrough' in self.f: file.write_text('2 ')
                if 'doublemain' in self.f: self.mainclicks=[['mousedown',2,'pause']]
                if 'doublepauses' in self.f: self.cur['status']='paused'
                if 'doublefront' in self.f: self.frontapp='Supervisor'
            return
        if w[0]=='double-click-time': return dict(seconds=0.5)
        if w[0]=='active': return dict(active=self.frontapp=='Supervisor')
        if w[0]=='click' and self.want is None and w[1:]==(790,608): self.go('Other'); return
        if w[0]=='click' and (self.quitask or self.want is None):
            if w[2]!=260 and not ('clickstays' in self.f and self.carded()): self.go('Supervisor'); self.raised=True
            return
        if w[0]=='click' and w[1:]==(40,300): self.frontapp='Finder'; self.desk=True; return
        if w[0]=='click':
            if 'deadclick' in self.f: return
            self.held=len(w)>3
            if self.held:
                clock[0]+=w[3]
                if 'heldlost' in self.f: return
            self.clicked()
    def quit_(self, ask=True, twice=False):
        if self.cur and ask: self.quitask=True; self.dismissed=self.dismissed or 'cardstays' not in self.f; self.raised='questionunder' not in self.f; self.frontapp='Supervisor' if self.raised else self.frontapp; self.asks=getattr(self,'asks',0)+(2 if 'twice' in self.f or twice else 1)
        else: self.end('stopped'); self.running=False; self.crashed()
    def crashed(self):
        if 'crashquit' in self.f: (drive.CRASHES/f'supervisor-{clock[0]}.ips').write_text('')
    def clicked(self):
        if self.want=='close-session-over': self.over='stuckbox' in self.f; return
        if self.want=='main':
            # A click beside the box only closes it, as in the app.
            if getattr(self,'over',False): self.over=False
            elif not ('blindstart' in self.f and self.db): self.pre=True
            return
        if self.want=='heading': return
        if self.want=='dismiss-moment': self.cur['gotit']=True; return
        if self.want in('toggle-overlay-more','pause','resume'):
            if 'deadtimer' in self.f: return
            if self.want=='toggle-overlay-more': self.more=not getattr(self,'more',False)
            else: self.cur['status']='paused' if self.want=='pause' else 'active'
            if 'clickactivates' in self.f: self.frontapp='Supervisor'
            return
        self.nclick=getattr(self,'nclick',0)+1
        if 'secondclick' in self.f and self.nclick%2: return
        if self.want=='allow-session': self.cur['exceptions'].append(self.rules[0])
        self.dismissed=True; self.raised='raisesmain' in self.f
        if self.raised: self.hidden=False; self.full=False
        if 'clickactivates' in self.f or ('fourth' in self.f and self.nclick==4): self.frontapp='Supervisor'
    def pid(self): return 7 if self.running else None
    def picture(self,p): return None
    def start(self):
        self.running=True; self.row=self.pending if 'lategrant' in self.f and hasattr(self,'pending') else self.row; self.shown_after=1.0; self.opened=clock[0]; self.stderr=self.out/'e.txt'; self.stderr.write_text('did not draw in time' if 'slowlaunch' in self.f or 'coldmac' in self.f else f'probe 5 at {int(clock[0]*1000)+600} main window_painted\nprobe 6 at {int(clock[0]*1000)+601} shown because the page asked\n')
        if self.cur: self.end('abandoned')
        self.quitask=False; self.hidden=False
    def first_frames(self,app,folder,act,seconds=8):
        act()
        if app=='Neutral': return [(300,0.6 if 'allbusy' in self.f else 1.0)]*5
        return [(900,1.0 if 'blankfirst' in self.f else 0.5)]+[(950,0.5)]*20
    def last_session(self): return self.db[-1]
    def script(self,t):
        if 'AXMinimized' in t: self.hidden=self.minimized=True; return ''
        if 'set position' in t: self.mainat=tuple(int(n) for n in t.split(' to {')[-1].rstrip('}').split(', ')); return ''
        if 'set visible' in t: self.hidden='to false' in t; self.minimized=False; self.washidden='to true' in t; self.unhid='to true' in t; return ''
        if 'activate' in t: self.frontapp='Finder'; self.desk=True; return ''
        if 'menu bar 2' in t: return '900, 0, 34, 24'
        if 'AXCloseButton' in t: self.quit_(); return ''
        raise AssertionError(t)
    def session(self):
        self.upd()
        if not self.running: raise drive.Failed('no app')
        if not self.cur: return None
        return dict(pomodoro=dict(phase=self.phase()),status=self.cur.get('status','active'),exceptions=self.cur['exceptions'],metrics=dict(focused_seconds=self.focused),
                    focus=dict(state='idle' if clock[0]-self.lastinput>120 else 'focused',activity=dict(key=self.key()),distracting=self.matched(),next_nudge_in_seconds=90-int(clock[0]-self.since-30)%90 if self.carded() else None))
    def js(self, body, window='main', timeout=15):
        self.upd(); clock[0]+=0.2
        if not self.running: raise drive.Failed('no app')
        if body==drive.WRITE_CLICKS_DOWN: self.mainclicks=[]; self.want=None; return
        if body=='return window.driveClicks' and window=='main': return getattr(self,'mainclicks',[])
        if 'elementFromPoint' in body: return ['DIV','modal-backdrop'] if getattr(self,'over',False) else ['BUTTON','primary']
        if 'data-tab' in body:
            if 'close-session-over' in body: self.over=False
            return
        if body.startswith('return document.querySelector("[data-action='): return 'Pause' if self.cur else None
        if 'open-preflight' in body and 'getBoundingClientRect' not in body: self.pre=True; return
        if 'driveQuits = 0' in body: self.asks=0; return
        if 'driveQuits' in body: return self.asks
        if '.preflight-panel' in body and not getattr(self,'pre',False): return None
        if '.preflight-panel' in body: return f"Distractions{0 if self.off() and 'lostlist' in self.f else 1} on the list"
        if "'.overlay-slab'" in body:
            blind=self.frontapp in('Safari','Google Chrome') and not self.row and 'blindlabel' not in self.f or 'alwaysblind' in self.f
            return {'heading':"Can't see site",'under it':'Allow Accessibility.','colour':'state-suspicious'} if blind else {'heading':'On task','under it':self.cur['goal'],'colour':'state-focused'}
        if '"stop"' in body: return self.cur is None
        if 'timer_of_50' in body: return dict(hidden=True,frames=0,timer_of_50_took_ms=50)
        if 'setTimeout' in body: self.end('stopped'); self.running=False; return
        if 'first-run-skip' in body: self.first=False; return
        if 'cancel-quit' in body and 'getBounding' not in body: self.quitask=False; return
        if 'first-run-title' in body: return None if not self.first else PAGES[self.page]
        if 'first-run-next' in body: self.page=min(self.page+('stuckpage' not in self.f),3); return
        if 'first-run-practice' in body: self.call('start_session',input=dict(goal='Practice',duration_minutes=5)); return
        if 'first-run-end-practice' in body: self.end('stopped'); return
        if 'quit-confirm-title' in body: return 'End this session and quit?' if self.quitask else None
        if 'set_status_window_size' in body: return 0
        if 'innerText' in body: return ''
        if 'driveFocus = []' in body: self.keys=[]; self.cardkey='alwayskey' in self.f; return
        if 'driveFocus' in body: return [['focus',self.keyat*1000+80]] if self.cardkey and 'deafcard' not in self.f and 'alwayskey' not in self.f else []
        if 'hasFocus' in body: return getattr(self,'cardkey',False) and 'deafcard' not in self.f
        if 'driveKeys = []' in body: self.keys=[]; return
        if 'driveKeys' in body: return self.keys
        if '.live-strip i' in body: return [['strip-on',20],['strip-off',0 if 'emptybar' in self.f else 18]]
        if 'overlay-more-body' in body: return getattr(self,'more',False)
        if 'close-preflight' in body: self.pre=False; return
        if 'activeElement' in body: return 'BODY' if 'notab' in self.f or not getattr(self,'cardkey',False) else 'dismiss-distraction'
        if '.interrupt-alert h2' in body and 'getBounding' in body: self.want='heading'; return dict(x=100,y=100,h=272)
        if '.moment-round-over h2' in body: return 'Round 1 done' if self.rounded() else None
        if '.interrupt-alert h2' in body: return 'Round 1 done' if self.rounded() else f'You opened {self.key()}.' if self.carded() else None
        if '.notice-access' in body and self.off() and 'lostlist' in self.f: return None
        if '.notice-access' in body: return 'macOS hasn\'t allowed Accessibility.' if not self.row and 'nonotice' not in self.f else None
        if 'splice(0)' in body: return ([[True,228]]*3 if 'flash' in self.f else [])+[[True,312 if 'nosize' in self.f else 420]]*30 if self.carded() else []
        if 'visibilitychange' in body: return
        if 'drivePress = null' in body: return
        if 'return window.drivePress' in body: return dict(held_ms=4500,button_replaced=False,readings=[dict(after_ms=900,changed=['nudges','should_nudge'] if 'noreminder' not in self.f else [])])
        if '.overlay-shell' in body and 'textContent' in body: return 'On task'
        if 'localStorage.setItem' in body: self.notimer="'1'" in body; return
        if 'localStorage.getItem' in body: return '1' if self.notimer and 'switchlost' not in self.f else ''
        if "'mark'" in body: return [[n,int(self.opened*1000)+500] for n in ['snapshot in','trends in','voice status in']+([] if 'notimes' in self.f else ['drawn'])+([] if getattr(self,'notimer',False) and 'timeranyway' not in self.f else ['timer came'])]
        if 'timeOrigin' in body: return clock[0]*1000
        if 'getEntriesByType' in body: return dict(page_ready_ms=3034 if 'coldmac' in self.f else 300,first_paint_ms=400)
        if 'driveFrames' in body: return
        if 'overlay-shell' in body:
            n=[420,297] if self.carded() else [228,161]
            return dict(needs=n,has=[312,258] if 'nosize' in self.f else n)
        if 'return window.driveClicks' in body: return [['mousedown',0,'x']]
        if 'getBoundingClientRect' in body and 'open-preflight' in body: self.want='main'; return dict(x=100,y=200,right=200,bottom=220,w=920,h=760)
        if 'getBoundingClientRect' in body:
            self.want=next(k for k in ('cancel-quit','close-session-over','dismiss-moment','allow-session','dismiss-distraction','toggle-overlay-more','pause','resume') if k in body)
            return dict(x=100,y=200,right=200,bottom=220,w=420,h=272)
        if 'session-over-title' in body: return 'Session done.' if getattr(self,'over',False) else None
        if 'innerText' in body: return ''
        raise AssertionError(body)
    def call(self,c,**a):
        self.upd()
        if c=='get_session_snapshot': return dict(storage_notice=dict(kind='off') if self.off() else None)
        if c=='get_rules': return [1]
        if c=='update_rules': self.rules=a['rules']
        elif c=='start_session': self.timeroff='restartlost' in self.f and clock[0]-getattr(self,'endedat',-9)<0.1; self.pre=False; self.cur=dict(goal=a['input']['goal'],min=a['input']['duration_minutes'],t0=clock[0],exceptions=[],round=a['input'].get('pomodoro',{}).get('work_minutes')); self.focused=0
        elif c=='stop_session': self.end('stopped')
        elif c=='set_status_window_enabled': self.timeroff=not a['enabled'] or ('switchlost2' in self.f and self.timeroff)
        elif c=='get_capture_access': return dict(permissions=dict(accessibility='granted' if self.row!=('wrongaccess' in self.f) else 'missing'))
        elif c=='automation_tray': self.quit_(ask='trayquits' not in self.f)
        elif c=='get_history': return [dict(goal=self.db[-1]['goal'],id=len(self.db))]
        elif c=='get_session_report': return dict(focus_percent=70 if 'countsblind' in self.f else 100,nudge_count=0,apps=[dict(key=k,seconds=int(v)) for k,v in self.reports[-1].items() if v>=1])
        elif c=='review_candidates': return [dict(key=k) for k,v in self.reports[-1].items() if v>=120 and (k!='Finder' or 'asksfinder' in self.f)]
        else: raise AssertionError(c)
M=[None]
def run_cmd(cmd,**k):
    m=M[0]; c=list(map(str,cmd))
    if c[0]=='open' and '-g' in c: m.chrome='nochrome' not in m.f
    elif c[0]=='osascript' and 'CoreServicesUIAgent' in c[-1]: pass
    elif c[0]=='defaults': m.aside=c[-1]=='true'
    elif c==['open','-a','Safari']: m.go('Safari'); m.site='start'
    elif c==['open',str(m.stage_app)]: m.go('Neutral')
    elif c[0]=='open':
        if 'Other window' in c: m.other=True; m.go('Other')
        elif 'Neutral' in c: m.go('Neutral')
        elif 'trusted-watch' in c: i=c.index('trusted-watch'); want=c[i+3]=='1'; drive.Path(c[i+1]).write_text(json.dumps(dict(accessibility=want if 'sysgrant' not in m.f else not want,seconds=2)))
        elif 'Neutral.app' in c[-1] or any('Neutral.app' in x for x in c): m.go('Neutral'); m.full='full' in c and 'nostagefull' not in m.f
        elif 'TextEdit' in c: m.go('TextEdit'); m.full=False
        elif 'Safari' in c or 'Google Chrome' in c: m.go('Safari' if 'Safari' in c else 'Google Chrome'); m.site=[x for x in c if x.startswith('http')][0][7:-1]
        else: m.go('Supervisor'); m.hidden=False
    elif c[0]=='pkill' and c[1]=='-f': pass
    elif c[0]=='pkill':
        if c[2]=='Other': m.other=False
        if m.frontapp==c[2]: m.go('Finder'); m.full=False
    elif c[0]=='osascript': m.quit_(ask='dockquits' not in m.f, twice='docktwice' in m.f)
    elif c[0]=='pmset': m.asleep=True
    elif c[0]=='caffeinate':
        if m.asleep and 'sleepmoves' in m.f: m.at=[5,40]
        m.asleep=False
    elif c[0]=='pgrep': return types.SimpleNamespace(stdout='7\n8\n' if 'twocopies' in m.f else '7\n')
    return types.SimpleNamespace(stdout='',returncode=0,stderr='',kill=lambda:None)
import subprocess
drive.subprocess=types.SimpleNamespace(run=run_cmd,SubprocessError=subprocess.SubprocessError,Popen=run_cmd,DEVNULL=None)
drive.serve_stand_ins=lambda mac:None
def kill(pid,sig):
    m=M[0]; m.running=False
    if sig==6 and 'silentcrash' not in m.f: (drive.CRASHES/f'supervisor-{clock[0]}.ips').write_text('')
    if sig==15: m.end('stopped')
drive.os=types.SimpleNamespace(kill=kill,environ={},getloadavg=lambda:(1.0,1.0,1.0))
def setg(v):
    def f(app,p):
        if 'stuckgrant' not in M[0].f and 'lategrant' not in M[0].f: M[0].row=v
        M[0].pending=v
    return f
drive.grant=types.SimpleNamespace(grant=setg(True),revoke=setg(False))
import signal
drive.signal=types.SimpleNamespace(SIGKILL=types.SimpleNamespace(name='SIGKILL'),SIGTERM=15,SIGABRT=6)
class T(int):
    name='SIGTERM'
drive.signal.SIGTERM=T(15)
def go(granted,*faults,names=None):
    out=tempfile.mkdtemp(prefix='pretend-mac-'); drive.DATA=drive.Path(out)/'data'; drive.DATA.mkdir(); drive.CRASHES=drive.Path(out)/'crashes'; drive.CRASHES.mkdir(); clock[0]+=1; (drive.DATA/'sessions-dev.db').write_text('x'); (drive.DATA/'sessions-dev.db-wal').write_text('y'); m=Fake(out,granted,faults); M[0]=m
    buf=io.StringIO()
    with contextlib.redirect_stdout(buf): code=drive.run(m, names or (drive.SCENARIOS if granted else drive.MISSING))
    assert sorted(p.name for p in drive.DATA.iterdir())==['sessions-dev.db','sessions-dev.db-wal'] and (drive.DATA/'sessions-dev.db').read_text()=='x','history file not put back'
    shutil.rmtree(out)
    return code,m.results
bad=0
for g in (True,False):
    code,res=go(g)
    print('good app, granted' if g else 'good app, missing', 'exit',code, len(res),'checks')
    for r in res:
        if r['verdict'] in('failed','broken'): bad+=1; print('  UNEXPECTED',r['verdict'],r['check'],str(r['detail'])[-500:])
whole=[r['check'] for r in go(True,names=[name for name in drive.SCENARIOS if name!='starts'])[1]]
halves=[go(True,names=names) for names in drive.HALVES.values()]; ok=all(code==0 for code,_ in halves) and [r['check'] for _,res in halves for r in res]==whole; bad+=not ok; print('ok ' if ok else 'BAD','two halves are the whole',[len(res) for _,res in halves])
for g,fault,expect in [(1,'nosize','card'),(1,'nosize','timer is on screen'),(1,'offscreen','timer is on screen'),(1,'covered','full-screen'),(1,'notoverfull','full-screen'),(1,'nocard','card over an app'),(1,'slowlaunch','once its page'),
  (1,'stealskeys','typing'),(1,'deadclick','real click'),(1,'cancelthrough','on the card that comes'),(1,'notagain','comes back with the next reminder'),(1,'cancelthrough',"on a reminder's card"),(1,'clickstays','with a card never touched, a click on the main window'),(1,'cardcovers',"ends under Quit's open question"),(1,'heldback','left behind another app holds no card'),(1,'staysup','by the Dock, the card steps aside'),(1,'staysup','by a click on its window'),(1,'cardlost','after Cancel'),(1,'cardstays','with a card up puts the question'),(1,'questionunder','with a card up puts the question'),(1,'doublethrough','presses nothing in the app behind the card'),(1,'doublemain','presses nothing in our main window behind the card'),(1,'doublepauses','presses nothing in our main window'),(1,'doublefront','presses nothing in our main window'),(1,'blindstage','on the app itself is seen twice'),(1,'blindmain','on our main window itself is seen twice'),(1,'trayquits',"tray's Quit"),(1,'dockquits',"Dock's Quit, sent as its event, asks"),(1,'docktwice','one quit event asks to quit once'),(1,'cmdw','Cmd-W'),(1,'losesspans','killed'),(1,'twocopies','second copy'),(1,'countslocked','locked screen'),(1,'countslocked','sleeping'),
  (1,'timerstays','timer goes'),(1,'buried','without taking the keyboard'),(1,'grabs','without taking the keyboard'),(1,'ghost','window was closed'),(1,'ghost','window was minimized'),(1,'desktoplost','still in view'),(1,'flicker','from app to app'),(1,'asksfinder','ask about Finder'),(1,'unhides','main window hidden'),(1,'unhides','out of sight again'),(1,'timerout','timer hides with'),(1,'timerout','out of sight again'),(1,'timerlost','comes back with'),(1,'timerback','no timer comes back'),(1,'restartlost','a session started at once'),(1,'switchlost2','turned off and on'),(1,'heldlost','held over a reminder'),(1,'noax','VoiceOver can press'),(1,'notab','the keyboard can go to'),(1,'traytwice',"tray's Quit asks to quit once"),(1,'raisesmain','still in front after Back to my task, 1'),(1,'raisesmain','Allow once with the main window minimized brings nothing else up, 1'),(1,'raisesmain','Back to my task with their app in full screen'),(1,'stuckbox','a real click works in the main window'),(1,'blindstart','a real click works in the main window'),(1,'latespace','the card comes along'),(1,'latespace','the timer comes along'),(1,'escnothing','with Supervisor in use'),(1,'blinks','card that grows'),(1,'nogrow','card that grows'),(1,'blindwatch','seen to go'),(1,'emptybar','bar shows'),(1,'deafpage','with Supervisor in use'),(1,'deadtimer','with another app in use'),(1,'clickactivates','with another app in use'),(1,'nocycle','the keyboard can go to'),(1,'nocycle','the keyboard comes to the card 2 s after Supervisor is in front, 12'),(1,'notab','the keyboard comes to the card as soon as'),(1,'alwayskey','stays with the main window without'),(1,'notoverfull','over full-screen Safari, 1'),(1,'nodrag','moved by its title bar'),(1,'sleepmoves','keeps its place'),(1,'crashquit','no crash report'),(1,'silentcrash','a crash does leave'),(1,'fourth','still in front after Allow once, 2 of 4'),(1,'desktoplost','with Finder in front'),(1,'stuckpage','walked through'),(1,'twice','asks to quit once'),(1,'lostlist','counts the distractions'),(0,'lostlist','missing permission is still said'),(1,'clickactivates','still in front'),(1,'flash','corner window first'),(1,'stuckgrant','taken away'),(0,'stuckgrant','given during'),(1,'noinput','stand in for a person'),(1,'notoverfull','full-screen Safari'),(0,'leaky','no permission, no site'),(0,'blindlabel','over a website the timer'),(0,'alwaysblind','over another app it says On task'),(0,'alwaysblind','with the permission given the timer'),(0,'countsblind','counts all of it as work'),(0,'nonotice','says why'),(0,'wrongaccess','Accessibility is')]:
    code,res=go(bool(g),*fault.split('+')); red=[r['check'] for r in res if r['verdict']=='failed']; br=[(r['check'],str(r['detail'])[-300:]) for r in res if r['verdict']=='broken']
    ok=code==1 and any(expect in c for c in red) and all('not tested' in d for _,d in br)
    bad+=not ok
    print('ok ' if ok else 'BAD',fault,'->',red, br or '')

code,res=go(True,'dialog'); v={r['verdict'] for r in res}; ok=code==1 and v=={'broken'}; bad+=not ok; print('ok ' if ok else 'BAD','a dialog on screen: nothing is judged',v,[(r['check'],str(r['detail'])[-160:]) for r in res][:6])
code,res=go(True,'nochrome'); c=[(r['verdict'],r['check']) for r in res if 'Chrome' in r['check']]; ok=code==0 and [x[0] for x in c]==['noted']; bad+=not ok; print('ok ' if ok else 'BAD',c,code,[(r['check'],str(r['detail'])[-200:]) for r in res if r['verdict'] in ('failed','broken')])

code,res=go(True,'fakefull'); c=[(r['verdict'],r['check']) for r in res if 'full-screen' in r['check']]; ok=code==1 and {v for v,n in c}=={'broken','noted'} and len(c)>=9; bad+=not ok; print('ok ' if ok else 'BAD','a Mac that only says it is in full screen',c)

for f,want in (('lategrant','failed'),('lategrant+sysgrant','noted')):
    code,res=go(False,*f.split('+')); c=[(r['verdict'],str(r['detail'])[-170:]) for r in res if 'given during' in r['check']]; ok=code==(want=='failed') and [v for v,_ in c]==[want]; bad+=not ok; print('ok ' if ok else 'BAD',f,c)

for f,want in (('blankfirst','never empty'),('allbusy','reads as blank')):
    code,res=go(True,f); red=[r['check'] for r in res if r['verdict'] in('failed','broken')]; ok=code==1 and len(red)==1 and want in red[0]; bad+=not ok; print('ok ' if ok else 'BAD',f,red)

for f,want,verdict in (('notimes',12,'failed'),('timeranyway',6,'failed'),('switchlost',6,'broken')):
    code,res=go(True,f); c=[r['verdict'] for r in res if 'the times of start' in r['check']]; ok=code==1 and len(c)==12 and c.count(verdict)==want; bad+=not ok; print('ok ' if ok else 'BAD',f,c)

code,res=go(True,'coldmac'); c=[(r['verdict'],r['check']) for r in res if ('once its page' in r['check'] or 'second launch' in r['check']) and 'call by call' not in r['check']]; ok=len(c)==2 and all(v=='noted' and 'not tested' in n for v,n in c); bad+=not ok; print('ok ' if ok else 'BAD','coldmac',c)

code,res=go(True,'secondclick'); c=[(r['verdict'],str(r['detail'])[:200]) for r in res if 'real click on' in r['check']]; ok=code==1 and len(c)==8 and all(v=='failed' and 'a second click did it' in d for v,d in c); bad+=not ok; print('ok ' if ok else 'BAD','secondclick',c)

code,res=go(True,'nostagefull'); c=[(r['verdict'],r['check']) for r in res if 'comes along to' in r['check'] and ('other app' in r['check'] or 'another app' in r['check'] or 'TextEdit' in r['check'])]; ok=[v for v,_ in c]==['broken']*12+['passed']*4 and not any(r['verdict']=='failed' for r in res); bad+=not ok; print('ok ' if ok else 'BAD','our own app never in full screen: TextEdit is tried once, nothing is called wrong',c)

code,res=go(True,'noreminder'); c=[(r['verdict'],str(r['detail'])[-260:]) for r in res if 'held over' in r['check']]; ok=code==1 and len(c)==6 and all(v=='broken' and 'not tested' in d for v,d in c); bad+=not ok; print('ok ' if ok else 'BAD','a press no reminder came in proves nothing',c)

code,res=go(True,'deafcard'); c=[r for r in res if r['verdict'] in('failed','broken')]; d=[str(r['detail']) for r in res if 'comes to the card' in r['check']]; ok=code==0 and not c and len(d)==12 and all("'page': False" in x.split("'after'")[1] for x in d); bad+=not ok; print('ok ' if ok else 'BAD','a page that never says it has the keyboard, and takes it: seen, and not called lost',len(d))

code,res=go(True,'deadclick'); c=[r['check'] for r in res if r['verdict']=='failed']; ok='a real click works in the main window' in c; bad+=not ok; print('ok ' if ok else 'BAD','deadclick reddens the control too',c)
print('PROBLEMS',bad)
sys.exit(1 if bad else 0)
