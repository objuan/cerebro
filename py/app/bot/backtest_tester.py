import logging
import gzip
import itertools
import copy
from openpyxl import Workbook
from openpyxl.styles import PatternFill

if __name__ =="__main__":
    import sys
    import os
    from logging.handlers import RotatingFileHandler

    sys.argv.append("BINANCE")
    
    sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
    LOG_DIR = "logs"
    LOG_FILE = os.path.join(LOG_DIR, "back.log")
    os.remove(LOG_FILE)

    logging.basicConfig(level=logging.DEBUG)
    logger = logging.getLogger()
    logger.handlers.clear()
    
    formatter = logging.Formatter("%(asctime)s - %(levelname)s - " "[%(filename)s:%(lineno)d] \t%(message)s")
    console_handler = logging.StreamHandler()
    console_handler.setLevel(logging.DEBUG)
    console_handler.setFormatter(formatter)

    file_handler = RotatingFileHandler(
            LOG_FILE,
            maxBytes=5_000_000,
            backupCount=0,
            encoding="utf-8"
        )
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)
    logger.addHandler(console_handler)

from collections import defaultdict
from typing import Dict
import pandas as pd

from zoneinfo import ZoneInfo
from typing import List, Dict, Any
from datetime import datetime, timedelta
from bot.indicators import Indicator
from company_loaders import *
from collections import deque
from mulo_live_client import MuloLiveClient
from config import DB_FILE,CONFIG_FILE,TF_SEC_TO_DESC,BACK_CONFIG_FILE
from props_manager import PropertyManager
import importlib
from order_book import Trade

logger = logging.getLogger(__name__)

from report import *
from reports.db_dataframe import *
from renderpage import RenderPage
from utils import *
from reports.report_manager import ReportManager
from bot.backtest_db import *
from bot.backtest_manager import *  
from binance_order import Binance_OrderManager
from mulo.mulo_job import MuloJob
from binance.client import Client

