"""Independent narrow fixtures: tier reduction and nonfuture provisional FX; route conditions."""
import sys,types,json
sys.modules['strategy']=types.ModuleType('strategy')
from core import Book,quote,ms,iso
from market import Live,Gap
from fxdesk import Desk
import bot
from types import SimpleNamespace
T=ms('2026-12-30T17:00:00+09:00');K='binance|BTCUSDT';sym='BTC-USDT-SWAP'
cfg=dict(fees={'binance':{'swap':.0005}},extra_cost=.0005,book_share=.1,max_quote_age_ms=5000)
b=Book(cfg);b.deposit(T-10000,'binance','USDT',59.4,'test')
ts=[[1,10,.004],[3,10,.01],[10,10,.02]]
q=quote('binance','BTCUSDT',[(99,100)],[(100,100)],T-5000,T-4999,1,'okx',sym)
b.swap(T-4998,q,'buy',5,T-5000,'test',tiers=ts,lev=10,tiers_ms=T-5000,step=1)
r=b.liquidate_if_needed(T,'binance',{K:90},'mark')
assert r['stage']=='부분청산' and r['tier_after']==1 and b.s['pos'][K]['qty']==1 and abs(b.bal('binance','USDT')-11.52)<1e-6
print(json.dumps({'tier3_to_1':r},ensure_ascii=False))
C=ms('2027-01-03T10:00:00+09:00')
z=bot.Bot.__new__(bot.Bot);z.desk=Desk(SimpleNamespace(now=lambda:C),later=5);z.m={'known':[]};z.fx={'rate':1400,'source':'upbit','candle_close_kst':iso(C+60000)}
# [Claude] 기준시각 전의 분봉을 하나도 모르면 이제 환율과 분봉 시각이 비어 있어(None), 그 경우를 읽을 수 있게 함
f=z.fx_of(C);print(json.dumps({'provisional_future_fx':f,'future':bool(f['candle_close_kst']) and ms(f['candle_close_kst'])>C},ensure_ascii=False))
m=Live();m.now=lambda:C
check=dict(from_='upbit',to='binance',asset='USDT',network='트론(TRC20)',checked_kst=iso(C-1000),valid_until_kst=iso(C+1000),withdraw_open=True,deposit_open=True,min_withdraw=.1,min_deposit=10)
check['from']=check.pop('from_')
for name,change,w,amount in [('valid',{},'working',10),('missing',None,'working',10),('withdraw_closed',{},'deposit_only',10),('deposit_closed',{'deposit_open':False},'working',10),('min',{},'working',9),('expired',{'valid_until_kst':iso(C-1)},'working',10)]:
 m.upbit_wallet=lambda:{'USDT':{'wallet_state':w}}
 m.route_note=lambda:{'checks':[] if change is None else [check|change]}
 r=m.route_open('upbit','binance','USDT','트론(TRC20)',amount);assert r['ok']==(name=='valid');print(json.dumps({'route_case':name,'ok':r['ok'],'why':r['why']},ensure_ascii=False))
