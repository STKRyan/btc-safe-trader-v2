#!/usr/bin/env python3
"""Idempotent public Kalshi/Polymarket history importer for SQLite or DuckDB."""
import argparse, datetime as dt, email.utils, json, logging, os, re, sqlite3, time, urllib.parse, urllib.request, urllib.error, sys

ASSETS = {
 "BTC": ("bitcoin","btc"), "ETH": ("ethereum","ether","eth"), "SOL": ("solana","sol"),
 "XRP": ("ripple","xrp"), "ZEC": ("zcash","zec"), "HYPE": ("hyperliquid","hype"),
 "DOGE": ("dogecoin","doge"), "BNB": ("binance coin","bnb"), "GOLD": ("gold","xau"),
 "SILVER": ("silver","xag"), "OIL": ("crude oil","wti","brent","oil")
}
KALSHI="https://external-api.kalshi.com/trade-api/v2"
GAMMA="https://gamma-api.polymarket.com"
POLY_DATA="https://data-api.polymarket.com"
UA="Jarvis-Enterprise-MarketHistory/1.0"
POLY_CHUNK=14*86400
KALSHI_PERIODS=4500

def get_json(url):
    req=urllib.request.Request(url,headers={"User-Agent":UA,"Accept":"application/json"})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req,timeout=25) as r: return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            if e.code not in (408,429,500,502,503,504) or attempt==3: raise
            retry_after=e.headers.get("Retry-After") if e.headers else None
            delay=None
            if retry_after:
                try: delay=float(retry_after)
                except ValueError:
                    try:
                        retry_at=email.utils.parsedate_to_datetime(retry_after)
                        if retry_at.tzinfo is None: retry_at=retry_at.replace(tzinfo=dt.timezone.utc)
                        delay=(retry_at-dt.datetime.now(dt.timezone.utc)).total_seconds()
                    except (TypeError,ValueError,OverflowError): delay=None
            time.sleep(max(0,min(60,delay if delay is not None else 1.5**attempt)))
        except (urllib.error.URLError,TimeoutError,json.JSONDecodeError):
            if attempt==3: raise
            time.sleep(1.5**attempt)
    raise RuntimeError("request retries exhausted")

def items(payload,*keys):
    if isinstance(payload,list): return [x for x in payload if isinstance(x,dict)]
    if isinstance(payload,dict):
        for k in keys:
            if isinstance(payload.get(k),list): return [x for x in payload[k] if isinstance(x,dict)]
    return []

def asset_matches(text):
    text=str(text or "").lower()
    matches=[]
    for asset,aliases in ASSETS.items():
        if any(re.search(r"(?<![a-z0-9])"+re.escape(a)+r"(?![a-z0-9])",text) for a in aliases):
            matches.append(asset)
    return matches

def asset_match(text):
    matches=asset_matches(text)
    return matches[0] if len(matches)==1 else None

def poly_market_asset_match(market):
    # Prefer the actual question/title/slug. Descriptions often contain generic
    # cross-asset copy, which made otherwise valid BTC/ETH markets look ambiguous.
    primary=" ".join(str(market.get(k) or "") for k in ("question","title","slug","ticker"))
    matches=asset_matches(primary)
    if len(matches)==1: return matches[0]
    if len(matches)>1: return None
    return asset_match(market.get("description"))

def probability(value):
    try: n=float(value)
    except (TypeError,ValueError): return None
    return n if 0<=n<=1 else None

def epoch(value,default):
    if value is None: return int(default.timestamp())
    if isinstance(value,int): return value
    d=dt.datetime.fromisoformat(value.replace("Z","+00:00"))
    if d.tzinfo is None: d=d.replace(tzinfo=dt.timezone.utc)
    return int(d.timestamp())

