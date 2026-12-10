from ib_insync import *
import sys

if __name__ =="__main__":
    sys.argv.append("BINANCE")

from binance import AsyncClient,BinanceSocketManager
import asyncio
import time
import pandas as pd
from datetime import datetime, timedelta
import logging
import json
import math
import sqlite3
from config import DB_FILE,CONFIG_FILE,BINANCE_MODE
from utils import convert_json
from renderpage import WSManager
import traceback
from collections import deque

logger = logging.getLogger()
logger.setLevel(logging.DEBUG)

logging.getLogger("ib_insync").setLevel(logging.WARNING)

class TradeOp:
    def __init__(self,side, price,size,time,pnl,comm):
        self.side=side
        self.price=price
        self.size=size
        self.quantity = size
        self.time = time
        self.pnl = pnl
        self.comm = comm
        
        
class PositionTrade:

    
    def __init__(self, symbol):
        self.symbol = symbol
        self.list=[]

    def appendBuy(self, price,size,time,pnl,comm):
        self.list.append(TradeOp("BUY", price,size,time,pnl,comm))

    def appendSell(self, price,size,time,pnl,comm):
        self.list.append(TradeOp("SELL", price,size,time,pnl,comm))
        #self.exit_time = datetime.now()
        #self.exit_price = exit_price
        #self.pnl = (exit_price - self.entry_price) * self.entry_size

    def get_BUY(self):   
        return [op for op in self.list if op.side == "BUY"] 
  
    def get_SELL(self):   
        return [op for op in self.list if op.side == "SELL"] 
    
    def isClosed(self):
        if len(self.list)>0:
            return self.list[-1].side == "SELL"
        else:
            return False
        
    @property
    def price(self):
        if self.list>0:
            return self.list[-1].price
        else:
            return 0
    
    @property
    def quantity(self):
        if self.list>0:
            return self.list[-1].quantity
        else:
            return 0
        
    def eval(self):
 
        buys = deque()
        pnl = 0.0
        commissions = 0.0
        for op in self.list:
            commissions += op.comm
            if op.side == "BUY":
                buys.append([op.size, op.price,op.comm])

            elif op.side == "SELL":
                sell_size = op.size
                sell_price = op.price

                while sell_size > 0 and buys:
                    buy_size, buy_price ,comm = buys[0]

                    matched = min(buy_size, sell_size)

                    pnl += (sell_price - buy_price) * matched

                    buy_size -= matched
                    sell_size -= matched

                    if buy_size == 0:
                        buys.popleft()
                    else:
                        buys[0][0] = buy_size

        return {"pnl": pnl-commissions,"balance": pnl, "comm": commissions}

    @property
    def comm(self):
        comm = 0.0
        for op in self.list:
            comm+= op.comm
        return comm

    def to_dict(self):
        e = self.eval()
        return {
            "symbol": self.symbol,
            "list": [
                {
                    "side": op.side,
                    "price": op.price,
                    "size": op.size,
                    "time": op.time,
                     "pnl": op.pnl,
                      "comm": op.comm,
                }
                for op in self.list
            ],
            "pnl": e["pnl"],
            "balance": e["balance"],
             "comm":e["comm"]
        }



###############

class Position:
    position:float
    avgCost:float
    marketPrice:float
    marketValue:float

    def __init__(self,symbol):
        self.symbol=symbol
        self.position=0
        self.avgCost=None
        self.marketPrice=None
        self.marketValue=None

        #self.current_trade: PositionTrade | None = None
        #self.trades: list[PositionTrade] = []

    async def set(self, name, value):
        if name == "position":
            old_position = self.position
            self.position = value

        elif name == "avgCost":
            self.avgCost = value

        elif name == "marketPrice":
            self.marketPrice = value
            

    def to_dict(self):
        return {
            "symbol" :  self.symbol ,
            "position" :  self.position ,
            "avgCost" :  self.avgCost if self.avgCost is not None else None,
            "marketPrice" :  self.marketPrice if self.marketPrice else None,
            "marketValue" :  self.marketValue if self.marketValue else None,
        }
 
    
###############

