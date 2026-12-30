"""Independent execution tests, pinned Claude code, synthetic exchange-formatted inputs only."""
import json,pathlib,unittest
import core,market,bot
from core import Book,quote,Reject
CFG=json.loads(pathlib.Path(core.__file__).with_name("settings.json").read_text()); NOW=1798617600000
def account():
 b=Book(CFG);b.deposit(NOW-10000,"binance","USDT",10000,"audit");return b
def q(ts,recv,seq=1,bid=99,ask=100,depth=100):
 return quote("binance","BTCUSDT",[(bid,depth)],[(ask,depth)],ts,recv,seq,"okx","BTC-USDT-SWAP")
def buy(b,Q,now=NOW,signal=NOW-10000,qty=1):
 return b.swap(now,Q,"buy",qty,signal,"independent exercise",tiers=[[1000,10,.005]],tiers_ms=now-1,lev=2,step=.01)
class Audit(unittest.TestCase):
 def test_freshness(self):
  for age in (4900,5000,5100,60000):
   try:buy(account(),q(NOW-age,NOW-1));accepted=True
   except Reject:accepted=False
   print("AGE",age,accepted);self.assertEqual(accepted,age<=5000)
 def test_post_signal(self):
  for recv in (NOW-1001,NOW-1000,NOW-999):
   try:buy(account(),q(NOW-2000,recv),signal=NOW-1000);accepted=True
   except Reject:accepted=False
   print("SIGNAL",recv-NOW,accepted);self.assertEqual(accepted,recv>NOW-1000)
 def test_size_conversion_and_reuse(self):
  for sym,ctv,ctmult in [("BTC-USDT-SWAP",.01,1),("XRP-USDT-SWAP",10,10),("DOGE-USDT-SWAP",100,10)]:
   m=market.Live();m.now=lambda:NOW
   m.okx=lambda path,**opts:[{"instId":sym,"ctVal":str(ctv),"ctMult":str(ctmult),"lotSz":"1","minSz":"1","lever":"10","settleCcy":"USDT","ctType":"linear","instCategory":"1","state":"live","ruleType":"normal"}] if "instruments" in path else [{"bids":[["99","25"]],"asks":[["100","25"]],"ts":str(NOW-1),"seqId":1}]
   Q=m.book(sym);ct=ctv*ctmult;self.assertEqual(Q["asks"][0][1],25*ct)
   b=account();b.deposit(NOW,"binance","USDT",10000000,"audit")
   actual=b.swap(NOW,Q,"buy",20*ct,NOW-2,"audit",tiers=[[1000000,10,.005]],tiers_ms=NOW,lev=2,step=ct)
   self.assertAlmostEqual(actual["qty"],2*ct);self.assertAlmostEqual(actual["levels"][0][2],2*ct)
   with self.assertRaises(Reject):b.swap(NOW,Q,"buy",ct,NOW-2,"audit",tiers=[[1000000,10,.005]],tiers_ms=NOW,lev=2,step=ct)
   print("DEPTH",sym,ct,actual["qty"])
 def test_stop_partial_actual_book(self):
  b=account();buy(b,q(NOW-1,NOW-1),qty=5)
  first=b.swap(NOW+1,q(NOW,NOW+1,2,bid=95,ask=96,depth=20),"sell",5,NOW,"stop",reduce_only=True,step=.01)
  self.assertEqual((first["qty"],first["price"]),(2,95));self.assertEqual(b.s["pos"]["binance|BTCUSDT"]["qty"],3)
  with self.assertRaises(Reject):b.swap(NOW+2,q(NOW,NOW+1,2,bid=95,ask=96,depth=20),"sell",3,NOW,"stop",reduce_only=True,step=.01)
  second=b.swap(NOW+3,q(NOW+2,NOW+3,3,bid=94,ask=96,depth=30),"sell",3,NOW,"stop",reduce_only=True,step=.01)
  self.assertEqual((second["qty"],second["price"]),(3,94));self.assertFalse(b.s["pos"]);print("STOP",first["qty"],first["price"],second["qty"],second["price"])
 def test_liquidation_wipes_without_book(self):
  # This reproduces a compliance defect, NOT a pass of liquidation.
  b=Book(CFG);b.deposit(NOW-100,"binance","USDT",100,"audit")
  b.swap(NOW,q(NOW-1,NOW-1,bid=99,ask=100),"buy",1.8,NOW-2,"audit",tiers=[[1000,10,.005]],tiers_ms=NOW,lev=2,step=.01)
  trig=b.liquidation_price("binance|BTCUSDT");r=b.liquidate_if_needed(NOW+1,"binance",{"binance|BTCUSDT":trig-.01},"independent mark trigger")
  self.assertIsNotNone(r);self.assertFalse(b.s["pos"]);print("LIQ",json.dumps(r,ensure_ascii=False));self.assertNotIn("levels",r);self.assertNotIn("price",r);self.assertEqual(b.bal("binance","USDT"),0)
class ExecutionPath(unittest.TestCase):
 def fakebot(self,book,quotes):
  class Market:
   t=NOW-10000
   def now(self):return self.t
   def instruments(self):return {"BTC-USDT-SWAP":dict(lot=.01,min=.01,ct=1)}
   def book(self,sym):
    self.t=NOW if self.t<NOW else self.t+1;return quotes(self.t)
  mk=Market();x=bot.Bot.__new__(bot.Bot);x.cfg=CFG;x.mk=mk;x.b=book;x.fixed=False;x.dry=True;x.notes=[];x.rate=lambda:dict(rate=1350,status="확정");x.flush=lambda:None;x.after_fill=lambda *a:None;x.log=lambda *a:None;x.publish=lambda *a:None;x.sleep=lambda s:setattr(mk,"t",mk.t+61000);x.check_liquidation=lambda sym:False;return x
 def test_real_bot_work_freshness(self):
  for age in (4900,5000,5100,60000):
   x=self.fakebot(account(),lambda t:q(t-age,t-1));got=x.work("BTC-USDT-SWAP","buy",1,"audit",False,.02,20,2,([[1000,10,.005]],NOW-10000));print("BOT_WORK",age,got);self.assertEqual(bool(got),age<=5000)
 def test_real_bot_exit_partial(self):
  b=account();buy(b,q(NOW-1,NOW-1),qty=5);count=[0]
  def books(t):
   count[0]+=1;return q(t-1,t,1+count[0],bid=95 if count[0]==1 else 94,ask=96,depth=20 if count[0]==1 else 30)
  x=self.fakebot(b,books);x.p={"exit_band":.02};x.m={"trade":{"sym":"BTC-USDT-SWAP","side":1}};x.exit("stop fixture");fills=[r for r in b.lines if r["kind"]=="swap" and r["reduce_only"]]
  print("BOT_EXIT",[(r["qty"],r["price"]) for r in fills]);self.assertEqual([(r["qty"],r["price"]) for r in fills],[(2,95),(3,94)]);self.assertIsNone(x.m["trade"])
if __name__=="__main__":unittest.main(verbosity=2)