class Store:
    def __init__(self,path,backend,expected_database=None,max_database_size_gb=4.0):
        self.backend=backend
        self._pending=0
        if backend=="sqlite":
            self.db=sqlite3.connect(path); self.db.execute("PRAGMA journal_mode=WAL")
        elif backend=="duckdb":
            try: import duckdb; self.db=duckdb.connect(path)
            except ImportError as e: raise SystemExit("Install DuckDB with: pip install duckdb") from e
        elif backend=="postgres":
            try: import psycopg
            except ImportError as e: raise SystemExit("Install PostgreSQL support with: pip install psycopg[binary]") from e
            self.db=psycopg.connect(path)
            if expected_database:
                actual=self.db.execute("SELECT current_database()").fetchone()[0]
                if str(actual)!=str(expected_database):
                    self.db.close()
                    raise RuntimeError("PostgreSQL target database mismatch: expected %s, connected to %s" % (expected_database,actual))
            self.max_database_size_bytes=int(float(max_database_size_gb)*1024**3) if max_database_size_gb and float(max_database_size_gb)>0 else None
            if self.max_database_size_bytes:
                current_size=int(self.db.execute("SELECT pg_database_size(current_database())").fetchone()[0])
                if current_size>=self.max_database_size_bytes:
                    self.db.close()
                    raise RuntimeError("PostgreSQL size guard: database is already at or above %.2f GB" % float(max_database_size_gb))
        else: raise ValueError("unsupported storage backend: "+backend)
        if expected_database and backend!="postgres":
            self.db.close()
            raise ValueError("--expected-database is supported only with --backend postgres")
        logging.info("Initializing PostgreSQL historical archive schema")
        self.db.execute("""CREATE TABLE IF NOT EXISTS market_probability_history(
          provider VARCHAR, asset VARCHAR, market_id VARCHAR, token_id VARCHAR DEFAULT '',
          market_title VARCHAR, observed_at TIMESTAMP, interval_minutes INTEGER,
          implied_probability DOUBLE PRECISION, raw_price DOUBLE PRECISION, metadata_json VARCHAR,
          PRIMARY KEY(provider,market_id,token_id,observed_at,interval_minutes))""")
        self.db.execute("""CREATE INDEX IF NOT EXISTS market_probability_history_asset_provider_interval_idx
          ON market_probability_history(asset,provider,interval_minutes,observed_at)""")
        self.db.execute("""CREATE TABLE IF NOT EXISTS market_ingest_runs(
          run_id VARCHAR PRIMARY KEY, provider VARCHAR, asset VARCHAR, started_at TIMESTAMP,
          finished_at TIMESTAMP, rows_written BIGINT, status VARCHAR, error VARCHAR)""")
        self.db.commit()
        self._pending=0
        logging.info("PostgreSQL historical archive schema ready")
    def database_size_bytes(self):
        if self.backend!="postgres": return None
        return int(self.db.execute("SELECT pg_database_size(current_database())").fetchone()[0])
    def insert(self,row):
        if self.backend=="postgres":
            try:
                with self.db.cursor() as cur:
                    cur.execute("""INSERT INTO market_probability_history
                      (provider,asset,market_id,token_id,market_title,observed_at,interval_minutes,
                       implied_probability,raw_price,metadata_json)
                      VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                      ON CONFLICT(provider,market_id,token_id,observed_at,interval_minutes) DO NOTHING""",row)
                    inserted=cur.rowcount
            except Exception:
                logging.exception("PostgreSQL history insert failed asset=%s market=%s",row[1],row[2])
                raise
            self._pending+=1
            if self._pending>=100: self.commit()
            return int(inserted)
        sql="INSERT OR IGNORE INTO market_probability_history VALUES(?,?,?,?,?,?,?,?,?,?)"
        before=self.db.total_changes if self.backend=="sqlite" else self.db.execute("SELECT COUNT(*) FROM market_probability_history").fetchone()[0]
        self.db.execute(sql,row); self.db.commit()
        after=self.db.total_changes if self.backend=="sqlite" else self.db.execute("SELECT COUNT(*) FROM market_probability_history").fetchone()[0]
        return int(after-before)
    def commit(self):
        self.db.commit()
        self._pending=0
    def close(self):
        self.commit()
        self.db.close()

def paginate(base,path,params,keys):
    cursor=None
    seen=set()
    for _ in range(10000):
        q=dict(params)
        if cursor: q["cursor"]=cursor
        p=get_json(base+path+"?"+urllib.parse.urlencode(q))
        batch=items(p,*keys); yield from batch
        cursor=(p.get("cursor") or p.get("next_cursor")) if isinstance(p,dict) else None
        if not cursor or not batch: break
        if cursor in seen: raise RuntimeError("pagination cursor repeated; stopping to prevent duplicate-page loop")
        seen.add(cursor)
    else:
        raise RuntimeError("pagination exceeded 10000 pages; refusing to report an incomplete backfill as complete")

