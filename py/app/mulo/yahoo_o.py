import asyncio
import logging
import pandas as pd
import yfinance as yf

logger = logging.getLogger(__name__)

class Yahoo:



    async def get_float_list( symbols: list[str]) -> pd.DataFrame:
        df = await Yahoo.get_fundamentals(symbols)

        logger.info("Fetching float list for symbols: %s", symbols)
        logger.info("Fetched fundamentals DataFrame: %s", df)

        df = df.reset_index() if df.index.name == "symbol" else df

        columns = [
            "symbol",
            "float",
            "shares_outstanding",
            "float_pct",
            "shares_short",
            "short_ratio",
            "short_percent_float",
            "market_cap"
        ]
        # Converti NaN / NaT in None (SQL NULL)
        df = df.astype(object).where(pd.notna(df), None)

        return df[[c for c in columns if c in df.columns]]

    async def get_fundamentals( symbols: list[str]) -> pd.DataFrame:
        """
        Recupera i dati fondamentali Yahoo Finance per una lista di ticker.

        Returns:
            DataFrame: una riga per simbolo, con fondamentali e float.
        """

        if not symbols:
            return pd.DataFrame()

        semaphore = asyncio.Semaphore(5)

        async def fetch(symbol):
            async with semaphore:
                try:
                    return await asyncio.to_thread(
                        Yahoo._fetch_fundamentals, symbol
                    )
                except Exception as exc:
                    logger.warning(
                        "Fundamentals error %s: %s", symbol, exc
                    )
                    return {"symbol": symbol, "error": str(exc)}

        results = await asyncio.gather(
            *(fetch(s) for s in dict.fromkeys(symbols))
        )

        df = pd.DataFrame(results)

        if not df.empty:
            df = df.set_index("symbol", drop=True)

        return df

    @staticmethod
    def _raw(data, key):
        value = data.get(key)
        if isinstance(value, dict):
            return value.get("raw")
        return value

    def _fetch_fundamentals( symbol: str) -> dict:
        ticker = yf.Ticker(symbol)
        info = ticker.get_info()

        shares = info.get("sharesOutstanding")
        float_shares = info.get("floatShares")

        float_pct = (
            float_shares / shares * 100
            if float_shares and shares
            else None
        )

        return {
            "symbol": symbol,

            # Company
            "name": info.get("longName"),
            "sector": info.get("sector"),
            "industry": info.get("industry"),
            "country": info.get("country"),

            # Market
            "price": info.get("currentPrice"),
            "market_cap": info.get("marketCap"),
            "enterprise_value": info.get("enterpriseValue"),

            # Shares / Float
            "shares_outstanding": shares,
            "float": float_shares,
            "float_pct": float_pct,
            "implied_shares_outstanding": info.get(
                "impliedSharesOutstanding"
            ),

            # Short interest
            "shares_short": info.get("sharesShort"),
            "shares_short_prior_month": info.get(
                "sharesShortPriorMonth"
            ),
            "short_ratio": info.get("shortRatio"),
            "short_percent_float": info.get("shortPercentOfFloat"),
            "short_percent_shares_outstanding": info.get(
                "sharesPercentSharesOut"
            ),

            # Ownership
            "held_percent_insiders": info.get(
                "heldPercentInsiders"
            ),
            "held_percent_institutions": info.get(
                "heldPercentInstitutions"
            ),

            # Valuation
            "pe_ratio": info.get("trailingPE"),
            "forward_pe": info.get("forwardPE"),
            "peg_ratio": info.get("pegRatio"),
            "price_to_book": info.get("priceToBook"),
            "price_to_sales": info.get("priceToSalesTrailing12Months"),

            # Financials
            "revenue": info.get("totalRevenue"),
            "ebitda": info.get("ebitda"),
            "net_income": info.get("netIncomeToCommon"),
            "gross_margins": info.get("grossMargins"),
            "operating_margins": info.get("operatingMargins"),
            "profit_margins": info.get("profitMargins"),
            "free_cash_flow": info.get("freeCashflow"),
            "operating_cash_flow": info.get("operatingCashflow"),

            # Per share
            "eps": info.get("trailingEps"),
            "forward_eps": info.get("forwardEps"),
            "book_value": info.get("bookValue"),

            # Other
            "beta": info.get("beta"),
            "dividend_yield": info.get("dividendYield"),
            "average_volume": info.get("averageVolume"),
            "average_volume_10d": info.get("averageDailyVolume10Day"),
            "fifty_two_week_high": info.get("fiftyTwoWeekHigh"),
            "fifty_two_week_low": info.get("fiftyTwoWeekLow"),
        }


async def main():
    f = await Yahoo.get_fundamentals(["AAPL"])

    print(f)


if __name__ == "__main__":
    asyncio.run(main())
