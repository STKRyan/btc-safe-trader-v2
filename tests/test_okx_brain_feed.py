import unittest
from unittest.mock import patch
from collections import deque
import okx_brain_feed as feed

class OKXFeedTests(unittest.TestCase):
    def setUp(self):
        with feed._LOCK: feed._STATE.clear()
    def test_snapshot_uses_book_trades_and_candles(self):
        now=1795888800.0
        with feed._LOCK:
            feed._STATE["BTC-USDT"]={"trades":deque([(now,"buy",100.0,2.0),(now,"buy",100.0,1.0),(now,"sell",100.0,0.2)],maxlen=600),"bids":[(99.9,20.0)],"asks":[(100.1,20.0)],"book_ts":now,"trade_ts":now,"candle_ts":now,"candles":[(now,100,102,99,101,100),(now-60,99,101,98,100,80),(now-120,98,100,97,99,70)],"last_price":100.0,"last_error":None}
        with patch.object(feed.time,"time",return_value=now): snap=feed.okx_snapshot("BTC",10)
        self.assertTrue(snap["available"]); self.assertEqual(snap["source"],"OKX")
        self.assertEqual(snap["trade_count"],3); self.assertGreater(snap["net_flow_pct"],0)
        self.assertIsNotNone(snap["candle_move_pct"])
    def test_stale_data_abstains(self):
        with feed._LOCK: feed._STATE["BTC-USDT"]={"trades":deque(),"bids":[],"asks":[],"book_ts":0,"trade_ts":0,"candle_ts":0,"candles":[],"last_price":None,"last_error":"timeout"}
        snap=feed.okx_snapshot("BTC",10); self.assertFalse(snap["available"]); self.assertFalse(snap["fresh"])
    def test_hype_mapping_and_unknown_abstention(self):
        self.assertEqual(feed._SYMBOLS["HYPE"],"HYPE-USDT"); self.assertFalse(feed.okx_snapshot("UNKNOWN")["available"])
    def test_poll_parses_public_payloads(self):
        now=1795888800.0
        def fake(path,params):
            if path.endswith("/books"): return [{"bids":[["99","2","0","1"]],"asks":[["101","3","0","1"]]}]
            if path.endswith("/trades"): return [{"ts":str(int(now*1000)),"side":"buy","px":"100","sz":"1"}]
            return [[str(int(now*1000)),"99","102","98","101","5","5","500","1"],[str(int((now-60)*1000)),"98","100","97","99","4","4","400","1"],[str(int((now-120)*1000)),"97","99","96","98","3","3","300","1"]]
        with patch.object(feed.time,"time",return_value=now): self.assertTrue(feed._poll_symbol("BTC","BTC-USDT",fake))
        with feed._LOCK:
            self.assertEqual(len(feed._STATE["BTC-USDT"]["trades"]),1); self.assertEqual(len(feed._STATE["BTC-USDT"]["candles"]),3)
if __name__=="__main__": unittest.main()