def kalshi_cutoff():
    """Fetch Kalshi's moving archive boundary on every run; timestamps are RFC3339."""
    payload=get_json(KALSHI+"/historical/cutoff")
    value=payload.get("market_settled_ts") or payload.get("market_settled_at")
    if not value: raise RuntimeError("Kalshi historical cutoff response has no market settlement cutoff")
    return epoch(value,dt.datetime.now(dt.timezone.utc))

_KALSHI_MARKET_CACHE = {}

def kalshi_markets(asset,start,end):
    # Discover both tiers once per run, then reuse the asset buckets. Cache
    # failures too, so one 429 does not trigger 11 repeated catalog scans.
    cache_key=(int(start),int(end))
    if cache_key not in _KALSHI_MARKET_CACHE:
        try:
            found={name:{} for name in ASSETS}; historical_discovered=False
            for path,params in (("/markets",{"limit":1000,"min_close_ts":start,"max_close_ts":end}),
                                ("/historical/markets",{"limit":1000})):
                try:
                    for m in paginate(KALSHI,path,params,("markets",)):
                        title=" ".join(str(m.get(k) or "") for k in ("title","subtitle","ticker","event_ticker","series_ticker"))
                        matched=asset_match(title)
                        if matched and m.get("ticker"): found[matched][str(m["ticker"])]=m
                    if path=="/historical/markets": historical_discovered=True
                except Exception as e:
                    if path=="/historical/markets":
                        raise RuntimeError("Kalshi historical market discovery failed; refusing an incomplete archive: "+str(e)) from e
                    logging.warning("Kalshi live-market discovery failed: %s",e)
            if not historical_discovered:
                raise RuntimeError("Kalshi historical market discovery did not complete")
            _KALSHI_MARKET_CACHE[cache_key]={name:list(rows.values()) for name,rows in found.items()}
        except Exception as e:
            _KALSHI_MARKET_CACHE[cache_key]=e
            raise
    cached=_KALSHI_MARKET_CACHE[cache_key]
    if isinstance(cached,BaseException):
        raise RuntimeError("Cached Kalshi market discovery failure for this run: "+str(cached)) from cached
    return list(cached.get(asset,[]))

def kalshi_market_window(m,start,end):
    """Restrict candle requests to each market's actual open/close lifetime."""
    open_value=m.get("open_time") or m.get("created_time")
    close_value=(m.get("close_time") or m.get("latest_expiration_time") or
                 m.get("expected_expiration_time") or m.get("settlement_ts") or m.get("settled_time"))
    if open_value:
        try: start=max(int(start),epoch(open_value,dt.datetime.fromtimestamp(int(start),dt.timezone.utc)))
        except (TypeError,ValueError,OverflowError): pass
    if close_value:
        try: end=min(int(end),epoch(close_value,dt.datetime.fromtimestamp(int(end),dt.timezone.utc)))
        except (TypeError,ValueError,OverflowError): pass
    return int(start),int(end)

def kalshi_candles(m,start,end,interval,cutoff):
    start,end=kalshi_market_window(m,start,end)
    if start>=end: return []
    ticker=str(m["ticker"]); series=m.get("series_ticker"); out=[]
    settled=m.get("settlement_ts") or m.get("settled_time") or m.get("close_time")
    try: archived=bool(settled) and epoch(settled,dt.datetime.now(dt.timezone.utc)) < cutoff
    except (ValueError,TypeError): archived=False
    step=KALSHI_PERIODS*interval*60; cursor=start
    while cursor<end:
        stop=min(end,cursor+step)
        q=urllib.parse.urlencode({"start_ts":cursor,"end_ts":stop,"period_interval":interval})
        if archived:
            url=KALSHI+"/historical/markets/"+urllib.parse.quote(ticker,safe="")+"/candlesticks?"+q
            p=get_json(url)
        else:
            if not series: raise RuntimeError("Live Kalshi market missing series_ticker: "+ticker)
            url=KALSHI+"/series/"+urllib.parse.quote(str(series),safe="")+"/markets/"+urllib.parse.quote(ticker,safe="")+"/candlesticks?"+q
            try: p=get_json(url)
            except urllib.error.HTTPError as e:
                if e.code!=404: raise
                p=get_json(KALSHI+"/historical/markets/"+urllib.parse.quote(ticker,safe="")+"/candlesticks?"+q)
        batch=items(p,"candlesticks")
        if isinstance(p,dict) and not batch and isinstance(p.get("market_candlesticks"),list):
            for group in p["market_candlesticks"]: batch.extend(items(group,"candlesticks"))
        out.extend(batch); cursor=stop+1; time.sleep(.08)
    return out

