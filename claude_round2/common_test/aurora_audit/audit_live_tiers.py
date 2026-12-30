"""Read-only public venue terms; capture computed sizes and merged thresholds; never trade."""
from datetime import datetime,timezone
import json,market
m=market.Live();res={}
for sym in ('BTC-USDT-SWAP','XRP-USDT-SWAP','DOGE-USDT-SWAP'):
 try:
  i=m.instruments()[sym];d=m.okx('public/position-tiers?instType=SWAP&tdMode=cross&instFamily='+sym[:-5])
  relevant=[x for x in d if x['instFamily']==sym[:-5]]
  p,t=m.mark(sym);raw=[[float(x['maxSz'])*i['ct'],min(float(x['maxLever']),i['lever']),float(x['mmr'])] for x in sorted(relevant,key=lambda x:int(x['tier']))]
  merged,ts=m.tiers(sym,p)
  res[sym]={'mark':p,'mark_ms':t,'okx_first_tiers':raw[:3],'merged_first_tiers':merged[:3],'received_ms':ts,'binance_table_as_of':market.TABLE_DATE}
 except Exception as e:res[sym]={'error':type(e).__name__+': '+str(e)}
print(json.dumps({'checked_at':datetime.now(timezone.utc).isoformat(),'data':res},ensure_ascii=False,indent=2))
