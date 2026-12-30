"""Read-only actual OKX public API instrument/book verification; no orders, balances, strategies."""
from datetime import datetime,timezone
import json
from pathlib import Path
from market import Live
from core import Book
import core
cfg=json.loads(Path(core.__file__).with_name('settings.json').read_text())
m=Live();result={}
for sym in ('BTC-USDT-SWAP','XRP-USDT-SWAP','DOGE-USDT-SWAP'):
 try:
  inst=m.instruments()[sym];sig=m.now();q=m.book(sym);now=m.now();b=Book(cfg);b.usable(q,now,sig,True);side='buy';p,z=q['asks'][0];step=inst['lot']*inst['ct'];got,px,used=b.walk(q,side,z,limit=p,step=step)
  result[sym]={'instrument':inst,'source':q['source'],'quote_symbol':q['source_symbol'],'exchange_ms':q['ts'],'receive_ms':q['recv'],'signal_ms':sig,'now_ms':now,'top_ask':p,'available_coins':z,'available_contracts':z/inst['ct'],'allowed_coin_limit':z*.1,'lot_coin_step':step,'walk_coins':got,'walk_contracts':got/inst['ct'],'used':used,'pass':got<=z*.1+1e-8}
 except Exception as e:result[sym]={'error':type(e).__name__+': '+str(e)}
print(json.dumps({'checked_at':datetime.now(timezone.utc).isoformat(),'data':result},ensure_ascii=False,indent=2))
