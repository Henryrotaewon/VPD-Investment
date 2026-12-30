"""Controlled independent funding, leverage, liquidation and proxy tests against pinned code."""
import json
from types import SimpleNamespace
from unittest.mock import Mock
from core import Book, quote, Reject, ms
import bot
from market import Gap, merge
T=ms('2026-12-30T17:00:00+09:00')
cfg=dict(fees={'binance':{'swap':.0005}}, extra_cost=.0005, book_share=.1,max_quote_age_ms=5000)
K='binance|BTCUSDT'; sym='BTC-USDT-SWAP'; tiers=[[100,10,.004]]
def book(qty=1,deposit=1000,entry=100):
 b=Book(cfg); b.deposit(T-10000,'binance','USDT',deposit,'test')
 q=quote('binance','BTCUSDT',[(entry-1,100)],[(entry,100)],T-5000,T-4999,1,'okx',sym)
 b.swap(T-4998,q,'buy' if qty>0 else 'sell',abs(qty),T-5000,'test',tiers=tiers,lev=10,tiers_ms=T-5000)
 return b
def instance(b):
 z=bot.Bot.__new__(bot.Bot);z.b=b;z.cfg=cfg;z.m={'trade':{'sym':sym,'funding':T},'due':[],'end':T+9999999};z.flush=Mock()
 z.mk=SimpleNamespace(next_funding=lambda s:(T+8*3600000,.1),funding_history=lambda s,t:{T:.01},candles=lambda *a,**k:[(T-60000,99,99,99,99),(T,110,110,110,110)])
 return z
def emit(k,v):print(json.dumps({k:v},ensure_ascii=False))
for side in [1,-1]:
 b=book(side);z=instance(b);pre=b.bal('binance','USDT');z.funding(T+20000);row=b.lines[-1]
 emit('funding_sign_'+str(side),{'pay':row['paid_usdt'],'wallet_delta':b.bal('binance','USDT')-pre,'recorded_time':row['funding_time_kst'],'source':row['source']})
b=book();z=instance(b);z.mk.candles=lambda *a,**k:[(T-120000,81,81,81,81)]
# [Claude] 옛 가격을 쓰지 않으면 펀딩 줄이 없으므로 mark를 없을 수 있는 값으로 읽는다
z.funding(T+1000);emit('missing_settlement_mark',{'used_mark':b.lines[-1].get('mark'),'funding_event_remains':len(z.m['due'])})
b=book();z=instance(b);z.mk.funding_history=lambda *a:{}
z.funding(T+1000);z.funding(T+3601000);z.mk.funding_history=lambda *a:{T:.01};z.funding(T+3625000)
emit('history_delay',{'funding_rows':len([r for r in b.lines if r['kind']=='funding']),'due':z.m['due']})
b=book();z=instance(b);z.fixed=False;z.cfg=dict(cfg,close_before_end_s=0)
z.mk.now=lambda:T+1000;z.mk.funding_history=Mock(side_effect=Gap('outage'));z.manage=Mock();z.due_points=Mock();z.report=Mock()  # [Claude] 이제 평가와 관리까지 끝까지 돌므로, 상태가 비어 있는 이 가짜 봇에서는 마지막 보고만 뺀다
try:z.tick()
except Gap:pass
emit('outage_blocks_manage',{'manage_called':z.manage.called,'due_points_called':z.due_points.called})
b=book();z=instance(b);z.mk.next_funding=Mock(side_effect=Gap('outage'))
for _ in range(2):
 try:z.funding(T+1000)
 except Gap:pass
z.mk.next_funding=lambda s:(T+8*3600000,.01);z.funding(T+21000)
emit('duplicate_funding',{'payments':len([r for r in b.lines if r['kind']=='funding']),'due':len(z.m['due'])})
b=book();emit('margin',{'maintenance_at_90':b.maintenance('binance',{K:90}),'liquidation_price':b.liquidation_price(K)})
b=Book(cfg);b.deposit(T-10000,'binance','USDT',1000,'test')
q=quote('binance','BTCUSDT',[(99,10)],[(100,10)],T-5000,T-4999,1,'okx',sym)
try:b.swap(T-4998,q,'buy',1,T-5000,'test',tiers=tiers,lev=11,tiers_ms=T-5000);emit('overlever','accepted')
except Reject as e:emit('overlever',str(e))
b=book(deposit=11.2);row=b.liquidate_if_needed(T,'binance',{K:89},'mark')
emit('liquidation',{'result':row,'remaining':b.bal('binance','USDT')})
b=book();openrow=b.lines[-1]
wrong=quote('binance','BTCUSDT',[(101,100)],[(102,100)],T,T+1,2,'other',sym)
try:b.swap(T+2,wrong,'sell',1,T,'exit',reduce_only=True);emit('wrong_source','accepted')
except Reject as e:emit('wrong_source',str(e))
ok=quote('binance','BTCUSDT',[(101,100)],[(102,100)],T,T+1,2,'okx',sym)
close=b.swap(T+2,ok,'sell',1,T,'exit',reduce_only=True)
emit('proxy',{'open':{k:openrow[k] for k in ('venue','symbol','fee','extra_cost','quote')},'close':{k:close[k] for k in ('venue','symbol','fee','extra_cost','quote')}})
emit('merged_tiers',merge([[1,100,.004],[2,50,.01]],[[100,75,.005],[200,75,.008]],100))
b=book();z=instance(b);z.mk.funding_history=lambda *a:{}
z.funding(T+1000)
q=quote('binance','BTCUSDT',[(100,100)],[(101,100)],T+1000,T+1001,2,'okx',sym)
b.swap(T+1002,q,'sell',1,T+1000,'exit',reduce_only=True);z.m['trade']=None
z.mk.funding_history=lambda *a:{T:.01};z.funding(T+22000)
emit('post_close_delayed',{'qty':b.lines[-1]['qty'],'paid':b.lines[-1]['paid_usdt'],'due':len(z.m['due'])})
b=book(deposit=11.2);emit('liquidation_price_formula',b.liquidation_price(K))
b=book();fake=quote('binance','BTCUSDT',[(101,100)],[(102,100)],T,T+1,2,'okx','ETH-USDT-SWAP')
try:
 row=b.swap(T+2,fake,'sell',1,T,'exit',reduce_only=True);emit('cross_product_core',row['quote']['symbol'])
except Reject as e:emit('cross_product_core',str(e))