class Balance:
    
    ws :WSManager = None
    positionMap : dict[str,Position]

    def __init__(self,config,ib,props):
        Balance.props=props
        Balance.config=config
        Balance.ib=ib
        Balance.positionMap={}
        Balance.run_mode = config["live_service"].get("mode","sym") 
        Balance.cash_usd=0
        Balance.cash_eur=0
       
        if BINANCE_MODE:
            pass
        else:
            if ib:
                Balance.ib.updatePortfolioEvent  += Balance.onUpdatePortfolio
                Balance.ib.positionEvent   += Balance.onPositionEvent 
                Balance.ib.accountSummaryEvent     += Balance.onAccountSummaryEvent   
                Balance.ib.accountValueEvent     += Balance.onAccountValueEvent 
                
            
            #d = {v.tag: v.value for v in values}
            #logger.info(f"accountValues: {values}") 

    async def bootstrap():
        
        if BINANCE_MODE:
            if  Balance.run_mode  != "sym":
                mode = Balance.config["markets"]["BINANCE"]["MODE"]
                logger.info(f"BALANCE BOOT: {mode}")
                API_KEY = Balance.config["markets"]["BINANCE"][mode]["API_KEY"]
                API_SECRET = Balance.config["markets"]["BINANCE"][mode]["API_SECRET"]

                logger.info(f"BINANCE API_KEY: {API_KEY}")
                try:
                    client = await AsyncClient.create(API_KEY, API_SECRET,  testnet=mode=="PAPER")

                    account = await client.get_account()
                    '''
                    balances = {
                        b["asset"]: float(b["free"]) + float(b["locked"])
                        for b in account["balances"]
                        if float(b["free"]) > 0 or float(b["locked"]) > 0
                    }
                    '''
                    for b in account["balances"]:

                        #logger.info(f"balance: {b}")    
                        if float(b["free"]) > 0 or float(b["locked"]) > 0:
                            symbol =  b["asset"]
                            pos = float(b["free"]) + float(b["locked"])

                            #logger.info(f"balance: {b}")    

                            #logger.info(balances)
                            await Balance.update(symbol,{"symbol": symbol, "position":pos, "avgCost":0})

                            if symbol =="USDC":
                                Balance.cash_usd = pos

                                def get_cash_usd ():
                                    return Balance.cash_usd 
                                Balance.props.add_computed("account.cash_usd", get_cash_usd)
                                        
                    '''
                    bsm = BinanceSocketManager(client)

                    socket = bsm.user_socket()

                    async with socket as stream:
                        while True:
                            msg = await stream.recv()
                            logger.info(msg)
                    '''
                            
                    await client.close_connection()
                except:
                    logger.error("",exc_info=True)
                    exit(-1)

        else:
            if  Balance.run_mode  != "sym" and Balance.ib:
                for value in Balance.ib.accountValues():    
                        #logger.info(f"accountValues: {v}") 
                        if value.tag == "CashBalance" and value.currency == "USD":
                            Balance.cash_usd = float(value.value)
                        
                        if value.tag == "CashBalance" and value.currency == "EUR":
                            Balance.cash_eur = float(value.value)

                positions  = Balance.ib.positions()
                logger.info(f"positions: {positions}")  
                #list = []
                for p in positions:
                    await Balance.update(p.contract.symbol,{"symbol": p.contract.symbol, "position": p.position, "avgCost":p.avgCost})
                    #list.append({"symbol": p.contract.symbol, "position": p.position, "avgCost":p.avgCost})

                def get_cash_usd ():
                    return Balance.cash_usd 
                Balance.props.add_computed("account.cash_usd", get_cash_usd)

                def get_cash_eur ():
                    return Balance.cash_eur
                Balance.props.add_computed("account.cash_eur", get_cash_eur)
         
    
    def to_dict():
        return  [ v.to_dict() for k,v in Balance.positionMap.items()]

    def get_position(symbol)-> Position:
        if symbol in Balance.positionMap:
            return Balance.positionMap[symbol]
        else:
            return Position(symbol)
    
    async def update(symbol, data):

        #logger.info(f"BALANCE  {data}")
        if not symbol in Balance.positionMap:
            Balance.positionMap[ symbol] = Position(symbol)

        if "marketPrice" in data :
            #Balance.positionMap[symbol].avgCost = data["avgCost"]
            await Balance.positionMap[symbol].set("marketPrice",data["marketPrice"])

        if "avgCost" in data :
            #Balance.positionMap[symbol].avgCost = data["avgCost"]
            await Balance.positionMap[symbol].set("avgCost",data["avgCost"])
   
        if "position" in data :
            await Balance.positionMap[symbol].set("position",data["position"])
        
     
        #if "marketPrice" in data and data["marketPrice"]:
        #    Balance.positionMap[symbol].marketPrice = data["marketPrice"]
        #if "marketValue" in data and data["marketValue"]:
        #    Balance.positionMap[symbol].marketValue = data["marketValue"]
    
    async def onUpdatePortfolio(portfoglio : PortfolioItem):
        #logger.info(f"onUpdatePortfolio: {portfoglio}")

        msg = {"type": "UPDATE_PORTFOLIO", "symbol" : portfoglio.contract.symbol , "position" : portfoglio.position, "marketPrice": portfoglio.marketPrice, "marketValue" : portfoglio.marketValue}
        await Balance.update(portfoglio.contract.symbol,msg)
        if Balance.ws:
            ser = json.dumps(msg)
            await Balance.ws.broadcast(msg)

    async def onPositionEvent(position : Position):
        
        #logger.info(f"onPositionEvent: {position}")
      
        msg = {"type": "POSITION", "symbol" : position.contract.symbol , "position" : position.position, "avgCost": position.avgCost}
        #await Balance.update(position.contract.symbol,msg)
        if Balance.ws:
            ser = json.dumps(msg)
            await Balance.ws.broadcast(msg)

        
    async def sym_change(symbol, quantity, price):
        logger.info(f"sym_change: {symbol} {quantity} {price}")
        if not symbol in Balance.positionMap:
            Balance.positionMap[ symbol] = Position(symbol)

        pos = Balance.get_position(symbol)
        logger.info(f" pos.position: { pos.position}")
        
        msg = {"type": "POSITION", "symbol" : symbol , "position" : float(pos.position) + float(quantity), "avgCost": price}
        
        await Balance.update(symbol,msg)
        if Balance.ws:
            ser = json.dumps(msg)
            await Balance.ws.broadcast(msg)

    async def onAccountSummaryEvent(value : AccountValue):
        logger.info(f"onAccountSummaryEvent: {value}")

    async def onAccountValueEvent(value : AccountValue):
        #logger.info(f"onAccountValueEvent: {value.tag}")
        #TODO
        if value.tag == "CashBalance" and value.currency == "USD":
            Balance.cash_usd = float(value.value)
            if Balance.ws:
                await Balance.ws.broadcast({"type":"props", "path": "account.cash_usd", "value":Balance.cash_usd } )
        
        if value.tag == "CashBalance" and value.currency == "EUR":
            Balance.cash_eur = float(value.value)
            if Balance.ws:
                await Balance.ws.broadcast({"type":"props", "path": "account.cash_eur", "value":Balance.cash_eur } )
    
    async def onUSDChanged():
        logger.info(f"propagate cash_usd {Balance.cash_usd}") 

        await Balance.props.renderPage.send({"type":"props", "path": "account.cash_usd", "value":Balance.cash_usd } )

########################################

if __name__ =="__main__":
    with open(CONFIG_FILE, "r", encoding="utf-8") as f:
        config = json.load(f)
    config = convert_json(config)

    console_handler = logging.StreamHandler()
    console_handler.setLevel(logging.INFO)
    formatter = logging.Formatter("%(asctime)s - %(levelname)s - " "[%(filename)s:%(lineno)d] \t%(message)s")
    console_handler.setFormatter(formatter)
    logger.addHandler(console_handler)

    async def main():
        b = Balance(config,None, None)
        await Balance.bootstrap()

        logger.info(Balance.to_dict())
    
        while True:
            await asyncio.sleep(1)

    asyncio.run(main())