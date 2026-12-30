"""Independent on-code audit for items 9–10. Run PYTHONPATH=path/to/pinned/claude_round2 python this_file.py.
All market responses are hypothetical fixtures; no actual strategy or order, remote writing or workflow dispatch.
"""
import argparse, json, pathlib, tempfile, sys, copy, unittest.mock as mock
import bot, core, rounds
from market import Gap
from core import Book, quote, ms, iso

CFG=json.loads((pathlib.Path(bot.__file__).parent/'settings.json').read_text())
T=ms('2027-01-03T09:00:00+09:00')
M=60_000
FX=lambda at,status='확정',rate=1000: dict(rate=rate,source='upbit',candle_close_kst=iso(at//M*M),received_ms=at,status=status,basis_kst=iso(at))
class Market:
    def __init__(self,now): self.t=now;self.book_calls=0;self.candle_calls=0;self.thin=False
    def now(self): return self.t
    def book(self,sym):
        self.book_calls+=1
        z=10 if self.thin else 1000
        return quote('binance','BTCUSDT',[(99,z)],[(101,z)],self.t-100,self.t,source='okx',source_symbol=sym)
    def candles(self,sym,frame,since):
        self.candle_calls+=1
        return [[since+2*M,80,80,80,80,1]]
    def fx(self,now): return FX(now)
def make(path,r,now=None):
    c=rounds.one(CFG,r);t=ms(c['start_kst']);mk=Market(now or t)
    b=bot.Bot(c,mk,path,dry=True,sleep=lambda n:None)
    b.desk.done[t]=FX(t)
    b.start(t,ms(c['end_kst']))
    return b,mk
def rows(p,name):return [json.loads(s) for s in (p/name).read_text().splitlines()]
def opened(b,t,quantity=5):
    b.b.deposit(t,'binance','USDT',1000,'synthetic non-scored fixture')
    q=quote('binance','BTCUSDT',[(100,1000)],[(101,1000)],t,t+1,source='okx',source_symbol='BTC-USDT-SWAP')
    b.b.swap(t+2,q,'buy',quantity,t-1,'audit fixture',tiers=[[1e6,10,.004]],lev=2,tiers_ms=t,step=1)
    b.m['trade']={'sym':'BTC-USDT-SWAP'}; b.flush()
    return 'binance|BTCUSDT'
def run(root):
    results={}
    # Actual start, hourly, after_fill, 07:30 and round-end paths, with clock moving.
    p=root/'slots';b,m=make(p,CFG['rounds'][0])
    # Direct after_fill on an actual (paper) Book.spot and actual bot path
    qt=quote('upbit','USDT',[(999,10000)],[(1000,10000)],T+1000,T+1001)
    t=T+1002;m.t=t;b.b.spot(t,qt,'buy',1,'KRW',T+999,'fixture');b.flush();b.after_fill({},t)
    for x in (T+60*M,ms('2027-01-04T07:30:00+09:00'),ms(CFG['rounds'][0]['end_kst'])):
        m.t=x+3000;b.desk.done[x]=FX(x);b.due_points(m.t)
    rec=rows(p,'marks.jsonl'); bases={r['basis'] for r in rec}; fields=['at_kst','basis','usdtkrw','equity_krw','peak_krw','drawdown_pct','max_drawdown_pct']
    results['slot_fields']={'pass':set(['시작','체결 직후','매시 정각','07:30','라운드 종료'])<=bases and all(all(k in r for k in fields) for r in rec),'basis':sorted(bases),'records':len(rec),'daily_rows':len(rows(p,'daily.jsonl'))}
    # Pending MDD must be included, even after later FX settlement; actual mark_row excludes it.
    p=root/'pending';b,m=make(p,CFG['rounds'][0]);x=T+60*M;m.t=x
    b.point('매시 정각',4_900_000,x,FX(x,'잠정'),x)
    pending=b.m['mdd'];logged=rows(p,'marks.jsonl')[-1]
    results['pending_mdd']={'pass':abs(pending-.02)<1e-10,'expected_fraction':.02,'actual_fraction':pending,'logged':logged}
    # At missed slot, the code manufactures historical order book by scaling current quote to old candle close.
    p=root/'late';b,m=make(p,CFG['rounds'][0]); k=opened(b,T+1000);m.t=T+60*M+3*M;b.desk.done[T+60*M]=FX(T+60*M)
    b.due_points(m.t);r=rows(p,'marks.jsonl')[-1]
    results['missed_slot_market_evidence']={'pass':'1분봉' not in r['how'] and r['close_prices'].get(k)==99 and any(x['at_kst']==iso(T+60*M) and x['status']=='누락' and x['equity_krw'] is None for x in rows(p,'marks.jsonl')),'how':r['how'],'fake_close_price':r['close_prices'].get(k),'current_bid':99,'current_ask':101,'historic_candle':80,'book_calls':m.book_calls,'candle_calls':m.candle_calls,'valuation_at':r['at_kst'],'recorded_at':r['time_kst']}
    # Thin depth: code returns full hypothetical exit despite 90%+ of position not executable at quote.
    p=root/'thin';b,m=make(p,CFG['rounds'][0]);k=opened(b,T+1000);m.t=T+2000;m.thin=True;q=m.book('BTC-USDT-SWAP')
    n=b.b.s['pos'][k]['qty'];got,px,_=b.b.walk(q,'sell',n);
    # [Claude] 이제 잔량이 모자라면 금액을 내지 않고 거절하므로, 그 거절을 결과로 받는다
    try: nav,_=b.b.value_krw(1000,{k:q});why='value returned'
    except core.Reject as e: nav=None;why=str(e)
    results['thin_nav']={'pass':nav is None and k not in b.b.closes,'pos_qty':n,'visible_10pct_qty':got,'nav_reported':nav,'imputed_full_qty_price':b.b.closes.get(k),'reason':why}
    # 3 independent round selection and funding; no inherited balance.
    p=root/'rounds';p.mkdir();round_data=[]
    for r in CFG['rounds']:
        t=ms(r['start_kst']); pick=rounds.pick(CFG,p,t);b,m=make(p/r['ledger'],r)
        row=rows(p/r['ledger'],'ledger.jsonl')[0];round_data.append(dict(id=r['id'],pick=pick['id'],amount=row['amount'],bal=b.b.bal('upbit','KRW'),positions=len(b.b.s['pos']),n=b.b.s['n'],prev=row['prev']))
        b.m['status']='round_finished';b.flush()
    results['round_fresh']={'pass':all(r['id']==r['pick'] and r['amount']==r['bal']==5e6 and r['positions']==0 and r['n']==1 and r['prev']=='0'*64 for r in round_data),'rounds':round_data}
    # Main entry point with clock and no loop: before start should not create state.
    p=root/'preopen'/'round1';mk=Market(T-1000)
    with mock.patch.object(bot,'Live',return_value=mk),mock.patch.object(sys,'argv',['bot.py','--out',str(p),'--seconds','1','--dry']):
        rc=bot.main()
    results['no_early_start']={'pass':rc==0 and not p.exists(),'return_code':rc,'folder_created':p.exists()}
    # 09:00 launcher starts late if runner starts late (real main + real Bot.start, loop disabled).
    p=root/'late-launch'/'round1';mk=Market(T+91000)
    orig_start=bot.Bot.start
    def seeded_start(self,now,end):
        self.desk.done[now//M*M]=FX(now)
        return orig_start(self,now,end)
    with mock.patch.object(bot,'Live',return_value=mk),mock.patch.object(bot.Bot,'start',seeded_start),mock.patch.object(bot.Bot,'loop',lambda *a:None),mock.patch.object(sys,'argv',['bot.py','--out',str(p),'--seconds','1','--dry']):
        with mock.patch('builtins.print'): rc=bot.main()
    row=rows(p,'marks.jsonl')[0];results['late_launch']={'pass':row['at_kst']==iso(T),'scheduled':iso(T),'actual_start':row['at_kst'],'return_code':rc}
    # 6-4 elimination is 0 NAV, not positive amount; test tick at positive 9000 KRW.
    p=root/'elimination';b,m=make(p,CFG['rounds'][0]);b.b=Book(b.cfg);b.b.deposit(T,'upbit','KRW',9000,'fixture positive residual');b.rate=lambda:FX(T);b.report=lambda *a:None
    b.tick();results['positive_cash_elimination']={'pass':b.m['status']!='eliminated','equity':b.m['equity'],'status':b.m['status']}
    return results
if __name__=='__main__':
    with tempfile.TemporaryDirectory(prefix='claude-independent-') as root:
        print(json.dumps(run(pathlib.Path(root)),ensure_ascii=False,indent=2))
