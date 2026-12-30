"""무작위 시험: 가격, 급락, 조회 끊김, 얇은 호가, 펀딩 간격, 저장 도중의 강제 종료를 섞어 봇 전체를 돌리고, 검산(audit.py)과 펀딩 누락·중복을 확인한다.

  python3 fuzz.py 묶음번호 초 [다시 볼 번호...]
"""
import sys, random, json, tempfile, time, os
from pathlib import Path
H_=Path(__file__).resolve().parents[1]; sys.path[:0]=[str(H_/'tests'),str(H_)]
import test_recovery as TR, test_bot as TB, bot as B, audit
from market import Gap
from core import Reject
H,M,T0,X,KX=TB.H,TB.M,TB.T0,TB.X,TB.KX
seed0=int(sys.argv[1]); ONE=[int(x) for x in sys.argv[3:]]; end=time.time()+float(sys.argv[2]); n=0; bad=0; stats={}
while time.time()<end:
    seed=ONE.pop(0) if ONE else seed0*100000+n; n+=1; R=random.Random(seed); 
    steps=[0.0]
    import math
    vol=R.choice([.0008,.002,.004,.008])
    r2=random.Random(seed+1)
    for _ in range(60*30): steps.append(steps[-1]+r2.gauss(0,vol)+(r2.random()<.001)*r2.gauss(0,.15))
    path=lambda m: 100*math.exp(steps[max(0,min(len(steps)-1,int(m)))])
    with tempfile.TemporaryDirectory() as d:
        mk=TB.Fake(path)
        tiers=R.choice([None,[[40,50,.01],[80,50,.02],[120,40,.05],[200,30,.07],[1e6,10,.1]]])
        if tiers: mk.tiers=lambda s,px=None: (tiers,mk.t)
        fl=R.choice([0,.02,.1]); kinds=[]
        for name in ("book","mark","candles","next_funding","funding_history","krw_candles"):
            f=getattr(mk,name)
            def g(*a,_f=f,_n=name,**k):
                if R.random()<fl or mk.t<mk.__dict__.get("until",0):
                    e=Gap(_n); e.outage=True; raise e
                return _f(*a,**k)
            setattr(mk,name,g)
        if R.random()<.3:
            bk=mk.book
            def thin(s,sz=400,bk=bk):
                q=bk(s); z=R.choice([3000,300,60]); q["bids"]=[(p,z+R.random()) for p,_ in q["bids"]]; q["asks"]=[(p,z+R.random()) for p,_ in q["asks"]]; return q
            mk.book=thin
        if R.random()<.3: mk.fund1=1; mk.funding_history=lambda s,since: {t:.0007 for t in range(-(-since//H)*H,mk.t-R.choice([0,2*M])+1,H)}; mk.next_funding=lambda s:((mk.t//H+1)*H,.0007)
        cfg=dict(TR.CFG,strategy=dict(TB.CFG["strategy"],leverage=R.choice([5.,8.,15.]),stop_days=R.choice([1.,3.])))
        b=B.Bot(cfg,mk,d,True,sleep=mk.sleep); 
        try:
            b.start(mk.t,T0+R.choice([9,14])*H)
            stop=T0+15*H; k=0
            while mk.t<stop and b.m["status"]=="running":
                try: b.tick()
                except (Gap,Reject) as e: b.note(e); b.flush()
                mk.sleep(4 if b.m["trade"] else 45)
                x=R.random()
                if x<.0008: mk.until=mk.t+R.choice([1,4,20,90])*M
                elif x<.0014:  # 죽음
                    step=R.randint(1,6); cnt=[0]; keep=(B.solid,B.put)
                    def w(f):
                        def g2(*a,**k2):
                            cnt[0]+=1
                            if cnt[0]==step: raise KeyboardInterrupt
                            return f(*a,**k2)
                        return g2
                    B.solid,B.put=w(keep[0]),w(keep[1])
                    try: b.tick()
                    except (KeyboardInterrupt,Gap,Reject): pass
                    finally: B.solid,B.put=keep
                    mk.t+=R.choice([5_000,3*M,25*M]); b=B.Bot(cfg,mk,d,True,sleep=mk.sleep)
            rd=lambda f:[json.loads(l) for l in Path(d,f).read_text().splitlines()] if Path(d,f).exists() else []
            rows,marks,fills=rd("ledger.jsonl"),rd("marks.jsonl"),rd("fill_fx.jsonl")
            a=audit.audit(rows,cfg)[0]+audit.check_marks(rows,marks,cfg,fills)[0]
            if b.m["status"]=="running": a=[x for x in a if "정각 평가" not in x]      # 시험이 먼저 끝나 마지막 평가를 적기 전
            fd=[(r["funding_time_kst"]) for r in rows if r["kind"]=="funding"]
            for r in rows:
                if r["kind"]=="liquidation": stats[r["stage"]]=stats.get(r["stage"],0)+1
            stats["funding"]=stats.get("funding",0)+len(fd); stats["miss"]=stats.get("miss",0)+sum(m.get("status")=="누락" for m in marks); stats["marks"]=stats.get("marks",0)+len(marks); stats[b.m["status"]]=stats.get(b.m["status"],0)+1
            # 펀딩 누락: 정산 시각에 들고 있던 포지션마다 줄이 있어야 한다
            iv=H if mk.__dict__.get('fund1') else 8*H
            have={}
            for r in rows:
                if r["kind"]=="funding": have[TB.B.ms(r["funding_time_kst"])]=r["qty"]
            q=0; j=0; ev=[(r["ms"],r["positions"].get(KX,{}).get("qty",0),r["kind"]) for r in rows]; last=rows[-1]["ms"]
            for t in range((T0//iv+1)*iv, int(mk.t)-3*M, iv):
                qq=0
                for m0,x0,_ in ev:
                    if m0<t: qq=x0
                    else: break
                if qq and t not in have and not (b.m["trade"] and b.m["trade"]["funding"]<=t) and b.m["status"]!="eliminated" and not any(d["since"]==t for d in b.m["due"]): a.append(f"펀딩 누락 {TB.B.iso(t)}")
                if t in have and abs(have[t]-qq)>1e-6: a.append(f"펀딩 수량 다름 {TB.B.iso(t)} {have[t]} {qq}")
            for t in have:
                if t%iv: a.append("없는 정산")
            if a and os.environ.get("KEEP"): __import__("shutil").copytree(d,os.environ["KEEP"]+f"/{seed}",dirs_exist_ok=True)
            if a: bad+=1; print("BAD",seed,a[:3],flush=True)
        except (SystemExit,Exception) as e:
            import traceback; bad+=1; print("CRASH",seed,type(e).__name__,str(e)[:200]); traceback.print_exc(limit=-3)
print(seed0,"runs",n,"bad",bad,stats)
