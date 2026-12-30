"""Additional independent fault injections, real pinned Bot/Book methods."""
import json,pathlib,tempfile
from unittest.mock import patch
import bot,core,rounds
from market import Gap
CFG=json.loads(pathlib.Path(core.__file__).with_name('settings.json').read_text())
T=core.ms('2027-01-03T09:00:00+09:00')
class MK:
 def now(self):return T+120001
 def fx(self,at):raise Gap('both FX feeds unavailable')
def emit(k,v):print(json.dumps({k:v},ensure_ascii=False))
with tempfile.TemporaryDirectory() as td:
 p=pathlib.Path(td); b=bot.Bot(CFG,MK(),p,dry=True)
 b.m={'round':0,'fx':None,'wait':[],'fills':[dict(ledger_n=1,at=T)]}
 b.b.deposit(T,'upbit','KRW',5000000,'audit');b.flush()
 f={'rate':1300,'source':'upbit','candle_close_kst':core.iso(T-60000)}
 b.desk.poke=lambda *a:None;b.desk.pick_fill=lambda *a:f
 with patch.object(bot,'put',side_effect=OSError('crash after fill_fx append before state atomic replace')):
  try:b.settle_fx(T+120001)
  except OSError:pass
 b2=bot.Bot(CFG,MK(),p,dry=True);b2.desk.poke=lambda *a:None;b2.desk.pick_fill=lambda *a:f;b2.settle_fx(T+120002)
 records=[json.loads(l) for l in (p/'fill_fx.jsonl').read_text().splitlines()]
 emit('fill_fx_duplicate_after_crash',{'records':len(records),'ledger_n':[x['ledger_n'] for x in records],'expected':1})
with tempfile.TemporaryDirectory() as td:
 p=pathlib.Path(td);b=bot.Bot(rounds.one(CFG,CFG['rounds'][0]),MK(),p,dry=True)
 try:b.start(T,T+7*86400000);res='unexpected success'
 except Gap as e:res=str(e)
 emit('startup_fx_outage',{'result':res,'ledger_created':(p/'ledger.jsonl').exists(),'state_created':(p/'state.json').exists()})
# Contract risk: partial close can realize losses greater than wallet before remaining position removed (e.g. market gaps).
b=core.Book(CFG);b.deposit(T-1000,'binance','USDT',100,'audit')
q=core.quote('binance','BTCUSDT',[(99,100)],[(100,100)],T-10,T-9,1,'okx','BTC-USDT-SWAP')
b.swap(T-8,q,'buy',5,T-11,'audit',tiers=[[1000,10,.004]],lev=6,tiers_ms=T-20,step=1)
q=core.quote('binance','BTCUSDT',[(40,20)],[(41,20)],T,T+1,2,'okx','BTC-USDT-SWAP')
r=b.swap(T+2,q,'sell',5,T,'audit partial after price gap',reduce_only=True,step=1)
emit('negative_wallet_on_partial',{'wallet':b.bal('binance','USDT'),'remaining_position':b.s['pos']['binance|BTCUSDT']['qty'],'filled':r['qty'],'ledger_balances':r['balances'],'expected_wallet_nonnegative':True})