def ingest_kalshi(store,asset,start,end,interval):
    count=0; cutoff=kalshi_cutoff()
    for m in kalshi_markets(asset,start,end):
        for c in kalshi_candles(m,start,end,interval,cutoff):
            raw=next((c.get(k) for k in ("price","close","yes_price","close_price") if c.get(k) is not None),None)
            p=probability(raw)
            if p is None and raw is not None:
                try:
                    cents=float(raw); p=cents/100 if 0<=cents<=100 else None
                except (TypeError,ValueError): pass
            ts=c.get("end_period_ts") or c.get("ts") or c.get("timestamp")
            if p is None or ts is None: continue
            stamp=dt.datetime.fromtimestamp(int(ts),dt.timezone.utc).replace(tzinfo=None)
            count+=store.insert(("kalshi",asset,str(m["ticker"]),"",str(m.get("title") or ""),
              stamp,interval,p,float(raw) if raw is not None else None,json.dumps({"candle":c},default=str)))
    return count

def poly_markets(asset):
    found={}
    for closed,active in (("false","true"),("false","false"),("true","false")):
        offset=0
        for _ in range(1000):
            q=urllib.parse.urlencode({"limit":200,"offset":offset,"closed":closed,"active":active})
            batch=items(get_json(GAMMA+"/markets?"+q),"markets")
            if not batch: break
            for m in batch:
                mid=m.get("conditionId") or m.get("id")
                if poly_market_asset_match(m)==asset and mid: found[str(mid)]=m
            if len(batch)<200: break
            offset+=len(batch); time.sleep(.08)
    return list(found.values())

def token_outcomes(m):
    """Pair each CLOB token with its Gamma outcome label by array position."""
    raw=m.get("clobTokenIds") or m.get("clob_token_ids") or []
    outcomes=m.get("outcomes") or []
    if isinstance(raw,str):
        try: raw=json.loads(raw)
        except json.JSONDecodeError: raw=[raw]
    if isinstance(outcomes,str):
        try: outcomes=json.loads(outcomes)
        except json.JSONDecodeError: outcomes=[]
    if not isinstance(outcomes,list): outcomes=[]
    return [(str(token),str(outcomes[i]) if i<len(outcomes) else "outcome_"+str(i),i)
            for i,token in enumerate(raw) if token]

def tokens(m):
    return [token for token,_,_ in token_outcomes(m)]

def poly_points(payload):
    """Normalize Data API v2 envelopes without assuming the legacy CLOB shape."""
    if isinstance(payload,list): return payload
    if not isinstance(payload,dict): return []
    data=payload.get("data",payload)
    if isinstance(data,list): return data
    if isinstance(data,dict):
        for key in ("history","points","prices","results"):
            if isinstance(data.get(key),list): return data[key]
    for key in ("history","points","prices","results"):
        if isinstance(payload.get(key),list): return payload[key]
    return []

POLY_BUCKET_SECONDS = {1:60, 5:300, 30:1800, 180:10800, 720:43200}
POLY_FINE_RETENTION_DAYS = {1:7, 5:60, 30:90}

def poly_next_cursor(payload):
    pagination=payload.get("pagination",{}) if isinstance(payload,dict) else {}
    return (pagination.get("next_cursor") if isinstance(pagination,dict) else None) or (payload.get("next_cursor") if isinstance(payload,dict) else None)

