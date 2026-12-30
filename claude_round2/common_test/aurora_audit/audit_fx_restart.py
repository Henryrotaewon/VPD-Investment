"""Independent FX, transfer and persistence tests; expected compliance failures intentionally report unittest errors."""
import json, unittest, tempfile, os
from datetime import datetime,timezone
from pathlib import Path
from unittest.mock import patch
import core, market, fxdesk, bot
CFG=json.loads(Path(core.__file__).with_name('settings.json').read_text())
C=core.ms('2027-01-03T10:00:00+09:00'); MIN=60000
def candle(s,p):return {'candle_date_time_utc':datetime.fromtimestamp(s/1000,timezone.utc).strftime('%Y-%m-%dT%H:%M:%S'),'trade_price':p}
class MockMarket:
 def now(self):return C+1
 def usdt_book(self):return core.quote('upbit','USDT',[(999,100000)],[(1000,100000)],C+1,C+1)
class FXTests(unittest.TestCase):
 def test_original_receipt_boundaries(self):
  for t,p in [(59999,1350),(60000,1350),(60001,1340)]:
   d=fxdesk.Desk(MockMarket(),later=5);d.take(C,'upbit',([candle(C-MIN,1350),candle(C-2*MIN,1340)],C+t));self.assertEqual(d.pick_fill(C,C+2*MIN)['rate'],p)
 def test_eval_earliest_received_followup(self):
  d=fxdesk.Desk(MockMarket(),later=5);d.take(C,'upbit',([candle(C,1360),candle(C+MIN,1370),candle(C-2*MIN,1340)],C+2*MIN+2000));self.assertEqual(d.pick(C,C+2*MIN+2000)['rate'],1360);self.assertEqual(d.pick_fill(C,C+2*MIN+2000)['rate'],1340)
 def test_missing_entire_forward_window(self):
  d=fxdesk.Desk(MockMarket(),later=5);d.take(C,'upbit',([candle(C-2*MIN,1340),candle(C+5*MIN,1390)],C+6*MIN+2000));self.assertEqual(d.pick(C,C+6*MIN+2001)['rate'],1340)
 def test_late_original_beats_forward_until_fixed(self):
  d=fxdesk.Desk(MockMarket(),later=5);d.take(C,'upbit',([candle(C-MIN,1350),candle(C,1360),candle(C-2*MIN,1340)],C+MIN+2000));self.assertEqual(d.pick(C,C+MIN+2001)['rate'],1350);self.assertEqual(d.pick_fill(C,C+MIN+2001)['rate'],1340)
 def test_prior_only_gap_should_resolve(self):
  d=fxdesk.Desk(MockMarket(),later=5);d.take(C,'upbit',([candle(C-20*MIN,1234),candle(C-21*MIN,1230)],C+20*MIN));self.assertIsNotNone(d.pick_fill(C,C+20*MIN),'actual prior-only response stalls')
 def test_fifth_window_exact_boundary_should_accept(self):
  d=fxdesk.Desk(MockMarket(),later=5);d.take(C,'upbit',([candle(C+4*MIN,1400),candle(C-2*MIN,1340)],C+6*MIN));self.assertEqual(d.pick(C,C+6*MIN)['rate'],1400)
 def test_desk_receipt_state_not_carried(self):
  d=fxdesk.Desk(MockMarket(),later=5);d.take(C,'upbit',([candle(C-MIN,1350),candle(C-2*MIN,1340)],C+3000));self.assertEqual(d.pick_fill(C,C+3000)['rate'],1350);fresh=fxdesk.Desk(MockMarket(),later=5);fresh.load(json.loads(json.dumps(d.dump([C]))));  # [Claude] 봇은 수신 기록을 state.json에 담아 새 작업에 넘긴다(bot.py flush와 __init__). 그 저장과 불러오기를 그대로 부른다
  fresh.take(C,'upbit',([candle(C-MIN,1350),candle(C-2*MIN,1340)],C+120000));self.assertEqual(fresh.pick_fill(C,C+120001)['rate'],1350,'receipt history lost')
class TransferTests(unittest.TestCase):
 def test_lock_fee_and_settle_once(self):
  b=core.Book(CFG);b.deposit(C,'upbit','USDT',100,'audit');b.transfer(C,'upbit','binance','USDT',98,2,15,network='TRC20');self.assertEqual(b.bal('upbit','USDT'),0);self.assertEqual(b.bal('binance','USDT'),0);b.settle(C+899999);self.assertEqual(b.bal('binance','USDT'),0);b.settle(C+900000);self.assertEqual(b.bal('binance','USDT'),98);n=b.s['n'];b.settle(C+900001);self.assertEqual(b.s['n'],n)
 def test_shutdown_core_reject(self):
  b=core.Book(CFG);b.deposit(C,'upbit','USDT',100,'audit')
  with self.assertRaises(core.Reject):b.transfer(C,'upbit','binance','USDT',98,2,15,open_for_transfer=False)
 def test_bot_shutdown_not_checked(self):
  b=bot.Bot.__new__(bot.Bot);b.b=core.Book(CFG);b.b.deposit(C,'upbit','USDT',100,'audit');b.cfg=CFG;b.mk=MockMarket();b.mk.route_open=lambda *a:False;b.notes=[];b.flush=lambda:None;b.bring_cash(C);self.assertEqual(b.b.bal('upbit','USDT'),100,'route_open never checked')
 def test_bot_usdt_purchase(self):
  b=bot.Bot.__new__(bot.Bot);b.b=core.Book(CFG);b.b.deposit(C,'upbit','KRW',5000000,'audit');b.cfg=CFG;b.mk=MockMarket();b.notes=[];b.flush=lambda:None;b.fixed=True;b.fx_of=lambda t:{'rate':999};b.after_fill=lambda q,t:None;b.bring_cash(C);self.assertAlmostEqual(b.b.bal('upbit','USDT'),4995.0049,places=4);self.assertAlmostEqual(b.b.bal('upbit','KRW'),.0951,places=4)
class CrashTests(unittest.TestCase):
 def test_restart_after_ledger_append_before_state_replace(self):
  with tempfile.TemporaryDirectory() as d:
   b=bot.Bot(CFG,MockMarket(),d,dry=True);b.m={'round':0,'fx':None};b.b.deposit(C,'upbit','KRW',5000000,'audit');b.flush();b.b.deposit(C+1,'upbit','USDT',100,'audit')
   with patch.object(bot,'put',side_effect=OSError('simulated crash before state replace')):
    with self.assertRaises(OSError):b.flush()
   self.assertEqual(len(Path(d,'ledger.jsonl').read_text().splitlines()),2);b2=bot.Bot(CFG,MockMarket(),d,dry=True);self.assertEqual(b2.b.bal('upbit','USDT'),100)
 def test_normal_restart_after_transfer(self):
  with tempfile.TemporaryDirectory() as d:
   b=bot.Bot(CFG,MockMarket(),d,dry=True);b.m={'round':0,'fx':None};b.b.deposit(C,'upbit','USDT',100,'audit');b.b.transfer(C,'upbit','binance','USDT',100,0,15);b.flush();b2=bot.Bot(CFG,MockMarket(),d,dry=True);b2.b.settle(C+900000);b2.flush();b3=bot.Bot(CFG,MockMarket(),d,dry=True);n=b3.b.s['n'];b3.b.settle(C+900001);self.assertEqual(n,b3.b.s['n']);self.assertEqual(b3.b.bal('binance','USDT'),100)
if __name__=='__main__':unittest.main(verbosity=2)
