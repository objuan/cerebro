from fastapi import FastAPI
from fastapi.responses import JSONResponse, HTMLResponse
from ib_insync import Stock,util
import asyncio
import websockets
import time as _time
import pandas as pd
import sqlite3
from datetime import datetime, timedelta,time,timezone
import time
import logging
from typing import List, Dict
import requests
#from app.mulo.yahoo import Yahoo
from message_bridge import *
from utils import *
#from job_cache import JobCache
#from job import *
from renderpage import RenderPage
import warnings
from company_loaders import *
from market import *
from dataclasses import dataclass
from config import TF_SEC_TO_DESC,BINANCE_MODE,get_db_conn
import pymysql
import numpy as np

warnings.filterwarnings("ignore")

logger = logging.getLogger(__name__)

#intervals = [10, 30, 60, 300]
def date():
        return datetime.utcnow().date().isoformat()  # es. "2026-03-06"

#Legal ones are: 1 secs, 5 secs, 10 secs, 15 secs, 30 secs, 1 min, 2 mins, 3 mins,
#4 mins, 5 mins, 10 mins, 15 mins, 20 mins, 30 mins, 1 hour, 2 hours, 3 hours, 4 hours, 8 hours, 1 day, 1W, 1M,
tf_to_ib ={
    "10s" : "10 secs",
    "30s" : "30 secs",
    "1m" : "1 min",
    "5m" : "5 mins",
    "19m" : "10 mins",
    "15m" : "15 mins",
    "30m" : "30 mins",
    "1h" : "1 hour",
    "1d" : "1 day"
}
tf_to_ib_period ={
    "10s" : '1 D',
    "30s" : '1 D',
    "1m" : '3 D',
    "5m" : '7 D',
    "19m" : '7 D',
    "15m" : '7 D',
    "30m" : '7 D',
    "1h" : '30 D',
    "1d" : '2 M',
}

def since_to_durationStr(seconds: int) -> str:
   # delta = datetime.now() - datetime.fromtimestamp(float(since_unix)/1000)

    '''
    now = datetime.now(timezone.utc)
    #since = datetime.fromtimestamp(since_unix, tz=timezone.utc)
    since = datetime.fromtimestamp(float(since_unix)/1000)
    delta = now - since
    '''

    #logger.info(f"since_to_durationStr << {seconds}")

    #seconds = int(delta.total_seconds())

    # IB vuole la durata "più grande possibile"
    if seconds < 60:
        return f"{seconds} S"

    minutes = seconds // 60
    if minutes < 60:
        return f"{seconds} S"  # IB in realtà preferisce sempre secondi sotto 1h

    #logger.info(f"mm << {minutes}")

    hours = minutes // 60
    if hours < 24:
        return f"{hours * 60 * 60} S"

    #logger.info(f"hh << {hours}")

    days = hours // 24
    if days < 7:
        return f"{days} D"

    weeks = days // 7
    if weeks < 4:
        return f"{weeks} W"

    months = days // 30
    if months < 12:
        return f"{months} M"

    years = days // 365
    return f"{years} Y"

RETENTION_DAYS = 1

def ms(ts):
    return int(ts * 1000)

def now_ms():
    return int(time.time() * 1000)

def week_ago_ms():
    return ms(time.time() - RETENTION_DAYS * 86400)

#########################

def open_conn():
   return  get_db_conn()
   '''
   return pymysql.connect(
                host="192.168.1.100",
                user="root",
                password="alice",
                database="binance",
                autocommit=True,
                charset="utf8mb4",
            )
     '''