def poly_lifetime_history(token,bucket_seconds=10800):
    """Fetch the full token lifetime using the API's unbounded interval preset."""
    out=[]; cursor=None; seen=set()
    for _ in range(10000):
        params={"token_id":token,"interval":"max","bucket_seconds":bucket_seconds,"limit":10000}
        if cursor: params["cursor"]=cursor
        payload=get_json(POLY_DATA+"/v2/prices-history?"+urllib.parse.urlencode(params))
        out.extend(poly_points(payload))
        next_cursor=poly_next_cursor(payload)
        if not next_cursor: return out
        if next_cursor in seen: raise RuntimeError("Polymarket lifetime cursor repeated; stopping to prevent duplicate-page loop")
        seen.add(next_cursor); cursor=next_cursor; time.sleep(.08)
    raise RuntimeError("Polymarket lifetime history exceeded 10000 pages; refusing to report an incomplete backfill as complete")

def poly_history(token,start,end,fidelity):
    """Fetch recent fine-grain history; explicit API windows are capped at 15 days."""
    out=[]; window_start=start
    bucket_seconds=POLY_BUCKET_SECONDS[int(fidelity)]
    while window_start<end:
        window_end=min(end,window_start+POLY_CHUNK)
        cursor=None; seen=set()
        for _ in range(10000):
            params={"token_id":token,"start":window_start,"end":window_end,
                    "bucket_seconds":bucket_seconds,"limit":10000}
            if cursor: params["cursor"]=cursor
            payload=get_json(POLY_DATA+"/v2/prices-history?"+urllib.parse.urlencode(params))
            out.extend(poly_points(payload))
            next_cursor=poly_next_cursor(payload)
            if not next_cursor: break
            if next_cursor in seen: raise RuntimeError("Polymarket pagination cursor repeated; stopping to prevent duplicate-page loop")
            seen.add(next_cursor); cursor=next_cursor; time.sleep(.08)
        else:
            raise RuntimeError("Polymarket recent history exceeded 10000 pages")
        window_start=window_end; time.sleep(.08)
    return out

def poly_metadata(market,outcome,outcome_index):
    """Keep per-point metadata compact; market title/ID already have dedicated columns."""
    return {
        "outcome": outcome,
        "outcome_index": outcome_index,
        "resolved": market.get("resolved") is True or str(market.get("resolved","")).lower()=="true",
        "closed": market.get("closed") is True or str(market.get("closed","")).lower()=="true",
        "slug": market.get("slug"),
        "endDate": market.get("endDate"),
    }

def poly_interval_minutes(point,requested_bucket):
    resolution=point.get("resolution_seconds")
    return int(resolution)//60 if resolution is not None else int(requested_bucket)//60

def ingest_poly(store,asset,start,end,fidelity,recent_days=60):
    count=0; recent_days=int(recent_days)
    retention=POLY_FINE_RETENTION_DAYS.get(int(fidelity))
    if retention is not None and recent_days>retention:
        logging.warning("Polymarket %sm history retention is at least %s days; capping recent window from %s days",
                        fidelity,retention,recent_days)
        recent_days=retention
    recent_start=max(start,end-recent_days*86400)
    recent_bucket=POLY_BUCKET_SECONDS[int(fidelity)]
    for m in poly_markets(asset):
        mid=str(m.get("conditionId") or m.get("id")); title=str(m.get("question") or m.get("title") or "")
        for token,outcome,outcome_index in token_outcomes(m):
            # Permanent 3-hour history covers each outcome token's entire market life.
            batches=[(poly_lifetime_history(token,10800),10800)]
            # Fine-grain recent data adds value only below the permanent 3-hour tier.
            if recent_bucket < 10800:
                batches.append((poly_history(token,recent_start,end,fidelity),recent_bucket))
            for points,requested_bucket in batches:
                for point in points:
                    raw=point.get("price",point.get("p"))
                    ts=point.get("timestamp",point.get("t",point.get("ts")))
                    p=probability(raw)
                    if p is None or ts is None: continue
                    stamp=dt.datetime.fromtimestamp(int(ts),dt.timezone.utc).replace(tzinfo=None)
                    resolution=point.get("resolution_seconds")
                    interval_minutes=poly_interval_minutes(point,requested_bucket)
                    metadata={**poly_metadata(m,outcome,outcome_index),
                              "resolution_seconds":resolution,"requested_bucket_seconds":requested_bucket}
                    count+=store.insert(("polymarket",asset,mid,token,title,stamp,interval_minutes,p,float(raw),json.dumps(metadata,default=str)))
    return count