class BacktestTester:
    params : Dict
    
    def __init__(self,config, client : MuloLiveClient,manager : BacktestManager):
        self.client=client
        self.config=config
        self.orderManager=None
        self.manager = manager
        self.db=None

    async def run_test(self,historyID,excelFile): 

        wb = Workbook()
        ws = wb.active  # oppure wb["NomeFoglio"]


        mulo_job = MuloJob(DB_FILE,self.config) 
        mulo_job.b_client=  Client()
        tz = ZoneInfo("Europe/Rome")


        history = self.manager.get_history(historyID)
        print(history)
        in_data = json.loads(history["in_data"])   

        tf = in_data["timeframe"]   
        dt_from = in_data["dt_from"]
        dt_to = in_data["dt_to"]    
        t = history["trades"] 
        trades =  json.loads(t)   
        trades =  json.loads(trades)   

        dt = datetime.strptime(dt_from, "%Y-%m-%d %H:%M:%S")
        ts_from = int(dt.timestamp())

        dt = datetime.strptime(dt_to, "%Y-%m-%d %H:%M:%S")
        ts_to= int(dt.timestamp())

        logger.info(f"Running test for {historyID} with timeframe {tf} {dt_from} {dt_to} {ts_from} {ts_to}") 

        #logger.info(f"{type(trades)}\n{trades}")

        symbol_map = {}
        for t in trades:
            symbol = t["symbol"]

            if symbol not in symbol_map:
                    symbol_map[symbol] = []
            
            symbol_map[symbol].append(t)   

                
        giallo = PatternFill(
            fill_type="solid",
            start_color="FFFF00",
            end_color="FFFF00"
        )
        verde = PatternFill(
            fill_type="solid",
            start_color="CCFFCC",
            end_color="CCFFCC"
        )
        blue = PatternFill(
            fill_type="solid",
            start_color="CCCCFF",
            end_color="CCCCFF"
        )
        numeric_cols = [
                                ("open", "Open"),
                                ("high", "High"),
                                ("low", "Low"),
                                ("close", "Close"),
                                ("base_volume", "Volume"),
                                ("quote_volume", "Quote asset volume"),
                            ]
    
        def setColor(index,color):
           for cella in ws[index]:
                 cella.fill = color

        index=1
        for symbol in symbol_map:
            logger.info(f"============ {symbol} ====================")
            #logger.info(f"BACK  {len(symbol_map[symbol])}")

            #orders = self.orderManager.getTradeHistory(symbol, limit=100)
            back_trades = symbol_map[symbol ]

            real_trades =  self.orderManager.getLastTrades(symbol,dt_from,dt_to)

            #logger.info(f"REAL  {len(real_trades)}")

            ws.append([symbol,"","","","",""]   )
            ws.column_dimensions['A'].width = 20
            ws.column_dimensions['B'].width = 20

            setColor(index,verde)
            index+=1


            for t in back_trades:

                entry_datetime = t["entry_datetime"]
                dt = datetime.fromtimestamp(entry_datetime / 1000, tz=timezone.utc)
                entry_datetime=dt.strftime("%Y-%m-%d-%H-%M-%S")

                exit_datetime = t["exit_datetime"]
                dt = datetime.fromtimestamp(exit_datetime / 1000, tz=timezone.utc)
                exit_datetime=dt.strftime("%Y-%m-%d-%H-%M-%S")
              
                entry_price = t["entry_price"]
                exit_price = t["exit_price"]
                quantity = t["quantity"]
                gain = t["gain"]

                valori = [
                    entry_datetime,
                    exit_datetime,
                    float(entry_price),
                    float(exit_price),
                    float(quantity),
                    float(gain)
                ]
                ws.append(valori)

                setColor(index,giallo)
                index+=1

                #print(t)

            for t in real_trades:
                #logger.info(f"{t}")   

                if t.isClosed(): 
                    buys = t.get_BUY()
                    entry_price = buys[0].price 
                    entry_datetime = buys[0].time 

                    sells = t.get_SELL()
                    exit_price = sells[0].price 
                    exit_datetime = sells[0].time 

                    dt = datetime.fromtimestamp(entry_datetime , tz=timezone.utc)
                    entry_datetime=dt.strftime("%Y-%m-%d-%H-%M-%S")
             

                    dt = datetime.fromtimestamp(exit_datetime , tz=timezone.utc)
                    exit_datetime=dt.strftime("%Y-%m-%d-%H-%M-%S")
                

                    quantity = buys[0].quantity 
                    gain= (exit_price - entry_price) / entry_price * 100    
                    #logger.info(f"TRADE CLOSED {t.symbol} {t.entry_datetime} {t.exit_datetime} {t.entry_price} {t.exit_price} {t.quantity} {t.pnl}")
                   
                    buys = t.get_BUY()
                    sells = t.get_BUY()

                    valori = [
                        entry_datetime,
                        exit_datetime,
                        float(entry_price),
                        float(exit_price),
                        float(quantity),
                        float(gain)
                    ]
                    ws.append(valori)

                    setColor(index,blue)
                    index+=1

                    #####################################
                    # TEST VALORI

                    m = self.client.get_df(f"""
                        SELECT min(timestamp) as min
                        FROM ib_ohlc_history
                        WHERE symbol = %s and timeframe= %s and source = 'live'
                        """, (symbol,'1m'))
                    min_ts = m.iloc[0][0]
                    if min_ts:
                        
                        M = self.client.get_df(f"""
                            SELECT max(timestamp) as max
                            FROM ib_ohlc_history
                            WHERE symbol = %s and timeframe= %s and source = 'live'
                            """, (symbol,'1m'))
                        max_ts = M.iloc[0][0]
                        if max_ts:
                            logger.info(f"TEST  from {symbol}  ts:{min_ts} ts:{max_ts}")

                            dt_start = datetime.fromtimestamp(min_ts / 1000,tz)
                            dt_end = datetime.fromtimestamp(max_ts / 1000,tz)

                            klines = mulo_job.get_klines_batch(
                                symbol=symbol,
                                interval='1m',
                                start_dt=dt_start,
                                end_dt= dt_end
                            )

                            df_binance = pd.DataFrame(klines, columns=[
                                "Open time", "Open", "High", "Low", "Close", "Volume",
                                "Close time", "Quote asset volume", "Number of trades",
                                "Taker buy base", "Taker buy quote", "Ignore"
                            ])

                            df_live = self.client.get_df(f"""
                                SELECT *
                                FROM ib_ohlc_history
                                WHERE symbol = %s and timeframe= %s and source = 'live' 
                                """, (symbol,'1m'))
                            
                            logger.info(f"df_live:\n{df_live}")     
                            logger.info(f"klines:\n{df_binance}")     

                            #########

                            cmp = df_live.merge(
                                df_binance,
                                left_on="timestamp",
                                right_on="Open time",
                                how="inner"
                            )
                         
                            for live_col, kline_col in numeric_cols:
                                cmp[live_col] = pd.to_numeric(cmp[live_col])
                                cmp[kline_col] = pd.to_numeric(cmp[kline_col])

                                cmp[f"diff_{live_col}"] = (
                                    cmp[live_col] - cmp[kline_col]
                                )

                            diff_rows = pd.DataFrame()
                            for live_col, kline_col in numeric_cols:

                                mask = abs(cmp[live_col] - cmp[kline_col]) > 1e-10

                                if mask.any():

                                    tmp = cmp.loc[
                                        mask,
                                        [
                                            "timestamp",
                                            live_col,
                                            kline_col
                                        ]
                                    ].copy()

                                    tmp["field"] = live_col

                                    diff_rows = pd.concat(
                                        [diff_rows, tmp],
                                        ignore_index=True
                                    )


                            logger.info(diff_rows)



            #break

        min_ts = m.iloc[0][0]
        if min_ts:
            wb.save(excelFile)  
 

############################

if __name__ =="__main__":

    with open(CONFIG_FILE, "r", encoding="utf-8") as f:
        config = json.load(f)
    config = convert_json(config)

    logger.info("init")
    #init_company_db()

    async def main(historyID):
        render_page = RenderPage(None,None)
        propManager = PropertyManager(None)
        client = MuloLiveClient(DB_FILE,config,propManager)

        manager = BacktestManager(config,client,render_page)

        tester = BacktestTester(config,client,manager)
        tester.orderManager = Binance_OrderManager(config,client)
        tester.orderManager.order_table ="live_order"

        await tester.run_test(historyID,"dati.xlsx")  

    asyncio.run(main(416))