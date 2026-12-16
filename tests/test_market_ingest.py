import importlib.util, pathlib, tempfile, unittest, datetime, urllib.parse
from unittest.mock import patch
p=pathlib.Path(__file__).resolve().parents[1]/"scripts"/"market_ingest.py"
spec=importlib.util.spec_from_file_location("market_ingest",p)
m=importlib.util.module_from_spec(spec); spec.loader.exec_module(m)

class IngestTests(unittest.TestCase):
 def test_word_boundary_asset_classification(self):
  self.assertEqual(m.asset_match("Bitcoin market"),"BTC")
  self.assertEqual(m.asset_match("ETH price"),"ETH")
  self.assertIsNone(m.asset_match("whether price rises"))
  self.assertIsNone(m.asset_match("Bitcoin versus Ethereum market"))
 def test_probability_range(self):
  self.assertEqual(m.probability("0.72"),0.72)
  self.assertIsNone(m.probability(72))
  self.assertIsNone(m.probability(-0.1))
 def test_sqlite_idempotent_insert(self):
  with tempfile.TemporaryDirectory() as d:
   s=m.Store(str(pathlib.Path(d)/"test.db"),"sqlite")
   row=("poly","BTC","condition","token","Bitcoin",datetime.datetime(2026,1,1),60,.72,.72,"{}")
   self.assertEqual(s.insert(row),1); self.assertEqual(s.insert(row),0)
   alternate_interval=(*row[:6],5,*row[7:])
   self.assertEqual(s.insert(alternate_interval),1)
   self.assertEqual(s.db.execute("select count(*) from market_probability_history").fetchone()[0],2)
   s.close()
 def test_polymarket_token_outcome_alignment(self):
  market={"clobTokenIds":"[\"yes-token\",\"no-token\"]","outcomes":"[\"Yes\",\"No\"]"}
  self.assertEqual(m.token_outcomes(market),[("yes-token","Yes",0),("no-token","No",1)])
 def test_polymarket_v2_data_envelope(self):
  payload={"data":[{"timestamp":1760000000,"price":0.63}],"pagination":{"next_cursor":None}}
  self.assertEqual(m.poly_points(payload),payload["data"])
 def test_polymarket_v2_nested_envelope(self):
  payload={"data":{"history":[{"t":1760000000,"p":0.52}]}}
  self.assertEqual(m.poly_points(payload),payload["data"]["history"])
 def test_polymarket_whole_life_pagination(self):
  requested=[]
  def fake(url):
   query=urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
   requested.append(query)
   if "cursor" not in query:
    return {"data":[{"timestamp":1760000000,"price":0.6,"resolution_seconds":10800}],
            "pagination":{"next_cursor":"page-2"}}
   return {"data":[{"timestamp":1760000001,"price":0.7,"resolution_seconds":0}],
           "pagination":{"next_cursor":None}}
  with patch.object(m,"get_json",side_effect=fake), patch.object(m.time,"sleep"):
   points=m.poly_lifetime_history("token-123",10800)
  self.assertEqual(len(points),2)
  self.assertEqual(requested[0]["interval"],["max"])
  self.assertEqual(requested[0]["bucket_seconds"],["10800"])
  self.assertNotIn("start",requested[0])
  self.assertNotIn("end",requested[0])
  self.assertEqual(requested[1]["cursor"],["page-2"])

 def test_supported_polymarket_bucket_tiers(self):
  self.assertEqual(m.POLY_BUCKET_SECONDS,{1:60,5:300,30:1800,180:10800,720:43200})

 def test_postgres_schema_commits_ddl_before_ingest(self):
  class FakeCursor:
   def fetchone(self): return ("expected_db",)
  class FakeConnection:
   def __init__(self): self.sql=[]; self.commits=0
   def execute(self,sql,*args):
    self.sql.append(str(sql))
    return FakeCursor()
   def commit(self): self.commits+=1
   def close(self): pass
  class FakePsycopg:
   connection=FakeConnection()
   @classmethod
   def connect(cls,url): return cls.connection
  import sys
  with patch.dict(sys.modules,{"psycopg":FakePsycopg}):
   store=m.Store("postgresql://fake","postgres","expected_db",0)
   store.close()
  self.assertGreaterEqual(FakePsycopg.connection.commits,2)

 def test_postgres_schema_uses_valid_double_precision_type(self):
  class FakeCursor:
   def fetchone(self): return ("expected_db",)
  class FakeConnection:
   def __init__(self): self.sql=[]
   def execute(self,sql,*args):
    self.sql.append(str(sql))
    return FakeCursor()
   def commit(self): pass
   def close(self): pass
  class FakePsycopg:
   connection=FakeConnection()
   @classmethod
   def connect(cls,url): return cls.connection
  import sys
  with patch.dict(sys.modules,{"psycopg":FakePsycopg}):
   store=m.Store("postgresql://fake","postgres","expected_db",0)
   store.close()
  schema=" ".join(FakePsycopg.connection.sql)
  self.assertIn("implied_probability DOUBLE PRECISION",schema)
  self.assertIn("raw_price DOUBLE PRECISION",schema)

 def test_polymarket_metadata_is_compact_and_keeps_resolution_state(self):
  market={"question":"Bitcoin Up or Down?","description":"long description","resolved":True,
          "closed":True,"slug":"btc-updown","endDate":"2026-12-15T00:00:00Z",
          "outcomePrices":"[1,0]"}
  metadata=m.poly_metadata(market,"Yes",0)
  self.assertEqual(metadata["outcome"],"Yes")
  self.assertTrue(metadata["resolved"])
  self.assertTrue(metadata["closed"])
  self.assertNotIn("description",metadata)
  self.assertNotIn("outcomePrices",metadata)

 def test_point_resolution_is_preserved(self):
  self.assertEqual(m.poly_interval_minutes({"resolution_seconds":300},300),5)
  self.assertEqual(m.poly_interval_minutes({"resolution_seconds":10800},10800),180)
  self.assertEqual(m.poly_interval_minutes({"resolution_seconds":0},10800),0)
  self.assertEqual(m.poly_interval_minutes({},300),5)

 def test_recent_windows_have_no_boundary_gaps(self):
  requested=[]
  def fake(url):
   requested.append(urllib.parse.parse_qs(urllib.parse.urlparse(url).query))
   return {"data":[],"pagination":{"next_cursor":None}}
  with patch.object(m,"POLY_CHUNK",10), patch.object(m,"get_json",side_effect=fake), patch.object(m.time,"sleep"):
   m.poly_history("token-123",100,121,5)
  self.assertEqual([(int(q["start"][0]),int(q["end"][0])) for q in requested],
                   [(100,110),(110,120),(120,121)])

 def test_polymarket_asset_match_ignores_generic_multi_asset_description(self):
  market={"question":"Bitcoin Up or Down?","slug":"bitcoin-up-or-down","description":"Markets for Bitcoin, Ethereum, Solana and other assets."}
  self.assertEqual(m.poly_market_asset_match(market),"BTC")

 def test_polymarket_asset_match_rejects_ambiguous_primary_question(self):
  market={"question":"Bitcoin versus Ethereum","description":"Bitcoin"}
  self.assertIsNone(m.poly_market_asset_match(market))

 def test_kalshi_discovery_failure_is_cached_across_assets(self):
  m._KALSHI_MARKET_CACHE.clear()
  calls=[]
  def fake_paginate(base,path,params,keys):
   calls.append(path)
   if path=="/historical/markets": raise RuntimeError("429")
   return []
  with patch.object(m,"paginate",side_effect=fake_paginate):
   with self.assertRaises(RuntimeError): m.kalshi_markets("BTC",100,200)
   with self.assertRaises(RuntimeError): m.kalshi_markets("ETH",100,200)
  self.assertEqual(calls,["/markets","/historical/markets"])

 def test_kalshi_market_window_uses_open_and_close_times(self):
  market={"open_time":"2026-01-01T00:00:00Z","close_time":"2026-01-01T00:15:00Z"}
  start,end=m.kalshi_market_window(market,0,2000000000)
  self.assertEqual(start,m.epoch(market["open_time"],None))
  self.assertEqual(end,m.epoch(market["close_time"],None))

 def test_kalshi_market_discovery_is_cached_across_assets(self):
  m._KALSHI_MARKET_CACHE.clear()
  calls=[]
  def fake(url):
   calls.append(url)
   if "/historical/markets?" in url:
    return {"markets":[{"ticker":"ETH-OLD","title":"Ethereum market"}],"cursor":None}
   return {"markets":[{"ticker":"BTC-LIVE","title":"Bitcoin market"}],"cursor":None}
  with patch.object(m,"get_json",side_effect=fake):
   btc=m.kalshi_markets("BTC",100,200)
   eth=m.kalshi_markets("ETH",100,200)
  self.assertEqual([x["ticker"] for x in btc],["BTC-LIVE"])
  self.assertEqual([x["ticker"] for x in eth],["ETH-OLD"])
  self.assertEqual(len(calls),2)

 def test_chunk_caps(self):
  self.assertEqual(m.POLY_CHUNK,14*86400); self.assertLessEqual(m.KALSHI_PERIODS,5000)

if __name__=="__main__": unittest.main()