def main(argv=None):
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db",default=None,help="SQLite/DuckDB file or PostgreSQL connection URL; PostgreSQL defaults to DATABASE_URL")
    ap.add_argument("--expected-database",help="Abort before creating tables unless PostgreSQL current_database() matches this exact name")
    ap.add_argument("--max-db-size-gb",type=float,default=4.0,help="Stop PostgreSQL import at this database size in GB (default 4.0; set 0 to disable)")
    ap.add_argument("--backend",choices=("sqlite","duckdb","postgres"),default="sqlite")
    ap.add_argument("--assets",nargs="+",choices=tuple(ASSETS),default=list(ASSETS))
    ap.add_argument("--providers",nargs="+",choices=("kalshi","polymarket"),default=["kalshi","polymarket"])
    ap.add_argument("--start"); ap.add_argument("--end")
    ap.add_argument("--interval",type=int,choices=(1,60,1440),default=60)
    ap.add_argument("--fidelity",type=int,choices=(1,5,30,180,720),default=5,help="Recent Polymarket bucket in minutes: 1, 5, 30, 180 or 720; whole-life archive is also fetched at 3h")
    ap.add_argument("--recent-days",type=int,default=60,help="Recent fine-grain Polymarket lookback (default 60; 1m data is only retained for at least 7 days)")
    ap.add_argument("--dry-run",action="store_true"); ap.add_argument("--verbose",action="store_true")
    a=ap.parse_args(argv); logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO)
    end=epoch(a.end,dt.datetime.now(dt.timezone.utc)); start=epoch(a.start,dt.datetime(2020,1,1,tzinfo=dt.timezone.utc))
    if start>=end or a.recent_days<1 or a.max_db_size_gb<0: ap.error("start must precede end, recent-days must be positive, and max-db-size-gb cannot be negative")
    db_path=a.db or (os.environ.get("DATABASE_URL") if a.backend=="postgres" else None) or "jarvis_market_history.sqlite"
    if a.backend=="postgres" and not db_path:
        ap.error("--backend postgres requires --db or DATABASE_URL")
    store=Store(db_path,a.backend,a.expected_database,a.max_db_size_gb); failures=0; stop_for_size=False
    try:
        for provider in a.providers:
            for asset in a.assets:
                started=dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
                run_id=provider+":"+asset+":"+str(int(started.timestamp()))
                try:
                    if a.dry_run:
                        if provider=="kalshi": kalshi_cutoff(); count=len(kalshi_markets(asset,start,end))
                        else: count=len(poly_markets(asset))
                    elif provider=="kalshi": count=ingest_kalshi(store,asset,start,end,a.interval)
                    else: count=ingest_poly(store,asset,start,end,a.fidelity,a.recent_days)
                    status="dry_run" if a.dry_run else "success"; error=None
                    logging.info("%s %s: %s markets/rows=%d",provider,asset,status,count)
                except Exception as e:
                    failures+=1; count=0; status="failed"; error=str(e)[:1000]
                    logging.exception("%s %s failed",provider,asset)
                # Commit this asset's batch before writing its run marker. Partial
                # rows remain idempotent if an API request fails and the run retries.
                store.commit()
                run_row=(run_id,provider,asset,started,dt.datetime.now(dt.timezone.utc).replace(tzinfo=None),count,status,error)
                if a.backend=="postgres":
                    store.db.execute("INSERT INTO market_ingest_runs VALUES(%s,%s,%s,%s,%s,%s,%s,%s)",run_row)
                else:
                    store.db.execute("INSERT INTO market_ingest_runs VALUES(?,?,?,?,?,?,?,?)",run_row)
                store.db.commit()
                if a.backend=="postgres" and a.max_db_size_gb>0 and store.database_size_bytes()>=int(a.max_db_size_gb*1024**3):
                    logging.error("PostgreSQL size guard reached %.2f GB; stopping before the next asset",a.max_db_size_gb)
                    failures+=1; stop_for_size=True
                    break
            if stop_for_size: break
    finally: store.close()
    return 1 if failures else 0

if __name__=="__main__": sys.exit(main())
