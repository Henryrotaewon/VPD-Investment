# zero-edge monte carlo: how often does each risk setting reach 2x in 7 days when price is a pure random walk?
import numpy as np, sys, itertools
from multiprocessing import Pool
COST=0.0015   # per side on notional: 0.10% fee + 0.05% slip
FUND=0.0003/8 # per hour on notional
def paths(rng,n=20,h=72+168,sub=12):
    T=h*sub; t=lambda s:rng.standard_t(4,size=s)/np.sqrt(2)
    volh=np.r_[0.005,rng.uniform(.008,.014,n-1)]; beta=.6
    f=t((T,1)); e=t((T,n)); r=(np.sqrt(beta)*f+np.sqrt(1-beta)*e)*volh/np.sqrt(sub)
    return np.exp(np.cumsum(r-(volh**2/sub)/2,0)),volh
def run(a):
    seed,cfgs=a; rng=np.random.default_rng(seed); P,_=paths(rng); H=P[11::12]; out=[]
    for L,S,k,pyr in cfgs:
        eq=1.; pos={}; res=None; peak=1; ntr=0
        for h in range(72,240):
            c=H[:h]; lr=np.diff(np.log(c[-49:]),axis=0); v=lr.std(0)
            z24=np.log(c[-1]/c[-25])/(v*24**.5); z72=np.log(c[-1]/c[-72])/(v*71**.5)
            px=P[h*12-1]; 
            E=eq+sum(q*(px[i]-e) for i,(q,e,b,st) in pos.items())
            # pyramid
            for i,(q,e,b,st) in list(pos.items()):
                tgt=L*E/S; n=abs(q)*px[i]
                if pyr and n<.75*tgt:
                    d=(tgt-n)/px[i]*np.sign(q); eq-=abs(d)*px[i]*COST; pos[i]=(q+d,(e*q+px[i]*d)/(q+d),b,st)
            if E>.05 and len(pos)<S:
                s=.5*z24+.5*z72; ok=(np.sign(z24)==np.sign(z72))&((np.sign(z24)==np.sign(z24[0])))
                for i in np.argsort(-np.abs(s)*ok):
                    if len(pos)>=S or not ok[i] or abs(s[i])<.8: break
                    if i in pos: continue
                    q=np.sign(s[i])*L*E/S/px[i]; eq-=abs(q)*px[i]*COST; ntr+=1
                    pos[i]=(q,px[i],px[i],k*v[i]*24**.5)
            for m in range(h*12,h*12+12):
                p=P[m]
                for i,(q,e,b,st) in list(pos.items()):
                    b=max(b,p[i]) if q>0 else min(b,p[i])
                    if (q>0 and p[i]<b*(1-st)) or (q<0 and p[i]>b*(1+st)):
                        eq+=q*(p[i]-e)-abs(q)*p[i]*COST; del pos[i]
                    else: pos[i]=(q,e,b,st)
                E=eq+sum(q*(p[i]-e) for i,(q,e,b,st) in pos.items())
                if E>=2.02 or E<=.03: res=E;break
            if res: break
            eq-=sum(abs(q)*P[h*12,i]*FUND for i,(q,e,b,st) in pos.items())
        out.append((max(E,0),ntr))
    return out
if __name__=="__main__":
    cf=[(L,S,k,p) for L in (3,5,8) for S in (1,2) for k in (.5,1.) for p in (0,1)]
    N=int(sys.argv[1])
    with Pool(4) as p: R=np.array(p.map(run,[(s,cf) for s in range(N)],chunksize=8))
    print("L slots stop pyr | P2x  P<20%left  median mean trades")
    for j,c in enumerate(cf):
        x=R[:,j,0]; print(c,"%.3f %.3f %.2f %.2f %.0f"%((x>=2).mean(),(x<.2).mean(),np.median(x),x.mean(),R[:,j,1].mean()))