class MuloJob:

    def __init__(self,db_file, config):
        self.ib=None
        self.ready=False
        self.config=config
        self.symbols=[]
        self.tickers = {}
        self.db_file=db_file
        self.table_name="ib_ohlc_history"
        self.last_ts = {}
        self.historyActive =config["live_service"]["fetch_enabled"]

        self.TIMEFRAME_UPDATE_SECONDS =config["live_service"]["TIMEFRAME_UPDATE_SECONDS"]
        self.TIMEFRAME_LEN_CANDLES =config["live_service"]["TIMEFRAME_LEN_CANDLES"]
        self.history_provider = config["live_service"]["history_provider"]
        #self.useHistoryYahoo = self.history_provider=="yahoo"
        if not BINANCE_MODE:
            self.market = MarketService(config).getMarket("AUTO")
        self.marketZone = None

        self.conn = open_conn()
        #self.conn_exe =  self.conn.cursor()

        #self.conn_exe=sqlite3.connect(db_file, isolation_level=None)
        #self.conn = sqlite3.connect(db_file, isolation_level=None, check_same_thread=False)

        #self.cur_exe = self.conn_exe.cursor()

        self.cur = self.conn.cursor()
        self.cur_exe = self.cur

        #self.cur_exe.execute("PRAGMA journal_mode=WAL;")
        #self.cur_exe.execute("PRAGMA synchronous=NORMAL;")

        self.update_ts={}
        self.symbol_to_exchange_map={}
        self.metric_semaphore = asyncio.Semaphore(2)

        if BINANCE_MODE:
            self.ib = None
            mode = self.config["markets"]["BINANCE"]["MODE"]
            self.order_table = self.config["markets"]["BINANCE"][mode]["order_table"]
        else:
            mode = self.config["markets"]["USA"]["MODE"]
            self.order_table = self.config["markets"]["USA"]["order_table"]


    def getCurrentZone(self):
        return self.market.getCurrentZone()

    # aggiorna il ticker corrente

    def db_clear_live(self, symbol,timeframe="1m"):
        m = self.get_df(f"""
                    SELECT min(timestamp) as min
                    FROM ib_ohlc_history
                    WHERE symbol = %s and timeframe= %s and source = 'live'
                    """, (symbol,timeframe))

        min_ts = m.iloc[0][0]
        if min_ts:
            logger.info(f"Clear from {symbol} {timeframe} ts:{min_ts}")
            q = f"""
                        DELETE  FROM ib_ohlc_history
                                 WHERE symbol = '{symbol}' and timeframe='{timeframe}' and timestamp>={min_ts}
                                  """
            logger.info(q)
            self.cur.execute(q)
            #self.conn.commit()

    async def db_updateTicker(self,new_ticker):
        #print(new_ticker)
        symbol = new_ticker["s"]
        #if not symbol  in self.symbol_to_exchange_map:
        #    return

        #run_time = int(_time.time() * 1000)
        dt = datetime.fromtimestamp(new_ticker["ts"] / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S%z")
        dt = dt[:-2] + ":" + dt[-2:]

        ds_run_time  = datetime.utcnow().isoformat()
        if BINANCE_MODE:
            ex="binance"
        else:
            ex = self.get_exchange(symbol)
        tf = TF_SEC_TO_DESC[new_ticker["tf"]]

        dt = pd.to_datetime(dt).tz_localize(None)
        sql=f"""
                         INSERT INTO ib_ohlc_history (
                            exchange,
                            symbol,
                            timeframe,
                            timestamp,
                            open,
                            high,
                            low,
                            close,
                            base_volume,
                            quote_volume,
                            day_volume,
                            quote_day_volume,
                            day_gain,
                            source,
                            datetime,
                            ds_updated_at
                        )
                        VALUES (
                            %s, %s, %s, %s,
                            %s, %s, %s, %s,
                            %s, %s, %s, %s, %s, %s,
                            %s, %s
                        )

                        ON DUPLICATE KEY UPDATE

                            open = VALUES(open),
                            high = VALUES(high),
                            low = VALUES(low),
                            close = VALUES(close),

                            base_volume = VALUES(base_volume),
                            quote_volume = VALUES(quote_volume),

                            source = VALUES(source),
                            datetime = VALUES(datetime),
                            ds_updated_at = VALUES(ds_updated_at)

                    """

        self.cur_exe.execute(sql,(ex,symbol,tf,new_ticker["ts"],new_ticker["o"],
                                              new_ticker["h"],new_ticker["l"],new_ticker["c"],
                                               new_ticker["v"],new_ticker["v"]* new_ticker["c"],
                                               new_ticker["day_v"], new_ticker["day_qv"], new_ticker["gain"]
                                                 , "live",  dt, ds_run_time))
        '''
        if int(new_ticker["tf"])>30:
            key = symbol+"_"+tf

            if not key in self.update_ts:
                self.update_ts[key] = new_ticker["ts"]

            last_update_delta_min = datetime.now() - datetime.fromtimestamp(float(self.update_ts[key])/1000)

            if self.getCurrentZone() == MarketZone.LIVE:
                if tf=="1m" and last_update_delta_min.total_seconds() > 60:
                    #await self._align_data(symbol,TF_SEC_TO_DESC[new_ticker["tf"]])
                    asyncio.create_task(self._align_data(symbol,TF_SEC_TO_DESC[new_ticker["tf"]]))

                    self.update_ts[key] = new_ticker["ts"]

                elif tf == "5m" and last_update_delta_min.total_seconds() > 60*5:
                    #await self._align_data(symbol,TF_SEC_TO_DESC[new_ticker["tf"]])
                    asyncio.create_task(self._align_data(symbol,TF_SEC_TO_DESC[new_ticker["tf"]]))

                    self.update_ts[key] = new_ticker["ts"]
                #print("last_update_delta_min" , last_update_delta_min)
        '''

    ###
    async def on_update_live_symbols(self,new_symbols,liveMode=True):
        logger.info(f"UPDATE SYMBOLS .. {new_symbols}")#MAX:{self.max_symbols}")

        set_new = set(new_symbols)
        set_old = set(self.symbols)

        to_add = list(set_new - set_old)       # presenti in new_symbols ma non prima
        to_remove = list(set_old - set_new)    # presenti prima ma non più
        common = list(set_new & set_old)       # presenti in entrambi

        self.symbols = new_symbols

        self.sql_symbols = str(self.symbols)[1:-1]

        if not BINANCE_MODE:
            if len(self.symbols) > 0:
                    self.df_fundamentals = await CompanyUtils(self,self.config).get_float_list( self.symbols)
            else:
                logger.error(f"Empty symbol list !!! {new_symbols}")
                return

        #for s in self.symbols:
        #    self.tickers[s] = Ticker(symbol=s)

        logger.info(f"LISTEN SYMBOLS {self.symbols}")


    ##############

    def get_exchange(self,symbol):
        if not symbol in self.symbol_to_exchange_map:
                df = self.get_df("SELECT exchange FROM STOCKS WHERE symbol = %s",(symbol,))
                if not df.empty:
                    self.symbol_to_exchange_map[symbol] = df.iloc[0]["exchange"]
        return self.symbol_to_exchange_map[symbol] if symbol in self.symbol_to_exchange_map else "DUMMY"

    async def _fetch_missing_history(self, symbol, timeframe, since, useYahoo):
        #since = week_ago_ms()

        try:
            update_delta_min = datetime.now() - datetime.fromtimestamp(float(since)/1000)
            candles= candles_from_seconds(update_delta_min.total_seconds(),timeframe)

            logger.info(f">> Fetching history y:{useYahoo} s:{symbol} tf:{timeframe} s:{since} d:{update_delta_min} #{candles}")

            #dt_start =  datetime.fromtimestamp(float(since)/1000)

            exchange = self.get_exchange(symbol)

            if timeframe == "1m" and not  useYahoo: #or not self.useHistoryYahoo:
                dt_end = datetime.utcnow()
                dt_start = dt_end - timedelta(days=15)
                #logger.info(f">> Fetching LAST WEEK only for 1m  {symbol} {dt_start} -> {dt_end}")


                if update_delta_min.total_seconds() > self.TIMEFRAME_UPDATE_SECONDS[timeframe]:
                    #logger.info(f"durationStr {since_to_durationStr(int(update_delta_min.total_seconds() ))}")


                    if False:#self.useHistoryYahoo:

                        df = yf.download(
                            tickers=symbol,
                            start=dt_start.strftime("%Y-%m-%d"),
                            interval="1m",
                            auto_adjust=False,
                             prepost=True,        # include premarket + afterhours
                            progress=False,
                        )
                    else:
                        contract =  Stock(symbol, 'SMART', 'USD')

                        #if timeframe != "1d":
                        end = datetime.now(timezone.utc).strftime('%Y%m%d-%H:%M:%S')
                        #else:
                        #    end = datetime.now(timezone.utc).strftime('%Y%m%d-00:00:00')

                        logger.info(f">> durationStr {since_to_durationStr(int(update_delta_min.total_seconds()))}")

                        bars =  await self.ib.reqHistoricalDataAsync(
                            contract,
                            endDateTime=end,
                            durationStr=since_to_durationStr(int(update_delta_min.total_seconds()) ),#tf_to_ib_period[timeframe],      # period back: 2 giorni
                            barSizeSetting=tf_to_ib[timeframe], #'1 min', # 1 minuto
                            whatToShow='TRADES',
                            useRTH=False,           # includi orari estesi
                            formatDate=2 #unixtime
                        )
                        df = util.df(bars)

                        try:
                            logger.info(f">> #{len(bars)}")
                            #logger.info(f"\n{df.columns}")
                            #df["timestamp"] = df["date"] * 1000
                            #df["Datetime"] = (df["date"].view("int64") // 10**6).astype("int64")
                            df = df.rename(columns={
                                "open": "Open",
                                "high": "High",
                                "low": "Low",
                                "close": "Close",
                                "volume": "Volume",
                                "date" :"Datetime",
                                "average" : "VWAP"
                            })
                            #df = df[["Datetime","Open","Close","High","Low","Volume"]]
                            #df.reset_index(drop=True, inplace=True)
                            #df.drop(columns=["index"], inplace=True)
                            #logger.info(f"\n{df.tail(5)}")

                            await self.process_data_batch(exchange,symbol, timeframe,  df,useYahoo)

                        except:
                            logger.error("ERROR", exc_info=True)

                        #await self.process_data(exchange,symbol, timeframe, cursor, df)

            else:

                MAX_WINDOW = timedelta(days=7)

                dt_cursor = datetime.fromtimestamp(float(since) / 1000)
                dt_now = datetime.utcnow()

                batch_count = 500
                i = 0
                while dt_cursor < dt_now:

                    dt_end = min(dt_cursor + MAX_WINDOW, dt_now)

                    logger.debug(
                        f"Fetching {timeframe} chunk {symbol} {dt_cursor} -> {dt_end}"
                    )


                    df = yf.download(
                            tickers=symbol,
                            start=dt_cursor.strftime("%Y-%m-%d"),
                            end=dt_end.strftime("%Y-%m-%d"),
                            interval=timeframe,
                            auto_adjust=False,
                             prepost=True,        # include premarket + afterhours
                            progress=False,
                        )



                    if not await self.process_data(exchange,symbol, timeframe, cursor, df,useYahoo):
                        break

                    # AVANZA IL CURSORE DI 7 GIORNI
                    dt_cursor = dt_end - timedelta(hours=1)

        except:
            logger.error("ERROR", exc_info=True)

    ########

    async def process_data_batch(self, exchange, symbol, timeframe,  df, useYahoo):

        if df is None or df.empty:
            return False

       # logger.info(f"process_data_batch \n{df}")

        if useYahoo:
            df = df.reset_index()

        df.columns = [c[0] if isinstance(c, tuple) else c for c in df.columns]

        if BINANCE_MODE:
            provider = "binance"
        else:
            provider = "yahoo" if useYahoo else "ib"

            if useYahoo:
                    dateName = "Date" if "Date" in df.columns else "Datetime"
                    df["Datetime"] = df[dateName]
                    df["timestamp"] = df[dateName].astype("int64") // 10**6 # // 10**9
            else:
                    if timeframe == "1d":
                        df["timestamp"] = (
                            pd.to_datetime(df["Datetime"], utc=True)
                            .view("int64") // 10**9
                        ).astype("int64")
                    else:
                        df["timestamp"] = df["Datetime"].astype("int64") // 10**9
                        df["Datetime"] = (
                            df["Datetime"]
                            .dt.tz_convert("UTC")
                            .dt.tz_localize(None)
                        )

        ohlcv = [
            (b.timestamp * 1000, b.Open, b.High, b.Low, b.Close, b.Volume, str(b.Datetime))
            for b in df.itertuples(index=False)
        ]

        # rimuove ultima candela parziale
        ohlcv = ohlcv[:-1]

        #logger.info(f"ohlcv \n{ohlcv}")

        if not ohlcv:
            return False

        rows = [
            (
                exchange,
                symbol,
                timeframe,
                ts,
                open_,
                high,
                low,
                close,
                vol,
                vol * close,
                provider,
                dt,
                datetime.utcnow().isoformat()
            )
            for ts, open_, high, low, close, vol, dt in ohlcv
        ]

        sql = """
                INSERT INTO ib_ohlc_history (
                    exchange,
                    symbol,
                    timeframe,
                    timestamp,

                    open,
                    high,
                    low,
                    close,

                    base_volume,
                    quote_volume,

                    source,
                    datetime,
                    ds_updated_at
                )
                VALUES (
                    %s, %s, %s, %s,
                    %s, %s, %s, %s,
                    %s, %s,
                    %s, %s, %s
                )

                ON DUPLICATE KEY UPDATE

                    open = VALUES(open),
                    high = VALUES(high),
                    low = VALUES(low),
                    close = VALUES(close),

                    base_volume = VALUES(base_volume),
                    quote_volume = VALUES(quote_volume),

                    source = VALUES(source),
                    datetime = VALUES(datetime),
                    ds_updated_at = VALUES(ds_updated_at)
            """

        self.cur_exe.executemany(sql, rows)
        #cursor.commit()

        if timeframe == "1m":
            start_ts = ohlcv[0][0]

            asyncio.create_task(
                self.rebuild_metrics_bg(symbol, start_ts)
            )

        return True

    async def process_data(self,exchange,symbol,timeframe,df, useYahoo):

                if df.empty:
                    #logger.info("No data returned, stopping.")
                    return False

                if useYahoo:
                    df = df.reset_index()

                df.columns = [c[0] if isinstance(c, tuple) else c for c in df.columns]

                #logger.info(f"\n{df}")

                if BINANCE_MODE:
                    provider ="binance"
                else:
                    provider = "yahoo" if useYahoo else "ib"
                    if useYahoo:
                        dateName = "Date" if "Date" in df.columns else "Datetime"
                        df["Datetime"] = df[dateName]
                        df["timestamp"] = df[dateName].astype("int64") // 10**9 # // 10**9
                    else:
                        if timeframe == "1d":
                            df["timestamp"] = (
                                pd.to_datetime(df["Datetime"], utc=True)
                                .view("int64") // 10**9
                            ).astype("int64")
                        else:
                            df["timestamp"] = df["Datetime"].astype("int64") // 10**9


                logger.info(f"..{symbol} \n{df.tail(1)}")

                ohlcv = [
                    (b.timestamp * 1000, b.Open, b.High, b.Low, b.Close, b.Volume,str(b.Datetime))
                    for b in df.itertuples(index=False)
                ]

                # ultima candela parziale
                if timeframe != "1d":
                    ohlcv = ohlcv[:-1]

                logger.debug(f"Rows fetched: {len(ohlcv)}")



                if not ohlcv:
                    return False

                for ts, open_, high, low, close, vol,dt ,in ohlcv:
                    self.cur_exe.execute("""
                      INSERT INTO ib_ohlc_history (
                            exchange,
                            symbol,
                            timeframe,
                            timestamp,

                            open,
                            high,
                            low,
                            close,

                            base_volume,
                            quote_volume,

                            source,
                            datetime,
                            ds_updated_at
                        )
                        VALUES (
                            %s, %s, %s, %s,
                            %s, %s, %s, %s,
                            %s, %s,
                            %s, %s, %s
                        )

                        ON DUPLICATE KEY UPDATE

                            open = VALUES(open),
                            high = VALUES(high),
                            low = VALUES(low),
                            close = VALUES(close),

                            base_volume = VALUES(base_volume),
                            quote_volume = VALUES(quote_volume),

                            source = VALUES(source),
                            datetime = VALUES(datetime),
                            ds_updated_at = VALUES(ds_updated_at)

                    """, (
                        exchange,
                        symbol,
                        timeframe,
                        ts,
                        open_,
                        high,
                        low,
                        close,
                        vol,
                        vol * close,
                        provider,
                        dt,
                        #int(time.time() * 1000),
                        datetime.utcnow().isoformat()

                    ))

                #cursor.commit()
                return True

    def get_max_time(self,symbol, timeframe):
        m = self.get_df(f"""
                    SELECT max(timestamp) as max
                    FROM ib_ohlc_history
                    WHERE symbol = %s and timeframe=%s and source != 'live'
                    """, (symbol,timeframe,))

        return m.iloc[0][0]

    def get_klines_batch(self, symbol, interval, start_dt, end_dt):
        all_klines = []

        start_ts = int(start_dt.timestamp() * 1000)
        end_ts = int(end_dt.timestamp() * 1000)

        while start_ts < end_ts:
            klines = self.b_client.get_historical_klines(
                symbol=symbol,
                interval=interval,
                start_str=start_ts,
                end_str=end_ts,
                limit=1000
            )

            if not klines:
                break

            all_klines.extend(klines)

            # ultimo timestamp ricevuto
            last_open_time = klines[-1][0]

            # evita loop infinito
            if last_open_time == start_ts:
                break

            # prossimo blocco (aggiungi 1 ms per non duplicare)
            start_ts = last_open_time + 1

        return all_klines


    ''' solo 1m '''
    async def align_data_1m(self,symbol, testMode=False):


                self.db_clear_live(symbol,"1m")
                end = datetime.now(timezone.utc).strftime('%Y-%m-%d-%H:%M:%S')

                max_ts = self.get_max_time(symbol, "1m")

                logger.info(f"Prev ts {symbol} {max_ts}")


                if BINANCE_MODE:
                    #end = datetime.now().astimezone(timezone.utc).strftime('%Y-%m-%d-%H:%M:%S')

                    logger.info(f"end {end}")
                    if not max_ts:
                        dt_start = datetime.now(timezone.utc) - timedelta(days=30)
                        #dt_start = datetime.now().astimezone(timezone.utc) - timedelta(days=1)
                        start = dt_start.strftime('%Y-%m-%d-%H:%M:%S')
                    else:
                        dt_start = datetime.utcfromtimestamp(max_ts / 1000)
                        start = dt_start.strftime('%Y%m%d-%H:%M:%S')

                    logger.info(f"dt_start { dt_start}")

                    klines = self.get_klines_batch(
                        symbol=symbol,
                        interval='1m',
                        start_dt=dt_start,
                        end_dt= datetime.now(timezone.utc)
                    )
                    #await self.b_client.close_connection()

                    df = pd.DataFrame(klines, columns=[
                        "Open time", "Open", "High", "Low", "Close", "Volume",
                        "Close time", "Quote asset volume", "Number of trades",
                        "Taker buy base", "Taker buy quote", "Ignore"
                    ])

                    logger.info(f"#{len(df)}")

                    df["Datetime"] = pd.to_datetime(df["Open time"], unit='ms')
                    df["timestamp"] = (df["Open time"] // 1000).astype(int)

                    numeric_cols = ["Open", "High", "Low", "Close", "Volume"]
                    df[numeric_cols] = df[numeric_cols].astype(float)
                     #df = df.iloc[:-1]
                    #logger.info(f"\n{df}")

                    if df is None or df.empty:
                        return symbol, None

                    return symbol, df

                else:
                    # Timestamp UTC nel formato richiesto da IBKR
                    now_utc = datetime.now(timezone.utc)
                    end = now_utc.strftime("%Y%m%d-%H:%M:%S")

                    if not max_ts:
                        time = since_to_durationStr(int(60 * 60 * 24*7 ))
                    else:
                        # max_ts è un timestamp Unix in millisecondi
                        max_datetime = datetime.fromtimestamp(
                            float(max_ts) / 1000,
                            tz=timezone.utc
                        )

                        update_delta = now_utc - max_datetime
                        update_delta_seconds = max(0, int(update_delta.total_seconds()))

                        candles = candles_from_seconds(
                            update_delta_seconds,
                            '1m'
                        )

                        time = since_to_durationStr(update_delta_seconds)

                        logger.info(
                            f">> Fetching history {symbol} "
                            f"delta:{time} d:{update_delta} #{candles}"
                        )

                    contract =   Stock(symbol, 'SMART', 'USD')

                    logger.info(f"Fetching historical data for {symbol}")
                    bars =  await self.ib.reqHistoricalDataAsync(
                                contract,
                                endDateTime=end,
                                durationStr=time,#tf_to_ib_period[timeframe],      # period back: 2 giorni
                                barSizeSetting='1 min', #'1 min', # 1 minuto
                                whatToShow='TRADES',
                                useRTH=False,           # includi orari estesi
                                formatDate=2 #unixtime
                            )
                 #   logger.info(f"Fetched {len(bars)} bars for {symbol}")
                 #   logger.info(f"Bars: {bars[0]}")
                try:
                    df = util.df(bars)

                    if df is None or df.empty:
                        return symbol, None

                    df = df.rename(columns={
                                    "open": "Open",
                                    "high": "High",
                                    "low": "Low",
                                    "close": "Close",
                                    "volume": "Volume",
                                    "date" :"Datetime",
                                    "average" : "VWAP"
                                })
                    return symbol, df
                except:
                    logger.error("ERROR", exc_info=True)
                    return symbol, None

    async def _align_data(self, symbol, timeframe):

        if not self.historyActive:
            return

        try:
            logger.info(f"Align_data {symbol} {timeframe}")

            query_max = f"""
                SELECT max(timestamp) as max
                FROM {self.table_name}
                WHERE symbol = %s and timeframe= %s and source != 'live'
                """

            #conn = self.conn#sqlite3.connect(self.db_file)

            #for symbol in self.live_symbols():
            if True:
                    max_dt=None
                    update = False
                    #logger.info(f"query_max {query_max}")
                    #df_min = pd.read_sql_query(query_min, conn, params= (symbol, timeframe))
                    df_max = self.get_df(query_max,  params= (symbol, timeframe))
                    #logger.info(f"{df_max}")
                    #print(df)
                    if df_max.iloc[0]["max"]:
                        #if not df_min.iloc[0]["min"]:
                            max_dt = int(df_max.iloc[0]["max"]/1000) # ultima data in unix time
                        #else:
                        #    max_dt = int(df_min.iloc[0]["min"]/1000) # ultima data in unix time


                    logger.info(f"max_dt {max_dt}")
                    if max_dt:
                        #if  self.marketZone == MarketZone.LIVE:

                            last_update_delta_min = datetime.now() - datetime.fromtimestamp(float(max_dt))

                            #cache_key = f"{symbol}_{timeframe}_{max_dt}"
                            #val = self.cache.getCache(cache_key)
                            #if not val:
                            logger.info(f"LAST UPDATE DELTA {symbol} {timeframe} {last_update_delta_min}")
                            # devo aggiornare ???

                            if (timeframe =="1m" and last_update_delta_min.total_seconds()/60 > 1):
                                update=True
                            if (timeframe =="5m" and last_update_delta_min.total_seconds()/60 > 5):
                                update=True
                            if (timeframe =="1h" and last_update_delta_min.total_seconds()/60 > 30):
                                update=True
                            if (timeframe =="1d" and last_update_delta_min.total_seconds()/60 > 24*60):
                                update=True

                    else:
                        update=True
                        max_dt = int(
                            (datetime.now() - timedelta(seconds=self.TIMEFRAME_LEN_CANDLES[timeframe]))
                            .timestamp()
                            )
                        logger.info(f"BEGIN HISTORY {max_dt} delta{self.TIMEFRAME_LEN_CANDLES[timeframe]}")

                    #update=True
                    if update:
                        #cache_key = f"{symbol}_{timeframe}_{max_dt}"
                        #val = self.cache.getCache(cache_key)
                        #print("CACHE",df)
                        #if not val:
                        if True:
                            #logger.debug(f"MAX.. {max_dt}")
                            logger.info(f"UPDATE HISTORY symbol:{symbol} tf:{timeframe} ->  since:{max_dt} {datetime.fromtimestamp(float(max_dt))}")

                            useYahoo = timeframe =="1d"
                            await self._fetch_missing_history(self.cur_exe,symbol,timeframe,max_dt*1000,useYahoo)
                            #self.cache.addCache_str(cache_key,cache_key)
                        else:
                            pass

            #conn.close()
        except:
            logger.error("ERROR",exc_info=True)

    async def ohlc_data(self,symbol: str, timeframe: str, limit: int = 1000):
        await self._align_data(symbol,timeframe)

        query = f"""
            SELECT timestamp as t, open as o, high as h , low as l, close as c, quote_volume as qv, base_volume as bv
            FROM {self.table_name}
            WHERE symbol= %s AND timeframe= %s
            ORDER BY timestamp DESC
            LIMIT %s"""

        #conn = sqlite3.connect(self.db_file)
        df = self.get_df(query,  params= (symbol, timeframe, limit))
        df = df.iloc[::-1].reset_index(drop=True)

        #conn.close()
        return df

    ########## tutti insieme
    async def history_data(self,symbols: List[str], timeframe: str, *, since : int=None, limit: int = 1000):
        if len(symbols) == 0:
            logger.error("symbol empty !!!")
            return None

        for symbol in symbols:
            await self._align_data(symbol,timeframe)

        sql_symbols = str(symbols)[1:-1]

        #conn = sqlite3.connect(self.db_file)
        if since:
            #since = int(dt_from.timestamp()) * 1000
            query = f"""
                SELECT *
                FROM {self.table_name}
                WHERE symbol in ({sql_symbols}) AND timeframe='{timeframe}'
                and timestamp>= {since}
                ORDER BY timestamp DESC
                LIMIT {limit}"""

            #print("since",since)
            df = self.get_df(query)
        else:
            query = f"""
                SELECT *
                FROM {self.table_name}
                WHERE symbol in ({sql_symbols}) AND timeframe='{timeframe}'
                ORDER BY timestamp DESC
                LIMIT {limit}"""

            df = self.get_df(query)
            #print(query)

        df = df.iloc[::-1].reset_index(drop=True)
        #conn.close()
        return df



    #######################

    async def last_close(self,symbol: str,sym_start_time:datetime = None)-> float:
        if not sym_start_time:

            ieri_mezzanotte = (
                (datetime.now()
                - timedelta(days=1))
                .replace(hour=23, minute=59, second=59, microsecond=0)

            )
        else:

            ieri_mezzanotte = (
                    (sym_start_time
                    - timedelta(days=1))
                    .replace(hour=23, minute=59, second=59, microsecond=0)

                )
        unix_time = int(ieri_mezzanotte.timestamp()) * 1000

        ###
        '''
        last = self.get_df(f"""
                SELECT max(timestamp) as t
                FROM ib_ohlc_history
                WHERE symbol=? AND timeframe=?""", (symbol,"1m"))
        if len(last>0):
                lastTime = last.iloc[0]["t"]
                logger.info(f"Last time lastTime:{lastTime}  unix_time:{unix_time}")
                if (not lastTime or lastTime <unix_time):
                    await self._align_data(symbol,"1m")
        else:
        '''

        #await self._align_data(symbol,"1m")

        #print("Last close time ", unix_time)
        df = self.get_df(f"""
                SELECT close
                FROM ib_ohlc_history
                WHERE symbol='{symbol}' AND timeframe='1m'
                AND timestamp < {unix_time}
                ORDER BY timestamp DESC
                LIMIT 1
            """)

        if len(df)>0:
            return  float(df.iloc[0]["close"])
        else:
            return 0
    #######################

    def get_day_white_list(self):
        dt_day = str(datetime.now().date())
        sql = f"""
                SELECT symbol from  watch_list
                WHERE name="day_watch" and dt_day='{dt_day}'
        """
        #print(sql)
        df = self.get_df(sql)
        return df["symbol"].dropna().unique().tolist()

    def is_in_white_list(self,symbol):
        df = self.get_df(f"""
                SELECT * from  watch_list
                WHERE symbol='{symbol}' and name='day_watch'
            """)
        if (len(df)>0):
            #2026-02-11 11:57:47
            sdate =  str(df.loc[0, "ds_timestamp"])
            dt = datetime.strptime(sdate, "%Y-%m-%d %H:%M:%S")
            date = str(dt.date())

            date_str = str(datetime.now().date())

            logger.info("WATCH : "+symbol+ " "+ date +"=="+ date_str)

            return (date_str == date)

        else:
            return False

    def is_in_blacklist(self,symbol):
        df = self.get_df(f"""
                SELECT * from  black_list
                WHERE symbol='{symbol}'
            """)
        if (len(df)>0):
            date =  str(df.loc[0, "last_day"])
            date_str = str(datetime.now().date())

            logger.info("BLACK : "+symbol+ " "+ date +"=="+ date_str)

            return (df.iloc[0]["provider_disable"] == 1
                    or (df.iloc[0]["user_day_disable"] == 1 and date_str == date)
                    or df.iloc[0]["user_all_disable"] == 1)
        else:
            return False

    def add_watch(self,name,type,symbol):
        logger.info(f"ADD TO WATCH {name} {type} {symbol}")

        dt_day = str(datetime.now().date())

        df = self.get_df(f"""
                SELECT * from  watch_list
                WHERE symbol='{symbol}' and name='{name}'
            """)
        if len(df) == 0:
           self.cur_exe.execute("""
                    INSERT INTO watch_list (
                        name,
                        type,
                        symbol,
                        dt_day
                    )
                    VALUES (%s, %s, %s, %s)
                """, (
                    name,
                    type,
                    symbol,
                    dt_day
                ))
        else:
            self.cur_exe.execute("""
                UPDATE watch_list set type=%s dt_day =%s where symbol = %s and name= %s """, (type,dt_day,symbol,name    ))

        #self.conn_exe.commit()

    def clear_day_watch(self,name,type,symbol):
        self.cur_exe.execute("""
                DELETE FROM  watch_list where  type=%s  where symbol = %s and name= %s """, (type,symbol,name    ))
        #self.conn_exe.commit()


    def add_blacklist(self,symbol, errorDesc, user_mode=None ):
        df = self.get_df(f"""
                SELECT * from  black_list
                WHERE symbol='{symbol}'
            """)
        provider_disable = 1 if not user_mode else 0
        user_day_disable = 1 if user_mode =="day" else 0
        user_all_disable = 1 if user_mode =="all" else 0

       # date_str = datetime.fromisoformat(row[0]).date().isoformat()
        date_str = str(datetime.now().date())

        if len(df) == 0:

            self.cur_exe.execute("""
                      INSERT INTO black_list (
                            symbol,
                            error,
                            provider_disable,
                            user_day_disable,
                            user_all_disable,
                            last_day
                        )
                        VALUES (
                            %s, %s, %s, %s, %s, %s
                        )
                    """, (
                        symbol,
                        errorDesc,
                        provider_disable,
                        user_day_disable,
                        user_all_disable,
                        date_str
                    ))

            #self.conn_exe.commit()
        else:

            self.cur_exe.execute("""
                        UPDATE black_list set provider_disable=%s,user_day_disable=%s, user_all_disable=%s,last_day=%s where symbol = %s """, (
                        provider_disable,user_day_disable, user_all_disable,date_str,
                        symbol)
                    )

            #self.conn_exe.commit()

    #########

    def get_day_symbols(self):
        df = self.get_df(
            "SELECT symbol FROM ib_day_watch WHERE date = %s AND enabled = 1",
            (date(),)
        )

        symbols = df["symbol"].tolist()

        symbols = [s for s in symbols if not self.is_in_blacklist(s)]

        return symbols

    def reset_day_symbols(self):
        self.cur_exe.execute("""
            UPDATE ib_scan_watch SET closed = 1 where closed = 0
        """)

    def add_day_symbol(self, profile, symbol):
        today = date() # es. "2026-03-06"
        self.cur_exe.execute("""
                        INSERT INTO ib_day_watch (
                                profile,
                                symbol,
                                date,
                                count,
                                enabled
                            )
                            VALUES (
                                %s, %s, %s, %s, 1
                            )

                            ON DUPLICATE KEY UPDATE

                                count = count + 1
                    """, (
                        profile,symbol,today,1)
                    )

        df = self.get_df(
            "SELECT * FROM ib_scan_watch WHERE symbol = %s and closed=0 order by ts_enter desc limit 1",
            (symbol,)
        )
        logger.info(f"ADD SYMBOL {symbol}, {df}")
        if df.empty:

            self.cur_exe.execute("""
                            INSERT INTO ib_scan_watch (
                                profile,  symbol
                            )
                            VALUES (%s, %s)
                        """, (
                            profile,symbol)
                        )

    def reset_day_symbol(self):
        ts = int(time.time())
        dt = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        sql = f"""
                            UPDATE ib_scan_watch SET ts_exit= {ts}, ds_exit='{dt}', closed=1
                            WHERE ts_exit is NULL
                        """
        logger.info(f"RESET  WATCH SYMBOL {sql}")

        self.cur_exe.execute(sql)

    def del_day_symbol(self,symbol):
        logger.info(f"REMOVE SYMBOL {symbol}")
        df = self.get_df(
            "SELECT * FROM ib_scan_watch WHERE symbol = %s and closed=0 order by ts_enter desc limit 1",
            (symbol,)
        )
        if not df.empty:
            id = df.loc[0]["id"]

            ts = int(time.time())
            dt = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

            logger.info(f"FIND SYMBOL {symbol} {id}")

            sql = f"""
                            UPDATE ib_scan_watch SET ts_exit= {ts}, ds_exit='{dt}', closed=1
                            WHERE ID = {id}
                        """

            logger.info(f"UPDATE WATCH SYMBOL {sql}")

            self.cur_exe.execute(sql)

    def is_last_trade_buy(self, symbol):
        df = self.get_last_trade(symbol)
        if len(df)>0:
            return df.iloc[0]["side"]=="BUY"
        else:
            return False

    def get_last_trade(self, symbol):
        df = self.get_df(f'''SELECT * FROM {self.order_table}
                                    WHERE  symbol='{symbol}'
                                    order by id desc LIMIT 1
                             ''')
        return df


    #######################

    def execute(self, query, params=None):
        #logger.info("SQL QUERY: %s PARAMS: %s", query, params)

        try:
            cur = self.conn.cursor()
            cur.execute(query, params)
            self.conn.commit()

            return cur.rowcount

        except Exception:
            self.conn.rollback()
            logger.exception("SQL execution error")
            raise

    def get_df(self,query, params=()):
        logger.debug(f"SQL QUERY: {query} PARAMS: {params}")
        #conn = sqlite3.connect(self.db_file)
        df = pd.read_sql_query(query, self.conn, params=params)
        #conn.close()
        return df

    def get_disct(self,query, params=()):
        #conn = sqlite3.connect(self.db_file)
        df = pd.read_sql_query(query, self.conn, params=params)
        #conn.close()
        return df

    ###################

    async def rebuild_metrics_bg(self, symbol, start_ts):

        async with self.metric_semaphore:

            await asyncio.to_thread(
                self.rebuild_day_metrics,
                symbol,
                "1m",
                start_ts
            )

    def rebuild_day_metrics(self,
        symbol,
        timeframe,
        from_timestamp
    ):

          # =====================================================
        # PRENDE ANCHE 24H PRECEDENTI
        # =====================================================
        logger.info(f"UPDATE META FROM {symbol} {from_timestamp}")

        lookback_ts = from_timestamp - (24 * 60 * 60 * 1000)

        conn = open_conn()

        query = """
            SELECT
                symbol,
                timeframe,
                timestamp,
                datetime,
                close,
                base_volume,
                quote_volume
            FROM ib_ohlc_history
            WHERE symbol = %s
            AND timeframe = %s
            AND timestamp >= %s
            ORDER BY timestamp
        """

        df = pd.read_sql_query(
            query,
            conn,
            params=(
                symbol,
                timeframe,
                lookback_ts
            )
        )

        if len(df) == 0:
            return

        logger.info(f"candles to update: {len(df)}")

        # =====================================================
        # NORMALIZE
        # =====================================================

        df["datetime"] = pd.to_datetime(
            df["timestamp"],
            unit="ms",
            utc=True
        )

        df["base_volume"] = pd.to_numeric(
            df["base_volume"],
            errors="coerce"
        ).fillna(0)

        df["quote_volume"] = pd.to_numeric(
            df["quote_volume"],
            errors="coerce"
        ).fillna(0)

        df["close"] = pd.to_numeric(
            df["close"],
            errors="coerce"
        ).fillna(0)

        # =====================================================
        # INDEX TEMPORALE
        # =====================================================

        df = df.sort_values("datetime")

        df = df.set_index("datetime")


        # rolling 24h volume
        df["day_volume"] = (
            df["base_volume"]
            .rolling("24h")
            .sum()
        )

        df["quote_day_volume"] = (
            df["quote_volume"]
            .rolling("24h")
            .sum()
        )

        # close 24h fa
        prev_24h_close = (
            df["close"]
            .rolling("24h")
            .apply(lambda x: x.iloc[0], raw=False)
        )

        # gain %
        df["day_gain"] = (
            (df["close"] - prev_24h_close)
            / prev_24h_close
        ) * 100.0

        df["day_gain"] = df["day_gain"].fillna(0)

        # =====================================================
        # TORNA A COLONNE NORMALI
        # =====================================================

        df = df.reset_index()

        # =====================================================
        # SOLO DATI TARGET
        # =====================================================

        df = df[
            df["timestamp"] >= from_timestamp
        ].copy()

        # =====================================================
        # BULK UPDATE
        # =====================================================

        rows = list(zip(
            df["day_volume"],
            df["quote_day_volume"],
            df["day_gain"],
            df["symbol"],
            df["timeframe"],
            df["timestamp"]
        ))

        sql = """
            UPDATE ib_ohlc_history
            SET
                day_volume = %s,
                quote_day_volume = %s,
                day_gain = %s
            WHERE
                symbol = %s
                AND timeframe = %s
                AND timestamp = %s
        """

        cur = conn.cursor()
        cur.executemany(sql, rows)

        conn.commit()
        conn.close()

        logger.info(f"updated rows: {len(rows)}")
