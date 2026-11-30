```python
import io
import time
from datetime import date

import pandas as pd
import requests
import streamlit as st
import yfinance as yf

# -----------------------------------
# NSE 200 EMA DAILY SCANNER
# -----------------------------------

st.set_page_config(
    page_title="NSE 200 EMA Scanner",
    layout="wide"
)

st.title("📈 NSE Shares — 200 EMA Daily Scanner")
st.write(
    "इस महीने Daily Candle पर 200 EMA के नीचे से ऊपर "
    "पहली बार बंद हुए शेयरों की लिस्ट"
)

# -----------------------------------
# NSE ALL EQUITY SYMBOLS
# -----------------------------------

@st.cache_data(ttl=3600)
def get_nse_stocks():

    url = "https://archives.nseindia.com/content/equities/EQUITY_L.csv"

    headers = {
        "User-Agent": "Mozilla/5.0",
        "Accept": "text/csv,*/*",
        "Referer": "https://www.nseindia.com/"
    }

    response = requests.get(
        url,
        headers=headers,
        timeout=30
    )
    response.raise_for_status()

    df = pd.read_csv(io.BytesIO(response.content))
    df.columns = df.columns.str.strip().str.upper()

    df["SYMBOL"] = df["SYMBOL"].astype(str).str.strip()
    df["NAME OF COMPANY"] = df["NAME OF COMPANY"].astype(str).str.strip()

    df = df[
        (df["SYMBOL"] != "") &
        (df["SYMBOL"].str.upper() != "SYMBOL")
    ]

    df = df.drop_duplicates(subset=["SYMBOL"])

    return df[["SYMBOL", "NAME OF COMPANY"]]


# -----------------------------------
# GET CLOSE PRICE FROM YFINANCE DATA
# -----------------------------------

def get_stock_close(data, symbol):

    if data is None or data.empty:
        return None

    try:
        if isinstance(data.columns, pd.MultiIndex):

            if symbol in data.columns.get_level_values(0):
                stock_data = data[symbol]

            elif symbol in data.columns.get_level_values(1):
                stock_data = data.xs(
                    symbol,
                    axis=1,
                    level=1
                )

            else:
                return None

            if "Close" not in stock_data.columns:
                return None

            close = stock_data["Close"]

        else:
            if "Close" not in data.columns:
                return None

            close = data["Close"]

        close = pd.to_numeric(close, errors="coerce")
        close = close.dropna()

        if close.empty:
            return None

        close.index = pd.to_datetime(close.index)

        if close.index.tz is not None:
            close.index = close.index.tz_localize(None)

        return close.sort_index()

    except Exception:
        return None


# -----------------------------------
# SCAN 200 EMA CROSSOVER
# -----------------------------------

def scan_200_ema(stocks, progress_bar, status_text):

    results = []
    failed = []

    symbols = [
        str(symbol).strip() + ".NS"
        for symbol in stocks["SYMBOL"].tolist()
    ]

    name_map = dict(
        zip(stocks["SYMBOL"], stocks["NAME OF COMPANY"])
    )

    today = pd.Timestamp(date.today())
    month_start = today.replace(day=1)

    batch_size = 40
    total_batches = (len(symbols) + batch_size - 1) // batch_size

    for batch_no, start in enumerate(
        range(0, len(symbols), batch_size),
        start=1
    ):

        batch = symbols[start:start + batch_size]

        status_text.text(
            f"Scanning batch {batch_no}/{total_batches} "
            f"— {len(batch)} shares"
        )

        try:
            data = yf.download(
                tickers=batch,
                period="1y",
                interval="1d",
                auto_adjust=True,
                group_by="ticker",
                threads=True,
                progress=False
            )

        except Exception:
            data = pd.DataFrame()

        for symbol in batch:

            try:
                close = get_stock_close(data, symbol)

                if close is None or len(close) < 200:
                    failed.append(symbol)
                    continue

                # 200 EMA
                ema = close.ewm(
                    span=200,
                    adjust=False,
                    min_periods=200
                ).mean
